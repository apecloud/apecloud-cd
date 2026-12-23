#!/usr/bin/env python3
"""Adapt a validated KubeBlocks matrix item to the testinfra Pod runner."""
import argparse
import os
from pathlib import Path
import re
import runpy
import shlex
import sys
from types import SimpleNamespace

from kubeblocks_cluster import PULL_SECRET, REGISTRY


UTILS = Path('testinfra/.github/utils')
ENTRY = UTILS / 'kbcli-test-pod.sh'
CREDENTIALS = ('JIHULAB_ACCESS_TOKEN', 'JIHULAB_ACCESS_USER')
# These options are owned by the phase or by testinfra. Accept older generated
# Boolean defaults but never forward them, even when expressed as --key=value.
MANAGED_BOOL = {'-rn', '--random-namespace', '-kr', '--keep-resource', '-go', '--generate-output',
                '-oc', '--only-cluster', '-u', '--upgrade', '-vs', '--volume-snapshot'}
RESERVED = {'-t', '--type', '-v', '--version', '-kv', '--kubeblocks-version', '-pv', '--previous-version',
            '-n', '--namespace', '-rs', '--random-suffix', '--data-namespace', '--kubeconfig', '--service-account',
            '-jt', '-ju', '-ak', '-sk', '-cn', '-cp', '-rg', '--cluster-name', '--cloud-provider', '--region'}


def redact(text: str) -> str:
    """Archive sanitization also works when checkout failed before testinfra was available."""
    for key, value in os.environ.items():
        if value and (key in CREDENTIALS or re.search('TOKEN|PASSWORD|SECRET|ACCESS_KEY|PRIVATE_KEY|CREDENTIAL|OSS_KEY_ID|LICENSE', key)):
            text = text.replace(value, '***')
    text = re.sub(r'(?i)(https?://)[^/\s@]+@', r'\1***@', text)
    text = re.sub(r'(?i)(?:bearer|basic)\s+[^\s,]+', '***', text)
    text = re.sub(r'''(?i)((?:token|password|secret|access[-_]key|client-key-data|client-certificate-data|certificate-authority-data|authorization)[\w.-]*["']?(?:[ \t]*[:=][ \t]*|[ \t]+))[^\r\n]+''', r'\1***', text)
    text = re.sub(r'\b(?:gh[pousr]_|github_pat_|glpat-|AKIA|ASIA)[A-Za-z0-9_-]{10,}', '***', text)
    text = re.sub(r'\beyJ[\w-]+\.[\w-]+\.[\w-]+', '***', text)
    return re.sub(r'-----BEGIN [^-]*PRIVATE KEY-----.*?(?:-----END [^-]*PRIVATE KEY-----|\Z)', '***', text, flags=re.S)


def check_public_data(text):
    """Reject recognizable credentials and endpoints without echoing the input."""
    if redact(text) != text or re.search(r'(?i)[a-z][a-z0-9+.-]*://|\bLTAI[A-Za-z0-9]{12,}|\bwebhook\s*[:=]', text):
        raise ValueError('Possible credential or endpoint in public KubeBlocks artifact')


def required(key):
    if not os.getenv(key):
        raise ValueError('Missing ' + key)
    return os.environ[key]


def suite_args(stage, previous):
    # TEST_ARGS is the matrix generator's validated result, never raw user ARGS.
    words = shlex.split(os.getenv('TEST_ARGS', ''))
    args = []
    while words:
        word = words.pop(0)
        key, equal, value = word.partition('=') if word.startswith('-') else (word, '', '')
        if key in MANAGED_BOOL:
            if equal and value not in ('true', 'false'):
                raise ValueError('Invalid managed Boolean')
            if not equal and words and words[0] in ('true', 'false'):
                words.pop(0)
            continue
        if key in RESERVED or re.search('password|secret|token|access[-_]key', key, re.I):
            raise ValueError('Reserved or sensitive test option')
        args.append(key)
        if equal:
            args.append(value)
    # Disable CSI backups independently of object storage and engine-native backups.
    args.extend(['--volume-snapshot', 'false'])
    if stage in ('upgrade', 'install'):
        args.extend(['--upgrade', 'true'])
        if '--config-s3' not in args and '-cs' not in args:
            args.extend(['--config-s3', 'true'])
    if stage in ('current', 'install') and not previous and not set(args).intersection(
            {'--service-version', '--chaos-mesh', '-cm', '--only-kubectl', '--ape-local'}):
        args.extend(['--chaos-mesh', 'true'])
    return shlex.join(args)


def command():
    stage, kind = required('STAGE'), required('TEST_TYPE')
    if stage not in ('install-previous', 'install', 'pre', 'upgrade', 'current', 'service'):
        raise ValueError('Invalid STAGE')
    if not re.fullmatch(r'0|[1-9][0-9]*', kind) or (kind == '0') != (stage in ('install-previous', 'install', 'upgrade')):
        raise ValueError('Invalid TEST_TYPE for STAGE')
    pre = stage in ('install-previous', 'pre')
    previous = os.getenv('KB_PRE_VERSION', '').removeprefix('v')
    version = (previous if pre and previous else required('KB_VERSION')).removeprefix('v')
    namespace = required('TEST_NAMESPACE')
    data = os.getenv('DATA_NAMESPACE') or namespace
    suffix = os.getenv('RANDOM_SUFFIX', '')
    if pre or (kind != '0' and previous):
        data, suffix = required('DATA_NAMESPACE'), required('RANDOM_SUFFIX')
        if data == namespace:
            raise ValueError('Upgrade cases require a separate data namespace')
    args = ['bash', str(ENTRY), '--keep-pod', '--namespace', namespace,
            '--service-account', required('TEST_SERVICE_ACCOUNT'), '--pod-name', required('TEST_POD_NAME'),
            '--image', f'{REGISTRY}/apecloud/kubeblocks-e2e:main', '--image-pull-secret', PULL_SECRET,
            '--kubeconfig', required('POD_KUBECONFIG'), '--version', version, '--type', kind,
            '--random-suffix', suffix, '--data-namespace', data, '--log-file', os.getenv('FILE_LOG') or 'kubeblocks-test.log',
            '--test-args=' + suite_args(stage, previous)]
    if pre:
        args.append('--pre-test')
    elif kind != '0' and previous:
        # Type 0 + previous would perform a second installation and create clusters.
        args.extend(['--previous-version', previous])
    for key in CREDENTIALS:
        if os.getenv(key):
            args.extend(['--credential', key])
    return args


def diagnose():
    # Reuse the same cluster check and diagnostics as normal execution. In
    # particular, do not call --collect again after the collector acknowledged.
    sys.path.insert(0, str(UTILS.resolve()))
    api = runpy.run_path(str(UTILS / 'kbcli_pod.py'))
    slot = required('EXISTING_CLUSTER_ID')
    if not re.fullmatch('cluster-[1-4]', slot):
        raise ValueError('Invalid EXISTING_CLUSTER_ID')
    required('KUBECONFIG')
    registered = os.getenv('E2E_CLUSTER_UID_' + slot[-1])
    active = os.getenv('E2E_CLUSTER_UID')
    if registered and active and active != registered:
        raise ValueError('Inconsistent cluster UID')
    api['verify_cluster'](slot, registered or required('E2E_CLUSTER_UID'))
    options = SimpleNamespace(namespace=required('TEST_NAMESPACE'), pod_name=required('TEST_POD_NAME'),
                              output_dir=Path('.'), log_file=os.getenv('FILE_LOG') or 'kubeblocks-test.log')
    api['Job'](options).diagnostics()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('run', 'diagnose'))
    if parser.parse_args().action == 'diagnose':
        diagnose()
        return
    args = command()
    env = os.environ.copy()
    env['TEST_TYPE_NAME'] = required('TEST_NAME')
    env.pop('PREVIOUS_KUBEBLOCKS_VERSION', None)
    # Synchronous mode submits, monitors and collects. Exec lets testinfra
    # handle cancellation directly and preserves its exit code for Actions.
    os.execvpe('bash', args, env)


if __name__ == '__main__':
    try:
        main()
    except (OSError, RuntimeError, ValueError, ImportError) as error:
        sys.exit(redact(str(error)))
