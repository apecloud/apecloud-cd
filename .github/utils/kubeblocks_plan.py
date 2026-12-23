"""Bridge the immutable plan artifact and the Actions matrices."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from kubeblocks_cluster import emit, require, verify_data, stopped, owner
from kubeblocks_pod import check_public_data

E = os.environ


def output(key, obj):
    emit(key, json.dumps(obj, separators=(',', ':')), 'GITHUB_OUTPUT')


def prepare(plan):
    output('active', bool(plan['install']))
    output('service', bool(plan['service']))
    if E['CLUSTER_MODE'] == 'existing':
        output('service_matrix', plan['service'])
    # Preserve plan positions even when eligible later blocks some cases.
    output('engine_names', [item['name'] for item in plan['execution']])
    # Catalog IDs only identify default engines. Use the null catalog entry (0)
    # for variants so a missing engine_names output falls back to engine-{index}.
    output('engine_ids', [int(item['id']) if item.get('variant', 'default') == 'default'
                          and item.get('stage') != 'service' else 0 for item in plan['execution']])
    output('pre', plan['pre'])
    if plan['install']:
        output('first', plan['install'][0])
        output('target', plan['install'][-1])
    emit('origin', E['GITHUB_RUN_ATTEMPT'], 'GITHUB_OUTPUT')
    for key in ('KB_VERSION', 'KB_PRE_VERSION'):
        emit(key.lower(), E[key], 'GITHUB_OUTPUT')


def eligible(plan):
    existing = E['CLUSTER_MODE'] == 'existing'
    if existing and E['KB_PRE_VERSION']:
        stopped()
        owner(E['KB_PRE_VERSION'])
    data = {}
    for file in Path('results').glob('*/result.json'):
        result = json.loads(file.read_text())
        if str(result['run_attempt']) == E['GITHUB_RUN_ATTEMPT']:
            data[result['case_key']] = result
    if E['KB_PRE_VERSION']:
        installation = data.get(plan['install'][0]['case_key'], {})
        require(installation.get('result') == '[PASSED]' and installation.get('suffix'),
                'Previous installation failed or is missing. Start a full run')
        emit('suffix', installation['suffix'], 'GITHUB_OUTPUT')
    available = {}
    for item in plan['pre']:
        row = data.get(item['case_key'])
        if not row or row['result'] != '[PASSED]':
            continue
        key = item['resource_key']
        record = row.get('pre_data', {})
        if existing:
            if not record or record['origin'] != E['GITHUB_RUN_ATTEMPT']:
                continue
            try:
                if verify_data(key, record['origin']) != record['resources']:
                    continue
            except (RuntimeError, subprocess.CalledProcessError):
                continue
        available[key] = record
    # Keep original plan positions stable when a prerequisite blocks a case.
    ready, blocked = {}, []
    for index, item in enumerate(plan['execution']):
        key = item['resource_key']
        if item['requires_pre'] and key not in available:
            blocked.append(index)
        else:
            ready[index] = dict(item, pre_record=available.get(key, {}))
    require(len({item['case_key'] for item in ready.values()}) == len(ready), 'Duplicate eligible case key')
    payload = json.dumps(ready)
    check_public_data(payload)
    Path('eligible.json').write_text(payload)
    # Keep names in the artifact. Actions can suppress an entire job output on a secret match.
    output('execution', list(ready))
    output('blocked', blocked)
    if blocked:
        print('::warning::Blocked by missing pre-test data: ' +
              ', '.join(plan['execution'][i]['case_key'] for i in blocked))


def load_case():
    group = E['GROUP_PREFIX']
    index = E['CASE_KEY'].rsplit('-', 1)[-1]
    item = json.loads(Path('eligible.json').read_text()).get(index)
    require(item and index.isdigit() and E['CASE_KEY'] == f'{group}-execution-{index}'
            and re.fullmatch(re.escape(group) + r'-[a-zA-Z0-9.-]+', item['case_key']),
            'Missing or mismatched eligible case')
    emit('CASE_KEY', item['case_key'])
    emit('TEST_NAME', item['name'])
    emit('LOG_ID', f"{E['GITHUB_RUN_ID']}-{E['GITHUB_RUN_ATTEMPT']}-{item['case_key']}")
    for key, field in [('STAGE', 'stage'), ('KB_VERSION', 'version'), ('KB_PRE_VERSION', 'previous_version'),
                       ('TEST_TYPE', 'id'), ('TEST_ARGS', 'test_args'), ('RESOURCE_KEY', 'resource_key')]:
        emit(key, item[field])
    emit('REQUIRES_PRE', json.dumps(item['requires_pre']))
    emit('PRE_RECORD', json.dumps(item['pre_record']))


def validate():
    mode = E['CLUSTER_MODE']
    require(mode in ('existing', 'terraform'), 'Invalid cluster-mode')
    for key in ('REGION', 'INSTANCE_TYPE', 'CLOUD_PROVIDER', 'CLUSTER_VERSION'):
        require(re.fullmatch(r'[a-zA-Z0-9._-]+', E[key]), f'Invalid {key}')
    require(E['TEST_STAGE'] in ('all', 'service'), 'Invalid test stage')
    require(E['TEST_STAGE'] == 'all' or mode == 'terraform', 'Standalone service runs require terraform')
    if mode == 'existing':
        for key in ('KB_VERSION', 'KB_PRE_VERSION'):
            require(not re.match(r'v?0\.[5-9]\.', E[key]), 'Legacy versions require the Terraform runner')
        require(re.fullmatch('cluster-[1-4]', E['EXISTING_CLUSTER_ID']), 'Invalid existing-cluster-id')
        if E['DRY_RUN'] != 'true':
            if E['GITHUB_REPOSITORY'] == 'apecloud/apecloud-cd':
                require(E.get('GITHUB_EVENT_NAME') == 'workflow_dispatch'
                        and E['GITHUB_WORKFLOW_REF'] ==
                        'apecloud/apecloud-cd/.github/workflows/kubeblocks-test-k8s.yml@refs/heads/main',
                        'Run the KubeBlocks E2E workflow manually from apecloud-cd main')
            else:
                ref = 'apecloud/kubeblocks/.github/workflows/e2e-kubeblocks.yml@'
                require(E['GITHUB_REPOSITORY'] == 'apecloud/kubeblocks' and E['ENTRY_VERSION'] == '2'
                        and E['GITHUB_WORKFLOW_REF'] in [ref + r for r in E['TRUSTED_REFS'].split() if r.startswith('refs/')],
                        'Use the approved KubeBlocks v2 workflow with the slot lock')
            require(re.fullmatch('[0-9a-f]{40}', E['CONFIG_REF'])
                    and (not E.get('APPROVED_CD_SHA') or E['CONFIG_REF'] == E['APPROVED_CD_SHA']),
                    'Pin APECD_REF to a full commit SHA matching any configured approval')


if __name__ == '__main__':
    if sys.argv[1] == 'load-case':
        load_case()
    elif sys.argv[1] == 'validate':
        validate()
    else:
        {'prepare': prepare, 'eligible': eligible}[sys.argv[1]](json.loads(Path('plan.json').read_text()))
