"""Shared report parsing for artifact creation and legacy result imports."""
import re

PASSED, FAILED, BLOCKED = '[PASSED]', '[FAILED]', '[BLOCKED]'
FIELDS = ('version', 'topology', 'passed', 'failed', 'skipped', 'operation')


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


def public_summary(report):
    """Only publish short labels and counts, never free-form failure details."""
    fields = report_fields(report)
    for i, pattern in ((0, r'[0-9][A-Za-z0-9.+_-]{0,63}'),
                       (1, r'[A-Za-z0-9_.-]{1,64}'),
                       (5, r'\[[A-Za-z0-9_. -]{1,48}\][A-Za-z0-9_.-]{0,32}')):
        if not re.fullmatch(pattern, fields[i]):
            fields[i] = ''
    return dict(zip(FIELDS, fields))


def result_fields(record):
    if 'summary' not in record:
        report = record.get('report', '')
        return report_fields(report) if isinstance(report, str) else None
    summary = record['summary']
    if not isinstance(summary, dict) or not all(isinstance(summary.get(k), str) for k in FIELDS):
        return None
    fields = [summary[k] for k in FIELDS]
    if fields[2:5] != ['', '', ''] and not all(n.isdecimal() for n in fields[2:5]):
        return None
    return fields
