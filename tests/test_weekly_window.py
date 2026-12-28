"""Verify rolling weekly collection and the immutable historical publication contract."""
import copy
import json
from pathlib import Path
import shutil
import tempfile
import unittest

from pipeline import browser_status, collect, run_daily, temporal, weekly_status
from pipeline.collectors.browser import Response
from pipeline.daily_status import validate_tree
from pipeline.run_daily import encoded, read
from schemas.validate import validate_record


ROOT = Path(__file__).resolve().parents[1]
CUTOFF = '2026-12-06T10:00:00+09:00'
START = '2026-11-29T10:00:00+09:00'
ROLLING = {'version': 1, 'mode': 'rolling', 'days': 7}


class WeeklyWindowTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.repo = self.folder / 'repo'
        shutil.copytree(ROOT / 'config', self.repo / 'config')
        self.registry = self.repo / 'config/sources.yml'
        self.payloads, self.calls = {}, []
        # One official document per browser isolates window and publication behavior.
        boundaries = {'chrome-releases': 'class="post-body"', 'edge-beta': 'class="content"',
                      'firefox-beta': 'class="c-release-notes"', 'safari-security': 'id="article-body"',
                      'brave-blog': 'class="prose"', 'whale-notices': 'data-role="commentContent"',
                      'opera-mobile': 'class="entry-content"', 'vivaldi-ios': 'class="entry-content"'}
        config = read(self.registry)
        self.assertEqual(ROLLING, config['baseline']['weekly_window'])
        self.sources = {source['source_id']: source for source in config['sources']}
        for source in config['sources']:
            sid = source['source_id']
            source['enabled'] = sid in boundaries
            if source['enabled']:
                source['parser'] = 'html_document'
                self.payloads[source['url']] = self.article('2026-12-02', boundaries[sid])
        self.registry.write_bytes(encoded(config))

    @staticmethod
    def article(day, boundary='class="c-release-notes"'):
        return (f'<meta property="article:published_time" content="{day}">'
                f'<div {boundary}><p id="tabs">Tab grouping added.</p></div>')

    def request(self, url):
        self.calls.append(url)
        value = self.payloads[url]
        if isinstance(value, BaseException):
            raise value
        body = value if isinstance(value, str) else json.dumps(value)
        return Response(url, body.encode(), observed_at='2026-12-06T11:00:00+09:00')

    def run_collection(self, name, *, cutoff=CUTOFF, mode='weekly_reconcile', sources=None, resume=False):
        return collect.collect_sources(self.repo, self.folder / name, cutoff=cutoff, mode=mode,
                                       source_ids=sources, daily_status=mode == 'daily',
                                       transport=self.request, resume=resume)

    def state(self, name):
        return read(self.folder / name / 'feature-run.json')

    def candidates(self, name, sid):
        return read(self.folder / name / 'work/candidates' / (sid + '.json'))

    def choices(self, name, *, browser=None, selected=None):
        decisions, dispositions = [], []
        for path in sorted((self.folder / name / 'work/candidates').glob('*.json')):
            for row in read(path):
                if browser is not None and row['browser'] != browser:
                    continue
                chosen = row['source_id'] == selected
                dispositions.append(dict(source_id=row['source_id'], source_item_id=row['source_item_id'],
                                         revision_id=row['revisions'][-1]['revision_id'],
                                         disposition='selected' if chosen else 'excluded'))
                if chosen:
                    decisions.append(dict(source_item_id=row['source_item_id'],
                                          revision_id=row['revisions'][-1]['revision_id'],
                                          canonical_key='tab-groups', title='Tab groups',
                                          change_kind='product_change', evidence_quote=row['evidence']['excerpt']))
        return dict(decisions=decisions, dispositions=dispositions)

    def set_weekly_policy(self, value):
        config = read(self.registry)
        if value is None:
            config['baseline'].pop('weekly_window', None)
        else:
            config['baseline']['weekly_window'] = value
        self.registry.write_bytes(encoded(config))

    def test_policy_validates_new_and_historical_registries_without_reinterpreting_other_modes(self):
        config = read(self.registry)
        validate_record('sources_config', config)
        legacy = copy.deepcopy(config)
        del legacy['baseline']['weekly_window']
        validate_record('sources_config', legacy)
        for bad in (None, {}, dict(ROLLING, version=2), dict(ROLLING, version=True),
                    dict(ROLLING, mode='full'), dict(ROLLING, days=0), dict(ROLLING, days=True),
                    dict(ROLLING, extra='unsupported')):
            candidate = copy.deepcopy(config)
            candidate['baseline']['weekly_window'] = bad
            with self.subTest(policy=bad), self.assertRaises(ValueError):
                validate_record('sources_config', candidate)
        lower = lambda mode, **kw: temporal.window_start(mode, CUTOFF, '2026-01-01', 30, **kw)
        self.assertEqual(START, lower('weekly_reconcile', weekly_window=ROLLING))
        self.assertEqual('2026-01-01T00:00:00+09:00', lower('weekly_reconcile'))
        self.assertEqual('2026-11-06T10:00:00+09:00', lower('daily', weekly_window=ROLLING))
        self.assertEqual('2026-01-01T00:00:00+09:00', lower('legacy', weekly_window=ROLLING))
        self.assertEqual('2026-11-20T00:00:00+09:00',
                         lower('manual', manual_since='2026-11-20', weekly_window=ROLLING))

    def test_timestamp_day_and_late_edit_boundaries_use_real_pinned_collection(self):
        config = read(self.registry)
        for source in config['sources']:
            if source['browser'] == 'chrome':
                source['enabled'] = source['source_id'] == 'chrome-platform-status'
        self.registry.write_bytes(encoded(config))
        dates = ['2026-11-29T00:59:59Z', '2026-11-29T01:00:00Z', '2026-12-06T01:00:00Z',
                 '2026-12-06T01:00:01Z', '2026-11-29', '2026-12-06', '2026-11-28', '2026-12-07']
        api = 'https://chromestatus.com/api/v0/features?num=100&start=0'
        rows = [dict(id=i, name='Tabs', summary='Tab grouping added.', created={'when': stamp},
                     updated={'when': stamp}) for i, stamp in enumerate(dates)]
        rows.append(dict(id=8, name='Old feature', summary='Tab sharing added.',
                         created={'when': '2026-02-01'}, updated={'when': '2026-12-02T10:00:00Z'}))
        self.payloads[api] = dict(total_count=len(rows), features=rows)
        identities = []
        for name, cutoff in [('kst', CUTOFF), ('utc', '2026-12-06T01:00:00Z')]:
            self.assertTrue(self.run_collection(name, cutoff=cutoff, sources=['chrome-platform-status'])['complete'])
            state = self.state(name)
            self.assertEqual(START, state['start'])
            candidate = self.candidates(name, 'chrome-platform-status')
            self.assertEqual({'1', '2', '4', '5', '8'}, {row['item_key'] for row in candidate})
            identities.append({row['source_item_id'] for row in candidate})
            pin = read(self.folder / name / 'work/browser-pin.json')
            checkpoint = read(self.folder / name / 'work/checkpoints/chrome-platform-status.json')
            self.assertEqual(state['browser_pin'], browser_status.value_hash(pin))
            self.assertEqual(state['browser_pin'], checkpoint['pin'])
            self.assertEqual(START, pin['scope']['start'])
        self.assertEqual(identities[0], identities[1])

    def test_interruption_resumes_only_with_unchanged_window_and_registry(self):
        url = self.sources['firefox-beta']['url']
        body = self.payloads[url]
        self.payloads[url] = KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            self.run_collection('interrupted', sources=['firefox-beta'])
        self.payloads[url] = body
        self.assertTrue(self.run_collection('interrupted', sources=['firefox-beta'], resume=True)['complete'])
        original = (self.folder / 'interrupted/work/candidates/firefox-beta.json').read_bytes()
        self.calls.clear()
        self.run_collection('interrupted', sources=['firefox-beta'], resume=True)
        self.assertEqual([], self.calls)
        self.set_weekly_policy(dict(ROLLING, days=8))
        with self.assertRaisesRegex(ValueError, 'baseline changed|original commit, window, registry'):
            self.run_collection('interrupted', sources=['firefox-beta'], resume=True)
        self.assertEqual(original, (self.folder / 'interrupted/work/candidates/firefox-beta.json').read_bytes())

    def test_skipped_week_does_not_expand_window_or_rewrite_old_results(self):
        self.run_collection('first', sources=['firefox-beta'])
        old = (self.folder / 'first/feature-run.json').read_bytes()
        self.run_collection('after-gap', cutoff='2026-12-20T10:00:00+09:00', sources=['firefox-beta'])
        self.assertEqual('2026-12-13T10:00:00+09:00', self.state('after-gap')['start'])
        self.assertEqual([], self.candidates('after-gap', 'firefox-beta'))
        self.assertEqual(old, (self.folder / 'first/feature-run.json').read_bytes())
        self.assertFalse((self.repo / 'data/daily-status').exists())

    def test_historical_browser_receipt_survives_policy_change_and_new_whole_weekly_result(self):
        self.set_weekly_policy(None)
        for url, body in self.payloads.items():
            self.payloads[url] = body.replace('2026-12-02', '2026-11-25')
        base = run_daily.commit_candidate(self.repo)
        old_cutoff = weekly_status.FIRST_GUARDED_CUTOFF
        self.run_collection('historical', cutoff=old_cutoff)
        collect.save_features(self.repo, self.folder / 'historical',
                              self.choices('historical', browser='whale'), browser='whale')
        rel = browser_status.detail_path('weekly_reconcile', old_cutoff)
        original = (self.repo / rel).read_bytes()
        self.assertEqual('2026-01-01T00:00:00+09:00', read(self.repo / rel)['scope']['start'])
        run_daily.commit_candidate(self.repo)
        self.set_weekly_policy(ROLLING)
        run_daily.commit_candidate(self.repo)
        validate_tree(self.repo, base=base)
        self.run_collection('changed-policy-same-cutoff', cutoff=old_cutoff)
        with self.assertRaisesRegex(ValueError, 'scope differs|registry fingerprint'):
            collect.save_features(self.repo, self.folder / 'changed-policy-same-cutoff',
                                  self.choices('changed-policy-same-cutoff', browser='firefox'), browser='firefox')
        self.assertEqual(original, (self.repo / rel).read_bytes())
        self.run_collection('new-cutoff')
        collect.save_features(self.repo, self.folder / 'new-cutoff', self.choices('new-cutoff'))
        self.assertEqual(START, read(self.repo / weekly_status.path(CUTOFF))['scope']['start'])
        validate_tree(self.repo, base=base)
        run_daily.commit_candidate(self.repo)
        validate_tree(self.repo, base=base)
        self.assertEqual(original, (self.repo / rel).read_bytes())

    def test_writer_and_ci_reject_wrong_rolling_start_and_keep_legacy_start_validation(self):
        self.run_collection('whole')
        collect.save_features(self.repo, self.folder / 'whole', self.choices('whole'))
        path = self.repo / weekly_status.path(CUTOFF)
        accepted = path.read_bytes()
        for bad in ('2026-11-30T10:00:00+09:00', '2026-11-28T10:00:00+09:00', '2026-01-01T00:00:00+09:00'):
            value = json.loads(accepted)
            value['scope']['start'] = bad
            path.write_bytes(encoded(browser_status.seal(value)))
            with self.subTest(start=bad), self.assertRaisesRegex(ValueError, 'Weekly window'):
                validate_tree(self.repo)
        path.write_bytes(accepted)
        legacy = read(self.registry)['baseline']
        del legacy['weekly_window']
        with self.assertRaisesRegex(ValueError, 'full registered history'):
            browser_status.check_window(read(path)['scope'], legacy)
        validate_tree(self.repo)

    def test_daily_thirty_day_scope_and_completed_result_survive_weekly_collection(self):
        url = self.sources['firefox-beta']['url']
        self.payloads[url] = self.article('2026-11-15')
        daily_cutoff = '2026-12-06T07:00:00+09:00'
        self.run_collection('daily', cutoff=daily_cutoff, mode='daily')
        self.assertEqual('2026-11-06T07:00:00+09:00', self.state('daily')['start'])
        self.assertEqual({'chrome', 'edge', 'firefox', 'safari', 'whale'},
                         {self.sources[sid]['browser'] for sid in self.state('daily')['sources']})
        self.assertEqual(1, len(self.candidates('daily', 'firefox-beta')))
        collect.save_features(self.repo, self.folder / 'daily', self.choices('daily', selected='firefox-beta'))
        daily_path = self.repo / 'data/daily-status/2026-12-06.json'
        original = daily_path.read_bytes()
        self.assertEqual(1, read(daily_path)['change_count'])
        self.run_collection('weekly')
        self.assertEqual([], self.candidates('weekly', 'firefox-beta'))
        collect.save_features(self.repo, self.folder / 'weekly', self.choices('weekly'))
        self.assertEqual(original, daily_path.read_bytes())
        self.assertEqual(1, len(read(self.repo / 'data/catalog/features/catalog.json')))
        validate_tree(self.repo)


if __name__ == '__main__':
    unittest.main()
