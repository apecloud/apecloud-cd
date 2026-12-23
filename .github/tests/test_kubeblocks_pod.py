import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'utils'))
import kubeblocks_pod as pod


class PodAdapterTests(unittest.TestCase):
    def setUp(self):
        env = dict(TEST_NAMESPACE='test-run', DATA_NAMESPACE='data-1', RANDOM_SUFFIX='abc',
                   TEST_POD_NAME='test-pod', TEST_SERVICE_ACCOUNT='kb-test',
                   POD_KUBECONFIG='phase.config', KB_VERSION='v1.1.0', KB_PRE_VERSION='v1.0.2',
                   TEST_TYPE='2', TEST_NAME='postgresql', STAGE='current', FILE_LOG='kubeblocks-test.log',
                   EXISTING_CLUSTER_ID='cluster-2', KUBECONFIG='runner.config', E2E_CLUSTER_UID_2='uid')
        context = patch.dict(os.environ, env, clear=True)
        context.start()
        self.addCleanup(context.stop)

    def args(self, **env):
        with patch.dict(os.environ, env):
            cmd = pod.command()
        args = shlex.split(next(a.split('=', 1)[1] for a in cmd if a.startswith('--test-args=')))
        return cmd, args

    def test_private_image(self):
        cmd, _ = self.args()
        self.assertEqual(cmd[cmd.index('--image') + 1], 'apecloud-registry.cn-zhangjiakou.cr.aliyuncs.com/apecloud/kubeblocks-e2e:main')
        self.assertEqual(cmd[cmd.index('--image-pull-secret') + 1], 'testinfra-registry')

    def test_pre_and_current_use_same_data(self):
        pre, _ = self.args(STAGE='pre')
        current, _ = self.args()
        self.assertIn('--pre-test', pre)
        self.assertNotIn('--previous-version', pre)
        self.assertEqual(pre[pre.index('--version') + 1], '1.0.2')
        self.assertEqual(current[current.index('--version') + 1], '1.1.0')
        self.assertEqual(current[current.index('--previous-version') + 1], '1.0.2')
        for cmd in (pre, current):
            self.assertEqual(cmd[cmd.index('--data-namespace') + 1], 'data-1')
            self.assertEqual(cmd[cmd.index('--random-suffix') + 1], 'abc')

    def test_managed_booleans_and_type_zero(self):
        previous, _ = self.args(STAGE='install-previous', TEST_TYPE='0')
        self.assertIn('--pre-test', previous)
        self.assertNotIn('--previous-version', previous)
        for stage in ('upgrade', 'install'):
            cmd, args = self.args(STAGE=stage, TEST_TYPE='0', TEST_ARGS=(
                '--config-s3 true --upgrade true --keep-resource true -kr=false --random-namespace=true '
                '-rn false --only-cluster true -oc -go true --generate-output false'))
            self.assertNotIn('--previous-version', cmd)
            self.assertNotIn('--pre-test', cmd)
            self.assertEqual(args[args.index('--upgrade') + 1], 'true')
            self.assertFalse(set(args) & {'--keep-resource', '--random-namespace', '--only-cluster', '--generate-output'})

    def test_only_volume_snapshot_is_disabled_in_all_phases(self):
        for stage in ('install-previous', 'pre', 'upgrade', 'install', 'current', 'service'):
            with self.subTest(stage=stage):
                kind = '2' if stage in ('pre', 'current', 'service') else '0'
                _, args = self.args(STAGE=stage, TEST_TYPE=kind, TEST_ARGS=(
                    '--config-s3 true --volume-snapshot=true -eb true -ldb=true'))
                self.assertEqual(args.count('--volume-snapshot'), 1)
                self.assertEqual(args[args.index('--volume-snapshot') + 1], 'false')
                for key in ('-eb', '-ldb', '--config-s3'):
                    self.assertEqual(args.count(key), 1)
                    self.assertEqual(args[args.index(key) + 1], 'true')
                self.assertFalse(set(args) & {'--enable-backup', '--large-data-backup', '--test-ops'})

    def test_object_storage_and_cow_operations_are_preserved(self):
        ops = 'backup,restore,wal-g,xtrabackup,snapshot,cow'
        _, args = self.args(TEST_TYPE='82', TEST_ARGS=f'-vs true --test-ops={ops}')
        self.assertEqual(args[args.index('--test-ops') + 1], ops)
        self.assertNotIn('-vs', args)
        self.assertFalse(set(args) & {'--enable-backup', '--large-data-backup', '--config-s3'})

    def test_standalone_and_service(self):
        for stage in ('current', 'service'):
            cmd, args = self.args(STAGE=stage, KB_PRE_VERSION='', RANDOM_SUFFIX='', DATA_NAMESPACE='',
                                  TEST_ARGS="--filter='two words' --enable-proxy true")
            self.assertNotIn('--previous-version', cmd)
            self.assertEqual(cmd[cmd.index('--data-namespace') + 1], 'test-run')
            self.assertEqual(args[:4], ['--filter', 'two words', '--enable-proxy', 'true'])
            self.assertEqual('--chaos-mesh' in args, stage == 'current')

    def test_reject_invalid_identity_and_unsafe_options(self):
        for env in [dict(TEST_TYPE='0'), dict(TEST_TYPE=''), dict(RANDOM_SUFFIX=''),
                    dict(DATA_NAMESPACE='test-run'), dict(STAGE='unknown')]:
            with self.assertRaises(ValueError):
                self.args(**env)
        for option in ['-n', '--namespace', '-t', '--type', '--version', '-rs', '-ak', '-sk', '--jihulab-token']:
            with self.assertRaisesRegex(ValueError, '^Reserved or sensitive test option$'):
                self.args(TEST_ARGS=option + '=do-not-print')

    def test_credentials_are_opt_in(self):
        cmd, _ = self.args(JIHULAB_ACCESS_TOKEN='chart-value', OSS_KEY_SECRET='oss-value',
                           GITHUB_TOKEN='github-value', AWS_ACCESS_KEY_ID='cloud-value')
        self.assertEqual(cmd.count('--credential'), 1)
        self.assertEqual(cmd[-1], 'JIHULAB_ACCESS_TOKEN')
        self.assertNotIn('-value', str(cmd))

    def test_archive_redaction(self):
        with patch.dict(os.environ, OSS_KEY_SECRET='hidden-value'):
            text = pod.redact('ok [FAILED]\nhidden-value\nhttps://user:password@git.test/\n'
                              'Authorization: Bearer private\n--jihulab-token confidential\n'
                              'client-key-data: private\n-----BEGIN PRIVATE KEY-----\nprivate\n-----END PRIVATE KEY-----')
        self.assertIn('ok [FAILED]', text)
        for value in ('hidden-value', 'password', 'private', 'confidential'):
            self.assertNotIn(value, text)

    def test_exec_and_diagnose(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / pod.UTILS).mkdir(parents=True)
            (root / pod.UTILS / 'kbcli-test-pod.sh').write_text('''set -eu
[[ $TEST_TYPE_NAME == postgresql && -z ${PREVIOUS_KUBEBLOCKS_VERSION:-} ]]
[[ " $* " == *" --keep-pod "* && " $* " == *" --log-file kubeblocks-test.log "* ]]
exit 124
''')
            (root / pod.UTILS / 'kbcli_pod.py').write_text('''
def verify_cluster(slot, uid):
    assert slot == 'cluster-2' and uid == 'uid'
class Job:
    def __init__(self, a):
        self.a = a
    def diagnostics(self):
        print(self.a.namespace, self.a.pod_name)
''')
            script = Path(pod.__file__).resolve()
            for mode, code in [('run', 124), ('diagnose', 0)]:
                proc = subprocess.run([sys.executable, str(script), mode], cwd=root, text=True,
                                      capture_output=True, env=dict(os.environ, PREVIOUS_KUBEBLOCKS_VERSION='stale'))
                self.assertEqual(proc.returncode, code, proc.stderr)
            self.assertIn('test-run test-pod', proc.stdout)


if __name__ == '__main__':
    unittest.main()
