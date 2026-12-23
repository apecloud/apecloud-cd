"""Run with python3 -B -m unittest discover -s .github/tests -p test_kubeblocks_matrix.py."""
import copy
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'utils'))
import kubeblocks_test_matrix as matrix


def archive(name):
    file = ROOT / 'archive' / '20261221' / (name + '.yml')
    jobs = json.loads(subprocess.check_output(['yq', '-o=json', '.jobs', str(file)]))
    for job in jobs.values():
        inputs = job.get('with', {})
        if inputs.get('test-type', '').isdigit():
            yield inputs, job['if']


class MatrixTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = matrix.load_catalog()
        cls.names, cls.variants, cls.services = matrix.index_catalog(cls.config)

    def generate(self, selection='', **env):
        settings = dict(KB_VERSION='v1.0.2', CLOUD_PROVIDER='gke', TEST_TYPE=selection)
        settings.update(env)
        return matrix.build(self.config, settings)[0]

    def test_short_namespace_collision(self):
        config = copy.deepcopy(self.config)
        config['engines'].append(dict(id=999, enabled=True, category='community', storage='none',
                                      variants=[dict(name='pre-mogdb', variant='default', stages=['current'], args='')]))
        env = dict(KB_VERSION='v1.0.2', KB_PRE_VERSION='v0.9.1', TEST_TYPE='mogdb|pre-mogdb')
        with self.assertRaisesRegex(ValueError, 'Namespace collision: single-pre-mogdb-default and single-current-pre-mogdb-default'):
            matrix.build(config, env)

    def test_archive_inventory(self):
        disabled = {22, 26, 30, 31, 35, 37, 39, 40, 50, 63, 64, 65}
        all_names = '|'.join(v['name'] for _, v in self.variants.values())
        ordinary = self.generate(all_names)
        upgraded = self.generate(all_names, KB_PRE_VERSION='v0.9.1')
        for section, file, rows, total in [
                ('pre', 'kbcli-pre-test-k8s', upgraded['pre'], 72),
                ('current', 'kbcli-test-k8s', ordinary['current'], 73),
                ('service', 'kubeblocks-e2e-test', ordinary['service'], 109)]:
            expected = []
            for inputs, condition in archive(file):
                i = int(inputs['test-type'])
                if not i or i in disabled:
                    continue
                name = inputs['test-type-name']
                args = inputs['test-args'].split('${{')[0].strip()
                expected.append((str(i), name, args))
                if section == 'service':
                    continue
                engine, variant = self.variants[self.names[name.removesuffix('-pre')]]
                rules = variant.get(section, variant.get('current', {}))
                excluded = re.findall(r"! contains\(inputs\.(?:KB_VERSION|release-version), '([^']+)'", condition)
                providers = re.findall(r"inputs.CLOUD_PROVIDER != '([^']+)'", condition)
                self.assertEqual(rules.get('exclude-versions', []), excluded, name)
                self.assertEqual(rules.get('exclude-providers', []), providers, name)
                self.assertEqual(rules.get('exclude-on', {}).get('providers', []),
                                 re.findall(r"inputs.CLOUD_PROVIDER == '([^']+)'", condition), name)
            self.assertEqual(len(rows), total)
            self.assertCountEqual([(r['id'], r['name'], r['args']) for r in rows], expected)
        self.assertEqual(ordinary['execution'], ordinary['current'])
        self.assertEqual(len(self.variants), 73)
        self.assertEqual(len(set(k[0] for k in self.variants)), 69)
        self.assertEqual({e['id'] for e in self.config['engines']}, set(range(89)))

    def test_all_names_and_aliases(self):
        for name, key in self.names.items():
            with self.subTest(name=name):
                if isinstance(key, str):
                    with self.assertRaisesRegex(ValueError, key):
                        self.generate('redis|' + name)
                    continue
                canonical = self.variants[key][1]['name']
                others = {'redis', 'etcd'}
                for text in [name, f'{name}|{name}', f'etcd|{name}|redis', f'{name}|etcd|redis']:
                    rows = self.generate(text)['current']
                    expected = {canonical} | (others if text.count('|') == 2 else set())
                    self.assertCountEqual([r['name'] for r in rows], expected)

    def test_selectors(self):
        plan = self.generate(' asmysql-orc | postgresql-etcd |asmysql-proxy|asmysql-orc ')
        self.assertEqual([r['variant'] for r in plan['current']], ['etcd', 'proxy', 'orc'])
        self.assertFalse(plan['service'])
        self.assertEqual(self.generate('mysql')['current'][0]['category'], 'enterprise')
        self.assertEqual(self.generate('victoria-metrics')['current'][0]['id'], '55')
        self.assertEqual(self.generate('postgresql')['current'][0]['category'], 'community')
        self.assertFalse(self.generate()['service'])
        for text in [' ', '|', 'redis||mysql', 'redis|', '55', 'apecloud', 'oceanbas-ent', 'redis|unknown']:
            with self.assertRaises(ValueError, msg=text):
                self.generate(text)

    def test_service_scope(self):
        group = 'redis|mongodb|postgresql|kafka'
        for skip in ('redis', 'redis|mongodb', 'postgresql|kafka', 'mongodb|postgresql'):
            self.assertFalse(self.generate(group, KUBEBLOCKS_E2E_TEST_SKIP=skip)['service'])
        self.assertTrue(self.generate(group, KUBEBLOCKS_E2E_TEST_SKIP='redis|postgresql')['service'])
        self.assertTrue(self.generate('redis-cluster', KUBEBLOCKS_E2E_TEST_SKIP='redis')['service'])
        # An old caller can send a stale selection before latest has been resolved.
        for value in ('none', 'postgresql', 'auto'):
            self.assertEqual(self.generate(group, SERVICE_VERSION_TEST_TYPE=value), self.generate(group))
        for settings in [dict(KB_VERSION='v1.0.1-alpha.1'), dict(KB_VERSION='v1.1.1'), dict(KB_PRE_VERSION='v0.9.9')]:
            self.assertFalse(self.generate(group, SERVICE_VERSION_TEST_TYPE='redis', **settings)['service'])
        self.assertTrue(self.generate(group, KB_VERSION='v1.1.0', KUBEBLOCKS_E2E_TEST_VERSION='v1.1.')['service'])

    def test_unknown_service_skip_leaves_plan_unchanged(self):
        text = 'postgresql|minio'
        release = dict(GROUP_PREFIX='g2', EXISTING_CLUSTER_ID='cluster-2')
        for settings in ({}, release, dict(release, KB_PRE_VERSION='v1.0.1'),
                         dict(KB_VERSION='v1.0.2-alpha.1'), dict(KB_VERSION='v1.1.0'),
                         dict(CLUSTER_MODE='terraform', TEST_STAGE='service')):
            baseline = self.generate(text, **settings)
            for skip in ('unknown', 'unknown|postgresql', 'minio|unknown'):
                with self.subTest(settings=settings, skip=skip):
                    self.assertEqual(self.generate(text, **settings, KUBEBLOCKS_E2E_TEST_SKIP=skip), baseline)

    def test_release_skip_uses_original_groups(self):
        original = [group.split('|') for group in matrix.LEGACY_GROUPS]
        assigned = []
        cuts = [0, 4, 8, 10, 13]
        for i in range(1, 5):
            base = '|'.join(original[i - 1][cuts[i - 1]:])
            extra = '|'.join(original[i][:cuts[i]])
            text = base + '|' + extra
            assigned.extend(text.split('|'))
            env = dict(GROUP_PREFIX=f'g{i}', EXISTING_CLUSTER_ID=f'cluster-{i}')
            with self.subTest(slot=i):
                baseline = self.generate(text, **env)
                self.assertCountEqual([row['name'] for row in baseline['current']], text.split('|'))
                plan = self.generate(text, **env, KUBEBLOCKS_E2E_TEST_SKIP='redis|postgresql')
                self.assertEqual(plan['current'], baseline['current'])
                self.assertEqual(plan['service'], self.generate(base if i == 4 else text, **env)['service'])
                skipped = self.generate(text, **env, KUBEBLOCKS_E2E_TEST_SKIP=extra.split('|')[0])
                self.assertEqual(skipped['service'], self.generate(base, **env)['service'])
                inverse = self.generate(text, **env, KUBEBLOCKS_E2E_TEST_SKIP=base.split('|')[0])
                self.assertEqual(inverse['service'], self.generate(extra, **env)['service'])
        self.assertEqual(len(set(assigned)), 67)
        self.assertCountEqual(assigned, '|'.join(matrix.LEGACY_GROUPS).split('|'))

    def test_invalid_release_selection(self):
        with self.assertRaises(ValueError):
            self.generate('', GROUP_PREFIX='g1')
        with self.assertRaisesRegex(ValueError, 'Duplicate release test'):
            self.generate('redis|redis', GROUP_PREFIX='g1')

    def test_cd_release_checkout(self):
        workflow = ROOT / 'workflows/kubeblocks-test-k8s.yml'
        steps = json.loads(subprocess.check_output(['yq', '-o=json', '.jobs.prepare.steps', str(workflow)]))
        resolve = steps[0]['run']
        self.assertEqual(steps[1]['with']['ref'], '${{ steps.cd-ref.outputs.ref || env.CONFIG_REF }}')
        for ref, expected in [('main', 'refs/heads/main'), ('v0.2.24', 'refs/tags/v0.2.24'),
                              ('v0.2.25', 'refs/tags/v0.2.25'), ('v1.0.3-beta.23', 'refs/tags/v1.0.3-beta.23'),
                              ('refs/tags/vnext', 'refs/tags/vnext'), ('a' * 40, 'a' * 40),
                              ('0.2.25', None), ('refs/tags/0.2.25', None), ('feature/test', None),
                              ('V1.0', None), ('vbad..tag', None), ('', None)]:
            with self.subTest(ref=ref), tempfile.TemporaryDirectory() as cwd:
                output = Path(cwd, 'output')
                env = dict(os.environ, CONFIG_REF=ref, GITHUB_OUTPUT=str(output))
                result = subprocess.run(['bash', '-e', '-c', resolve], env=env, capture_output=True, text=True)
                self.assertEqual(result.returncode == 0, expected is not None, result.stderr)
                if expected:
                    self.assertEqual(output.read_text(), f'ref={expected}\n')
        validate = next(step['run'] for step in steps if step.get('id') == 'plan')
        before_python = validate.split('python3 .github/utils/kubeblocks_plan.py validate')[0]
        sha = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
        for ref, approved, valid in [('v0.2.25', '', True), ('v0.2.25', sha, True),
                                     ('v0.2.25', '0' * 40, False), (sha, sha, True),
                                     ('main', '', True), ('main', sha, True), ('main', '0' * 40, False)]:
            env = dict(os.environ, CONFIG_REF=ref, APPROVED_CD_SHA=approved, CLUSTER_MODE='existing', DRY_RUN='false')
            result = subprocess.run(['bash', '-e', '-c', before_python + '\necho "$CONFIG_REF"'],
                                    cwd=ROOT, env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode == 0, valid, (ref, approved, result.stderr))
            if valid:
                self.assertEqual(result.stdout.strip(), sha)

    def test_testinfra_branch(self):
        workflow = ROOT / 'workflows/kubeblocks-test.yml'
        config = json.loads(subprocess.check_output(['yq', '-o=json', '.', str(workflow)]))
        self.assertEqual(config['env']['TESTINFRA_BRANCH'], 'main')
        checkout = next(step['with'] for step in config['jobs']['execute']['steps']
                        if step.get('with', {}).get('repository') == 'apecloud/testinfra')
        self.assertEqual(checkout['ref'], '${{ env.TESTINFRA_BRANCH }}')

    def test_preview_permissions(self):
        # KubeBlocks preview grants only these scopes to the reusable workflow.
        readonly = {'contents': 'read', 'actions': 'read'}
        for name in ('kubeblocks-e2e-test', 'kubeblocks-test-k8s', 'kubeblocks-pre-test-k8s',
                     'kubeblocks-test-pre', 'kubeblocks-test', 'terraform-init', 'terraform-destroy'):
            path = ROOT / 'workflows' / (name + '.yml')
            workflow = json.loads(subprocess.check_output(['yq', '-o=json', '.', str(path)]))
            permissions = workflow['permissions']
            self.assertLessEqual(permissions.items(), readonly.items(), name)
            for job, spec in workflow['jobs'].items():
                with self.subTest(workflow=name, job=job):
                    effective = spec.get('permissions', permissions)
                    self.assertLessEqual(effective.items(), readonly.items())
                    if name == 'kubeblocks-test-k8s' and job != 'prepare':
                        self.assertIn('!inputs.dry-run', spec['if'])
                    if (name, job) in [('kubeblocks-e2e-test', 'preview'), ('kubeblocks-test-k8s', 'prepare')]:
                        self.assertEqual(effective, readonly)
                        self.assertNotIn('secrets', spec)

    def test_feishu_cluster_metadata(self):
        workflow = ROOT / 'workflows/kubeblocks-test-k8s.yml'
        steps = json.loads(subprocess.check_output(['yq', '-o=json', '.jobs.preflight.steps', str(workflow)]))
        script = next(s['run'] for s in steps if s.get('id') == 'metadata')
        nodes = [{'status': {'nodeInfo': {'architecture': arch}}} for arch in ('arm64', 'amd64', 'amd64')]
        mock = '''kubectl() {
          case "$2" in
            version) echo '{"serverVersion":{"gitVersion":"v1.37.1-eks-123"}}' ;;
            get) echo "$NODES" ;;
          esac
        }'''
        for command, expected in [(mock, 'server_version=1.37\nnode_arch=amd64+arm64\n'),
                                  ('kubectl() { return 1; }', 'server_version=\nnode_arch=\n')]:
            with tempfile.TemporaryDirectory() as tmp:
                output = Path(tmp) / 'outputs'
                env = dict(os.environ, GITHUB_OUTPUT=str(output), NODES=json.dumps({'items': nodes}))
                subprocess.run(['bash', '-eo', 'pipefail', '-c', command + '\n' + script], env=env, check=True)
                self.assertEqual(output.read_text(), expected)

    def test_feishu_titles(self):
        workflow = ROOT / 'workflows/kubeblocks-test-k8s.yml'
        jobs = json.loads(subprocess.check_output(['yq', '-o=json', '.jobs', str(workflow)]))
        for report, mode, previous, service, expected in [
            ('report', 'terraform', '', '', '[v1] KubeBlocks Test on eks:1.37:amd64'),
            ('report', 'existing', 'v0', '', '[v0 → v1] KubeBlocks Test on cluster-2:1.36:arm64'),
            ('report', 'terraform', '', 'true', '[v1] KubeBlocks Service Version Test on eks:1.37:amd64'),
            ('service-report', 'existing', '', 'true', '[v1] KubeBlocks Service Version Test on cluster-2:1.36:arm64'),
            ('report', 'existing', '', '', '[v1] KubeBlocks Test on cluster-2:unknown:unknown'),
        ]:
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as tmp:
                self.assertIn('preflight', jobs[report]['needs'])
                step = next(s for s in jobs[report]['steps'] if s.get('id') == 'title')
                output = Path(tmp) / 'env'
                env = dict(os.environ, GITHUB_ENV=str(output), KB_VERSION='v1', KB_PRE_VERSION=previous,
                           CLUSTER_MODE=mode, CLOUD_PROVIDER='eks', CLUSTER_VERSION='1.37', INSTANCE_TYPE='amd64',
                           EXISTING_CLUSTER_ID='cluster-2', SERVICE_TITLE=service,
                           SERVER_VERSION='1.36' if 'unknown' not in expected else '',
                           NODE_ARCH='arm64' if 'unknown' not in expected else '')
                subprocess.run(['bash', '-e', '-c', step['run']], env=env, check=True)
                self.assertRegex(output.read_text().strip(), '^TITLE=' + re.escape(expected) +
                                 r' \[\d{4}-\d\d-\d\d-\d\d:\d\d:\d\d\]$')

    def test_service_workflow_order(self):
        workflow = ROOT / 'workflows/kubeblocks-test-k8s.yml'
        jobs = json.loads(subprocess.check_output(['yq', '-o=json', '.jobs', str(workflow)]))
        self.assertIn('engines', jobs['report']['needs'])
        self.assertIn('report', jobs['service']['needs'])
        self.assertIn('service', jobs['service-report']['needs'])
        self.assertIn('service-report', jobs['finish']['needs'])
        self.assertIn('needs.prepare.outputs.service_matrix', jobs['service']['strategy']['matrix']['test'])
        self.assertIn('needs.eligible.outputs.execution', jobs['engines']['strategy']['matrix']['engine'])
        title = jobs['engines']['name']
        self.assertEqual(title, jobs['engines']['with']['test-type-name'])
        self.assertIn("matrix.test.name ||", title)
        self.assertIn("fromJSON(needs.prepare.outputs.engine_names || '[]')[matrix.engine]", title)
        self.assertIn("[fromJSON(needs.prepare.outputs.engine_ids || '[]')[matrix.engine]]", title)
        fallback = json.loads(re.search(r"fromJSON\('(.+?)'\)\[fromJSON", title)[1])
        for engine in self.config['engines']:
            if engine['enabled']:
                self.assertEqual(fallback[int(engine['id'])], engine['variants'][0]['name'])
        self.assertEqual(jobs['engines']['strategy']['matrix']['test'],
                         [{'attempt': '${{ needs.eligible.outputs.attempt }}'}])
        self.assertIn('matrix.engine)', jobs['engines']['with']['case-key'])
        self.assertEqual(jobs['engines']['with'], jobs['service']['with'])
        for token in ("inputs.cluster-mode == 'existing'", "needs.engines.result == 'failure'",
                      "needs.target.outputs.test-result == '[PASSED]'", '!cancelled()', '!inputs.dry-run'):
            self.assertIn(token, jobs['service']['if'])

    def test_stage_modes_and_install(self):
        regular = self.generate('redis', CLUSTER_MODE='terraform')
        self.assertTrue(regular['service'])
        self.assertEqual(regular['execution'], regular['current'])
        self.assertEqual(regular['install'][0]['args'], '--config-s3 true --upgrade true')
        separate = self.generate('redis', CLUSTER_MODE='terraform', TEST_STAGE='service')
        self.assertEqual(separate['execution'], regular['service'])
        self.assertFalse(separate['current'])
        self.assertEqual(separate['install'][0]['args'], '')
        upgrade = self.generate('redis|camellia-redis-proxy', KB_PRE_VERSION='v0.9.1')
        pre, target = upgrade['install']
        self.assertEqual([pre['stage'], target['stage']], ['install-previous', 'upgrade'])
        self.assertEqual(pre['args'], '')
        self.assertEqual(target['args'], '--config-s3 true --upgrade true --keep-resource true')
        self.assertEqual([pre['previous_version'], target['previous_version']], ['', ''])
        self.assertEqual(pre['version'], 'v0.9.1')
        self.assertEqual([x['requires_pre'] for x in upgrade['current']], [True, False])
        self.assertEqual([x['previous_version'] for x in upgrade['current']], ['v0.9.1', ''])
        self.assertEqual(upgrade['pre'][0]['resource_key'], upgrade['current'][0]['resource_key'])
        self.assertEqual(len(upgrade['pre']), 1)

    def test_cloud_and_version(self):
        for cloud in ('aks', 'eks'):
            self.assertFalse(any(self.generate('polardbx', CLOUD_PROVIDER=cloud).values()))
        self.assertFalse(self.generate('kingbase', CLOUD_PROVIDER='aks', KB_VERSION='v0.9.2')['current'])
        self.assertTrue(self.generate('kingbase', CLOUD_PROVIDER='eks', KB_VERSION='v0.9.2')['current'])
        self.assertFalse(self.generate('postgresql-etcd', KB_VERSION='0.9.1')['current'])
        self.assertFalse(self.generate('vastbase', KB_PRE_VERSION='v0.8.0', KB_VERSION='v0.9.1')['pre'])
        plan = self.generate('foundationdb|selectdb', CLOUD_PROVIDER='aks', KB_PRE_VERSION='v0.9.1')
        self.assertTrue(plan['pre'])
        self.assertFalse(plan['current'])
        self.assertTrue(matrix.excluded({'requires-version': 'v1.10.0'}, 'v1.2.0', 'eks'))

    def test_arguments(self):
        for mode in ('existing', 'terraform'):
            row = self.generate('postgresql-etcd', CLUSTER_MODE=mode,
                                ARGS='--test-ops="one two" -lc 1')['execution'][0]
            self.assertEqual(shlex.split(row['test_args']), ['--external-etcd', 'true', '--test-ops', 'one two', '--limit-cpu', '1'])
            self.assertEqual(row['argv'], shlex.split(row['test_args']))
            for args in ['--test-ops https://example.org/hook', '--test-ops password=example',
                         '--type 2', '--service-version=18', '-ee true', '--version 1', '--replicas 3',
                         '--namespace other', '--foo 1', '--test-ops a -ops b', '--limit-cpu', '--limit-cpu=',
                         '--limit-cpu --limit-memory 2', '--test-ops "', '--test-ops ' + 'z'*257]:
                with self.assertRaises(ValueError, msg=args):
                    self.generate('redis', CLUSTER_MODE=mode, ARGS=args)

    def test_invalid_config(self):
        for change in [lambda c: c['engines'].append(c['engines'][1]),
                       lambda c: c['engines'][1]['variants'][0].update(aliases=['Redis 默认']),
                       lambda c: c['service'][0].update(source='bad'),
                       lambda c: c['service'][1].update(variant='18'),
                       lambda c: c['service'][1].update(args='--type 4')]:
            copy_config = copy.deepcopy(self.config)
            change(copy_config)
            with self.assertRaises(ValueError):
                matrix.build(copy_config, {'KB_VERSION': 'v1.0.1'})
        for settings in [dict(CLUSTER_MODE='bad'), dict(TEST_STAGE='service'), dict(TEST_STAGE='bad'),
                         dict(GROUP_PREFIX='g4', EXISTING_CLUSTER_ID='cluster-3'), dict(KB_VERSION='bad'),
                         dict(GROUP_PREFIX='g5'), dict(EXISTING_CLUSTER_ID='cluster-5')]:
            with self.assertRaises(ValueError):
                self.generate('redis', **settings)

    def test_summary_focuses_on_selected_engines(self):
        env = dict(KB_VERSION='v1.0.3-beta.23', TEST_TYPE='mogdb|yashandb', DRY_RUN='true',
                   EXISTING_CLUSTER_ID='cluster-2', KUBEBLOCKS_E2E_TEST_VERSION='v1.1.')
        plan, report = matrix.build(self.config, env)
        visible, folded = report.split('<details>')
        self.assertIn('`cluster-2` · `Dry Run`', visible)
        self.assertIn('|v1.0.3-beta.23|-|43, 47|', visible)
        self.assertIn('Selected Cases (3)', visible)
        self.assertIn('Skipped Cases for Selected Engines (2)', visible)
        self.assertIn('|install-kubeblocks|0|install|--config-s3 true --upgrade true|', visible)
        for case in plan['execution']:
            name, number = case['name'], case['id']
            self.assertEqual(visible.count(f'|{name}|{number}|current|'), 1)
            self.assertIn(f'|{name}-pre|{number}|pre|no previous version|', visible)
            self.assertIn(case['case_key'], folded)
        self.assertNotIn('postgresql', visible)
        self.assertIn('single-service-postgresql-18|upgrade, alpha or version prefix exclusion', folded)
        self.assertTrue(folded.endswith('\n\n</details>\n'))

    def test_summary_respects_variant_and_upgrade_order(self):
        _, report = matrix.build(self.config, dict(KB_VERSION='v1.0.2', KB_PRE_VERSION='v1.0.1',
                                                   TEST_TYPE='postgresql-etcd'))
        visible, folded = report.split('<details>')
        self.assertNotIn('Dry Run', visible)
        self.assertNotIn('Skipped Cases', visible)
        self.assertNotIn('postgresql-18', visible)
        self.assertIn('postgresql-18', folded)
        stages = ['install-previous', 'pre', 'upgrade', 'current']
        positions = [visible.index(f'|{stage}|') for stage in stages]
        self.assertEqual(positions, sorted(positions))

    def test_dry_run_and_empty_summary(self):
        for mode, stage, selection, dry in [('terraform', 'service', 'kafka', 'true'),
                                             ('terraform', 'service', 'etcd', 'false'),
                                             ('terraform', 'all', 'polardbx', 'false'),
                                             ('existing', 'all', 'polardbx', 'false')]:
            with tempfile.TemporaryDirectory() as cwd:
                report = Path(cwd, 'summary')
                env = dict(PATH=os.environ['PATH'], GITHUB_STEP_SUMMARY=str(report), DRY_RUN=dry,
                           TEST_STAGE=stage, CLUSTER_MODE=mode, KB_VERSION='v1.0.2', TEST_TYPE=selection,
                           KUBEBLOCKS_E2E_TEST_SKIP='etcd' if selection == 'etcd' else '')
                subprocess.run(['bash', str(ROOT / 'utils/kubeblocks-test-matrix.sh')], cwd=cwd, check=True, env=env)
                self.assertIn('execution: 2' if dry == 'true' else 'Empty plan', report.read_text())

    def test_preview_cli(self):
        for mode in ('existing', 'terraform'):
            for selector, args, valid in [('redis', '--test-ops PRIVATE', True), ('redis', '--type PRIVATE', False),
                                           ('bad', '', False), ('polardbx', '', True)]:
                with tempfile.TemporaryDirectory() as cwd:
                    report = Path(cwd, 'summary')
                    env = dict(PATH=os.environ['PATH'], GITHUB_STEP_SUMMARY=str(report), CONFIG_REF='ref-test',
                               TEST_STAGE='preview', CLUSTER_MODE=mode, KB_VERSION='v1.0.2', TEST_TYPE=selector, ARGS=args)
                    result = subprocess.run(['bash', str(ROOT / 'utils/kubeblocks-test-matrix.sh')], cwd=cwd,
                                            capture_output=True, text=True, env=env)
                    self.assertEqual(result.returncode == 0, valid, result.stderr)
                    summary = report.read_text()
                    self.assertNotIn('PRIVATE', summary + result.stdout + result.stderr)
                    if valid:
                        plan = json.loads(Path(cwd, 'plan.json').read_text())
                        self.assertEqual(plan, self.generate(selector, CLUSTER_MODE=mode, CLOUD_PROVIDER='eks', ARGS=args))
                        for part in ('ref-test', 'Pending runtime', 'single-current-redis-default', 'Reason'):
                            self.assertIn(part, summary)
                        if selector == 'polardbx':
                            self.assertIn('Empty plan', summary)
                    else:
                        self.assertFalse(Path(cwd, 'plan.json').exists())


if __name__ == '__main__':
    unittest.main()
