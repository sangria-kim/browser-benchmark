import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from scripts.build_dashboard import ROOT, build


class DashboardDataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.output = Path(cls.temp.name)
        cls.data = build(cls.output)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_every_event_and_flag_is_preserved(self):
        expected = {json.loads(p.read_text())['event_id'] for p in (ROOT/'data/events').glob('*.json')}
        self.assertEqual(expected, {d['event_id'] for d in self.data['events']})
        flags = {p.stem for p in (ROOT/'experiments/chrome').glob('*.md') if p.name != 'README.md'}
        self.assertEqual(flags, {f['id'] for f in self.data['flags']})

    def test_original_evidence_not_reclassified(self):
        for e in self.data['events']:
            original = json.loads((ROOT/'data/events'/f'{e["event_id"]}.json').read_text())
            for key, value in original.items():
                self.assertEqual(value, e[key], (e['event_id'], key))

    def test_webtoon_is_explicit_and_channel_difference_is_retained(self):
        catalog = self.data['catalog']['events']
        self.assertNotIn('chrome-android-headphone-disconnect-pause-source-20261114', catalog)
        brave = catalog['brave-split-view-edge-drag-restore-stable-1-99-55-20261105']['webtoon']
        self.assertIn('Beta 1.99.48', brave['scope'])
        for entry in catalog.values():
            if entry.get('webtoon', {}).get('status') == 'done':
                self.assertTrue(entry['webtoon']['url'].startswith('https://'))

    def test_board_detail_preserves_event_comparison_and_webtoon(self):
        html = (self.output / 'index.html').read_text()
        data = json.loads(html.split('id="daily-data">')[1].split('</script>')[0])
        event_id = 'firefox-pip-playback-speed-stable-160-20261110'
        original = self.data['catalog']['events'][event_id]
        context = data['card_context'][event_id]
        self.assertEqual(original['webtoon'], context['webtoon'])
        for field in ('before', 'after'):
            self.assertEqual(original['comparison'][field], context[field])
        source = data['card_context']['src-82284d6c37170a8065617d7d']
        self.assertIsNone(source['webtoon'])
        self.assertNotIn('event_title', source)
        for event in self.data['events']:
            context = data['card_context'][event['event_id']]
            self.assertEqual(context['event_title'], event.get('title'))
        self.assertTrue(source['temporal_scope']['since'])
        report = json.loads((ROOT / 'data/reports/history/2026-11-16/revision-1.json').read_text())
        item = next(i for i in report['items'] if i['subject_id'] == 'src-82284d6c37170a8065617d7d')
        self.assertEqual(source['first_observed_at'], item['observed_at'])
        self.assertNotEqual(source['first_observed_at'], source['observed_at'])

    def test_flag_timelines_and_relative_deployment(self):
        flag = next(f for f in self.data['flags'] if f['id']=='android-vertical-tabs')
        self.assertTrue(any(h['date']=='2026-07-21' for h in flag['history']))
        html = (self.output/'research.html').read_text()
        self.assertIn('href="style.css"',html)
        self.assertIn('src="app.js"',html)
        self.assertEqual(self.data['source']['sha'].__len__(),40)

    def test_mobile_capture_gallery_preserves_card_provenance_and_limited_evidence(self):
        board = (self.output / 'index.html').read_text()
        self.assertIn('mobile-captures/2026-12/index.html', board)
        header = board.split('<header', 1)[1].split('</header>', 1)[0]
        self.assertNotIn('mobile-capture-link', header)
        data = json.loads(board.split('id="daily-data">')[1].split('</script>')[0])
        cards = {c['id']: c for c in data['cards']}
        gallery = self.output / 'mobile-captures/2026-12'
        manifest = json.loads((gallery / 'manifest.json').read_text())
        page = (gallery / 'index.html').read_text()
        items = manifest['items']
        self.assertEqual(23, len(items))
        self.assertEqual(13, sum(bool(x['card_id']) for x in items))
        self.assertEqual(7, sum(not x['card_id'] and x['status'] in ('동작 확인', '부분 확인') for x in items))
        paths = {}
        for x in items:
            self.assertIn(x['id'], page)
            for image in x['images']:
                name = image['name']
                file = self.output / 'captured-media/2026-12-mobile' / name
                self.assertEqual(image['sha256'], hashlib.sha256(file.read_bytes()).hexdigest())
                self.assertIn('src="../../captured-media/2026-12-mobile/' + name + '"', page)
                paths[name] = image['sha256']
            if not x['card_id']:
                self.assertFalse(any(c['id'].endswith('-' + x['id']) and any('/2026-12-mobile/' in m['url'] for m in c['media']) for c in data['cards']))
                continue
            card = cards[x['card_id']]
            self.assertNotIn(card['id'], data['api_topics'])
            self.assertIn(x['status'], card['device_test'])
            self.assertIn(x['ver'], card['device_test'])
            self.assertIn(x['note'], card['condition'])
            actual = {m['url'].rsplit('/',1)[1] for m in card['media'] if '/2026-12-mobile/' in m['url']}
            self.assertEqual({i['name'] for i in x['images']}, actual)
        self.assertEqual(38, len(paths))
        # A later installed Stable build must not replace the original source version/channel.
        edge_id = 'daily-2026-12-16-feature-8a97432d17f5abdb5ac79983'
        self.assertEqual(('미확인', '정식판'), (cards[edge_id]['version'], cards[edge_id]['stage']))
        self.assertIn('159.0.4402.72', cards[edge_id]['device_test'])

    def test_public_catalog_has_no_operational_exports(self):
        text = (ROOT/'dashboard/catalog.json').read_text()
        for forbidden in ['mailto:', '@gmail.com', 'Sentinel_', 'notion-file-block://', 'X-Amz-', 'Gmail']:
            self.assertNotIn(forbidden,text)


if __name__ == '__main__':
    unittest.main()
