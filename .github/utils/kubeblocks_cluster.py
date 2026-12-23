"""Manage the lifetime of one dedicated slot and its task-scoped identities."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys

E = os.environ
OWNER = ('configmap', 'kb-e2e-owner', '-n', 'kube-system')
LOCK = ('configmap', 'kb-e2e-slot-lock', '-n', 'kube-system')
PREFIX = 'e2e.kubeblocks.io/'


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def kube(*args, obj=None):
    return subprocess.run(['kubectl', '--request-timeout=45s', *args], check=True,
                          input=json.dumps(obj) if obj else None, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE if obj and obj.get('kind') == 'Secret' else None,
                          text=True).stdout.strip()


def get(*args):
    return json.loads(kube('get', *args, '-o', 'json'))


def emit(key, value, target='GITHUB_ENV'):
    require(not re.search(r'[\r\n]', str(value)), 'Invalid output')
    with open(E[target], 'a') as stream:
        print(f'{key}={value}', file=stream)


def identity():
    slot = E['EXISTING_CLUSTER_ID']
    uids = [E[f'E2E_CLUSTER_UID_{i}'].strip() for i in range(1, 5)]
    require(re.fullmatch('cluster-[1-4]', slot) and all(uids) and len(set(uids)) == 4,
            'Configure four distinct slot UIDs and a valid slot')
    uid = get('namespace', 'kube-system')['metadata']['uid']
    marker = get('configmap', 'kb-e2e-cluster-identity', '-n', 'kube-system')['data']
    require(uid == uids[int(slot[-1])-1] and marker.get('cluster-id') == slot
            and marker.get('purpose') == 'kubeblocks-e2e', 'Dedicated cluster identity mismatch')
    print(f'Verified {slot} identity')


def dns(value):
    slug = re.sub('[^a-z0-9-]+', '-', value.lower()).strip('-')
    if slug == value and len(slug) <= 63:
        return slug
    return slug[:46].rstrip('-') + '-' + hashlib.sha256(value.encode()).hexdigest()[:16]


def labels(kind, key, attempt):
    return {PREFIX + k: v for k, v in dict(run=E['GITHUB_RUN_ID'], origin=attempt,
            group=E['GROUP_PREFIX'], kind=kind, key=dns(key)).items()}


def create(kind, name, tags, namespace=None, **fields):
    meta = {'name': name, 'labels': tags}
    if namespace:
        meta['namespace'] = namespace
    api = 'rbac.authorization.k8s.io/v1' if kind.endswith('Binding') else 'v1'
    kube('create', '-f', '-', obj=dict(apiVersion=api, kind=kind, metadata=meta, **fields))


def owned(meta, tags):
    return all(meta.get('labels', {}).get(k) == v for k, v in tags.items())


def remove(kind, name, tags, *options):
    obj = kube('get', kind, name, *options, '--ignore-not-found', '-o', 'json')
    if obj:
        require(owned(json.loads(obj)['metadata'], tags), f'Refusing to delete foreign {kind} {name}')
        kube('delete', kind, name, *options, '--ignore-not-found', '--timeout=180s', '--request-timeout=190s')


def release(*, allow_missing=False):
    rows = json.loads(subprocess.check_output(['helm', 'list', '-A', '--deployed', '--filter',
                                              '^kubeblocks$', '-o', 'json']))
    if allow_missing and rows == []:
        return None
    require(len(rows) == 1, 'Expected one deployed KubeBlocks release. Start a full run')
    return rows[0]['app_version'].removeprefix('v')


def generation():
    return {'run': E['GITHUB_RUN_ID'], 'origin': E['ORIGIN_ATTEMPT'], 'group': E['GROUP_PREFIX']}


def holder():
    return dict(generation(), repository=E['GITHUB_REPOSITORY'], attempt=E['GITHUB_RUN_ATTEMPT'])


def slot_holder():
    raw = kube('get', *LOCK, '--ignore-not-found', '-o', 'json')
    return json.loads(raw)['data'] if raw else None


def acquire_slot():
    # Atomic create serializes both repositories. Parallel cases in a partial
    # rerun may race to acquire the same attempt's lock.
    expected = holder()
    current = slot_holder()
    if current is None:
        try:
            create('ConfigMap', LOCK[1], {}, 'kube-system', data=expected)
            return
        except subprocess.CalledProcessError:
            current = slot_holder()
            if current is None:
                raise
    require(current == expected, f'Cluster busy. Check kube-system/{LOCK[1]} before retrying. Holder: {current}')


def finish():
    # Preflight may have failed before acquiring the slot, or lost a race.
    if slot_holder() != holder():
        return
    try:
        sweep()
    finally:
        require(slot_holder() == holder(), 'Refusing to release a foreign cluster lock')
        kube('delete', *LOCK)


def owner(version):
    expected = dict(generation(), version=version.removeprefix('v'))
    require(get(*OWNER)['data'] == expected and release() == expected['version'],
            'Installation changed. Start a full run')


def mark():
    version = E['KB_VERSION'].removeprefix('v')
    require(release() == version, 'Unexpected deployed KubeBlocks version')
    if E['STAGE'] == 'upgrade':
        kube('delete', *OWNER)
    create('ConfigMap', OWNER[1], {}, 'kube-system', data=dict(generation(), version=version))


def task_suffix(group, stage, resource):
    parts = []
    if group != 'single':
        parts.append(group)
    if stage != 'current':
        parts.append(stage)
    parts.append(resource.removesuffix('-default'))
    return '-'.join(parts)


def data_name(key, attempt):
    return dns(f"kb-data-{E['GITHUB_RUN_ID']}-{attempt}-{key}")


def verify_data(key, attempt):
    name = data_name(key, attempt)
    require(owned(get('namespace', name)['metadata'], labels('data', key, attempt)), 'Wrong data owner')
    rows = get('clusters.apps.kubeblocks.io', '-n', name)['items']
    require(rows and all('deletionTimestamp' not in r['metadata'] for r in rows),
            'Missing upgrade data. Start a full run')
    return sorted(r['metadata']['name'] for r in rows)


def stopped():
    rows = get('pods', '-A', '-l', 'app=kbcli-e2e-test')['items']
    require(all(r['status']['phase'] in ('Succeeded', 'Failed') for r in rows),
            'Cannot confirm all test Pods have stopped')


def check_stage():
    stage = E['STAGE']
    if stage in ('install', 'install-previous', 'install-current', 'upgrade'):
        require(E['ORIGIN_ATTEMPT'] == E['GITHUB_RUN_ATTEMPT'], 'Installation requires a full rerun')
    if E['ORIGIN_ATTEMPT'] != E['GITHUB_RUN_ATTEMPT']:
        acquire_slot()
    else:
        require(slot_holder() == holder(), 'Cluster lock lost. Start a full run')
    if stage == 'upgrade':
        stopped()
        owner(E['SOURCE_VERSION'])
    elif stage not in ('install', 'install-previous', 'install-current'):
        owner(E['KB_VERSION'])


REGISTRY = 'apecloud-registry.cn-zhangjiakou.cr.aliyuncs.com'
PULL_SECRET = 'testinfra-registry'


def provision():
    user = E.pop('ALIYUN_USER', '')
    password = E.pop('ALIYUN_PASSWORD', '')
    require(user and password, 'Missing ALIYUN_REGISTRY_USER or ALIYUN_REGISTRY_PASSWORD')
    check_stage()
    attempt = E['GITHUB_RUN_ATTEMPT']
    case, key = E['CASE_KEY'], E['RESOURCE_KEY']
    suffix = task_suffix(E['GROUP_PREFIX'], E['STAGE'], key)
    ns = dns(f"kb-e2e-{E['GITHUB_RUN_ID']}-{attempt}-{suffix}")
    pod = f'kb-e2e-runner-{secrets.token_hex(3)}'
    install = E['TEST_TYPE'] == '0'
    data = ns
    if E['REQUIRES_PRE'] == 'true' and E['STAGE'] == 'current':
        record = json.loads(E['PRE_RECORD'])
        data = data_name(key, record['origin'])
        require(data == record['namespace'] and record['resources'] == verify_data(key, record['origin']),
                'Upgrade data changed. Start a full run')
        emit('RANDOM_SUFFIX', record['suffix'])
    elif E['STAGE'] in ('pre', 'install-previous'):
        data = data_name(key, attempt)
        emit('RANDOM_SUFFIX', E.get('RANDOM_SUFFIX') or secrets.token_hex(4))
    elif not install:
        emit('RANDOM_SUFFIX', '')
    path = Path(E['RUNNER_TEMP']) / 'kb-pod.config'
    for k, v in dict(TEST_NAMESPACE=ns, TEST_POD_NAME=pod, DATA_NAMESPACE=data,
                     TEST_SERVICE_ACCOUNT='kb-test', POD_KUBECONFIG=path).items():
        emit(k, v)
    tags = labels('task', case, attempt)
    create('Namespace', ns, tags)
    auth = base64.b64encode(f'{user}:{password}'.encode()).decode()
    config = {'auths': {REGISTRY: {'auth': auth}}}
    create('Secret', PULL_SECRET, tags, ns, type='kubernetes.io/dockerconfigjson',
           stringData={'.dockerconfigjson': json.dumps(config)})
    if E['STAGE'] in ('pre', 'install-previous'):
        create('Namespace', data, labels('data', key, attempt))
    create('ServiceAccount', 'kb-test', tags, ns, automountServiceAccountToken=False)
    subject = dict(kind='ServiceAccount', name='kb-test', namespace=ns)
    # Dedicated E2E clusters only. Engine suites also manage cluster-wide addons.
    ref = dict(apiGroup='rbac.authorization.k8s.io', kind='ClusterRole', name='cluster-admin')
    create('ClusterRoleBinding', ns, tags, subjects=[subject], roleRef=ref)
    # Build a new client configuration using only endpoint, trust anchor and a bounded SA token.
    cfg = json.loads(kube('config', 'view', '--raw', '--flatten', '--minify', '-o', 'json'))
    cluster = cfg['clusters'][0]['cluster']
    require(cluster['server'].startswith('https://') and not cluster.get('insecure-skip-tls-verify'),
            'Expected a TLS-verified cluster endpoint')
    trust = {k: cluster[k] for k in ('server', 'certificate-authority-data', 'tls-server-name') if k in cluster}
    token = kube('create', 'token', 'kb-test', '-n', ns, '--duration=150m')
    with path.open('x') as f:
        json.dump({'apiVersion': 'v1', 'kind': 'Config', 'current-context': 'test',
                   'contexts': [{'name': 'test', 'context': dict(cluster='slot', user='test', namespace=data)}],
                   'clusters': [{'name': 'slot', 'cluster': trust}],
                   'users': [{'name': 'test', 'user': {'token': token}}]}, f)
    client = ('--kubeconfig', str(path), 'auth', 'can-i')
    kube(*client, 'get', 'namespaces/kube-system')
    kube(*client, 'get', 'configmaps/kb-e2e-cluster-identity', '-n', 'kube-system')
    kube(*client, 'create', 'deployments.apps' if install else 'clusters.apps.kubeblocks.io',
         '-n', 'kb-system' if install else data)
    if not install:
        kube(*client, 'get', 'clusterdefinitions.apps.kubeblocks.io')


def record_data():
    key, attempt = E['RESOURCE_KEY'], E['GITHUB_RUN_ATTEMPT']
    resources = verify_data(key, attempt)
    Path('pre-data.json').write_text(json.dumps(dict(origin=attempt, resources=resources,
        namespace=data_name(key, attempt), suffix=E['RANDOM_SUFFIX'])))


def cleanup():
    ns = E['TEST_NAMESPACE']
    tags = labels('task', E['CASE_KEY'], E['GITHUB_RUN_ATTEMPT'])
    errors = []
    for kind in ('clusterrolebinding', 'namespace'):
        try:
            remove(kind, ns, tags)
        except (RuntimeError, subprocess.CalledProcessError) as exc:
            errors.append(str(exc))
    require(not errors, 'Cleanup failed: ' + ', '.join(errors))


def sweep(stale=False):
    """Sweep only resources labeled by the allocator, after all test Pods have stopped."""
    stopped()
    selector = ','.join(PREFIX + field for field in ('kind', 'key', 'run', 'origin', 'group'))
    for kind in ('clusterrolebinding', 'namespace'):
        for row in get(kind, '-l', selector)['items']:
            meta = row['metadata']
            tags = meta['labels']
            run, attempt, group, role, key = (tags[PREFIX + field] for field in
                                               ('run', 'origin', 'group', 'kind', 'key'))
            if not stale and (run != E['GITHUB_RUN_ID'] or group != E['GROUP_PREFIX'] or
                              attempt not in (E['ORIGIN_ATTEMPT'], E['GITHUB_RUN_ATTEMPT'])):
                continue
            prefix = {'task': 'kb-e2e', 'data': 'kb-data'}.get(role)
            if not prefix or kind == 'clusterrolebinding' and role != 'task':
                continue
            require(run.isdigit() and attempt.isdigit() and re.fullmatch('single|g[1-4]', group)
                    and key and meta['name'].startswith(f'{prefix}-{run}-{attempt}-'),
                    'Inconsistent task ownership labels')
            remove(kind, meta['name'], tags)


def reset():
    require(E['ORIGIN_ATTEMPT'] == E['GITHUB_RUN_ATTEMPT'], 'Only a full run may reset a slot')
    acquire_slot()
    version = E['KB_VERSION'].removeprefix('v')
    if not E['KB_PRE_VERSION'] and release(allow_missing=True) == version:
        stopped()
        # Transfer ownership so engine checks accept this run and reject older reruns.
        kube('delete', *OWNER, '--ignore-not-found')
        create('ConfigMap', OWNER[1], {}, 'kube-system', data=dict(generation(), version=version))
        print(f'Reusing deployed KubeBlocks {version}. Skipping cleanup and installation.')
        emit('installation', 'reuse', 'GITHUB_OUTPUT')
        return
    kube('delete', *OWNER, '--ignore-not-found')
    identity()
    subprocess.run(['bash', '.github/utils/kubeblocks_destroy.sh'], check=True)
    sweep(stale=True)
    emit('installation', 'install', 'GITHUB_OUTPUT')


if __name__ == '__main__':
    os.umask(0o077)
    identity()
    {'identity': lambda: None, 'reset': reset, 'provision': provision, 'mark': mark,
     'record': record_data, 'cleanup': cleanup, 'finish': finish, 'stopped': stopped}[sys.argv[1]]()
