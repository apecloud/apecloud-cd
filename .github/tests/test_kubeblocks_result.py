import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'utils'))
from kubeblocks_report import public_summary


def load(name):
    path = Path(__file__).resolve().parents[1] / 'utils' / (name + '.py')
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


merge = load('kubeblocks-test-result')
sender = load('send_mesage')
BASE = 'https://github.com/apecloud/kubeblocks/actions/runs/123/job/'


def case(name, stage='current', category='community', group='g1'):
    return dict(case_key=f'{group}-{stage}-{name}', name=name, stage=stage, category=category,
                resource_key=name, requires_pre=stage == 'current')


def job(item, number, conclusion='success', **extra):
    group = item['case_key'].split('-', 1)[0]
    prefix = '' if group == 'single' else group + ' '
    stage = {'pre': 'pre', 'service': 'service'}.get(item['stage'], 'test')
    return dict(name=f'group / nested / {prefix}{stage} {item["name"]}',
                id=number, html_url=BASE + str(number), conclusion=conclusion, **extra)


def response(jobs, total=None):
    r = Mock()
    r.json.return_value = {'jobs': jobs, 'total_count': len(jobs) if total is None else total}
    return r


class ResultTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(tmp.name)
        env = patch.dict(os.environ, GITHUB_REPOSITORY='apecloud/kubeblocks', GITHUB_RUN_ID='123',
                         GITHUB_RUN_ATTEMPT='1', GITHUB_OUTPUT='outputs', GH_TOKEN='dummy',
                         GITHUB_API_URL='https://api.github.com', GITHUB_SERVER_URL='https://github.com')
        env.start()
        self.addCleanup(env.stop)
        for name in ('requests.get', 'time.sleep', 'requests.post'):
            mock = patch(name)
            setattr(self, name.split('.')[-1], mock.start())
            self.addCleanup(mock.stop)
        self.get.return_value = response([])
        self.plan = dict(install=[], pre=[], current=[], service=[], execution=[])

    def artifact(self, item, attempt=1, status='[PASSED]', suffix='', **kwargs):
        path = Path('results') / str(attempt) / (item['case_key'] + suffix) / 'result.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(dict(case_key=item['case_key'], run_attempt=str(attempt),
                                        result=status, **kwargs)))

    def collect(self, failed=False, link_failed=False):
        Path('plan.json').write_text(json.dumps(self.plan))
        merge.merge(Path('plan.json'), Path('results'))
        self.assertEqual(Path('outputs').read_text(), f'failed={failed}\nlink_failed={link_failed}\n'.lower())
        return Path('community.txt').read_text(), Path('enterprise.txt').read_text()

    def test_empty(self):
        self.assertEqual(self.collect(), ('', ''))
        self.get.assert_not_called()

    def test_order_categories_and_pagination(self):
        old = case('install-kubeblocks', 'install-previous')
        up = case('upgrade-kubeblocks', 'upgrade')
        pre = case('redis-pre', 'pre')
        pre['resource_key'] = 'redis'
        current = case('redis')
        service = case('redis-7', 'service')
        ent = case('redis-cluster', category='enterprise')
        self.plan.update(install=[old, up], pre=[pre], current=[current, ent], service=[service],
                         execution=[current, ent, service])
        items = [old, up, pre, current, ent, service]
        for item in items:
            self.artifact(item)
        wrong = job(current, 888)
        wrong['name'] += ' / caller'
        jobs = [job(item, i + 1) for i, item in enumerate(items)]
        self.get.side_effect = [response([wrong, job(case('redis', group='g2'), 999)] * 50, 106),
                                response(jobs, 106)]
        community, enterprise = self.collect()
        self.assertEqual([r.split('|')[0] for r in community.split('##')],
                         ['install-kubeblocks', 'upgrade-kubeblocks', 'redis-pre', 'redis', 'redis-7'])
        self.assertEqual([r.split('|')[0] for r in enterprise.split('##')],
                         ['install-kubeblocks', 'upgrade-kubeblocks', 'redis-cluster'])
        self.assertIn(BASE + '4##', community)
        self.assertTrue(enterprise.endswith(BASE + '5'))
        self.assertEqual(self.get.call_args.kwargs['params'], {'page': 2, 'per_page': 100})
        self.assertEqual(self.get.call_args.args[0], 'https://api.github.com/repos/apecloud/kubeblocks/actions/runs/123/attempts/1/jobs')

    def test_plan_indices_survive_blocked_cases_and_reruns(self):
        a, b = self.plan['execution'] = [case('one'), case('two')]
        self.plan['blocked'] = [a['case_key']]
        self.plan['indexed_group'] = 'g1'
        os.environ['GITHUB_RUN_ATTEMPT'] = '2'
        self.artifact(b, attempt=1)
        self.get.side_effect = [response([job(case('two', group='g2'), 99)]),
                                response([job(case('engine-1'), 42)])]
        community, _ = self.collect(failed=True)
        self.assertIn('two|[PASSED]', community)
        self.assertTrue(community.endswith(BASE + '42'))

    def test_cancelled_single_job_does_not_inherit_pass(self):
        os.environ['GITHUB_RUN_ATTEMPT'] = '2'
        item = case('redis', group='single')
        self.plan.update(indexed_group='single', execution=[item])
        self.artifact(item)
        self.get.return_value = response([
            job(case('redis'), 1), job(case('redis', 'service', group='single'), 2),
            dict(name='redis / test redis', id=3, html_url=BASE + '3', conclusion='cancelled')])
        text, _ = self.collect(failed=True)
        self.assertIn('缺失结果 cancelled', text)
        self.assertTrue(text.endswith(BASE + '3'))
        self.assertEqual(self.get.call_count, 1)

    def test_legacy_index_and_new_name_in_partial_rerun(self):
        os.environ['GITHUB_RUN_ATTEMPT'] = '2'
        a, b = self.plan['execution'] = [case('one'), case('two')]
        self.plan['indexed_group'] = 'g1'
        self.artifact(a)
        self.artifact(b, 2)
        old = job(a, 1)
        old['name'] = 'one / test one [kb:g1-execution-0]'
        self.get.side_effect = [response([job(b, 2)]), response([old])]
        rows = self.collect()[0].split('##')
        self.assertTrue(rows[0].endswith(BASE + '1'))
        self.assertTrue(rows[1].endswith(BASE + '2'))

    def test_ambiguous_display_name_rejected(self):
        self.plan['execution'] = [case('one'), dict(case('two'), name='one')]
        with self.assertRaisesRegex(ValueError, 'ambiguous job name'):
            self.collect()

    def test_pagination_by_link(self):
        item = case('redis')
        self.plan['execution'] = [item]
        self.artifact(item)
        pages = [response([]), response([]), response([job(item, 10)])]
        for n, page in enumerate(pages[:-1], 2):
            page.links = {'next': {'url': f'https://api.github.com/jobs?page={n}&per_page=100'}}
        self.get.side_effect = pages
        self.assertTrue(self.collect()[0].endswith(BASE + '10'))
        self.assertEqual(self.get.call_args.kwargs['params']['page'], 3)

    def test_report(self):
        raw = ('-- Test Result--\n[PASSED] | [Create] | [ClusterVersion=v2;ServiceVersion=8.0;Topology=cluster]\n'
               '[SKIPPED] | [Scale]\n[FAILED] | [Backup] | [BackupMethod=snapshot]\n[FAILED] | [Restore]')
        for data in (raw, raw.replace(' ', '#').replace('\n', '##')):
            self.assertEqual(merge.report_fields(data), ['8.0', 'cluster', '1', '2', '1', '[Backup]snapshot'])

    def test_mixed_artifacts_preserve_notification_fields(self):
        raw = ('[PASSED] | [Create] | [ServiceVersion=8.0;Topology=cluster]\n'
               '[FAILED] | [Backup] | [BackupMethod=snapshot]\n[SKIPPED] | [Scale]')
        a, b, c = self.plan['execution'] = [case('old'), case('new'), case('bad')]
        self.artifact(a, report=raw)
        self.artifact(b, summary=public_summary(raw))
        self.artifact(c, summary={'failed': '0'})
        self.get.return_value = response([job(a, 1), job(b, 2), job(c, 3)])
        rows = self.collect(failed=True)[0].split('##')
        for row in rows[:2]:
            self.assertIn('|[FAILED]|8.0|cluster|1|1|1|[Backup]snapshot|', row)
        self.assertIn('无效结果', rows[2])

    def test_partial_rerun_and_notification_only(self):
        os.environ['GITHUB_RUN_ATTEMPT'] = '3'
        a, b, c = self.plan['execution'] = [case('one'), case('two'), case('three')]
        for item in (a, b, c):
            self.artifact(item, status='[FAILED]' if item is b else '[PASSED]')
        self.artifact(b, 2)
        self.get.side_effect = [response([]), response([job(a, 11, 'skipped'), job(b, 22), job(c, 33, 'timed_out')]),
                                response([job(a, 1), job(b, 2), job(c, 3)])]
        rows = self.collect(failed=True)[0].split('##')
        self.assertTrue(rows[0].endswith(BASE + '1'))
        self.assertIn('[PASSED]', rows[1])
        self.assertTrue(rows[1].endswith(BASE + '22'))
        self.assertIn('缺失结果 timed_out', rows[2])
        self.assertTrue(rows[2].endswith(BASE + '33'))

    def test_failed_preflight_links_to_its_group_and_blocks_install(self):
        os.environ['FAILED_PREFLIGHT_KEY'] = 'single-preflight'
        install = case('install-kubeblocks', 'install')
        self.plan.update(install=[install], execution=[case('mogdb'), case('yashandb')])
        self.get.return_value = response([
            dict(name=f'caller / {title}', id=n, html_url=BASE + str(n), conclusion='failure')
            for n, title in enumerate(('g1 preflight', 'preflight'), 1)])
        text, _ = self.collect(failed=True)
        self.assertIn('install-kubeblocks|[BLOCKED]', text)
        self.assertEqual(text.count('前置阻断'), 3)
        self.assertNotIn('缺失结果', text)
        self.post.return_value.json.return_value = {'code': 0}
        self.post.return_value.status_code = 200
        sender.send_kbcli_file('url', 'community.txt', 'preflight')
        card = json.loads(json.loads(self.post.call_args.kwargs['data'])['card'])
        self.assertEqual(card['elements'][1]['columns'][0]['elements'][0]['content'],
                         f"<a href='{BASE}2'>preflight</a>")

    def test_blocked_and_never_started(self):
        pre = case('a', 'pre')
        a, b, c = [case(name) for name in 'abc']
        c['requires_pre'] = False
        self.plan.update(pre=[pre], execution=[a, b, c], blocked=[b['case_key']])
        self.artifact(pre, status='[FAILED]')
        self.get.return_value = response([job(pre, 1, 'failure'), job(a, 2, 'skipped'), job(c, 3, 'skipped')])
        text, _ = self.collect(failed=True)
        self.assertEqual(text.count('前置阻断'), 2)
        self.assertEqual(text.count(BASE), 1)
        self.assertIn('未启动', text)

    def test_duplicate_result_and_duplicate_jobs(self):
        a, b = self.plan['execution'] = [case('a'), case('b')]
        self.artifact(a)
        self.artifact(a, suffix='copy')
        self.artifact(b)
        self.get.return_value = response([job(a, 1), job(b, 2), job(b, 3)])
        text, _ = self.collect(failed=True, link_failed=True)
        self.assertIn('重复结果', text)
        self.assertIn('b|[PASSED]', text)
        self.assertIn('日志链接异常', text)
        self.assertEqual(text.count(BASE), 1)

    def test_retry_eventual_consistency(self):
        item = case('a')
        self.plan['execution'] = [item]
        self.artifact(item)
        self.get.side_effect = [merge.requests.Timeout(), response([]), response([job(item, 10)])]
        text, _ = self.collect()
        self.assertTrue(text.endswith(BASE + '10'))
        self.assertEqual(self.sleep.call_count, 2)

    def test_api_failure_keeps_status(self):
        self.get.side_effect = merge.requests.HTTPError('denied')
        item = case('a')
        self.plan['execution'] = [item]
        self.artifact(item)
        text, _ = self.collect(link_failed=True)
        self.assertIn('a|[PASSED]', text)
        self.assertIn('日志链接异常', text)
        self.assertNotIn('https:', text)
        self.assertEqual(self.get.call_count, 3)
        self.post.return_value = Mock(status_code=200, text='ok')
        self.post.return_value.json.return_value = {'code': 0}
        sender.send_kbcli_file('url', 'community.txt', 'broken')
        card = json.loads(json.loads(self.post.call_args.kwargs['data'])['card'])
        self.assertEqual(card['elements'][1]['columns'][0]['elements'][0]['content'],
                         f"<a href='{BASE.removesuffix('/job/')}'>a（日志链接异常）</a>")

    def test_run_fallback_preserves_job_links_and_blocked_rows(self):
        data = f'one|[FAILED]||||||failure|{BASE}7##two|[FAILED]||||||未启动|##three|[BLOCKED]||||||前置阻断|'
        self.post.return_value.status_code = 200
        self.post.return_value.json.return_value = {'code': 0}
        with patch.object(sender, 'FEISHU_TARGET_BYTES', 1):
            sender.send_kbcli_message('url', data, 'matrix', matrix=True)
        cards = [json.loads(json.loads(c.kwargs['data'])['card']) for c in self.post.call_args_list]
        run = BASE.removesuffix('/job/')
        for card in cards:
            self.assertEqual(card['elements'][0]['columns'][0]['elements'][0]['content'], '**Type**')
        labels = [c['elements'][1]['columns'][0]['elements'][0]['content'] for c in cards]
        self.assertEqual(labels, [f"<a href='{BASE}7'>one</a>", f"<a href='{run}'>two</a>", 'three'])
        with patch.dict(os.environ, GITHUB_RUN_ID=''):
            sender.send_kbcli_message('url', 'a|[FAILED]||||||日志链接异常|', 'matrix', matrix=True)
        card = json.loads(json.loads(self.post.call_args.kwargs['data'])['card'])
        self.assertNotIn('href=', str(card))
        self.assertIn('a（日志链接异常）', str(card))

    def test_unconfirmed_attempt_never_reuses_old_success(self):
        os.environ['GITHUB_RUN_ATTEMPT'] = '2'
        item = case('redis')
        self.plan['execution'] = [item]
        self.artifact(item)
        self.get.side_effect = merge.requests.Timeout()
        text, _ = self.collect(failed=True, link_failed=True)
        self.assertTrue(text.startswith('redis|[FAILED]|'))
        self.assertIn('轮次未确认', text)
        self.assertNotIn(BASE, text)

    def test_missing_job_and_artifact_is_not_skipped(self):
        self.plan['execution'] = [case('redis')]
        text, _ = self.collect(failed=True, link_failed=True)
        self.assertIn('缺失结果', text)
        self.assertIn('日志链接异常', text)
        self.assertEqual(self.get.call_count, 3)

    def test_archive_failure_and_wrong_link(self):
        item = case('a')
        self.plan['execution'] = [item]
        self.artifact(item, archive_status='failed')
        wrong = job(item, 2)
        wrong['html_url'] = BASE + '3'
        self.get.return_value = response([wrong])
        text, _ = self.collect(failed=True, link_failed=True)
        self.assertIn('a|[PASSED]', text)
        self.assertIn('归档失败', text)
        self.assertNotIn(BASE, text)

    def test_sender_legacy_and_plaintext(self):
        sender.send_kbcli_message('url', f'z|[FAILED]|##a|[PASSED]|{BASE}1', 'old')
        card = json.loads(json.loads(self.post.call_args.kwargs['data'])['card'])
        labels = [row['columns'][0]['elements'][0]['content'] for row in card['elements'][1:]]
        self.assertEqual(labels, [f"<a href='{BASE}1'>a</a>", 'z'])

    def test_file_sender_skip_empty_paginate_and_fail(self):
        file = Path('community.txt')
        file.write_text('')
        sender.send_kbcli_file('url', file, 'empty')
        self.post.assert_not_called()
        file.write_text('z|[BLOCKED]||||||前置阻断|##a|[PASSED]|1|cluster|1|0|0||' + BASE + '1')
        self.post.return_value = Mock(status_code=200, text='ok')
        self.post.return_value.json.return_value = {'code': 0}
        with patch.object(sender, 'FEISHU_TARGET_BYTES', 1):
            sender.send_kbcli_file('url', file, 'matrix')
        cards = [json.loads(json.loads(c.kwargs['data'])['card']) for c in self.post.call_args_list]
        self.assertEqual(len(cards), 2)
        self.assertEqual(cards[0]['elements'][1]['columns'][0]['elements'][0]['content'], 'z')
        self.assertIn('1 | 0 | 0', str(cards[1]))
        self.post.return_value.json.return_value = {'code': 99, 'msg': 'failed'}
        with self.assertRaises(RuntimeError):
            sender.send_kbcli_file('url', file, 'error')


if __name__ == '__main__':
    unittest.main()
