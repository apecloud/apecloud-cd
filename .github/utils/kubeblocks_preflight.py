#!/usr/bin/env python3
"""Read-only checks for an already authenticated, locked existing E2E cluster."""
import json
import os
import re
import subprocess
import sys
from decimal import Decimal
from pathlib import Path


class Failure(Exception):
    pass


def require(ok, message):
    if not ok:
        raise Failure(message)


def kubectl(*args):
    # Never forward API response bodies, exec plugin errors or kubeconfig paths.
    label = ' '.join(args[:4] if args[0] == 'auth' else args[:2])
    try:
        result = subprocess.run(['kubectl', *args, '--request-timeout=20s'],
                                capture_output=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise Failure(f'kubectl {label} 未能执行或超时') from None
    require(result.returncode == 0, f'kubectl {label} 查询失败或权限不足')
    return result.stdout.decode()


def get(resource, *flags):
    obj = json.loads(kubectl('get', resource, *flags, '-o', 'json'))
    if resource.startswith('clusterroles.'):
        return obj
    require(isinstance(obj.get('items'), list), f'{resource} 列表无效')
    return obj['items']


SCALES = {'n': '1e-9', 'u': '1e-6', 'm': '1e-3', '': '1', 'k': '1e3', 'K': '1e3',
          'M': '1e6', 'G': '1e9', 'T': '1e12', 'P': '1e15', 'E': '1e18'}
SCALES.update({unit + 'i': 1024 ** i for i, unit in enumerate('KMGTPE', 1)})


def quantity(value):
    match = re.fullmatch(r'((?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d{1,3})?)([A-Za-z]*)', str(value))
    require(match and match[2] in SCALES, 'CPU 或内存资源量格式无效')
    return Decimal(match[1]) * Decimal(SCALES[match[2]])


DIM = ('cpu', 'memory')
ZERO = (Decimal(0), Decimal(0))


def resources(data, required=False):
    require(isinstance(data, dict), '资源估算必须为对象')
    if required:
        require(all(k in data for k in DIM), 'CPU 和内存必须同时配置')
    return tuple(quantity(data.get(k, 0)) for k in DIM)


def add(a, b):
    return a[0] + b[0], a[1] + b[1]


def pod_requests(spec):
    def requests(container):
        return resources(container.get('resources', {}).get('requests', {}))

    steady = sidecars = peak = ZERO
    for container in spec['containers']:
        steady = add(steady, requests(container))
    for container in spec.get('initContainers', []):
        during = add(sidecars, requests(container))
        if container.get('restartPolicy') == 'Always':
            sidecars = during
        peak = tuple(map(max, peak, during))
    total = tuple(map(max, peak, add(steady, sidecars)))
    pod_level = spec.get('resources', {}).get('requests', {})
    total = tuple(quantity(pod_level[k]) if k in pod_level else total[i] for i, k in enumerate(DIM))
    return add(total, resources(spec.get('overhead', {})))


def available(notes):
    arch = os.getenv('INSTANCE_TYPE', '')
    free = {}
    pressure = 0
    for node in get('nodes'):
        meta, spec, status = node['metadata'], node.get('spec', {}), node['status']
        labels = meta.get('labels', {})
        cond = {v['type']: v['status'] for v in status.get('conditions', [])}
        if cond.get('DiskPressure') == 'True':
            pressure += 1
        if (cond.get('Ready') != 'True' or cond.get('DiskPressure', 'False') != 'False'
                or meta.get('deletionTimestamp') or spec.get('unschedulable')
                or labels.get('kubernetes.io/os', 'linux') != 'linux'
                or (arch and labels.get('kubernetes.io/arch') != arch)
                or any(t['effect'] in ('NoSchedule', 'NoExecute') for t in spec.get('taints', []))):
            continue
        free[meta['name']] = resources(status['allocatable'], required=True)
    if pressure:
        notes.append(f'警告：{pressure} 个节点有 DiskPressure，已排除')
    notes.append(f'合格节点 {len(free)}')
    require(free, '合格节点不足')
    for pod in get('pods', '-A'):
        spec = pod['spec']
        node = spec.get('nodeName')
        if node in free and pod.get('status', {}).get('phase') not in ('Failed', 'Succeeded'):
            used = pod_requests(spec)
            free[node] = tuple(a - b for a, b in zip(free[node], used))
    return tuple(sum(max(v[i], 0) for v in free.values()) for i in range(2))


def storage_check(classes):
    if not classes:
        return
    available_classes = set()
    defaults = set()
    for sc in get('storageclasses.storage.k8s.io'):
        meta = sc['metadata']
        if meta.get('deletionTimestamp') or not sc.get('provisioner'):
            continue
        available_classes.add(meta['name'])
        annotations = meta.get('annotations', {})
        if any(annotations.get(prefix + '/is-default-class') == 'true'
               for prefix in ('storageclass.kubernetes.io', 'storageclass.beta.kubernetes.io')):
            defaults.add(meta['name'])
    require('' not in classes or defaults, '缺少可用的默认 StorageClass')
    require(classes - {''} <= available_classes, '缺少指定的 StorageClass')


def can(verbs, resource, *flags):
    for verb in verbs.split():
        answer = kubectl('auth', 'can-i', verb, resource, *flags)
        require(answer.strip() == 'yes', f'Runner 缺少 {verb} {resource} 权限')


def check_role(name):
    resource = 'clusterroles.rbac.authorization.k8s.io/' + name
    role = get(resource)
    require(role['metadata']['name'] == name and role.get('rules'), f'{name} 不存在或无规则')
    for rule in role['rules']:
        require(rule.get('verbs') and (rule.get('resources') or rule.get('nonResourceURLs')),
                f'{name} 规则无效')
        for key in ('verbs', 'apiGroups', 'resources', 'resourceNames', 'nonResourceURLs'):
            require(not any('*' in s for s in rule.get(key, [])), f'{name} 含通配授权')
        if name == 'kb-e2e-reader':
            require(set(rule['verbs']) <= {'get', 'list', 'watch'}, f'{name} 包含写权限')
    can('bind', resource)


def rbac_check(plan):
    engines = bool(plan['pre'] or plan['execution'] or plan.get('service'))
    if plan['install']:
        can('bind', 'clusterroles.rbac.authorization.k8s.io/cluster-admin')
    if engines:
        check_role('kb-e2e-engine')
        check_role('kb-e2e-reader')
        can('get create delete', 'rolebindings.rbac.authorization.k8s.io', '-A')
    can('get list create delete', 'clusterrolebindings.rbac.authorization.k8s.io')
    can('get list create delete', 'namespaces')
    for resource in ('pods', 'secrets', 'configmaps', 'serviceaccounts'):
        can('get list create delete', resource, '-A')
    can('create', 'serviceaccounts', '--subresource=token', '-A')
    can('get', 'pods', '--subresource=log', '-A')
    can('create', 'pods', '--subresource=exec', '-A')
    can('list', 'events', '-A')
    can('get update patch delete', 'configmaps/kb-e2e-owner', '-n', 'kube-system')
    # Do not require CR permissions for resource types absent on a fresh cluster.
    discovered = set(kubectl('api-resources', '-o', 'name').splitlines())
    require('pods' in discovered, 'API 资源发现结果不完整')
    for resource in ('backups.dataprotection.kubeblocks.io', 'clusters.apps.kubeblocks.io'):
        if resource in discovered:
            can('get list patch delete', resource, '-A')
    if 'addons.extensions.kubeblocks.io' in discovered:
        can('get list patch delete', 'addons.extensions.kubeblocks.io')


def main():
    notes = ['### KB E2E 存量集群预检']
    success = False
    try:
        require(os.getenv('KUBECONFIG'), '未设置 KUBECONFIG')
        try:
            plan = json.loads(Path('plan.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            raise Failure('plan.json 无法读取或格式无效') from None
        classes = set()
        stages = ('install', 'pre', 'execution', 'service')
        plan.setdefault('service', [])
        for stage in stages:
            require(isinstance(plan[stage], list), 'plan.json 阶段必须为数组')
            for item in plan[stage]:
                storage = item.get('storage', 'none' if stage == 'install' else 'default')
                require(isinstance(storage, str) and storage, 'storage 配置无效')
                if storage != 'none':
                    classes.add('' if storage == 'default' else storage)
        require(any(plan[stage] for stage in stages), 'plan.json 没有可预检的任务')
        storage_check(classes)
        notes.append('StorageClass 检查通过' if classes else '无存储依赖')
        free = available(notes)
        notes.append(f'节点扣除已调度请求后 CPU {free[0]:f} 核，内存 {free[1]:f} 字节')
        for key, remaining in zip(DIM, free):
            require(remaining > 0, f'{key} 无剩余容量')
        rbac_check(plan)
        notes.append('Runner 权限及阶段 ClusterRole 检查通过')
        success = True
    except Failure as error:
        notes.append(f'失败：{error}')
    except (OSError, ValueError, TypeError, AttributeError, KeyError, ArithmeticError):
        notes.append('失败：plan.json 或集群返回数据无法读取或格式无效')
    summary = notes[0] + '\n\n' + ''.join(f'- {line}\n' for line in notes[1:])
    print(summary)
    if os.getenv('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as stream:
            stream.write(summary)
    return 0 if success else 1


if __name__ == '__main__':
    sys.exit(main())
