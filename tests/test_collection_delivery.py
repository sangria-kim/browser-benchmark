"""Exercise delivery checks against local Git and HTML only."""
from argparse import Namespace
from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import json
import sys
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import test_collection_windows as windows
from pipeline import browser_status, classification_progress, daily_status, run_daily
from scripts import check_collection_delivery as delivery

DAY = '2026-12-23'
DAILY = f'data/daily-status/{DAY}.json'
REPORT = delivery.REPORT
HEADER = '| 날짜 | Chrome | Edge | Firefox | Brave |'
ROW = '| 2026-12-23 | 수집 완료 | 수집 실패 | 수집 실패 | - |'
LINE = '- 2026-12-23 일일 조사. Chrome 수집 완료, Edge·Firefox 수집 실패.'
FEATURE = dict(feature_id='one', browser='brave', source_item_ids=['item'],
               source_revision_ids={'item': ['rev']})
SOURCE = 'data/source-items/brave/brave.json'


def report(row=ROW, *entries, history=LINE):
    return '\n'.join((HEADER, row, '2026-12-23 최신 요약', '## 조사별 확인 기록', history, *entries))


class Repository(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.git('init', '--quiet')
        self.git('config', 'user.email', 'test@example.invalid')
        self.git('config', 'user.name', 'Local test')
        self.write(REPORT, report())
        self.write(browser_status.CATALOG, [FEATURE])
        self.write(SOURCE, [dict(source_item_id='item', browser='brave', source_id='brave',
                                 item_key='test', revisions=[dict(revision_id='rev')])])
        self.base = self.commit()

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.root, text=True).strip()

    def write(self, rel, value):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value if isinstance(value, str) else json.dumps(value), encoding='utf-8')

    def commit(self):
        self.git('add', '-A')
        self.git('commit', '--quiet', '-m', 'fixture')
        return self.git('rev-parse', 'HEAD')


class PullRequest(Repository):
    def check(self):
        return delivery.check_pr(self.root, self.base, self.commit())

    def test_manual_brave_and_retry(self):
        self.write(browser_status.CATALOG, [FEATURE, dict(FEATURE, feature_id='two')])
        updated = ROW.replace('실패', '완료').replace(' - ', ' 수집 완료 ')
        self.write(REPORT, report(updated, '- 2026-12-23 일일 재시도. Edge·Firefox 수집 완료.',
                                  '- 2026-12-23 Brave 수동 조사. Brave 수집 완료.').replace('최신 요약', '완료'))
        self.assertIn('Collection PR checked', self.check())

    def test_ui_only_then_mixed(self):
        self.write('dashboard/daily/app.js', 'ui')
        self.assertIn('No collection', self.check())
        self.write(DAILY, {})
        with self.assertRaisesRegex(ValueError, 'app.js'):
            self.check()

    def test_stale_head_despite_merge_checkout(self):
        self.write('dashboard/new', 'new')
        self.base = self.commit()
        self.git('checkout', '--quiet', '--detach', 'HEAD^')
        self.write('data/weekly-status/2026-12-20T010000.000000Z.json', {})
        head = self.commit()
        self.git('merge', '--quiet', '--no-edit', self.base)
        with self.assertRaisesRegex(ValueError, 'does not include base'):
            delivery.check_pr(self.root, self.base, head)
        with self.assertRaises(subprocess.CalledProcessError):
            delivery.check_pr(self.root, 'missing-ref', head)

    def test_moved_file(self):
        (self.root / SOURCE).rename(self.root / SOURCE.replace('brave.json', 'other.json'))
        with self.assertRaisesRegex(ValueError, 'deletion'):
            self.check()

    def test_symlink_and_permission_change(self):
        (self.root / DAILY).parent.mkdir(parents=True)
        (self.root / DAILY).symlink_to('target')
        with self.assertRaisesRegex(ValueError, 'link'):
            self.check()
        (self.root / DAILY).unlink()
        (self.root / REPORT).chmod(0o755)
        with self.assertRaisesRegex(ValueError, 'mode change'):
            self.check()

    def test_report_history(self):
        for text in (report(history=''), report('')):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, 'removed date or result'):
                self.write(REPORT, text)
                self.check()

    def test_past_completion_cannot_change_without_matching_investigation(self):
        changed = ROW.replace('완료', '실패')
        for entry in ('', '- 2026-12-24 일일. Chrome 수집 실패.',
                      '- 2026-12-23 주간. Chrome 미시도, Edge 수집 실패.',
                      '- 2026-12-23 요청 조사. Chrome 수집 완료.',
                      '- 2026-12-23 부분 검증. Chrome 수집 실패 아님.'):
            with self.subTest(entry=entry), self.assertRaisesRegex(ValueError, '2026-12-23 Chrome'):
                delivery.check_report(report(), report(changed, entry))
        self.write(REPORT, report(changed))
        with self.assertRaisesRegex(ValueError, '2026-12-23 Chrome'):
            self.check()

    def test_preserve_attempted_cells_and_allow_retries(self):
        changed = '| 2026-12-23 | 수집 실패 | 수집 완료 | 수집 완료 | - |'
        delivery.check_report(report(), report(changed, '- 2026-12-23 일일 재시도. Edge·Firefox 수집 완료.',
                                               '- 2026-12-23 주간. Chrome 수집 실패.'))
        for row in (ROW.replace('수집 완료', '-'), ROW.replace('수집 실패', '-'),
                    ROW.replace('수집 실패', '무효'), '| 2026-12-23 | 수집 완료 |'):
            with self.subTest(row=row), self.assertRaisesRegex(ValueError, 'column'):
                delivery.check_report(report(), report(row, '- 2026-12-23 주간. 전체 미시도.'))

    def test_only_named_browsers_can_change_including_unattempted_cells(self):
        edge = ROW.replace('실패', '완료', 1)
        retry = '- 2026-12-23 일일 재시도. Edge 수집 완료.'
        delivery.check_report(report(), report(edge, retry))
        for row in (edge.replace('실패', '완료'), edge.replace(' - ', ' 수집 실패 ')):
            with self.subTest(row=row), self.assertRaisesRegex(ValueError, 'new matching result'):
                delivery.check_report(report(), report(row, retry))
        new_day = '| 2026-12-24 | - | - | - | 수집 완료 |'
        with self.assertRaisesRegex(ValueError, '2026-12-24 Brave'):
            delivery.check_report(report(), report(ROW + '\n' + new_day, retry))
        delivery.check_report(report(), report(ROW + '\n' + new_day, '- 2026-12-24 수동. Brave 수집 완료.'))

    def test_duplicate_rows_and_reused_results_do_not_justify_edits(self):
        with self.assertRaisesRegex(ValueError, 'duplicate date'):
            delivery.check_report(report(), report(ROW + '\n' + ROW))
        with self.assertRaisesRegex(ValueError, 'duplicate date'):
            delivery.check_report(report(), report() + '\n' + ROW)
        with self.assertRaisesRegex(ValueError, 'ambiguous result'):
            delivery.check_report(report(), report(ROW.replace('완료', '실패'),
                                                    '- 2026-12-23 주간. Chrome 수집 완료, Chrome 수집 실패.'))
        old = '- 2026-12-23 주간. Chrome 수집 실패.'
        before = report(history=old + '\n' + LINE)
        for copy in (old, old.replace('주간.', '주간.  ')):
            with self.subTest(copy=copy), self.assertRaisesRegex(ValueError, 'duplicate result'):
                delivery.check_report(before, before.replace('수집 완료', '수집 실패', 1) + '\n' + copy)

    def test_nested_output_paths(self):
        for rel in ('data/source-items/brave/data/source-items/brave/notes.json',
                    'data/catalog/features/_backup/data/catalog/features/temp.json'):
            with self.subTest(rel=rel), self.assertRaisesRegex(ValueError, 'unexpected path'):
                self.write(rel, 'not JSON')
                self.check()
            (self.root / rel).unlink()

    def test_evidence_history(self):
        for rows in ([], [dict(FEATURE, source_item_ids=[])], [dict(FEATURE, source_revision_ids={})]):
            with self.subTest(rows=rows), self.assertRaisesRegex(ValueError, 'one'):
                self.write(browser_status.CATALOG, rows)
                self.check()
        self.write(browser_status.CATALOG, [FEATURE])
        self.write(SOURCE, [])
        with self.assertRaisesRegex(ValueError, 'item'):
            self.check()

    def test_invalid_receipt_and_hidden_payload(self):
        for rel in ('data/browser-status/daily/bad.json', 'data/source-items/brave/notes.txt'):
            with self.subTest(rel=rel), self.assertRaisesRegex(ValueError, 'unexpected path'):
                self.write(rel, {})
                self.check()
                (self.root / rel).unlink()


class ScheduledRecord(unittest.TestCase):
    def setUp(self):
        self.data = windows.WindowTests()
        self.data.setUp()
        self.addCleanup(self.data.doCleanups)
        self.data.configure_small_registry()
        self.repo = self.data.repo.resolve()
        self.path = self.repo / REPORT
        self.path.parent.mkdir()
        self.path.write_text('| 날짜 | Chrome | Edge | Firefox | Safari | Whale | Brave | Vivaldi | Opera |\n'
                             '| --- | --- | --- | --- | --- | --- | --- | --- | --- |\n\n'
                             '## 조사별 확인 기록\n', encoding='utf-8')
        self.base = run_daily.commit_candidate(self.repo)

    def record(self, run, when):
        argv = ['check_collection_delivery.py', 'record', '--run-dir', str(self.data.folder / 'runs' / run),
                '--finished-at', when]
        with patch.object(sys, 'argv', argv), patch.object(Path, 'cwd', return_value=self.repo), redirect_stdout(StringIO()):
            delivery.main()
        return self.path.read_text(encoding='utf-8')

    def test_partial_collection_commit_then_limited_retry(self):
        d = self.data
        edge = d.sources['edge-beta']['url']
        good = d.payloads[edge]
        d.payloads[edge] = TimeoutError('private error')
        d.cli('first', cutoff=windows.STATUS_CUTOFF, extra=['--daily-status'], expected=2)
        for name in ('firefox', 'safari', 'whale', 'chrome'):
            d.publish_browser('first', name, d.browser_choices('first', name, select=False))
        self.assertNotIn('2026-11-24', self.path.read_text())
        first = self.record('first', '2026-11-24T01:00:00Z')
        self.assertIn('| 2026-11-24 | 수집 완료 | 수집 실패 | 수집 완료 | 수집 완료 | 수집 완료 | - | - | - |', first)
        self.assertIn('Edge 출처 미완료', first)
        self.assertIn('Firefox 기능 변경 0건', first)
        self.assertNotIn(str(d.folder), first)
        self.assertNotIn('private error', first)
        self.assertEqual(first, self.record('first', '2026-11-24T10:00:00+09:00'))
        partial = run_daily.commit_candidate(self.repo)
        self.assertIn('Collection PR checked', delivery.check_pr(self.repo, self.base, partial))

        d.payloads[edge] = good
        d.cli('retry', ['edge-beta'], cutoff=windows.STATUS_CUTOFF, extra=['--daily-status'])
        d.publish_browser('retry', 'edge', d.browser_choices('retry', 'edge', select=False))
        final = self.path.read_text()
        d.publish_browser('retry', 'edge', d.browser_choices('retry', 'edge', select=False))
        self.assertEqual(final, self.path.read_text())
        self.assertIn('| 2026-11-24 | 수집 완료 | 수집 완료 | 수집 완료 | 수집 완료 | 수집 완료 | - | - | - |', final)
        self.assertIn('Edge 수집 완료', final.splitlines()[-1])
        self.assertNotIn('Chrome', final.splitlines()[-1])
        self.assertEqual(2, final.count('- 2026-11-24 일일'))
        head = run_daily.commit_candidate(self.repo)
        self.assertIn('Collection PR checked', delivery.check_pr(self.repo, partial, head))

    def test_no_report_after_save_and_stale_writer(self):
        d = self.data
        d.cli('one', ['edge-beta', 'firefox-beta'], cutoff=windows.STATUS_CUTOFF, extra=['--daily-status'])
        d.publish_browser('one', 'edge', d.browser_choices('one', 'edge', select=False))
        original = classification_progress.progress
        def concurrent(*args):
            result = original(*args)
            self.path.write_text(self.path.read_text() + 'preserve me\n')
            return result
        with patch.object(classification_progress, 'progress', concurrent), self.assertRaisesRegex(ValueError, 'changed'):
            delivery.record(self.repo, d.folder / 'runs/one', windows.OBSERVED)
        self.assertTrue(self.path.read_text().endswith('preserve me\n'))
        with self.assertRaisesRegex(ValueError, 'missing new investigation'):
            delivery.check_pr(self.repo, self.base, run_daily.commit_candidate(self.repo))

    def test_weekly_partial_and_unpublished_stages(self):
        d = self.data
        d.cli('week', ['brave-blog', 'edge-beta'], cutoff='2026-11-29T10:00:00+09:00', mode='weekly_reconcile')
        d.publish_browser('week', 'brave', d.browser_choices('week', 'brave', select=False))
        self.assertNotIn('2026-11-29', self.path.read_text())
        text = self.record('week', '2026-11-29T11:00:00+09:00')
        self.assertIn('2026-11-29 주간 10:00:00 KST.', text)
        self.assertIn('Brave 수집 완료', text)
        self.assertIn('Edge 후보 판정 대기', text)
        d.publish_browser('week', 'edge', d.browser_choices('week', 'edge', select=False))
        final = self.path.read_text()
        self.assertEqual(2, final.count('- 2026-11-29 주간'))
        self.assertIn('Edge 수집 완료', final.splitlines()[-1])
        self.assertIn('Collection PR checked', delivery.check_pr(self.repo, self.base, run_daily.commit_candidate(self.repo)))

    def test_all_daily_saves_and_retry_after_report_write_error(self):
        d = self.data
        d.cli('day', cutoff=windows.STATUS_CUTOFF, extra=['--daily-status'])
        for browser in ('edge', 'firefox', 'safari', 'whale'):
            d.publish_browser('day', browser, d.browser_choices('day', browser, select=False))
            self.assertNotIn('2026-11-24', self.path.read_text())
        choices = d.browser_choices('day', 'chrome', select=False)

        def interrupted(path, raw):
            if path == self.path:
                raise OSError('report unavailable')
            run_daily.durable(path, raw)

        with patch.object(delivery, 'durable', interrupted), self.assertRaisesRegex(OSError, 'report unavailable'):
            d.publish_browser('day', 'chrome', choices)
        self.assertNotIn('2026-11-24', self.path.read_text())
        self.assertEqual('complete', run_daily.read(self.repo / 'data/daily-status/2026-11-24.json')['status'])
        marker = d.folder / 'runs/day/work' / delivery.COMPLETION
        saved = marker.read_bytes()
        d.publish_browser('day', 'chrome', choices)
        self.assertEqual(saved, marker.read_bytes())
        self.assertEqual(1, self.path.read_text().count('- 2026-11-24 일일'))
        self.assertIn('Collection PR checked', delivery.check_pr(self.repo, self.base, run_daily.commit_candidate(self.repo)))

    def test_published_outcome_in_prior_run_does_not_end_new_run(self):
        d = self.data
        d.cli('first', ['edge-beta'], cutoff=windows.STATUS_CUTOFF, extra=['--daily-status'])
        d.publish_browser('first', 'edge', d.browser_choices('first', 'edge', select=False))
        first = self.path.read_text()
        run_daily.commit_candidate(self.repo)
        d.cli('second', ['edge-beta', 'firefox-beta'], cutoff=windows.STATUS_CUTOFF, extra=['--daily-status'])
        d.publish_browser('second', 'firefox', d.browser_choices('second', 'firefox', select=False))
        self.assertEqual(first, self.path.read_text())
        d.publish_browser('second', 'edge', d.browser_choices('second', 'edge', select=False))
        self.assertEqual(2, self.path.read_text().count('- 2026-11-24 일일'))

    def test_previous_receipt_cannot_complete_new_partial_attempt(self):
        d = self.data
        d.cli('first', ['edge-beta'], cutoff=windows.STATUS_CUTOFF, extra=['--daily-status'])
        d.publish_browser('first', 'edge', d.browser_choices('first', 'edge', select=False))
        run_daily.commit_candidate(self.repo)
        d.cli('second', ['edge-beta', 'firefox-beta'], cutoff=windows.STATUS_CUTOFF, extra=['--daily-status'])
        text = self.record('second', '2026-11-24T10:00:00+09:00')
        self.assertIn('Edge 수집 실패', text.splitlines()[-1])
        self.assertNotIn('Edge 기능 변경', text.splitlines()[-1])
        self.assertIn('Edge 후보 판정 대기', text.splitlines()[-1])

    def test_retry_cannot_clear_unattributed_legacy_failure(self):
        day = '2026-12-20'
        original = ('| 날짜 | Chrome |\n| --- | --- |\n| 2026-12-20 | 수집 실패 |\n'
                    '## 조사별 확인 기록\n- 2026-12-20 일일 07:00 KST. Chrome 후보 판정 대기.\n'
                    '- 2026-12-20 주간 10:00 KST. Chrome Releases 출처 재확인 필요.\n')
        state = dict(sources=['one'], attempted_sources=['one'], source_results={})
        row = dict(sources={'one': 'complete'}, classification_complete=True, published=False)
        progress = dict(mode='weekly_reconcile', cutoff=day + 'T10:00:00+09:00', browsers={'chrome': row})
        first = delivery.instant(day + 'T11:00:00+09:00')
        failed = delivery.updated_report(original, state, progress, None, first)
        self.assertEqual(failed, delivery.updated_report(failed, state, progress, None, first))
        row['published'] = True
        retried = delivery.updated_report(failed, state, progress, None, delivery.instant(day + 'T12:00:00+09:00'))
        self.assertIn('Chrome 수집 완료', retried.splitlines()[-1])
        self.assertEqual('수집 실패', delivery.report_parts(retried)[1][day]['Chrome'])
        delivery.check_report(original, retried)

    def test_missing_tracked_report_is_not_a_minimal_checkout(self):
        d = self.data
        d.cli('one', ['edge-beta'], cutoff=windows.STATUS_CUTOFF, extra=['--daily-status'])
        self.path.unlink()
        with self.assertRaisesRegex(ValueError, 'Missing collection report'):
            d.publish_browser('one', 'edge', d.browser_choices('one', 'edge', select=False))

    def test_no_attempts_and_publication_pending(self):
        state = dict(sources=['edge-beta'], attempted_sources=[], source_results={})
        edge = dict(sources={'edge-beta': 'unattempted'}, published=False, classification_complete=False)
        progress = dict(mode='daily', cutoff=windows.STATUS_CUTOFF, browsers={'edge': edge})
        finished = delivery.instant(windows.OBSERVED)
        text = delivery.updated_report(self.path.read_text(), state, progress, None, finished)
        self.assertIn('전체 미시도', text)
        edge.update(sources={'edge-beta': 'complete'}, classification_complete=True)
        state['attempted_sources'] = ['edge-beta']
        text = delivery.updated_report(self.path.read_text(), state, progress, None, finished)
        self.assertIn('Edge 발행 대기', text)
        edge.update(sources={'edge-beta': 'unknown'})
        with self.assertRaisesRegex(ValueError, 'verify source attempts'):
            delivery.updated_report(self.path.read_text(), state, progress, None, finished)

    def test_other_scope_failure_unknown_attempts_and_missing_zone(self):
        d = self.data
        d.cli('daily', ['edge-beta'], cutoff=windows.STATUS_CUTOFF, extra=['--daily-status'])
        before = self.path.read_text().replace('\n\n', '\n| 2026-11-24 | - | 수집 실패 | - | - | - | - | - | - |\n\n')
        before += '- 2026-11-24 주간 10:00:00 KST. Edge 수집 실패.\n'
        self.path.write_text(before)
        d.publish_browser('daily', 'edge', d.browser_choices('daily', 'edge', select=False))
        text = self.path.read_text()
        self.assertIn('| - | 수집 실패 |', text)
        self.assertIn('Edge 수집 완료', text.splitlines()[-1])
        run = d.folder / 'runs/daily'
        with self.assertRaisesRegex(ValueError, 'timezone'):
            delivery.record(self.repo, run, '2026-11-24T14:00:00')
        state = d.state('daily')
        del state['attempted_sources']
        (run / 'feature-run.json').write_bytes(run_daily.encoded(state))
        with self.assertRaisesRegex(ValueError, 'source attempts'):
            delivery.record(self.repo, run, windows.OBSERVED)
        self.assertEqual(text, self.path.read_text())


def html(page):
    return '<script id="daily-data" type="application/json">' + json.dumps(page) + '</script>'


class Pages(Repository):
    def setUp(self):
        super().setUp()
        scope = dict(mode='daily', cutoff='2026-12-22T22:00:00+00:00', start='2026-11-23T07:00:00+09:00',
                     registry='a' * 64, origin='daily', expected={'chrome': ['c'], 'edge': ['e'], 'safari': ['s']})
        detail = browser_status.initial(scope)
        effect = dict(feature_id='one', source_id='s', item='item', revision='r', snapshot='b' * 64,
                      quote=None, changed=False)
        zero = dict(status='complete', change_count=0, collected_feature_count=0)
        partial = dict(status='incomplete', change_count=None, collected_feature_count=None)
        detail['browsers']['chrome'] = dict(zero, classification='c' * 64, effects=[])
        detail['browsers']['safari']['effects'] = [effect, dict(effect, revision='r2')]
        self.write(browser_status.detail_path('daily', scope['cutoff']), browser_status.seal(detail))
        daily = daily_status.receipt(scope['cutoff'], None, None)[1]
        self.write(DAILY, daily)
        weekly = dict(scope, mode='weekly_reconcile', cutoff='2026-12-23T01:00:00+00:00')
        self.write(browser_status.detail_path(weekly['mode'], weekly['cutoff']),
                   browser_status.seal(browser_status.initial(weekly)))
        sha = self.commit()
        status = dict(daily, has_detail=True, browser_results=dict(chrome=zero, edge=partial, safari=partial))
        card = dict(day=DAY, browser='safari', id=f'daily-{DAY}-one', collection_kind='근거 보강')
        self.page = dict(source=dict(sha=sha), daily_status={DAY: status}, cards=[card], detail_cards=[card])
        self.args = Namespace(base=sha, sha=sha, baseline=self.root / 'build', build=self.root / 'build',
                              html=self.root / 'response', date=[DAY], weekly_date=[DAY])
        self.write('build', html(self.page))

    def test_local_zero_incomplete_and_enrichment(self):
        self.write('response', html(self.page))
        with redirect_stdout(StringIO()) as output, patch.object(delivery, 'HTTPSConnection') as network:
            self.assertIn('Local comparison passed', delivery.check_pages(self.root, self.args))
        network.assert_not_called()
        self.assertIn('actual chrome complete 0 0 cards 0', output.getvalue())
        self.assertIn('actual safari incomplete None None cards 1 기능 변경 0 근거 보강 1', output.getvalue())
        self.assertIn('weekly edge incomplete', output.getvalue())

    def test_live_checks_all_receipts_and_distinguishes_missing_details(self):
        rel, old = daily_status.receipt('2026-12-22T07:00:00+09:00', 0, 0)
        self.write(rel, old)
        sha = self.commit()
        self.page['source']['sha'] = sha
        self.page['daily_status'][old['date']] = dict(old, has_detail=False)
        with patch.object(delivery, 'HTTPSConnection') as client, redirect_stdout(StringIO()) as output:
            connection = client.return_value
            response = connection.getresponse.return_value.__enter__.return_value
            response.status = 200
            from scripts.decision_topics import example_html
            response.read.side_effect = [html(self.page).encode(), example_html().encode()]
            self.assertIn('2 dates', delivery.check_live(self.root, sha))
            self.assertEqual(2, client.call_count)
            client.assert_called_with('sangria-kim.github.io', timeout=30)
            self.assertEqual([('GET', '/browser-benchmark/'), ('GET', '/browser-benchmark/decision-topics.html')],
                             [c.args for c in connection.request.call_args_list])
            response.read.assert_called_with(delivery.MAX_HTML_BYTES + 1)
            self.assertEqual(2, connection.close.call_count)
        self.assertIn('2026-12-22 live all complete 0 0 daily browser results unknown', output.getvalue())
        self.assertIn('2026-12-23 live safari incomplete None None cards 1', output.getvalue())

    def test_live_refuses_stale_checkout_old_page_missing_card_and_timeout(self):
        with patch.object(delivery, 'fetch_pages') as fetch, redirect_stdout(StringIO()):
            with self.assertRaisesRegex(ValueError, 'Checkout HEAD'):
                delivery.check_live(self.root, self.base)
            fetch.assert_not_called()
            fetch.return_value = html(self.page).replace(self.args.sha, self.base)
            with self.assertRaisesRegex(ValueError, 'Expected SHA'):
                delivery.check_live(self.root, self.args.sha)
            fetch.return_value = html(dict(self.page, cards=[]))
            with self.assertRaisesRegex(ValueError, 'daily-2026-12-23-one'):
                delivery.check_live(self.root, self.args.sha)
            fetch.side_effect = [html(self.page), 'stale example']
            with self.assertRaisesRegex(ValueError, 'decision-topics'):
                delivery.check_live(self.root, self.args.sha)
            fetch.side_effect = TimeoutError()
            with self.assertRaises(TimeoutError):
                delivery.check_live(self.root, self.args.sha)

    def test_fetch_rejects_redirects_and_oversized_response(self):
        with patch.object(delivery, 'HTTPSConnection') as client, patch.object(delivery, 'MAX_HTML_BYTES', 4):
            connection = client.return_value
            response = connection.getresponse.return_value.__enter__.return_value
            response.status = 302
            with self.assertRaisesRegex(ValueError, 'HTTP 302'):
                delivery.fetch_pages()
            connection.request.assert_called_once()
            response.read.assert_not_called()
            response.status = 200
            response.read.return_value = b'12345'
            with self.assertRaisesRegex(ValueError, 'size limit'):
                delivery.fetch_pages()
            response.read.assert_called_once_with(5)

    def test_missing_date_browser_and_mismatched_counts_or_cards(self):
        expected = delivery.expected_board(self.root, self.args.sha, [])
        for change in (
                lambda p: p['daily_status'].clear(),
                lambda p: p['daily_status'][DAY]['browser_results'].pop('edge'),
                lambda p: p['daily_status'][DAY]['browser_results']['chrome'].update(change_count=1),
                lambda p: p['daily_status'][DAY].update(collected_feature_count=0),
                lambda p: p['cards'][0].update(id='wrong'),
                lambda p: p['cards'][0].update(collection_kind='기능 변경'),
                lambda p: p['cards'][0].update(browser='edge'),
                lambda p: p['cards'].clear(),
                lambda p: p['cards'].append(p['cards'][0])):
            page = deepcopy(self.page)
            change(page)
            with self.subTest(change=change), self.assertRaises(ValueError):
                delivery.compare_board(page, expected, [DAY], 'actual')
        with self.assertRaisesRegex(ValueError, 'unknown'):
            delivery.compare_board(self.page, expected, ['2026-12-24'], 'actual')

    def test_optional_start_matches_receipt_across_dashboard_versions(self):
        expected = delivery.expected_board(self.root, self.args.sha, [])
        current = deepcopy(self.page)
        status = current['daily_status'][DAY]
        status['start'] = '2026-11-23T07:00:00+09:00'
        delivery.compare_board(current, expected, [], 'build')
        delivery.compare_board(deepcopy(current), expected, [], 'actual')
        status['start'] = '2026-11-24T07:00:00+09:00'
        with self.assertRaisesRegex(ValueError, 'expected start'):
            delivery.compare_board(current, expected, [], 'actual')

        # Completed dates retain their receipts when a newer UI adds start.
        previous = deepcopy(self.page)
        previous['daily_status'][DAY].update(status='complete', collected_feature_count=1, change_count=0)
        updated = deepcopy(previous)
        updated['daily_status'][DAY]['start'] = '2026-11-23T07:00:00+09:00'
        delivery.preserve_history(previous, updated)
        delivery.preserve_history(updated, deepcopy(updated))
        updated['daily_status'][DAY]['change_count'] = 1
        with self.assertRaisesRegex(ValueError, 'prior status'):
            delivery.preserve_history(previous, updated)

    def test_history_allows_additions_but_keeps_prior_results(self):
        current = deepcopy(self.page)
        current['cards'].append(dict(current['cards'][0], id='retry'))
        delivery.preserve_history(self.page, current)
        with self.assertRaisesRegex(ValueError, 'historical card'):
            delivery.preserve_history(current, self.page)
        current['daily_status'][DAY]['browser_results']['chrome']['change_count'] = 1
        with self.assertRaisesRegex(ValueError, 'prior status'):
            delivery.preserve_history(self.page, current)

    def test_invalid_html_or_old_deployment(self):
        good = html(self.page)
        for text in ('<html></html>', good[:-9], good + good, good.replace(self.args.sha, self.base)):
            with self.subTest(text=text[:40]), self.assertRaises(ValueError):
                delivery.parse_page(text, self.args.sha)


class ManagedDelivery(unittest.TestCase):
    def test_entire_daily_scope(self):
        self.check_publication(retry=False)

    def test_pinned_cli_records_final_scope_before_commit(self):
        self.check_publication(retry=True)

    def check_publication(self, retry):
        import shutil
        import test_scheduled
        from pipeline import scheduled

        fixture = test_scheduled.ScheduledTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        # Unlike the minimal collector fixture, the publication checkout has a report and writer.
        for rel in (REPORT, 'scripts/check_collection_delivery.py'):
            path = fixture.repo / rel
            path.parent.mkdir(exist_ok=True)
            shutil.copyfile(windows.ROOT / rel, path)
        base = run_daily.commit_candidate(fixture.repo)

        def command(*args):
            cli = scheduled.parser().parse_args(['--root', str(fixture.s.root), *args])
            return scheduled.dispatch(fixture.s, cli)

        collect = ['collect', '--mode', 'daily', '--cutoff', test_scheduled.DAY]
        parent = command(*collect)['run']['run_id']
        name = parent
        browsers = ['chrome', 'edge', 'safari', 'whale', 'firefox']
        if retry:
            name = command(*collect, '--parent', parent, '--reason', 'retry',
                           '--only-browser', 'firefox')['run']['run_id']
            browsers = ['firefox']
        data = windows.WindowTests()
        data.folder, data.sources = fixture.s.root, fixture.sources
        choices = fixture.folder / 'choices.json'
        original = (fixture.repo / REPORT).read_text(encoding='utf-8')
        for browser in browsers:
            choices.write_bytes(run_daily.encoded(data.browser_choices(name, browser, select=browser == 'firefox')))
            command('record', name, '--browser', browser, '--file', str(choices))
            command('save-browser', name, '--browser', browser)
            tree = fixture.s.pool.tree(name)
            report = (tree / REPORT).read_text(encoding='utf-8')
            if browser != browsers[-1]:
                self.assertEqual(original, report)
        self.assertEqual(1, len(delivery.report_parts(report)[2]) - len(delivery.report_parts(original)[2]))
        delivery.check_report(original, report)
        entry = report.splitlines()[-1]
        self.assertEqual({key.title(): '수집 완료' for key in browsers},
                         delivery.declared_results(entry, delivery.report_parts(original)[0]))
        self.assertNotIn('Brave', entry)
        command('save-browser', name, '--browser', 'firefox')
        self.assertEqual(report, (tree / REPORT).read_text(encoding='utf-8'))
        head = run_daily.commit_candidate(tree)
        self.assertIn('Collection PR checked', delivery.check_pr(tree, base, head))
        run_daily.git(fixture.repo, 'fetch', str(tree), head)
        run_daily.git(fixture.repo, 'merge', '--ff-only', 'FETCH_HEAD')
        command('retire', name)
        self.assertEqual(0, fixture.s.pool.count())


if __name__ == '__main__':
    unittest.main()
