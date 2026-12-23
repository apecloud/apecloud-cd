import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'utils'))
import kubeblocks_case as case
import kubeblocks_cluster as cluster
import kubeblocks_plan as plan


class Lifecycle(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(tmp.name)
        env = dict(GITHUB_RUN_ID='42', GITHUB_RUN_ATTEMPT='2', ORIGIN_ATTEMPT='2', GROUP_PREFIX='g4',
                   EXISTING_CLUSTER_ID='cluster-4', CLUSTER_MODE='existing', GITHUB_OUTPUT='out',
                   KB_VERSION='v1.0.1', KB_PRE_VERSION='v1.0.0', TEST_TYPE='2', STAGE='current',
                   FILE_LOG='test.log', TEST_NAME='postgresql', CASE_KEY='g4-current-postgresql-default',
                   OSS_BUCKET='test', OUTCOME='success', REGION='eastus', INSTANCE_TYPE='amd64',
                   CLOUD_PROVIDER='aks', CLUSTER_VERSION='1.35', TEST_STAGE='all', DRY_RUN='false',
                   GITHUB_REPOSITORY='apecloud/kubeblocks', ENTRY_VERSION='2', TRUSTED_REFS='refs/heads/main',
                   GITHUB_WORKFLOW_REF='apecloud/kubeblocks/.github/workflows/e2e-kubeblocks.yml@refs/heads/main',
                   CONFIG_REF='a'*40, APPROVED_CD_SHA='a'*40)
        env.update({f'E2E_CLUSTER_UID_{i}': str(i) for i in range(1, 5)})
        p = patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)

    def test_testinfra_pod_selector(self):
        running = {'items': [{'status': {'phase': 'Running'}}]}
        with patch.object(cluster, 'get', return_value=running) as get:
            with self.assertRaisesRegex(RuntimeError, 'Pods have stopped'):
                cluster.stopped()
            get.assert_called_once_with('pods', '-A', '-l', 'app=kbcli-e2e-test')

    def test_terraform_testinfra_scripts(self):
        utils = Path('testinfra/.github/utils')
        utils.mkdir(parents=True)
        for stage, script in [('pre', 'kbcli-pre-test.sh'), ('current', 'kbcli-test.sh')]:
            (utils / script).write_text(f'echo {stage}\n')
            with self.subTest(stage=stage), patch.dict(os.environ, STAGE=stage, TEST_ARGS=''):
                self.assertEqual(case.terraform(), 0)
                self.assertEqual(Path('test.log').read_text().strip(), stage)

    def test_entry(self):
        plan.validate()
        for field in ('ENTRY_VERSION', 'GITHUB_REPOSITORY', 'GITHUB_WORKFLOW_REF', 'CONFIG_REF', 'TRUSTED_REFS'):
            with patch.dict(os.environ, {field: ''}), self.assertRaises(RuntimeError):
                plan.validate()
        with patch.dict(os.environ, DRY_RUN='true', ENTRY_VERSION=''):
            plan.validate()

    def test_manual_cd_entry(self):
        ref = 'apecloud/apecloud-cd/.github/workflows/kubeblocks-test-k8s.yml@refs/heads/main'
        with patch.dict(os.environ, GITHUB_REPOSITORY='apecloud/apecloud-cd', GITHUB_EVENT_NAME='workflow_dispatch',
                        GITHUB_WORKFLOW_REF=ref, ENTRY_VERSION=''):
            for group in ('single', 'g4'):
                with patch.dict(os.environ, GROUP_PREFIX=group):
                    plan.validate()
            for invalid in [dict(GITHUB_EVENT_NAME='push'), dict(GITHUB_WORKFLOW_REF=ref + '-other'),
                            dict(GITHUB_WORKFLOW_REF=ref.replace('kubeblocks-test-k8s', 'other')),
                            dict(APPROVED_CD_SHA='b' * 40)]:
                with patch.dict(os.environ, invalid), self.assertRaises(RuntimeError):
                    plan.validate()

    def test_slot_busy_blocks_reset_and_finish(self):
        foreign = dict(cluster.holder(), repository='apecloud/apecloud-cd')
        with patch.object(cluster, 'slot_holder', return_value=foreign), patch.object(cluster, 'kube') as kube, \
                patch.object(cluster, 'sweep') as sweep:
            with self.assertRaisesRegex(RuntimeError, 'Cluster busy'):
                cluster.reset()
            cluster.finish()
            sweep.assert_not_called()
            kube.assert_not_called()

    def test_same_version_reuses_release_and_transfers_ownership(self):
        with patch.dict(os.environ, KB_PRE_VERSION=''), \
                patch.object(cluster, 'slot_holder', return_value=cluster.holder()), \
                patch.object(subprocess, 'check_output', return_value='[{"app_version":"1.0.1"}]'), \
                patch.object(cluster, 'stopped') as stopped, patch.object(cluster, 'kube') as kube, \
                patch.object(cluster, 'create') as create, patch.object(cluster, 'sweep') as sweep, \
                patch.object(subprocess, 'run') as destroy:
            cluster.reset()
            stopped.assert_called_once_with()
            kube.assert_called_once_with('delete', *cluster.OWNER, '--ignore-not-found')
            create.assert_called_once_with('ConfigMap', cluster.OWNER[1], {}, 'kube-system',
                                           data=dict(cluster.generation(), version='1.0.1'))
            with patch.object(cluster, 'get', return_value=create.call_args.kwargs):
                cluster.check_stage()
            destroy.assert_not_called()
            sweep.assert_not_called()
            self.assertEqual(Path('out').read_text(), 'installation=reuse\n')

    def test_missing_different_and_upgrade_versions_reset(self):
        for previous, rows in [('', []), ('', [{'app_version': '1.0.10'}]),
                               ('v1.0.0', [{'app_version': 'v1.0.1'}])]:
            with self.subTest(previous=previous, rows=rows), patch.dict(os.environ, KB_PRE_VERSION=previous), \
                    patch.object(cluster, 'acquire_slot'), patch.object(cluster, 'identity'), \
                    patch.object(cluster, 'kube'), patch.object(cluster, 'sweep') as sweep, \
                    patch.object(subprocess, 'check_output', return_value=json.dumps(rows)), \
                    patch.object(subprocess, 'run') as destroy:
                cluster.reset()
                destroy.assert_called_once_with(['bash', '.github/utils/kubeblocks_destroy.sh'], check=True)
                sweep.assert_called_once_with(stale=True)
        self.assertEqual(Path('out').read_text().splitlines(), ['installation=install'] * 3)

    def test_failed_release_lookup_does_not_reset(self):
        with patch.dict(os.environ, KB_PRE_VERSION=''), patch.object(cluster, 'acquire_slot'), \
                patch.object(subprocess, 'check_output', side_effect=subprocess.CalledProcessError(1, 'helm')), \
                patch.object(cluster, 'kube') as kube, patch.object(subprocess, 'run') as destroy:
            with self.assertRaises(subprocess.CalledProcessError):
                cluster.reset()
            kube.assert_not_called()
            destroy.assert_not_called()

    def test_slot_acquire_and_release(self):
        with patch.object(cluster, 'slot_holder', return_value=None), patch.object(cluster, 'create') as create:
            cluster.acquire_slot()
            create.assert_called_once_with('ConfigMap', cluster.LOCK[1], {}, 'kube-system', data=cluster.holder())
        with patch.object(cluster, 'slot_holder', return_value=cluster.holder()), patch.object(cluster, 'kube') as kube, \
                patch.object(cluster, 'sweep', side_effect=RuntimeError('cleanup failed')):
            with self.assertRaisesRegex(RuntimeError, 'cleanup failed'):
                cluster.finish()
            kube.assert_called_once_with('delete', *cluster.LOCK)

    def test_slot_create_race(self):
        for winner in (cluster.holder(), dict(cluster.holder(), run='43')):
            with patch.object(cluster, 'slot_holder', side_effect=[None, winner]), patch.object(
                    cluster, 'create', side_effect=subprocess.CalledProcessError(1, 'kubectl')):
                if winner == cluster.holder():
                    cluster.acquire_slot()
                else:
                    with self.assertRaisesRegex(RuntimeError, 'Cluster busy'):
                        cluster.acquire_slot()

    def test_cd_pin_with_optional_approval(self):
        with patch.dict(os.environ, APPROVED_CD_SHA=''):
            plan.validate()
            with patch.dict(os.environ, CONFIG_REF='main'), self.assertRaises(RuntimeError):
                plan.validate()
        with patch.dict(os.environ, APPROVED_CD_SHA='b'*40), self.assertRaises(RuntimeError):
            plan.validate()

    def test_slot_four(self):
        with patch.object(cluster, 'get', side_effect=[{'metadata': {'uid': '4'}},
                {'data': {'cluster-id': 'cluster-4', 'purpose': 'kubeblocks-e2e'}}]):
            cluster.identity()
        with patch.dict(os.environ, E2E_CLUSTER_UID_4='1'), self.assertRaises(RuntimeError):
            cluster.identity()

    def test_partial_run_cannot_reset_or_install(self):
        with patch.dict(os.environ, ORIGIN_ATTEMPT='1', STAGE='install'), patch.object(cluster, 'kube') as kube:
            for func in (cluster.reset, cluster.check_stage):
                with self.assertRaises(RuntimeError):
                    func()
            kube.assert_not_called()

    def test_missing_registry_credentials(self):
        with patch.dict(os.environ, ALIYUN_PASSWORD=''), patch.object(cluster, 'kube') as kube:
            with self.assertRaisesRegex(RuntimeError, 'ALIYUN_REGISTRY_PASSWORD'):
                cluster.provision()
            kube.assert_not_called()

    def test_short_task_names(self):
        for group, stage, key, expected in [
                ('single', 'current', 'mogdb-default', 'mogdb'),
                ('single', 'pre', 'mogdb-default', 'pre-mogdb'),
                ('g1', 'current', 'mogdb-default', 'g1-mogdb'),
                ('g4', 'service', 'mysql-8', 'g4-service-mysql-8'),
                ('single', 'current', 'mysql-orc-proxy', 'mysql-orc-proxy'),
                ('single', 'install-previous', 'kubeblocks', 'install-previous-kubeblocks')]:
            with self.subTest(expected=expected):
                self.assertEqual(cluster.task_suffix(group, stage, key), expected)

    def test_short_names_preserve_ownership_and_sweep(self):
        key = 'single-current-mogdb-default'
        env = dict(ALIYUN_USER='test', ALIYUN_PASSWORD='dummy', RESOURCE_KEY='mogdb-default',
                   CASE_KEY=key, GROUP_PREFIX='single', GITHUB_RUN_ID='51278818126',
                   REQUIRES_PRE='false', RUNNER_TEMP='.', GITHUB_ENV='env')
        with patch.dict(os.environ, env), patch.object(cluster, 'check_stage'), \
                patch.object(cluster, 'create') as create, patch.object(cluster, 'kube', side_effect=RuntimeError('stop')):
            with self.assertRaisesRegex(RuntimeError, 'stop'):
                cluster.provision()
            values = dict(line.split('=', 1) for line in Path('env').read_text().splitlines())
            ns = 'kb-e2e-51278818126-2-mogdb'
            self.assertEqual(values['TEST_NAMESPACE'], ns)
            self.assertEqual(values['DATA_NAMESPACE'], ns)
            self.assertRegex(values['TEST_POD_NAME'], r'^kb-e2e-runner-[0-9a-f]{6}$')
            tags = cluster.labels('task', key, '2')
            self.assertEqual(create.call_args_list[0].args, ('Namespace', ns, tags))
            rows = {'items': [{'metadata': {'name': ns, 'labels': tags}}]}
            with patch.object(cluster, 'stopped'), patch.object(cluster, 'get', return_value=rows), \
                    patch.object(cluster, 'remove') as remove:
                cluster.sweep()
                self.assertEqual([c.args for c in remove.call_args_list],
                                 [('clusterrolebinding', ns, tags), ('namespace', ns, tags)])

    def test_task_role_bindings(self):
        env = dict(ALIYUN_USER='test', ALIYUN_PASSWORD='dummy', RESOURCE_KEY='pg',
                   REQUIRES_PRE='false', RUNNER_TEMP='.', GITHUB_ENV='env')
        for task, stage in [('0', 'install'), ('0', 'install-previous'), ('0', 'upgrade'),
                            ('2', 'pre'), ('43', 'current'), ('47', 'service')]:
            with self.subTest(task=task), patch.dict(os.environ, env, TEST_TYPE=task, STAGE=stage), \
                    patch.object(cluster, 'check_stage'), patch.object(cluster, 'create') as create, \
                    patch.object(cluster, 'kube', side_effect=RuntimeError('stop before token creation')):
                with self.assertRaisesRegex(RuntimeError, 'stop before token creation'):
                    cluster.provision()
                ns = create.call_args_list[0].args[1]
                bindings = [c for c in create.call_args_list if c.args[0].endswith('Binding')]
                self.assertEqual(len(bindings), 1)
                binding = bindings[0]
                self.assertEqual(binding.args[:2], ('ClusterRoleBinding', ns))
                self.assertEqual(binding.kwargs['roleRef']['name'], 'cluster-admin')
                self.assertEqual(binding.kwargs['subjects'], [dict(kind='ServiceAccount', name='kb-test', namespace=ns)])

    def test_cleanup_revokes_admin_before_removing_task_namespace(self):
        with patch.dict(os.environ, TEST_NAMESPACE='task', DATA_NAMESPACE='data', TEST_TYPE='43'), \
                patch.object(cluster, 'remove') as remove:
            cluster.cleanup()
            self.assertEqual([c.args[:2] for c in remove.call_args_list],
                             [('clusterrolebinding', 'task'), ('namespace', 'task')])

    def test_registry_secret_is_scoped_to_task(self):
        env = dict(ALIYUN_USER='test', ALIYUN_PASSWORD='dummy:pass',
                   STAGE='pre', RESOURCE_KEY='pg', REQUIRES_PRE='false', RUNNER_TEMP='.', GITHUB_ENV='env')
        with patch.dict(os.environ, env), patch.object(cluster, 'check_stage'), patch.object(
                cluster.subprocess, 'run', side_effect=[subprocess.CompletedProcess([], 0, ''),
                subprocess.CalledProcessError(1, 'kubectl')]) as run:
            with self.assertRaises(subprocess.CalledProcessError):
                cluster.provision()
            self.assertNotIn('ALIYUN_PASSWORD', os.environ)
            args, kwargs = run.call_args
            self.assertEqual(kwargs['stderr'], subprocess.PIPE)
            secret = json.loads(kwargs['input'])
            ns = json.loads(run.call_args_list[0].kwargs['input'])['metadata']['name']
            self.assertEqual(secret['metadata']['namespace'], ns)
            self.assertEqual(secret['metadata']['name'], 'testinfra-registry')
            self.assertEqual(secret['type'], 'kubernetes.io/dockerconfigjson')
            config = json.loads(secret['stringData']['.dockerconfigjson'])
            self.assertEqual(list(config['auths']), ['apecloud-registry.cn-zhangjiakou.cr.aliyuncs.com'])
            auth = config['auths'][cluster.REGISTRY]['auth']
            self.assertEqual(base64.b64decode(auth), b'test:dummy:pass')
            outputs = Path('env').read_text()
            for value in ('dummy:pass', auth):
                self.assertNotIn(value, str(args) + outputs)
            os.environ.update(dict(line.split('=', 1) for line in outputs.splitlines()))
            with patch.object(cluster, 'remove') as remove:
                cluster.cleanup()
                remove.assert_called_with('namespace', ns, secret['metadata']['labels'])

    def test_sweep_scope(self):
        def resource(attempt):
            return dict(metadata=dict(name=f'kb-data-42-{attempt}-pg', labels=cluster.labels('data', 'pg', attempt)))
        with patch.object(cluster, 'stopped'), patch.object(cluster, 'remove') as remove, patch.object(
                cluster, 'get', side_effect=[{'items': []}, {'items': [resource('1'), resource('2')]}]):
            cluster.sweep()
            remove.assert_called_once_with('namespace', 'kb-data-42-2-pg', cluster.labels('data', 'pg', '2'))

    def test_foreign_resource(self):
        with patch.object(cluster, 'kube', return_value='{"metadata":{}}') as kube:
            with self.assertRaises(RuntimeError):
                cluster.remove('namespace', 'foreign', cluster.labels('task', 'pg', '2'))
            self.assertEqual(kube.call_count, 1)

    def test_pre_gate(self):
        pre = [dict(case_key='pre-'+k, resource_key=k) for k in 'abc']
        execution = [dict(case_key='current-'+k, name=k, resource_key=k, requires_pre=k != 'd') for k in 'abcd']
        data = dict(install=[dict(case_key='install')], pre=pre, execution=execution)
        for key in ['install', 'pre-a', 'pre-b', 'pre-c']:
            folder = Path('results', key)
            folder.mkdir(parents=True)
            (folder / 'result.json').write_text(json.dumps(dict(case_key=key, result='[PASSED]', suffix='abc',
                run_attempt=1 if key == 'pre-c' else 2, pre_data=dict(origin='2', resources=['pg']))))
        with patch.object(plan, 'owner'), patch.object(plan, 'stopped'), patch.object(plan, 'verify_data',
                side_effect=[subprocess.CalledProcessError(1, 'kubectl'), ['pg']]):
            plan.eligible(data)
        output = dict(line.split('=', 1) for line in Path('out').read_text().splitlines())
        self.assertEqual(json.loads(output['blocked']), [0, 2])
        self.assertEqual(json.loads(output['execution']), [1, 3])
        ready = json.loads(Path('eligible.json').read_text())
        self.assertEqual(ready['1']['pre_record']['resources'], ['pg'])
        self.assertEqual(ready['3']['pre_record'], {})
        self.assertNotIn('0', ready)
        self.assertEqual(output['suffix'], 'abc')

    def test_engine_display_names_follow_original_plan_indices(self):
        items = [dict(name=name, id=engine_id) for name, engine_id in
                 [('yashandb', '47'), ('postgresql-etcd', '2'), ('mogdb', '43')]]
        items[1]['variant'] = 'etcd'
        items.append(dict(name='postgresql-17', id='2', stage='service'))
        plan.prepare(dict(execution=items, pre=[], install=[], service=[]))
        output = dict(line.split('=', 1) for line in Path('out').read_text().splitlines())
        names = json.loads(output['engine_names'])
        ids = json.loads(output['engine_ids'])
        self.assertEqual(names[1], 'postgresql-etcd')
        self.assertEqual(ids, [47, 0, 43, 0])
        self.assertEqual([(names[i], ids[i]) for i in [0, 2]], [('yashandb', 47), ('mogdb', 43)])

    def test_reuse_matrix_only_exports_indices(self):
        os.environ.update(GITHUB_ENV='env', KB_PRE_VERSION='', GROUP_PREFIX='single')
        names = ['mogdb', 'yashandb']
        items = [dict(case_key=f'single-current-{name}-default', name=name, id=str(i),
                      stage='current', version='v1.0.3-beta.23', previous_version='',
                      resource_key=name, requires_pre=False, test_args='') for i, name in enumerate(names)]
        plan.eligible(dict(execution=items, pre=[]))
        output = dict(line.split('=', 1) for line in Path('out').read_text().splitlines())
        self.assertEqual(output['execution'], '[0,1]')
        for index in json.loads(output['execution']):
            with patch.dict(os.environ, CASE_KEY=f'single-execution-{index}'):
                plan.load_case()
            env = dict(line.split('=', 1) for line in Path('env').read_text().splitlines())
            self.assertEqual(env['TEST_NAME'], names[index])
            self.assertEqual(env['CASE_KEY'], items[index]['case_key'])

    def test_load_eligible_case(self):
        os.environ.update(GITHUB_ENV='env', KB_PRE_VERSION='')
        key = os.environ['CASE_KEY']
        item = dict(case_key=key, name='postgresql', id='2', stage='current', version='v1.0.1',
                    previous_version='', resource_key='pg', requires_pre=False, test_args="--filter='a b'")
        plan.eligible(dict(execution=[item], pre=[]))
        self.assertNotIn('--filter', Path('out').read_text())
        output = dict(line.split('=', 1) for line in Path('out').read_text().splitlines())
        self.assertEqual(json.loads(output['execution']), [0])
        os.environ.update(CASE_KEY='g4-execution-0', TEST_NAME='postgresql', GITHUB_RUN_ATTEMPT='3')
        for mismatch in [dict(CASE_KEY='g4-execution-1'), dict(GROUP_PREFIX='g2')]:
            with patch.dict(os.environ, mismatch), self.assertRaisesRegex(RuntimeError, 'eligible case'):
                plan.load_case()
        self.assertFalse(Path('env').exists())
        plan.load_case()
        env = dict(line.split('=', 1) for line in Path('env').read_text().splitlines())
        self.assertEqual(env, dict(CASE_KEY=key, TEST_NAME='postgresql', LOG_ID='42-3-'+key,
                                   STAGE='current', KB_VERSION='v1.0.1', KB_PRE_VERSION='',
                                   TEST_TYPE='2', TEST_ARGS=item['test_args'], RESOURCE_KEY='pg',
                                   REQUIRES_PRE='false', PRE_RECORD='{}'))

    def test_archive_failure_preserves_result(self):
        Path('test.log').write_text('[PASSED]\npassword=private\n')
        self.assertEqual(case.collect(), 0)
        with patch.object(case.subprocess, 'run') as run, patch.object(case.time, 'sleep'):
            run.return_value.returncode = 1
            self.assertEqual(case.upload(), 1)
            self.assertEqual(run.call_count, 3)
        row = json.loads(Path('result.json').read_text())
        self.assertEqual((row['result'], row['archive_status']), ('[PASSED]', 'failed'))
        self.assertEqual(set(row), {'run_id', 'run_attempt', 'case_key', 'result', 'summary', 'archive_status'})
        self.assertTrue(run.call_args.args[0][-1].endswith('/v1.0.1/42/2/g4-current-postgresql-default/postgresqlTest_Report.log'))
        self.assertNotIn('private', Path('archive/postgresqlTest_Report.log').read_text())

    def test_only_summary_published_on_failure(self):
        Path('test.log').write_text('done')
        Path(case.REPORT).write_text('[FAILED] | [Backup] | [BackupMethod=snapshot]\ninternal detail https://example.org')
        self.assertEqual(case.collect(), 1)
        payload = Path('result.json').read_text()
        self.assertNotIn('internal detail', payload)
        self.assertIn('internal detail', Path('archive', case.REPORT).read_text())
        self.assertEqual(json.loads(payload)['summary']['operation'], '[Backup]snapshot')
        self.assertIn('artifact-ready=true', Path('out').read_text())

    def test_unsafe_pre_data_blocks_publication(self):
        os.environ['STAGE'] = 'pre'
        Path('test.log').write_text('done')
        Path('pre-data.json').write_text(json.dumps(dict(origin='2', resources=['https://example.org'],
                                                        namespace='pg', suffix='abc')))
        with self.assertRaisesRegex(ValueError, 'Possible credential'):
            case.collect()
        self.assertFalse(Path('result.json').exists())
        self.assertNotIn('artifact-ready=true', Path('out').read_text())

    def test_logged_failure(self):
        Path('test.log').write_text('[FAILED]')
        self.assertEqual(case.collect(), 1)
        self.assertEqual(json.loads(Path('result.json').read_text())['result'], '[FAILED]')
