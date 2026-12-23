"""Generate the KubeBlocks execution plan offline from the checked-out case catalog."""
import html
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys

from kubeblocks_cluster import task_suffix
from kubeblocks_pod import check_public_data

CATALOG = Path(__file__).with_name('kubeblocks-test-cases.yaml')
SLUG = r'[a-z0-9]+(?:-[a-z0-9]+)*'
VERSION = r'v?\d+\.\d+\.\d+(?:[-+][a-zA-Z0-9.+-]+)?'
# Non-secret test/kbcli/test_kbcli.sh options. Ownership, lifecycle and
# variant switches are never accepted from ARGS, even on a default variant.
OPTIONS = dict(pair.split(':') for pair in '''
lc:limit-cpu lm:limit-memory s:storage lb:load-balancer lt:logs-tail
ro:random-ops vs:volume-snapshot eb:enable-backup bt:backup-times dt:delete-times
ca:check-addon oc:only-cluster ol:ape-local tm:test-mode cmpd:component-definition
cr:check-recovery b:benchmark ok:only-kubectl tpi:test-para-impact okb:only-kbcli
go:generate-output ld:large-data ldb:large-data-backup ds:data-size cds:chaos-durations
em:enable-monitor ops:test-ops er:enable-rollout edi:enable-dynamic-instance
rhn:random-hostnetwork rnp:random-nodeport rhs:random-heterogeneous
cpm:compatibility-mode inm:inforsuite-network-mode
'''.split())
ALIASES = {'-' + key: '--' + value for key, value in OPTIONS.items()}
ALLOWED = set(ALIASES.values())
FIXED = {'--external-etcd', '--enable-proxy', '--enable-orchestrator',
         '--service-version', '--topology', '--replicas'}


def check(condition, message):
    if not condition:
        raise ValueError(message)


def parse_args(text, fixed=False):
    check(len(text.encode()) <= 256 and (not text or text.isprintable()),
          'Invalid ARGS length or control character (maximum 256 bytes)')
    try:
        words = shlex.split(text)
    except ValueError:
        raise ValueError('Invalid argument quoting') from None
    result = {}
    tokens = iter(words)
    for word in tokens:
        key, sep, value = word.partition('=')
        check(re.fullmatch(r'--?[A-Za-z][A-Za-z0-9-]*', key), 'Expected an option name')
        key = ALIASES.get(key, key)
        check(key in (FIXED if fixed else ALLOWED), f'{key}: managed or unsupported option')
        check(key not in result, f'{key}: duplicate option')
        if not sep:
            value = next(tokens, '')
        check(value.strip() and not value.startswith('-'), f'{key}: missing value')
        check(re.fullmatch(r'[\w.,:/+=@% -]+', value) and not re.search(r'\s-', value),
              f'{key}: unsupported value format')
        check_public_data(value)
        result[key] = value
    return result


def load_catalog():
    # Use yq in the checkout's toolchain. Never include the YAML text in errors.
    def unique(pairs):
        data = dict(pairs)
        check(len(data) == len(pairs), 'Duplicate configuration field')
        return data
    raw = subprocess.run(['yq', '-o=json', '.', str(CATALOG)], capture_output=True)
    check(raw.returncode == 0, 'Cannot parse kubeblocks-test-cases.yaml')
    return json.loads(raw.stdout, object_pairs_hook=unique)


def schema(row, required, optional=''):
    keys = set(required.split())
    check(isinstance(row, dict) and keys <= row.keys() <= keys.union(optional.split()),
          f'Invalid configuration fields, required {required}')


def slug(value):
    check(isinstance(value, str) and re.fullmatch(SLUG, value), 'Invalid configuration identifier')
    return value


def validate_filter(rule):
    schema(rule, '', 'requires-version exclude-versions exclude-providers exclude-on')
    if 'requires-version' in rule:
        check(re.fullmatch(r'v?\d+\.\d+\.\d+', rule['requires-version']), 'Invalid minimum version')
    if 'exclude-on' in rule:
        pair = rule['exclude-on']
        schema(pair, 'version providers')
        check(isinstance(pair['version'], str) and pair['version'], 'Invalid version condition')
    for values in [rule.get('exclude-versions', []), rule.get('exclude-providers', []),
                   rule.get('exclude-on', {}).get('providers', [])]:
        check(isinstance(values, list) and all(isinstance(x, str) and x for x in values),
              'Invalid version/provider list')


def engine_id(value):
    if isinstance(value, str) and re.fullmatch(r'[0-9]+', value):
        value = int(value)
    check(type(value) is int and value >= 0, 'Invalid engine id')
    return value


def index_catalog(config):
    schema(config, 'engines service')
    check(all(isinstance(rows, list) and rows for rows in config.values()), 'Empty catalog')
    ids, names, variants, services = set(), {}, {}, {}

    def register(name, key):
        check(isinstance(name, str) and re.fullmatch(r'[\w() -]+', name) and name == name.strip()
              and not name.isdigit() and name not in ('none', 'auto'), 'Invalid selector')
        check(name not in names, f'Duplicate name or alias {name}')
        names[name] = key

    for engine in config['engines']:
        i = engine_id(engine.get('id'))
        check(i not in ids, 'Duplicate or invalid engine id')
        ids.add(i)
        if engine.get('enabled') is False:
            schema(engine, 'id enabled name status')
            check(engine['status'] in ('disabled', 'reserved', 'flow'), 'Invalid disabled status')
            register(engine['name'], engine['status'])
            continue
        schema(engine, 'id enabled category storage variants')
        check(i not in (0, 3) and engine['enabled'] is True and engine['variants']
              and engine['category'] in ('enterprise', 'community'), f'Invalid engine {i}')
        check(re.fullmatch(r'[a-z0-9][-a-z0-9.]*', engine['storage']), 'Invalid storage class')
        for v in engine['variants']:
            schema(v, 'name variant stages args', 'aliases pre current pre-name')
            key = (i, slug(v['variant']))
            check(key not in variants, f'Duplicate variant for {i}')
            check(v['stages'] in (['pre', 'current'], ['current']), f'Invalid stages for {i}')
            check(isinstance(v.get('aliases', []), list), 'Invalid alias list')
            register(slug(v['name']), key)
            for alias in v.get('aliases', []):
                register(alias, key)
            if 'pre-name' in v:
                slug(v['pre-name'])
            for stage in ('current', 'pre'):
                validate_filter(v.get(stage, {}))
            parse_args(v['args'], fixed=True)
            variants[key] = (dict(engine, id=i), v)
    for s in config['service']:
        schema(s, 'id source name variant args')
        key = (engine_id(s['id']), slug(s['source']))
        check(key in variants, 'Unknown service source')
        check(slug(s['name']) not in services, 'Duplicate service name')
        slug(s['variant'])
        check(parse_args(s['args'], fixed=True), 'Missing service parameters')
        services[s['name']] = (key, s)
    return names, variants, services


def select(text, names):
    selected, errors = [], []
    for token in text.split('|'):
        name = token.strip()
        key = names.get(name, 'unknown')
        if isinstance(key, tuple):
            selected.append(key)
        else:
            errors.append(f'{name or "<empty>"}: {key}')
    check(not errors, 'Invalid selection: ' + ', '.join(errors))
    return selected


def excluded(rule, version, provider):
    if rule.get('requires-version'):
        def numbers(text):
            return tuple(map(int, re.findall(r'\d+', text)[:3]))
        if numbers(version) < numbers(rule['requires-version']):
            return 'below minimum version'
    if any(version.startswith(part) for part in rule.get('exclude-versions', [])):
        return 'excluded version'
    if provider in rule.get('exclude-providers', []):
        return 'excluded provider'
    pair = rule.get('exclude-on')
    if pair and pair['version'] in version and provider in pair['providers']:
        return 'excluded version/provider'
    return ''


# Historical release boundaries are independent of the four current cluster slots.
LEGACY_GROUPS = (
    'yashandb|weaviate|pgpool|oceanbase|orchestrator|dolphindb|starrocks|mogdb|risingwave|vault|opensearch|greptimedb|victoria-metrics',
    'orioledb|oceanbase-proxy|victoria-logs|minio|foundationdb|rustfs|camellia-redis-proxy|polardb-pg|tidb|loki|rabbitmq|influxdb|zookeeper',
    'milvus|damengdb|kingbase|seaweedfs|etcd|vanilla-pg|greatdb|mssql|nebula|gaussdb|oceanbase-ent|oceanbase-ocp|oceanbase-pingan|tdengine|valkey',
    'kafka|qdrant|doris|starrocks-ent|asmysql|asmysql-orc|asmysql-proxy|asmysql-orc-proxy|clickhouse|selectdb|pulsar|nacos|apecloud-mysql',
    'hadoop|he3sql|hive|redis|postgresql|redis-cluster|postgresql-etcd|mongodb|mongodb-shard|rocketmq|oracle|elasticsearch|mariadb',
)


def skipped_sources(skip, names, ordered, release):
    if not skip:
        return set()
    # SKIP matches a whole sequence. A stale name must not shorten it or fail the plan.
    sequence = [names.get(token.strip()) for token in skip.split('|')]
    if any(not isinstance(key, tuple) for key in sequence):
        return set()
    groups = [select(text, names) for text in LEGACY_GROUPS] if release else [ordered]
    skipped = set()
    for group in groups:
        if any(group[i:i + len(sequence)] == sequence for i in range(len(group))):
            skipped.update(group)
    return skipped


def build(config, env):
    names, variants, services = index_catalog(config)
    mode = env.get('CLUSTER_MODE', 'existing')
    stage = env.get('TEST_STAGE', 'all')
    group = env.get('GROUP_PREFIX', 'single')
    slot = env.get('EXISTING_CLUSTER_ID') or 'cluster-1'
    version = env.get('KB_VERSION', '')
    previous = env.get('KB_PRE_VERSION', '')
    provider = env.get('CLOUD_PROVIDER', 'eks').lower()
    check(mode in ('existing', 'terraform'), 'Invalid CLUSTER_MODE')
    check(stage in ('all', 'preview', 'service') and (stage != 'service' or mode == 'terraform'),
          'Invalid TEST_STAGE for mode')
    check(re.fullmatch(r'single|g[1-5]', group), 'Invalid GROUP_PREFIX')
    check(re.fullmatch(VERSION, version) and (not previous or re.fullmatch(VERSION, previous)),
          'Invalid KB_VERSION or KB_PRE_VERSION')
    check(re.fullmatch(SLUG, provider), 'Invalid CLOUD_PROVIDER')
    if mode == 'existing':
        check(re.fullmatch('cluster-[1-4]', slot) and (group == 'single' or slot == 'cluster-' + group[1]),
              'Invalid cluster slot or group mismatch')
    target = version if version.startswith('v') else 'v' + version
    text = env.get('TEST_TYPE', '')
    if group != 'single':
        check(text, 'Missing release group selection')
    ordered = select(text, names) if text else list(variants)
    selected = set(ordered)
    existing_release = mode == 'existing' and group != 'single'
    if existing_release:
        check(len(selected) == len(ordered), f'Duplicate release test in {group} on {slot}')
    skipped = set()
    service_reason = '' if text else 'empty selection'
    prefix = env.get('KUBEBLOCKS_E2E_TEST_VERSION') or 'v1.0.'
    if previous or 'alpha' in target.lower() or not target.startswith(prefix):
        service_reason = 'upgrade, alpha or version prefix exclusion'
    elif text:
        skipped = skipped_sources(env.get('KUBEBLOCKS_E2E_TEST_SKIP', '').strip(), names, ordered,
                                  existing_release)
    extra = parse_args(env.get('ARGS', ''))
    plan = {name: [] for name in ('pre', 'current', 'service', 'install', 'execution')}
    details, keys = [], set()
    task_names = {}
    skipped_cases = []

    def add(section, phase, engine, name, variant, resource, args, reason='', requires=False, conditions=None,
            source=None):
        case = f'{group}-{phase}-{resource}'
        check(case not in keys, f'Duplicate case_key {case}')
        keys.add(case)
        details.append((name, str(engine['id']), variant, phase, args, case, reason or 'selected'))
        if reason:
            if source in selected:
                skipped_cases.append((name, str(engine['id']), phase, reason))
            return
        if mode == 'existing':
            suffix = task_suffix(group, phase, resource)
            other = task_names.setdefault(suffix, case)
            check(other == case, f'Namespace collision: {other} and {case}')
        argv = shlex.split(args)
        for option, value in extra.items():
            check(option not in argv, f'{option}: conflict with {case}')
            argv.extend([option, value])
        item = dict(id=str(engine['id']), name=name, variant=variant, stage=phase, case_key=case,
                    resource_key=resource, args=args, test_args=shlex.join(argv), argv=argv,
                    category=engine['category'], requires_pre=requires, storage=engine['storage'],
                    version=previous if phase in ('pre', 'install-previous') else version,
                    previous_version=previous if requires else '', run=True)
        conditions = conditions or {}
        item['requires-version'] = conditions.get('requires-version', '')
        item['exclude-versions'] = '|'.join(conditions.get('exclude-versions', []))
        plan[section].append(item)

    for key, (engine, v) in variants.items():
        name, variant = v['name'], v['variant']
        resource = engine['variants'][0]['name'] + '-' + variant
        common = 'not selected' if key not in selected else 'independent service run' if stage == 'service' else ''
        rule = v.get('current', {})
        if 'pre' in v['stages']:
            reason = common or ('no previous version' if not previous else excluded(v.get('pre', rule), target, provider))
            add('pre', 'pre', engine, v.get('pre-name', name + '-pre'), variant, resource, v['args'],
                reason, conditions=v.get('pre', rule), source=key)
        add('current', 'current', engine, name, variant, resource, v['args'],
            common or excluded(rule, target, provider), bool(previous and 'pre' in v['stages']), rule, source=key)
    if mode == 'existing' and not plan['current']:
        service_reason = service_reason or 'no ordinary tests'
    for name, (key, service) in services.items():
        engine, source = variants[key]
        resource = source['name'] + '-' + service['variant']
        add('service', 'service', engine, name, service['variant'], resource, service['args'],
            service_reason or ('not selected' if key not in selected else
                               'original group skipped' if key in skipped else ''), source=key)
    plan['execution'] = plan['service'] if stage == 'service' else plan['current']
    if plan['execution'] or plan['pre']:
        install = dict(id=0, category='community', storage='none')
        if previous:
            add('install', 'install-previous', install, 'install-kubeblocks-pre', 'default', 'kubeblocks', '')
        args = '' if stage == 'service' else '--config-s3 true --upgrade true'
        if previous:
            args += ' --keep-resource true'
        add('install', 'upgrade' if previous else 'install', install, 'install-kubeblocks',
            'default', 'kubeblocks', args)
    check(max(map(len, plan.values())) <= 256, 'Matrix exceeds GitHub Actions limit')
    ids = sorted({i for i, _ in selected})
    dry_run = stage == 'preview' or env.get('DRY_RUN', '').lower() == 'true'
    return plan, summary(plan, details, skipped_cases, ids, env.get('CONFIG_REF', 'local'),
                         mode, slot, group, version, previous, dry_run)


def summary(plan, details, skipped_cases, ids, ref, mode, slot, group, version, previous, dry_run):
    context = [mode, group]
    if mode == 'existing':
        context.append(slot)
    if dry_run:
        context.append('Dry Run')
    lines = ['## KubeBlocks Test Plan', '', ' · '.join(f'`{value}`' for value in context), '']

    def table(headers, rows):
        lines.extend(['|' + '|'.join(headers) + '|', '|---' * len(headers) + '|'])
        for row in rows:
            lines.append('|' + '|'.join(html.escape(cell).replace('|', '&#124;') for cell in row) + '|')
        lines.append('')

    table(('KB Version', 'Previous Version', 'Selected IDs'),
          [(version, previous or '-', ', '.join(map(str, ids)))])
    lines.extend([' · '.join(f'{key}: {len(value)}' for key, value in plan.items()), ''])
    if not plan['install']:
        lines.extend(['Empty plan: no applicable tests in this stage. See reasons below.', ''])

    # Execution aliases current or service. List each case once, in stage order.
    installs = plan['install']
    cases = installs[:-1] + plan['pre'] + installs[-1:] + plan['current'] + plan['service']
    if cases:
        lines.extend([f'### ✅ Selected Cases ({len(cases)})', ''])
        table(('Name', 'ID', 'Stage', 'Fixed args'),
              ((case['name'], case['id'], case['stage'], case['args']) for case in cases))
    if skipped_cases:
        lines.extend([f'### ⏭️ Skipped Cases for Selected Engines ({len(skipped_cases)})', ''])
        table(('Name', 'ID', 'Stage', 'Reason'), skipped_cases)

    lines.extend(['Pending runtime checks: pre-test results and cluster capacity.', '',
                  '<details>', f'<summary>Full case matrix ({len(details)})</summary>', '',
                  f'Config `{html.escape(ref)}`', ''])
    table(('Name', 'ID', 'Variant', 'Stage', 'Fixed args', 'case_key', 'Reason'), details)
    lines.append('</details>')
    return '\n'.join(lines) + '\n'


def main():
    output = Path('plan.json')
    summary_file = os.getenv('GITHUB_STEP_SUMMARY')
    try:
        plan, report = build(load_catalog(), os.environ)
        data = json.dumps(plan, separators=(',', ':'))
        check(len(data.encode('utf-16-le')) <= 900000, 'Plan too large for GitHub outputs')
        check_public_data(data)
        output.write_text(data + '\n', encoding='utf-8')
    except (ValueError, TypeError, KeyError, AttributeError, OSError) as exc:
        error = str(exc) if isinstance(exc, (ValueError, OSError)) else 'Invalid catalog shape'
        print('Matrix generation failed: ' + error, file=sys.stderr)
        if summary_file:
            with open(summary_file, 'a', encoding='utf-8') as stream:
                stream.write('## Invalid KubeBlocks plan\n\n' + html.escape(error) + '\n')
        return 1
    if (os.getenv('TEST_STAGE') == 'preview' or os.getenv('DRY_RUN', '').lower() == 'true'
            or not plan['install']):
        if summary_file:
            with open(summary_file, 'a', encoding='utf-8') as stream:
                stream.write(report)
        else:
            print(report, end='')
    return 0


if __name__ == '__main__':
    sys.exit(main())
