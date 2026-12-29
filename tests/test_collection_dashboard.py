import json
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase

from pipeline import browser_status, daily_status
from pipeline.normalize.storage import load_source_items
from scripts.build_daily_dashboard import write_home
from scripts.dashboard_collection import daily_board, effect_facts, latest_version_scope


ROOT = Path(__file__).resolve().parents[1]


class DailyBoardTests(TestCase):

    def test_december_9_cards_have_matching_version_and_channel_in_rendered_data(self):
        features = json.loads((ROOT / browser_status.CATALOG).read_text())
        payload = dict(events=[], catalog={}, source={'sha': '0' * 40})
        with TemporaryDirectory() as temp:
            output = Path(temp)
            write_home(output, ROOT, payload, [], {}, features=features, sources=load_source_items(ROOT))
            html = (output / 'index.html').read_text()
            for private_field in ('classification-progress.json', 'recorded_candidates', 'publication_blockers', 'workspace_id'):
                self.assertNotIn(private_field, html)
            data = json.loads(html.split('id="daily-data">')[1].split('</script>')[0])
        cards = [c for c in data['cards'] if c['day'] == '2026-12-09']
        for browser, version, channel, count in [('firefox', '162.0', 'stable', 15),
                                                 ('safari', '27.3', 'beta', 87)]:
            matching = [c for c in cards if c['browser'] == browser]
            self.assertEqual(count, len(matching))
            self.assertTrue(all(any(r['version'] == version and r['channel'] == channel
                                    for r in c['filter_evidence']) for c in matching))
        receipt = json.loads((ROOT / daily_status.FOLDER / '2026-12-09.json').read_text())
        self.assertEqual(receipt, {k: data['daily_status']['2026-12-09'][k] for k in receipt})

    def test_release_note_fallback_keeps_unknown_scope_and_confirmed_metadata(self):
        url = 'https://www.firefox.com/en-US/firefox/162.0/releasenotes/'
        effect = {'source_id': 'firefox-releases', 'item': 'item', 'revision': 'rev'}
        snapshot = {'evidence': {'url': url}}
        self.assertEqual('stable', effect_facts({}, effect, snapshot)['channel'])
        self.assertIsNone(effect_facts({}, effect, snapshot)['rollout_status'])
        self.assertIsNone(effect_facts({}, effect, snapshot)['platform'])
        self.assertIsNone(effect_facts({}, effect, {**snapshot, 'version': '163.0'})['channel'])
        for bad_url in (url.replace('/162.0/', '/162.0beta/'), url.replace('/162.0/', '/162.0esr/'),
                        url.replace('www.firefox.com', 'www.firefox.com.example.org')):
            self.assertIsNone(effect_facts({}, effect, {'evidence': {'url': bad_url}})['channel'])

    def test_technology_preview_version_requires_official_versioned_webkit_url(self):
        effect = {'source_id': 'safari-technology-preview', 'item': 'item', 'revision': 'rev'}
        url = 'https://webkit.org/blog/18658/release-notes-for-safari-technology-preview-258/'
        snapshot = {'revision_id': 'rev', 'channel': 'technology_preview', 'evidence': {'url': url}}
        self.assertEqual('258', effect_facts({}, effect, snapshot)['version'])
        self.assertEqual('257', effect_facts({}, effect, {**snapshot, 'version': '257'})['version'])
        for other_effect, other in (
                ({**effect, 'source_id': 'safari-release-notes'}, snapshot),
                (effect, {**snapshot, 'channel': 'stable'}),
                (effect, {**snapshot, 'evidence': {'url': url.replace('webkit.org', 'webkit.org.example.com')}}),
                (effect, {**snapshot, 'evidence': {'url': url.replace('258/', '258-beta/')}})):
            with self.subTest(other_effect=other_effect, snapshot=other):
                self.assertIsNone(effect_facts({}, other_effect, other)['version'])

    def test_technology_preview_number_does_not_outrank_regular_safari(self):
        preview = {'version': '258', 'channel': 'technology_preview', 'platform': ['macOS']}
        regular = {'version': '27.3', 'channel': 'beta', 'platform': ['iOS']}
        self.assertEqual(('258', ['macOS'], False), latest_version_scope([preview]))
        self.assertEqual(('27.3', ['iOS'], False), latest_version_scope([regular, preview]))

    def test_december_13_safari_preview_cards_keep_receipt_and_have_version_258(self):
        day = '2026-12-13'
        features = json.loads((ROOT / browser_status.CATALOG).read_text())
        catalog = json.loads((ROOT / 'dashboard/catalog.json').read_text())
        payload = dict(events=[], catalog=catalog, source={'sha': '0' * 40})
        with TemporaryDirectory() as temp:
            output = Path(temp)
            write_home(output, ROOT, payload, [], {}, features=features, sources=load_source_items(ROOT))
            data = json.loads((output / 'index.html').read_text().split('id="daily-data">')[1].split('</script>')[0])
        cards = [c for c in data['cards'] if c['day'] == day and c['browser'] == 'safari']
        self.assertEqual(14, len(cards))
        self.assertTrue(all(c['version'] == '258' and c['latest_version'] == '258'
                            and c['stage'] == '기술 미리보기' and
                            all(r['version'] == '258' and r['channel'] == 'technology_preview'
                                for r in c['filter_evidence']) for c in cards))
        receipt = json.loads((ROOT / daily_status.FOLDER / f'{day}.json').read_text())
        self.assertEqual((71, 63), (receipt['collected_feature_count'], receipt['change_count']))
        self.assertEqual(receipt, {k: data['daily_status'][day][k] for k in receipt})
        edge_id = 'daily-2026-12-13-feature-2e41ee79267da218cda33578'
        edge, = [c for c in data['cards'] if c['id'] == edge_id]
        self.assertNotIn(edge_id, data['api_topics'])
        self.assertEqual(('edge', '마지막 탭을 닫아도 Edge 창 유지', '159.0.4402.55'),
                         (edge['browser'], edge['title'], edge['version']))
        self.assertIn('159.0.4402.72 정식 arm64', edge['device_test'])
        for term in ('example.com', 'X로', '빈 새 탭', 'Cmd-W', '꺼짐 상태로 복원'):
            self.assertIn(term, edge['condition'])
        self.assertEqual(2, len(edge['media']))
        for state, media in zip(('off', 'on'), edge['media']):
            name = f'edge-last-tab-keep-window-{state}.png'
            self.assertTrue(media['url'].endswith('/dashboard/captured-media/' + name))
            self.assertIn('직접 캡처', media['note'])
            self.assertTrue((ROOT / 'dashboard/captured-media' / name).read_bytes().startswith(b'\x89PNG\r\n\x1a\n'))

    def test_december_13_opera_rollout_facts_only_apply_to_exact_revisions(self):
        catalog = {f['feature_id']: f for f in json.loads((ROOT / browser_status.CATALOG).read_text())}
        source = {s['source_item_id']: s for s in json.loads(
            (ROOT / 'data/source-items/opera/opera-desktop.json').read_text())}
        rel = browser_status.detail_path('weekly_reconcile', '2026-12-13T10:00:00+09:00')
        receipt = json.loads((ROOT / rel).read_text())
        expected = {
            'feature-3e65ff6a3c42523dabb8e8cc': 'stable',
            'feature-39857ad0b62ea65c852de6c5': 'stable_browser_early_preview_feature',
            'opera-vertical-tabs-autohide': 'stable_browser_early_preview_feature',
        }
        seen = set()
        for effect in receipt['browsers']['opera']['effects']:
            feature_id = effect['feature_id']
            if feature_id not in expected:
                continue
            seen.add(feature_id)
            snapshot = next(r for r in source[effect['item']]['revisions'] if r['revision_id'] == effect['revision'])
            self.assertEqual('https://blogs.opera.com/desktop/2026/12/opera-142-stable/', snapshot['evidence']['url'])
            facts = effect_facts(catalog[feature_id], effect, snapshot)
            self.assertEqual(('142', expected[feature_id]), (facts['version'], facts['channel']))
            other = effect_facts(catalog[feature_id], {**effect, 'revision': 'other'}, snapshot)
            self.assertEqual((None, 'unknown'), (other['version'], other['channel']))
        self.assertEqual(set(expected), seen)
        feature = catalog['opera-vertical-tabs-autohide']
        self.assertEqual('세로 탭 자동 숨김', feature['title'])
        self.assertTrue({'src-legacy-afe124189f7c8a9cca6bad78', 'src-legacy-ebd186f60e656840ae23e9c4'}
                        <= set(feature['source_item_ids']))
        self.assertEqual(4, receipt['browsers']['opera']['change_count'])

    def test_safari_beta_correction_requires_the_reviewed_revision_and_url(self):
        effect = {'source_id': 'safari-release-notes', 'item': 'item', 'revision': 'rev'}
        url = 'https://developer.apple.com/documentation/safari-release-notes/safari-27_3-release-notes'
        snapshot = {'revision_id': 'rev', 'evidence': {'url': url}}
        reviewed = {'url': url, 'version': '27.3', 'channel': 'beta', 'revisions': ['rev']}
        self.assertEqual('beta', effect_facts({}, effect, snapshot, reviewed)['channel'])
        self.assertIsNone(effect_facts({}, effect, snapshot)['channel'])
        self.assertIsNone(effect_facts({}, effect, {**snapshot, 'revision_id': 'later'}, reviewed)['channel'])
        self.assertIsNone(effect_facts({}, effect, {**snapshot, 'evidence': {'url': url + '-other'}},
                                       reviewed)['channel'])


    def test_board_shows_saved_features_from_the_morning_run(self):
        day = '2026-11-26'
        cutoff = '2026-11-26T07:00:00+09:00'
        detail = browser_status.read_current(ROOT, browser_status.detail_path('daily', cutoff))
        effects = [e for outcome in detail['browsers'].values() for e in outcome.get('effects', [])]
        ids = {e['feature_id'] for e in effects}
        changed = {e['feature_id'] for e in effects if e['changed']}
        receipt = json.loads((ROOT / daily_status.FOLDER / f'{day}.json').read_text())
        features = json.loads((ROOT / browser_status.CATALOG).read_text())
        payload = dict(events=[], catalog={}, source={'sha': '0' * 40})
        with TemporaryDirectory() as temp:
            output = Path(temp)
            write_home(output, ROOT, payload, [], {}, features=features, sources=load_source_items(ROOT))
            rendered = (output / 'index.html').read_text().split('id="daily-data">')[1].split('</script>')[0]
            data = json.loads(rendered)
        cards = [c for c in data['cards'] if c['day'] == day]
        self.assertEqual(len(ids), len(cards))
        self.assertEqual({f'daily-{day}-{i}' for i in ids}, {c['id'] for c in cards})
        self.assertEqual(len(changed), sum(c['collection_kind'] == '기능 변경' for c in cards))
        self.assertTrue(all(c['sources'] and c['device_test'] == '실기 확인 기록 없음' for c in cards))
        self.assertEqual(receipt, {k: data['daily_status'][day][k] for k in receipt})
        self.assertTrue(all(c['filter_evidence'] for c in cards))
        self.assertEqual(
            {browser: {key: outcome[key] for key in ('status', 'change_count', 'collected_feature_count')}
             for browser, outcome in detail['browsers'].items()},
            data['daily_status'][day]['browser_results'],
        )
        self.assertFalse(any(i['day'] == day for i in data['drafts']))

    def test_same_day_editorial_card_stays_available_only_for_details(self):
        day = '2026-11-26'
        event = json.loads(next((ROOT / 'data/events').glob('*.json')).read_text())
        event.update(event_id='editorial-overlap-fixture', observed_at=f'{day}T09:00:00+09:00',
                     title='독립 뉴스레터 상세 제목', summary='독립 뉴스레터 상세 제목')
        payload = dict(events=[event], catalog={}, source={'sha': '0' * 40})
        features = json.loads((ROOT / browser_status.CATALOG).read_text())
        with TemporaryDirectory() as temp:
            output = Path(temp)
            write_home(output, ROOT, payload, [], {}, features=features, sources=load_source_items(ROOT))
            rendered = (output / 'index.html').read_text().split('id="daily-data">')[1].split('</script>')[0]
            data = json.loads(rendered)
        issue = next(i for i in data['drafts'] if i['day'] == day)
        self.assertEqual([event['event_id']], [s['id'] for s in issue['stories']])
        self.assertNotIn(event['event_id'], [c['id'] for c in data['cards']])
        self.assertEqual([event['event_id']], [c['id'] for c in data['detail_cards']])
        self.assertTrue(all(c['id'].startswith(f'daily-{day}-') for c in data['cards'] if c['day'] == day))

    def test_empty_confirmed_and_incomplete_remain_distinct_without_detail(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            for day, counts in [('2026-12-01', (0, 0)), ('2026-12-02', (None, None))]:
                rel, value = daily_status.receipt(f'{day}T07:00:00+09:00', *counts)
                path = root / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(value))
            statuses, cards = daily_board(root, [], [])
        self.assertEqual([], cards)
        self.assertEqual(('complete', 0), (statuses['2026-12-01']['status'], statuses['2026-12-01']['change_count']))
        self.assertEqual(('incomplete', None), (statuses['2026-12-02']['status'], statuses['2026-12-02']['change_count']))
        self.assertNotIn('2026-12-03', statuses)


class NovemberCollectionTests(TestCase):
    # Pin the reviewed records. Later completion of these incomplete runs is
    # valid and must not silently replace the regression inputs.
    RECORDS_COMMIT = '27d047b51faa0ed59972096edf075e88a12fda2b'

    @classmethod
    def setUpClass(cls):
        temp = TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name) / 'records'
        subprocess.run(['git', 'clone', '--shared', '--no-checkout', str(ROOT), str(cls.root)],
                       check=True, capture_output=True)

        def git(*args):
            return subprocess.check_output(['git', '-C', str(cls.root), *args], stderr=subprocess.PIPE)

        git('reset', '--soft', cls.RECORDS_COMMIT)
        paths = {browser_status.CATALOG, 'dashboard/daily/titles.json'}
        for day in ('2026-11-27', '2026-11-28'):
            rel = browser_status.detail_path('daily', day + 'T07:00:00+09:00')
            paths.update([rel, f'{daily_status.FOLDER}/{day}.json'])
            detail = json.loads(git('show', f'HEAD:{rel}'))
            for browser, outcome in detail['browsers'].items():
                paths.update(f"data/source-items/{browser}/{e['source_id']}.json"
                             for e in outcome.get('effects', []))
        git('restore', '--source=HEAD', '--staged', '--worktree', '--', *sorted(paths))
        cls.features = json.loads((cls.root / browser_status.CATALOG).read_text())
        cls.sources = load_source_items(cls.root)
        cls.statuses, cls.cards = daily_board(cls.root, cls.features, cls.sources)

    def test_november_28_all_five_edge_cards_have_confirmed_scope(self):
        cards = [c for c in self.cards if c['day'] == '2026-11-28']
        self.assertEqual(8, len(cards))
        self.assertEqual(3, sum(c['collection_kind'] == '기능 변경' for c in cards))
        edge = [c for c in cards if c['browser'] == 'edge']
        self.assertEqual(5, len(edge))
        self.assertTrue(all(c['collection_kind'] == '근거 보강' for c in edge))
        self.assertTrue(all(c['version'] != '미확인' and c['stage'] != '단계 미확인' for c in edge))
        apple = next(c for c in edge if c['title_id'] == 'feature-ef52f67914e35fd5b3a96416')
        self.assertEqual(('158.0.4370.33', ['Android', 'iOS'], '정식판'),
                         (apple['version'], apple['platform'], apple['stage']))
        beta = next(c for c in edge if c['title_id'] == 'feature-52978585e8f80e3de853dad5')
        self.assertEqual(('159.0.4402.7', '베타', ['플랫폼 미확인']),
                         (beta['version'], beta['stage'], beta['platform']))
        self.assertIn('배포 상태: gradual.', beta['condition'])
        self.assertTrue(all(c['stage'] != '정식판' for c in cards if c['browser'] == 'chrome'))

    def test_november_27_preserves_changes_enrichment_and_unknown_slots(self):
        cards = [c for c in self.cards if c['day'] == '2026-11-27']
        self.assertEqual(12, len(cards))
        self.assertEqual(5, sum(c['collection_kind'] == '기능 변경' for c in cards))
        self.assertEqual(7, sum(c['collection_kind'] == '근거 보강' for c in cards))
        whale = [c for c in cards if c['browser'] == 'whale']
        self.assertEqual(3, len(whale))
        self.assertTrue(all((c['version'], c['platform'], c['stage']) ==
                            ('4.1', ['iOS'], '단계 미확인') for c in whale))
        tunnel = next(c for c in cards if c['title_id'] == 'feature-57a41b890977b77f9452fe77')
        self.assertEqual(('157.0.4341.42', ['iOS'], '정식판'),
                         (tunnel['version'], tunnel['platform'], tunnel['stage']))

    def test_actual_incomplete_days_and_confirmed_zero_browsers(self):
        for day in ('2026-11-27', '2026-11-28'):
            with self.subTest(day=day):
                status = self.statuses[day]
                self.assertEqual(('incomplete', None, None),
                                 (status['status'], status['change_count'], status['collected_feature_count']))
                detail = browser_status.read_current(self.root, browser_status.detail_path('daily', status['cutoff']))
                self.assertEqual(('complete', 0, 0), tuple(detail['browsers']['safari'][k]
                                 for k in ('status', 'change_count', 'collected_feature_count')))
                self.assertEqual(('incomplete', None), tuple(detail['browsers']['firefox'][k]
                                 for k in ('status', 'change_count')))
        edge = detail['browsers']['edge']
        self.assertEqual(('complete', 0, 5), (edge['status'], edge['change_count'], edge['collected_feature_count']))

    def test_later_catalog_enrichment_cannot_change_actual_cards(self):
        features = deepcopy(self.features)
        for feature in features:
            # Reuse a pinned revision, including its old observed_at. A revision
            # or cutoff filter alone would leak these later values into cards.
            if not feature.get('source_revision_ids'):
                continue
            ident, revisions = next(iter(feature['source_revision_ids'].items()))
            feature['feature_facts'] = {slot: dict(value=value, source_item_id=ident, revision_id=revisions[0])
                                       for slot, value in [('version', '999.0'), ('platform', ['FutureOS']),
                                                           ('channel', 'nightly'), ('rollout_status', 'future')]}
        statuses, cards = daily_board(self.root, features, self.sources)
        self.assertEqual(self.statuses, statuses)
        self.assertEqual(self.cards, cards)


class PublicationHistoryTests(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'repo'
        self.root.mkdir()
        self.git('init', '-b', 'main')
        self.git('config', 'user.name', 'Board test')
        self.git('config', 'user.email', 'board@example.invalid')
        self.git('commit', '--allow-empty', '-m', 'Before collection')
        self.git('switch', '-c', 'collection')
        self.snapshot = dict(revision_id='rev-1', evidence=dict(url='https://example.com/release', excerpt='Feature'),
                             version=None, channel=None, platform=['unknown'])
        self.source = dict(source_item_id='src-1', source_id='edge-stable', browser='edge', revisions=[self.snapshot])
        self.feature = dict(feature_id='feature-1', browser='edge', title='Original feature', source_item_ids=['src-1'],
                            source_revision_ids={'src-1': ['rev-1']}, feature_facts={})
        self.effect = dict(feature_id='feature-1', source_id='edge-stable', item='src-1', revision='rev-1',
                           snapshot=browser_status.value_hash(self.snapshot), quote=None, changed=True)
        self.save_day('2026-11-27')
        self.commit('Initial collection without facts')

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.root), *args], stderr=subprocess.PIPE).decode().strip()

    def write(self, rel, value):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value))

    def commit(self, message):
        self.write(browser_status.CATALOG, [self.feature])
        self.git('add', '.')
        self.git('commit', '-m', message)

    def save_day(self, day):
        cutoff = day + 'T07:00:00+09:00'
        rel, receipt = daily_status.receipt(cutoff, int(self.effect['changed']), 1)
        self.write(rel, receipt)
        scope = dict(mode='daily', cutoff=datetime.fromisoformat(cutoff).astimezone(timezone.utc).isoformat(),
                     start='2026-10-28T22:00:00+00:00',
                     origin='daily', registry='0' * 64, expected={'edge': ['edge-stable']})
        detail = browser_status.initial(scope)
        detail['browsers']['edge'] = dict(status='complete', classification='0' * 64,
                                         effects=[deepcopy(self.effect)], change_count=int(self.effect['changed']),
                                         collected_feature_count=1)
        self.write(browser_status.detail_path('daily', cutoff), browser_status.seal(detail))

    def board(self):
        return daily_board(self.root, [self.feature], [self.source])

    def enrich(self):
        self.feature['feature_facts'] = {slot: dict(value=value, source_item_id='src-1', revision_id='rev-1')
                                        for slot, value in [('version', '158.0'), ('platform', ['Android']),
                                                            ('channel', 'stable')]}
        self.effect['changed'] = False
        self.save_day('2026-11-28')
        self.commit('Enrich the same source revision on the next day')

    def test_beta_to_stable_preserves_each_day_for_same_feature(self):
        beta = dict(self.snapshot, revision_id='rev-2', version='163.0', channel='beta')
        self.source['revisions'].append(beta)
        self.feature['source_revision_ids']['src-1'].append('rev-2')
        self.effect.update(revision='rev-2', snapshot=browser_status.value_hash(beta))
        self.save_day('2026-11-28')
        self.commit('Pin confirmed Beta evidence')
        before = self.board()[1][-1]
        latest = dict(beta, revision_id='rev-3', version='163.0', channel='stable')
        self.source['revisions'].append(latest)
        self.feature['source_revision_ids']['src-1'].append('rev-3')
        self.effect.update(revision='rev-3', snapshot=browser_status.value_hash(latest))
        self.save_day('2026-11-29')
        self.commit('Record confirmed Stable evidence the next day')
        old, new = self.board()[1][-2:]
        self.assertEqual(before, old)
        self.assertEqual(old['title_id'], new['title_id'])
        self.assertEqual(('163.0', 'beta'), (old['latest_version'], old['filter_evidence'][0]['channel']))
        self.assertEqual(('163.0', 'stable'), (new['latest_version'], new['filter_evidence'][0]['channel']))

    def test_newest_version_platform_and_announced_target_do_not_mix(self):
        from scripts.dashboard_collection import latest_version_scope
        stable = {'version': '162.0', 'platform': ['Windows'], 'channel': 'stable'}
        beta = {'version': '163.2', 'platform': ['Android'], 'channel': 'beta'}
        announced = {'version': '164.0', 'platform': ['macOS'], 'rollout_status': 'announced'}
        self.assertEqual(('163.2', ['Android'], False), latest_version_scope([stable, beta, announced]))
        self.assertEqual(('162.0', ['Windows'], False), latest_version_scope([stable, announced]))
        self.assertEqual(('164.0', ['macOS'], True), latest_version_scope([announced]))

    def test_latest_numeric_version_and_exact_firefox_beta_url(self):
        from scripts.dashboard_collection import newest_numeric_version
        self.assertEqual('163.10', newest_numeric_version(['163.2', '163.10', '99.0', 'release note']))
        self.assertIsNone(newest_numeric_version(['release note']))
        snapshot = dict(evidence=dict(url='https://www.firefox.com/en-US/firefox/163.0beta/releasenotes/'))
        effect = dict(self.effect, source_id='firefox-beta')
        facts = effect_facts({}, effect, snapshot)
        self.assertEqual('163.0', facts['version'])
        self.assertEqual('beta', facts['channel'])
        self.assertIsNone(facts['platform'])
        self.assertIsNone(facts['rollout_status'])
        snapshot['evidence']['url'] = 'https://www.firefox.com/en-US/firefox/163.0/releasenotes/'
        self.assertIsNone(effect_facts({}, effect, snapshot)['version'])

    def test_same_revision_enrichment_and_merge_keep_old_card_fixed(self):
        before = self.board()[1][0]
        self.enrich()
        self.git('switch', 'main')
        self.git('merge', '--no-ff', 'collection', '-m', 'Merge both collection days')
        cards = self.board()[1]
        self.assertEqual(before, cards[0])
        self.assertEqual('미확인', cards[0]['version'])
        self.assertEqual(('158.0', ['Android'], '정식판', '근거 보강'),
                         tuple(cards[1][k] for k in ('version', 'platform', 'stage', 'collection_kind')))
        # Later changes to the source head and to the title also stay out.
        later = dict(self.snapshot, revision_id='rev-2', version='999', channel='nightly', platform=['FutureOS'])
        self.source['revisions'].append(later)
        self.source.update(version='999', channel='nightly', platform=['FutureOS'])
        self.feature['title'] = 'Later catalog title'
        self.commit('Later catalog change without receipt change')
        self.assertEqual(cards, self.board()[1])

    def test_uncommitted_effect_fails_instead_of_using_latest_catalog(self):
        self.effect['changed'] = False
        self.save_day('2026-11-28')
        with self.assertRaisesRegex(ValueError, 'without publication history'):
            self.board()

    def test_shallow_history_fails_even_when_head_contains_facts(self):
        self.enrich()
        target = Path(self.temp.name) / 'shallow'
        subprocess.run(['git', 'clone', '--depth=1', self.root.as_uri(), str(target)],
                       check=True, capture_output=True)
        with self.assertRaisesRegex(ValueError, 'full Git history'):
            daily_board(target, [self.feature], [self.source])

    def test_missing_git_history_fails_instead_of_backfilling(self):
        (self.root / '.git').rename(Path(self.temp.name) / 'saved-git')
        with self.assertRaisesRegex(ValueError, 'cannot read published feature history'):
            self.board()

    def test_fact_precedence_requires_both_citation_parts(self):
        snapshot = dict(version='source-version', platform=['Windows'], channel='beta', rollout_status='preview')
        for item, revision, exact in [('src-1', 'rev-1', True),
                                      ('src-other', 'rev-1', False),
                                      ('src-1', 'rev-other', False)]:
            with self.subTest(item=item, revision=revision):
                facts = {key: dict(value=value, source_item_id=item, revision_id=revision)
                         for key, value in [('version', 'feature-version'), ('rollout_status', 'gradual')]}
                expected = dict(snapshot, version='feature-version', rollout_status='gradual') if exact else snapshot
                self.assertEqual(expected, effect_facts(dict(feature_facts=facts), self.effect, snapshot))

    def test_features_on_one_source_page_keep_independent_facts(self):
        second = deepcopy(self.feature)
        second['feature_id'] = 'feature-2'
        second['feature_facts'] = {'version': dict(value='999', source_item_id='src-1', revision_id='rev-1')}
        self.save_day('2026-11-28')
        rel = browser_status.detail_path('daily', '2026-11-28T07:00:00+09:00')
        detail = json.loads((self.root / rel).read_text())
        detail['browsers']['edge']['effects'].append(dict(self.effect, feature_id='feature-2'))
        detail['browsers']['edge'].update(change_count=2, collected_feature_count=2)
        self.write(rel, browser_status.seal(detail))
        self.write(*daily_status.receipt('2026-11-28T07:00:00+09:00', 2, 2))
        self.write(browser_status.CATALOG, [self.feature, second])
        self.git('add', '.')
        self.git('commit', '-m', 'Two features on one shared page')
        cards = daily_board(self.root, [self.feature, second], [self.source])[1]
        cards = {c['title_id']: c for c in cards if c['day'] == '2026-11-28'}
        self.assertEqual('미확인', cards['feature-1']['version'])
        self.assertEqual('999', cards['feature-2']['version'])

    def test_multiple_citations_do_not_add_unknown_to_a_confirmed_channel(self):
        self.enrich()
        other = dict(self.snapshot, revision_id='rev-2')
        self.source['revisions'].append(other)
        self.feature['source_revision_ids']['src-1'].append('rev-2')
        self.save_day('2026-11-29')
        rel = browser_status.detail_path('daily', '2026-11-29T07:00:00+09:00')
        detail = json.loads((self.root / rel).read_text())
        detail['browsers']['edge']['effects'].append(dict(self.effect, revision='rev-2',
                                                         snapshot=browser_status.value_hash(other)))
        self.write(rel, browser_status.seal(detail))
        self.commit('Add another citation with no channel')
        card = self.board()[1][-1]
        self.assertEqual(('158.0', ['Android'], '정식판', '근거 보강'),
                         tuple(card[k] for k in ('version', 'platform', 'stage', 'collection_kind')))


class DashboardTopicTests(TestCase):
    def test_return_contract_and_incidental_api_use(self):
        from scripts.dashboard_topics import api_topic

        for excerpt in (
                'Icon URLs returned by the [Example API](https://example.com/api) will change to signed URLs.',
                'The Payments API now returns a different error code.',
                'The service changes the response schema of the Reports API.',
                '관리 API가 반환하는 아이콘 URL 변경',
                'Fixed randomized navigator.hardwareConcurrency values in scripts.'):
            with self.subTest(excerpt=excerpt):
                self.assertTrue(api_topic('동작 변경', excerpt=excerpt))
        self.assertTrue(api_topic('관리 API 응답 필드 변경'))
        for title, excerpt in (
                ('API 응답 보기', 'The inspector previews URLs returned by the Reports API.'),
                ('탭 미리보기', 'The preview uses links returned by the Reports API.'),
                ('사이트 아이콘 표시', 'The icon is shown in the toolbar. The API now returns a URL.'),
                ('사이트 설정', 'The API returns a list of links used by the settings page.'),
                ('Canvas 녹화의 객체 인수·반환값 표시', 'Added support for showing return values.')):
            with self.subTest(title=title):
                self.assertFalse(api_topic(title, excerpt=excerpt))

    def test_chromestatus_definitions_require_the_same_single_feature(self):
        from scripts.dashboard_topics import api_topic, platform_summary

        items = json.loads((ROOT / 'data/source-items/chrome/chrome-platform-status.json').read_text())
        sources = {item['source_item_id']: item for item in items}
        catalog = json.loads((ROOT / browser_status.CATALOG).read_text())
        cases = ('WebOTP', 'URLPattern', 'Idle Detection', 'Network Information', 'Container Timing',
                 'Captured Surface Control', 'File System Access', 'MediaStreamTrack Stats (Video)',
                 'URLSearchParams: updated constructor', 'URLSearchParams: sort() method',
                 'Simpler reading methods for Blob interface', 'scheduler.yield()', 'performance.now()',
                 'Remove CanvasRenderingContext2D method scrollPathIntoView',
                 'Raw Clipboard Access', 'Conditional Focus', 'Remove getMatchedCSSRules',
                 'Interoperable Private Attribution', 'Sending Messages to Extensions',
                 'ARIA Attribute Reflection for role attribute', 'FileReader - Set Result Only on Load',
                 'WebAudio: AudioBuffer copyFromChannel and copyToChannel', 'preferCurrentTab',
                 'jitterBufferTarget', 'jitterBufferMaximumDelay', 'URLPattern ignoreCase',
                 'Remove WebGPU limit maxFragmentCombinedOutputResources',
                 'Deprecate and Remove webkitCancelRequestAnimationFrame',
                 'Remove [LegacyNoInterfaceObject] from FontFaceSet IDL',
                 'WebGLObject Web IDL superinterface', "The 'SecureContext' WebIDL attribute.",
                 'onslotchange event handler IDL attribute', 'WorkerOptions for shared workers constructor',
                 'DOMMatrix setTransform/getTransform on 2D Canvas', 'getElementsByTagName accepts qualified names',
                 'Turn RTCRtpContributingSource from an interface into a dictionary',
                 'Focusable interface and sequential focus navigation',
                 'No Auto-Rewind for AnimationTrigger Play Methods',
                 'Renewed HTML insertion&streaming methods', 'TextTrackList and TextTrackCueList item methods',
                 'Window Management', 'CSSPageDescriptor for @page at-rules', 'Storage Quota Usage Details',
                 'IndexedDB database enumeration', 'Programmatic scroll promises',
                 'HTTP response status code in Resource Timing', 'EME MediaKeySession Closed Reason',
                 'Payment Request: Allow payment handlers to report back internal errors')
        for title in cases:
            with self.subTest(title=title):
                feature = next(f for f in catalog if f['title'] == title)
                refs = [sources[sid] for sid in feature['source_item_ids']]
                self.assertTrue(api_topic(title, definition=platform_summary(title, refs)))
        for title in ('Verifying IPFS client via HTTP APIs', 'Android Payment Apps',
                      'Payment handler minimal header UX', 'Support for commonName matching in Certificates',
                      'Chrome Extensions - Click-to-script phase 2b fluid site access',
                      'Dark mode support for web apps', 'Accordion pattern using name attribute on <details> elements',
                      'IndexedDB: SQLite backend'):
            with self.subTest(title=title):
                item = next(s for s in items if s['title'] == title)
                self.assertFalse(api_topic(title, definition=platform_summary(title, [item])))
        source = next(s for s in items if s['title'] == 'WebOTP')
        self.assertFalse(platform_summary('Tab sharing', [source]))
        self.assertFalse(platform_summary('WebOTP', [source, source]))
        self.assertFalse(platform_summary('WebOTP', [dict(source, source_id='release-notes')]))
        self.assertFalse(api_topic('Tab sharing', definition='Share a tab using the Web Share API.'))
        self.assertFalse(api_topic('탭 공유 (Web Share API 사용)', definition='An API for sharing.'))
        self.assertFalse(api_topic('CSS calc()'))
        for title in ('CORS: Access-Control-Allow-Methods headers', 'iPhone user interface',
                      'Change payment method', 'Notification attribution for PWAs on macOS'):
            self.assertFalse(api_topic(title, definition='Updates ' + title))
        self.assertTrue(api_topic('Future Widget', definition='Chrome status: Proposed. This feature provides a Web API.'))
        self.assertFalse(api_topic('Tab preview', definition='Shows tab thumbnails. Adds a Web API for plugins.'))

    def test_new_titles_distinguish_interface_changes_from_use_and_references(self):
        from scripts.dashboard_topics import api_topic

        for title in ('AsyncContext JavaScript API 제안', 'New Widget APIs on Android',
                      'PaymentRequest', 'Promise-based getUserMedia', 'ClipboardEvent Constructor',
                      'MediaRecorder', 'getUserMedia', 'File constructor', 'Manage browsers with Chrome Management API',
                      '알림 API 지원', '화면 캡처 API 제안', '신규 api 지원', 'navigator.share() 추가', 'MediaStreamTrack.getCapabilities()',
                      'Firefox Beta: Fetch API에서 요청 본문 스트리밍 업로드', 'Iterator.zip() 지원',
                      '웹 확장 프로그램 Offscreen API 지원', 'chrome.enterprise.policy API 도입'):
            with self.subTest(title=title):
                self.assertTrue(api_topic(title))
        for title in ('사이트별 접근 토글과 chrome.permissions.addHostAccessRequest API 제안',
                      '탭 공유 (Web Share API 사용)', 'Share page with the Web Share API',
                      'Share selected tabs with Web Share API', 'PaymentRequest 결제 내역 보기',
                      '번역 API를 활용한 페이지 요약', '공유 API를 사용한 링크 전송', 'API 키 관리 화면', '탭 공유 버튼 (Web Share API)',
                      'Share selected tabs using the Web Share API', 'AI 제안', 'Chrome 제안: SVG 이미지 크기 계산',
                      'Gemini 배포 목록 누락이나 개별 API는 유지', 'Web Inspector에서 WebGPU 셰이더 편집',
                      'Corner shaping', 'Autocapitalize', '참고 https://example.org/api/updates'):
            with self.subTest(title=title):
                self.assertFalse(api_topic(title, excerpt='See the API documentation.'))
        self.assertTrue(api_topic('한글 기능 제목 편집 대기', 'Translation API'))
        self.assertTrue(api_topic('이미지 디코더 추가', excerpt='Added support for the WebCodecs ImageDecoder API.'))
        self.assertFalse(api_topic('Firefox 확장 프로그램의 DNS over HTTPS 설정과 제어 표시',
                                   excerpt='Extensions can configure DoH with the dns API.'))

    def test_real_mixed_proposal_and_gemini_media_survive_projection(self):
        from unittest.mock import patch

        catalog = json.loads((ROOT / 'dashboard/catalog.json').read_text())
        features = json.loads((ROOT / browser_status.CATALOG).read_text())
        titles = json.loads((ROOT / 'dashboard/daily/titles.json').read_text())
        keys = {'feature-04d39cedf8b4b427de5e45ac', 'feature-b709848740747736b3054df2',
                'feature-06b7d1fda7381a140a221c69', 'feature-90c1d83709598fffee6a8645',
                'feature-6ba42247f6824607a2b34de8'}
        cards = [dict(id='daily-2026-12-13-' + f['feature_id'], original=f['title'],
                      title=titles.get(f['feature_id'], f['title']), media=[], browser='chrome')
                 for f in features if f['feature_id'] in keys]
        self.assertEqual(len(keys), len(cards))
        with TemporaryDirectory() as temp, patch('scripts.dashboard_collection.daily_board', return_value=({}, cards)):
            path = Path(temp)
            write_home(path, path, dict(events=[], catalog=catalog, source={}), [], {})
            html = (path / 'index.html').read_text()
            page = json.loads(html.split('id="daily-data">')[1].split('</script>')[0])
        self.assertEqual(['daily-2026-12-13-feature-b709848740747736b3054df2'], page['api_topics'])
        self.assertEqual(len(keys), len(page['cards']))
        for card in page['cards']:
            self.assertEqual(catalog.get('sources', {}).get(card['id'], {}).get('media', []), card['media'])
