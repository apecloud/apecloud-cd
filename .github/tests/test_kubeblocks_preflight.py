import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / 'utils/kubeblocks_preflight.py'
spec = importlib.util.spec_from_file_location('kubeblocks_preflight', SCRIPT)
preflight = importlib.util.module_from_spec(spec)
spec.loader.exec_module(preflight)


def item(stage, key, number='2'):
    return dict(id=number, name='postgresql', stage=stage, case_key=stage + '-' + key,
                resource_key=key, variant='default', args='', test_args='',
                category='community', requires_pre=False)


def node(name='good', arch='amd64', ready='True', pressure='False', **spec):
    return {'metadata': {'name': name, 'labels': {'kubernetes.io/arch': arch}},
            'spec': spec, 'status': {'allocatable': {'cpu': '8', 'memory': '16Gi'},
                                     'conditions': [{'type': 'Ready', 'status': ready},
                                                    {'type': 'DiskPressure', 'status': pressure}]}}


def request(cpu, memory='1Gi'):
    return {'resources': {'requests': {'cpu': cpu, 'memory': memory}}}


class PreflightTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(temp.name)
        self.env = {'KUBECONFIG': '/private/not-for-logs',
                    'INSTANCE_TYPE': 'amd64', 'GITHUB_OUTPUT': 'output', 'GITHUB_STEP_SUMMARY': 'summary'}
        self.plan = {'install': [item('install', 'kb', '0')], 'pre': [],
                     'execution': [item('current', f'pg{i}') for i in range(3)],
                     'service': [item('service', f'pg{i}') for i in range(3, 6)]}
        self.sc = {'metadata': {'name': 'fast', 'annotations': {'storageclass.kubernetes.io/is-default-class': 'true'}},
                   'provisioner': 'test.csi'}
        self.lists = {'nodes': [node()], 'pods': [], 'storageclasses.storage.k8s.io': [self.sc]}
        self.role_rules = {}
        self.api = ['pods', 'namespaces']
        self.calls = []
        self.fail = None

    def fake_run(self, cmd, **kwargs):
        self.assertEqual(cmd[0], 'kubectl')
        self.assertEqual(cmd[-1], '--request-timeout=20s')
        args = cmd[1:-1]
        self.calls.append(' '.join(args))
        if self.fail and self.calls[-1].startswith(self.fail):
            return subprocess.CompletedProcess(cmd, 1, b'no', b'secret-value')
        if args[0] == 'get':
            if args[1].startswith('clusterroles.'):
                role = args[1].split('/')[1]
                rules = self.role_rules.get(role, [{'resources': ['pods'], 'verbs': ['get'], 'apiGroups': ['']}])
                data = {'metadata': {'name': role}, 'rules': rules}
            else:
                data = {'items': self.lists[args[1]]}
            text = json.dumps(data)
        elif args[0] == 'api-resources':
            text = '\n'.join(self.api)
        else:
            self.assertEqual(args[:2], ['auth', 'can-i'])
            text = 'yes\n'
        return subprocess.CompletedProcess(cmd, 0, text.encode(), b'')

    def check(self, success=False, reason=''):
        self.calls.clear()
        Path('plan.json').write_text(json.dumps(self.plan))
        Path('output').write_text('previous=kept\n')
        Path('summary').write_text('')
        stdout = io.StringIO()
        with patch.dict(os.environ, self.env, clear=True), contextlib.redirect_stdout(stdout), \
                patch.object(preflight.subprocess, 'run', self.fake_run):
            code = preflight.main()
        summary = Path('summary').read_text()
        self.assertEqual(code, int(not success), summary)
        self.assertIn(reason, summary)
        self.assertNotIn('secret-value', summary + stdout.getvalue())
        self.assertNotIn('not-for-logs', summary + stdout.getvalue())
        self.assertEqual(Path('output').read_text(), 'previous=kept\n')
        return summary

    def test_fresh_cluster_without_parallel_limit(self):
        self.check(True)
        calls = '\n'.join(self.calls)
        for role in ('cluster-admin', 'kb-e2e-engine', 'kb-e2e-reader'):
            self.assertIn('auth can-i bind clusterroles.rbac.authorization.k8s.io/' + role, self.calls)
        self.assertNotIn('kb-e2e-installer', calls)
        self.assertNotIn('get clusterroles.rbac.authorization.k8s.io/cluster-admin', calls)
        self.assertIn('auth can-i create serviceaccounts --subresource=token -A', calls)
        self.assertIn('configmaps/kb-e2e-owner -n kube-system', calls)
        self.assertNotIn('kubeblocks.io', calls)

    def test_discovery_and_permission_failures(self):
        self.api.append('clusters.apps.kubeblocks.io')
        for prefix in ('get nodes', 'get pods', 'get storageclasses', 'api-resources',
                       'get clusterroles.rbac.authorization.k8s.io/kb-e2e-engine',
                       'auth can-i bind clusterroles.rbac.authorization.k8s.io/cluster-admin',
                       'auth can-i delete clusters.apps.kubeblocks.io',
                       'auth can-i create rolebindings', 'auth can-i create serviceaccounts --subresource',
                       'auth can-i patch configmaps/kb-e2e-owner'):
            with self.subTest(prefix=prefix):
                self.fail = prefix
                self.check(reason='查询失败或权限不足')

    def test_role_templates(self):
        for key, value in [('apiGroups', '*'), ('resources', 'pods/*'), ('verbs', '*'), ('nonResourceURLs', '/api/*')]:
            with self.subTest(key=key):
                rule = {'verbs': ['get'], 'resources': ['pods'], key: [value]}
                self.role_rules['kb-e2e-engine'] = [rule]
                self.check(reason='含通配授权')
        self.role_rules = {'kb-e2e-reader': [{'verbs': ['patch'], 'resources': ['nodes']}]}
        self.check(reason='包含写权限')
        self.role_rules = {'kb-e2e-engine': []}
        self.check(reason='无规则')

    def test_engine_only(self):
        self.plan['install'] = []
        self.check(True)
        self.assertNotIn('cluster-admin', '\n'.join(self.calls))

    def test_install_only(self):
        self.plan['execution'] = []
        self.plan['service'] = []
        self.lists['storageclasses.storage.k8s.io'] = []
        self.check(True, '无存储依赖')
        self.assertNotIn('kb-e2e-engine', '\n'.join(self.calls))

    def test_storage(self):
        self.sc['metadata']['annotations'] = {}
        self.check(reason='默认 StorageClass')

    def test_storage_from_plan(self):
        for task in self.plan['execution'] + self.plan['service']:
            task['storage'] = 'none'
        self.check(True, '无存储依赖')
        self.plan['service'][0]['storage'] = 'slow'
        self.check(reason='指定的 StorageClass')
        self.plan['service'][0]['storage'] = 'fast'
        self.check(True)

    def test_nodes(self):
        self.lists['nodes'].extend([node('disk', pressure='True'), node('arm', arch='arm64'),
                                    node('offline', ready='Unknown'), node('cordoned', unschedulable=True),
                                    node('tainted', taints=[{'effect': 'NoSchedule'}])])
        self.check(True, 'DiskPressure')
        self.lists['nodes'].pop(0)
        self.check(reason='合格节点不足')

    def test_pod_requests(self):
        spec = {'containers': [request('250m'), request('.25')], 'nodeName': 'good',
                'initContainers': [dict(request('500m'), restartPolicy='Always'), request('1.25')],
                'overhead': {'cpu': '250m', 'memory': '512Mi'}}
        self.assertEqual(preflight.pod_requests(spec), (2, 3584 * 1024**2))
        self.lists['pods'] = [{'spec': spec}, {'spec': spec, 'status': {'phase': 'Succeeded'}},
                              {'spec': dict(spec, nodeName='other')}]


        self.check(True, 'CPU 6')
        for cpu, memory, reason in [('8', '1Gi', 'cpu'), ('1', '16Gi', 'memory')]:
            spec['containers'] = [request(cpu, memory)]
            self.check(reason=reason + ' 无剩余容量')

    def test_invalid_plan(self):
        self.plan = dict(install=[], pre=[], execution=[])
        self.check(reason='没有可预检的任务')
        self.plan['execution'] = 'invalid'
        self.check(reason='阶段必须为数组')
        self.assertEqual(self.calls, [])

    def test_missing_kubeconfig(self):
        self.env.pop('KUBECONFIG')
        self.check(reason='未设置 KUBECONFIG')
        self.assertEqual(self.calls, [])


if __name__ == '__main__':
    unittest.main()
