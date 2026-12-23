"""Terraform runner and shared, per-attempt result packaging."""
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tarfile
import time

from kubeblocks_cluster import emit, require
from kubeblocks_pod import check_public_data, redact
from kubeblocks_report import public_summary

E = os.environ
REPORT = 'test-result-report-output.log'


def terraform():
    pre = E['STAGE'] in ('pre', 'install-previous')
    script = 'kbcli-pre-test.sh' if pre else 'kbcli-test.sh'
    args = shlex.split(E['TEST_ARGS'])
    command = ['bash', '.github/utils/' + script, '--type', E['TEST_TYPE'],
               '--kubeblocks-version', E['KB_VERSION'].removeprefix('v')]
    previous = E['KB_PRE_VERSION'].removeprefix('v')
    if previous:
        command.extend(['--previous-version', previous])
    for key in ('RANDOM_SUFFIX', 'REGION', 'CLOUD_PROVIDER', 'CLUSTER_NAME'):
        if E.get(key):
            command.extend(['--' + key.lower().replace('_', '-'), E[key]])
    if '--only-kubectl' in args:
        command.extend(['--example-dir', str(Path('testinfra/examples').resolve())])
    elif '--ape-local' not in args:
        if '--generate-output' not in args:
            args.extend(['--generate-output', 'true'])
        if not pre and not previous and '--service-version' not in args and '--chaos-mesh' not in args:
            args.extend(['--chaos-mesh', 'true'])
    if E.get('AWS_ACCESS_KEY_ID') and E.get('AWS_SECRET_ACCESS_KEY'):
        args.extend(['--aws-access-key-id', E['AWS_ACCESS_KEY_ID'], '--aws-secret-access-key', E['AWS_SECRET_ACCESS_KEY']])
    if E.get('JIHULAB_ACCESS_TOKEN') and not re.match(r'v?0\.[5-8]\.', E['KB_VERSION']):
        args.extend(['--jihulab-token', E['JIHULAB_ACCESS_TOKEN']])
    command.extend(['--args', shlex.join(args)])
    with open(E['FILE_LOG'], 'w') as log, subprocess.Popen(command, cwd='testinfra', text=True,
            errors='replace', stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as process:
        for line in process.stdout:
            clean = redact(line)
            print(clean, end='', flush=True)
            log.write(clean)
        return process.wait()


def safe_read(path):
    require(path.is_file() and not path.is_symlink(), 'Expected regular result file')
    return redact(path.read_text(errors='replace'))


def collect():
    root = Path('testinfra') if E['CLUSTER_MODE'] == 'terraform' else Path('.')
    path = Path(E['FILE_LOG'])
    log = safe_read(path) if path.exists() else ''
    report = safe_read(root / REPORT) if (root / REPORT).exists() else ''
    passed = E['OUTCOME'] == 'success' and bool(log.strip()) and '[FAILED]' not in log + report
    suffix = E.get('RANDOM_SUFFIX', '')
    if E['TEST_TYPE'] == '0' and not suffix:
        match = re.search(r'\[RANDOM-SUFFIX\]\s*([a-z0-9-]+)', log)
        suffix = match[1] if match else ''
    if E['STAGE'] == 'install-previous' and not suffix:
        passed = False
    require(re.fullmatch('[a-z0-9-]{0,63}', suffix), 'Invalid suffix')
    emit('random-suffix', suffix, 'GITHUB_OUTPUT')
    emit('test-result-report', ' '.join(report.splitlines()), 'GITHUB_OUTPUT')
    status = '[PASSED]' if passed else '[FAILED]'
    emit('test-result', status, 'GITHUB_OUTPUT')
    engine = re.search(r'-{5,}([^#(\n]+)\(', report)
    name = re.sub(r'[^a-zA-Z0-9_.-]', '_', engine[1].strip() if engine else E['TEST_NAME'])
    filename = name + 'Test_Report.log'
    data = dict(run_id=E['GITHUB_RUN_ID'], case_key=E['CASE_KEY'], run_attempt=int(E['GITHUB_RUN_ATTEMPT']),
                result=status, summary=public_summary(report), archive_status='skipped')
    if E['STAGE'] == 'install-previous':
        data['suffix'] = suffix
    if E['STAGE'] == 'pre' and Path('pre-data.json').exists():
        record = json.loads(Path('pre-data.json').read_text())
        data['pre_data'] = {k: record[k] for k in ('origin', 'resources', 'namespace', 'suffix')}
    folder = Path('archive')
    folder.mkdir(exist_ok=True)
    if log:
        (folder / filename).write_text(log)
    if report:
        (folder / REPORT).write_text(report)
    if Path('diagnostics.log').exists():
        (folder / 'diagnostics.log').write_text(safe_read(Path('diagnostics.log')))
    if E['KB_PRE_VERSION'] or E['STAGE'] == 'upgrade':
        snapshots = list(root.glob('upgrade_restart_snapshot_*.log'))
        if snapshots:
            target = folder / f"restart_snapshot_{E['GITHUB_RUN_ID']}_{time.strftime('%Y%m%d%H%M%S')}.tar.gz"
            with tarfile.open(target, 'w:gz') as tar:
                for source in snapshots:
                    clean = Path(source.name + '.redacted')
                    clean.write_text(safe_read(source))
                    tar.add(clean, arcname=source.name)
    payload = json.dumps(data)
    check_public_data(payload)
    Path('result.json').write_text(payload)
    emit('artifact-ready', 'true', 'GITHUB_OUTPUT')
    return 0 if passed else 1


def upload():
    path = Path('result.json')
    row = json.loads(path.read_text())
    version = 'v' + E['KB_VERSION'].removeprefix('v')
    prefix = '/'.join(['oss://' + E['OSS_BUCKET'], 'reports/kubeblocks', version,
                       E['GITHUB_RUN_ID'], E['GITHUB_RUN_ATTEMPT'], E['CASE_KEY'], ''])
    row['archive_status'] = 'failed'
    path.write_text(json.dumps(row))
    files = list(Path('archive').iterdir())
    if not files:
        return 1
    for file in files:
        for _ in range(3):
            if subprocess.run(['ossutil', 'cp', '-f', str(file), prefix + file.name]).returncode == 0:
                break
            time.sleep(1)
        else:
            return 1
    row['archive_status'] = 'uploaded'
    path.write_text(json.dumps(row))
    return 0


if __name__ == '__main__':
    sys.exit({'terraform': terraform, 'collect': collect, 'upload': upload}[sys.argv[1]]())
