#!/usr/bin/env python3
"""Merge KubeBlocks artifacts in plan order. Defer failure until after notification."""
import argparse
import json
import os
import re
import sys
import time
from collections import defaultdict
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import requests


CATEGORIES = ('community', 'enterprise')
PASSED, FAILED, BLOCKED = '[PASSED]', '[FAILED]', '[BLOCKED]'
MARKER = re.compile(r'\[kb:([^\[\]]+)\]\Z')


def report_fields(report):
    """Equivalent to utils.sh --type 36 for raw and hash-encoded reports."""
    if not report:
        return ['', '', '', '', '', '']
    version = mode = operation = ''
    counts = {PASSED: 0, FAILED: 0, '[SKIPPED]': 0}
    for line in report.replace('##', '\n').replace('#', ' ').splitlines():
        def value(field):
            match = re.search(r'\b' + field + r'=([^;\s\]|]+)', line)
            return match.group(1) if match else ''

        if '[Create]' in line and not version:
            version = re.sub(r'^\D+', '', value('ServiceVersion') or value('ClusterVersion'))
            mode = value('Topology') or mode
        for status in counts:
            if status in line:
                counts[status] += 1
                break
        if FAILED in line and not operation:
            parts = line.split('|')
            operation = parts[1].strip() if len(parts) > 1 else ''
            if operation in ('[Failover]', '[NoFailover]', '[Backup]', '[Restore]'):
                operation += value('HA') or value('BackupMethod')
    return [version, mode, *map(str, counts.values()), operation]


def read_plan(path):
    plan = json.loads(path.read_text(encoding='utf-8'))
    cases = {}
    for stage in ('install', 'pre', 'execution'):
        for item in plan[stage]:
            key = item['case_key']
            if not key or key in cases:
                raise ValueError('empty or duplicate case_key in plan')
            if stage != 'install' and item['category'] not in CATEGORIES:
                raise ValueError(f'unknown category for {key}')
            cases[key] = item
    blocked = set(plan.get('blocked', []))
    if blocked - cases.keys():
        raise ValueError('blocked case missing from plan')
    markers = {}
    if plan.get('indexed_group'):
        markers = {f"{plan['indexed_group']}-execution-{i}": item['case_key']
                   for i, item in enumerate(plan['execution'])}
    return cases, {item['case_key'] for item in plan['install']}, blocked, markers


def read_results(folder, cases, run_id, attempt):
    artifacts = defaultdict(lambda: defaultdict(list))
    invalid = False
    for path in folder.rglob('result.json'):
        try:
            row = json.loads(path.read_text(encoding='utf-8'))
            key = row['case_key']
            if key not in cases or str(row.get('run_id', run_id)) != run_id:
                continue
            number = int(str(row['run_attempt']))
            if not 1 <= number <= attempt:
                raise ValueError('invalid attempt')
            artifacts[key][number].append(row)
        except (OSError, KeyError, TypeError, ValueError):
            print('Invalid result artifact:', path, file=sys.stderr)
            invalid = True
    return artifacts, invalid


def list_jobs(repo, run_id, attempt, token):
    base = os.getenv('GITHUB_API_URL', 'https://api.github.com').rstrip('/')
    url = f'{base}/repos/{repo}/actions/runs/{run_id}/attempts/{attempt}/jobs'
    headers = {'Authorization': f'Bearer {token}', 'Accept': 'application/vnd.github+json'}
    page = 1
    jobs = []
    while True:
        response = requests.get(url, headers=headers, params={'per_page': 100, 'page': page}, timeout=15)
        response.raise_for_status()
        data = response.json()
        batch = data['jobs']
        if not isinstance(batch, list) or any(not isinstance(job, dict) for job in batch):
            raise ValueError('invalid jobs response')
        jobs.extend(batch)
        # Keep the authenticated request on the original endpoint, following
        # only the page number from GitHub's Link header.
        if isinstance(response.links, dict) and 'next' in response.links:
            query = urlsplit(response.links['next']['url']).query
            next_page = int(parse_qs(query)['page'][0])
            if next_page <= page:
                raise ValueError('invalid Jobs API pagination')
            page = next_page
            continue
        if 'total_count' in data:
            if len(jobs) >= int(data['total_count']):
                return jobs
            if not batch:
                raise ValueError('incomplete jobs response')
        elif len(batch) < 100:
            return jobs
        page += 1


def job_names(cases, markers):
    """Map exact leaf names to case keys, independent of reusable workflow callers."""
    indices = {key: marker.rsplit('-', 1)[1] for marker, key in markers.items()}
    names = {}
    for key, item in cases.items():
        group = key.split('-', 1)[0]
        prefix = '' if group == 'single' else group + ' '
        if key in indices:
            labels = [f"test {item['name']}", f"test engine-{indices[key]}"]
        elif item['stage'] == 'preflight':
            labels = ['preflight']
        else:
            stage = item['stage'] if item['stage'] in ('pre', 'service') else 'test'
            labels = [f"{stage} {item['name']}"]
        for label in labels:
            name = prefix + label
            if names.setdefault(name, key) != key:
                raise ValueError(f'ambiguous job name: {name}')
    return names


def job_history(cases, artifacts, repo, run_id, attempt, token, markers, names):
    # A skipped job is not a new execution. A cancelled job without an
    # artifact IS a new execution and must never inherit an earlier pass.
    remaining = set(cases)
    history = {}
    for number in range(attempt, 0, -1):
        if not remaining:
            break
        expected = {k for k in remaining if number in artifacts[k]
                    and any(r.get('result') != BLOCKED for r in artifacts[k][number])}
        for retry in range(3):
            matches = defaultdict(list)
            skipped = set()
            try:
                if not token or not repo or not run_id:
                    raise ValueError('missing GitHub configuration')
                for job in list_jobs(repo, run_id, number, token):
                    leaf = (job.get('name') or '').rsplit(' / ', 1)[-1]
                    # Earlier attempts may still have the old [kb:...] suffix.
                    marker = MARKER.search(leaf)
                    key = markers.get(marker[1], marker[1]) if marker else names.get(leaf)
                    if key not in remaining:
                        continue
                    if str(job.get('run_attempt', number)) != str(number) or str(job.get('run_id', run_id)) != run_id:
                        continue
                    if job.get('conclusion') == 'skipped':
                        skipped.add(key)
                    else:
                        matches[key].append(job)
                required = expected | matches.keys()
                if number == 1:
                    required.update(k for k in remaining - skipped if not artifacts[k])
                if all(len(matches[k]) == 1 and job_url(matches[k][0], repo, run_id)
                       for k in required):
                    break
            except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
                print(f'Jobs API attempt {number}: {type(exc).__name__}', file=sys.stderr)
                if retry == 2 or not token or not repo or not run_id:
                    # Unknown newer history precludes linking to an older job.
                    for key in remaining:
                        history[key] = (number, [], False)
                    return history
            if retry < 2:
                time.sleep(2 ** retry)
        for key in list(remaining):
            if matches[key] or number in artifacts[key] or number == 1:
                # No matching job or artifact is not proof that a job was skipped.
                known = bool(matches[key] or number in artifacts[key] or key in skipped)
                history[key] = (number, matches[key], known)
                remaining.remove(key)
    return history


def job_url(job, repo, run_id):
    server = os.getenv('GITHUB_SERVER_URL', 'https://github.com').rstrip('/')
    prefix = f'{server}/{repo}/actions/runs/{run_id}/job/'
    url = job.get('html_url') or ''
    if not isinstance(url, str) or not url.startswith(prefix):
        return ''
    job_id = url[len(prefix):]
    if not job_id.isdigit() or str(job.get('id', job_id)) != job_id:
        return ''
    return url


def resolve(rows, history, blocked, repo, run_id):
    number, jobs, known = history
    records = rows.get(number, [])
    record = records[0] if len(records) == 1 else {}
    status = record.get('result')
    if not jobs and (status == BLOCKED or (not records and blocked)):
        return BLOCKED, '', report_fields(''), ['前置阻断'], False
    url = job_url(jobs[0], repo, run_id) if len(jobs) == 1 else ''
    issues = []
    if not records:
        status = FAILED
        issues.append('缺失结果' if jobs or not known else '未启动')
        if not known and rows:
            last = max(rows)
            previous = rows[last]
            if len(previous) == 1 and previous[0].get('result') in (PASSED, FAILED, BLOCKED):
                issues.append(f"轮次未确认，历史记录 #{last} {previous[0]['result']}")
    elif len(records) > 1:
        status = FAILED
        issues.append('重复结果')
    elif status not in (PASSED, FAILED, BLOCKED) or not isinstance(record.get('report', ''), str):
        status = FAILED
        issues.append('无效结果')
    elif status == BLOCKED:
        issues.append('前置阻断')
    fields = report_fields(record.get('report') or '') if isinstance(record.get('report'), str) else report_fields('')
    if fields[3] not in ('', '0'):
        status = FAILED
    for job in jobs:
        conclusion = job.get('conclusion')
        if conclusion and conclusion != 'success':
            status = FAILED
            issues.append(conclusion)
    if str(record.get('archive_status', '')).lower().strip('[]') in ('failed', 'failure', 'error'):
        issues.append('归档失败')
    link_failed = not url and bool(jobs or records or not known)
    if link_failed:
        issues.append('日志链接异常')
    return status, url, fields, issues, link_failed


def message_row(item, status, url, fields, issues):
    name = item['name']
    fields[-1] = ' '.join(filter(None, [fields[-1], *issues]))
    return '|'.join(re.sub(r'[|#\r\n]', ' ', value) for value in [name, status, *fields, url])


def merge(plan, results):
    cases, installs, explicitly_blocked, markers = read_plan(plan)
    repo = os.getenv('GITHUB_REPOSITORY', '')
    run_id = os.getenv('GITHUB_RUN_ID', '')
    attempt = int(os.getenv('GITHUB_RUN_ATTEMPT', '1'))
    artifacts, failed = read_results(results, cases, run_id, attempt)
    preflight = os.getenv('FAILED_PREFLIGHT_KEY')
    if preflight:
        # Preflight has no result artifact. Its workflow conclusion is authoritative
        # for this attempt, even if older attempts produced installation results.
        explicitly_blocked.update(cases)
        cases = {preflight: {'name': 'preflight', 'stage': 'preflight'}, **cases}
        installs.add(preflight)
        artifacts[preflight][attempt].append({'result': FAILED})
    history = job_history(cases.keys() - explicitly_blocked, artifacts, repo, run_id, attempt,
                          os.getenv('GH_TOKEN') or os.getenv('GITHUB_TOKEN'), markers, job_names(cases, markers))
    categories = {item['category'] for key, item in cases.items() if key not in installs}
    messages = {category: [] for category in CATEGORIES}
    statuses = {}
    pre = {item['resource_key']: key for key, item in cases.items() if item['stage'] == 'pre'}
    link_failed = False
    for key, item in cases.items():
        prerequisites = [k for k in installs if k in statuses and
                         not (item['stage'] == 'pre' and cases[k]['stage'] == 'upgrade')]
        if item['stage'] == 'current' and item.get('requires_pre') and pre:
            prerequisites.append(pre.get(item['resource_key']))
        blocked = any(statuses.get(k) != PASSED for k in prerequisites)
        execution = history.get(key, (attempt, [], True))
        if key in explicitly_blocked:
            status, url, fields, issues, broken = BLOCKED, '', report_fields(''), ['前置阻断'], False
        else:
            status, url, fields, issues, broken = resolve(artifacts[key], execution, blocked, repo, run_id)
        statuses[key] = status
        failed |= status != PASSED or '归档失败' in issues
        link_failed |= broken
        if issues:
            prefix = '::warning::' if broken else ''
            print(f'{prefix}{key} attempt {execution[0]}: {", ".join(issues)}', file=sys.stderr)
        row = message_row(item, status, url, fields, issues)
        for category in categories if key in installs else [item['category']]:
            messages[category].append(row)
    for category, rows in messages.items():
        Path(f'{category}.txt').write_text('##'.join(rows), encoding='utf-8')
    outputs = f'failed={str(failed).lower()}\nlink_failed={str(link_failed).lower()}\n'
    if os.getenv('GITHUB_OUTPUT'):
        with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as output:
            output.write(outputs)
    print(outputs, end='')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--results', type=Path, required=True)
    args = parser.parse_args()
    merge(args.plan, args.results)
