"""Exercise delivery checks against local Git and HTML only."""
from argparse import Namespace
from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from pipeline import browser_status, daily_status
from scripts import check_collection_delivery as delivery

DAY = '2026-12-23'
DAILY = f'data/daily-status/{DAY}.json'
REPORT = delivery.REPORT
ROW = '| 2026-12-23 | 수집 실패 |'
LINE = '- 2026-12-23 일일 조사'
FEATURE = dict(feature_id='one', browser='brave', source_item_ids=['item'],
               source_revision_ids={'item': ['rev']})
SOURCE = 'data/source-items/brave/brave.json'


class Repository(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.git('init', '--quiet')
        self.git('config', 'user.email', 'test@example.invalid')
        self.git('config', 'user.name', 'Local test')
        self.write(REPORT, ROW + '\n2026-12-23 진행 중\n## 조사별 확인 기록\n' + LINE)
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
        self.write(REPORT, ROW.replace('실패', '완료') + '\n2026-12-23 완료\n## 조사별 확인 기록\n' + LINE + '\n- 2026-12-23 Brave')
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
        for text in (ROW, LINE):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, 'removed date or result'):
                self.write(REPORT, text)
                self.check()

    def test_preserve_attempted_cells_and_allow_retries(self):
        before = '| 2026-12-23 | 수집 실패 | 수집 완료 | - |'
        delivery.check_report(before, '| 2026-12-23 | 수집 완료 | 수집 실패 | 수집 완료 |')
        for row in ('| 2026-12-23 | - | 수집 완료 | 수집 실패 |',
                    '| 2026-12-23 | 수집 실패 | - | - |',
                    '| 2026-12-23 | 수집 실패 | 무효 | - |',
                    '| 2026-12-23 | 수집 실패 |'):
            with self.subTest(row=row), self.assertRaisesRegex(ValueError, 'column'):
                delivery.check_report(before, row)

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
        with redirect_stdout(StringIO()) as output, patch.object(delivery, 'urlopen') as network:
            self.assertIn('Local comparison passed', delivery.check_pages(self.root, self.args))
        network.assert_not_called()
        self.assertIn('actual chrome complete 0 0 cards 0', output.getvalue())
        self.assertIn('actual safari incomplete None None cards 1 기능 변경 0 근거 보강 1', output.getvalue())
        self.assertIn('weekly edge incomplete', output.getvalue())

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


if __name__ == '__main__':
    unittest.main()
