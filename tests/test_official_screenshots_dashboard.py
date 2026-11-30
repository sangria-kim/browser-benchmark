import base64
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scripts.build_daily_dashboard import write_home
from scripts.official_screenshots import ARCHIVE, PUBLISHED, attach_screenshots


class OfficialScreenshotTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.archive = self.root / ARCHIVE
        self.output = self.root / 'dist'
        self.output.mkdir()
        self.image = base64.b64decode(
            'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aAioAAAAASUVORK5CYII='
        )
        self.name = 'firefox/' + sha256(self.image).hexdigest() + '.png'
        self.path = self.archive / 'assets' / self.name
        self.path.parent.mkdir(parents=True)
        self.path.write_bytes(self.image)
        self.cards = [dict(id=f'daily-2026-11-{day}-feature-1', browser='firefox', media=[])
                      for day in (26, 27, 28)]
        self.item = dict(file=self.name, cards=[self.cards[i]['id'] for i in (0, 2)],
                         label='Widget picker', note='Android; capture version unknown',
                         source_url='https://example.org/source', reuse_url='https://example.org/license',
                         credit='Fixture')

    def save(self, entries):
        (self.archive / 'index.json').write_text(json.dumps(entries), encoding='utf-8')

    def test_home_publishes_one_asset_for_two_explicit_cards(self):
        self.save([self.item])
        with patch('scripts.dashboard_collection.daily_board', return_value=({}, self.cards)):
            write_home(self.output, self.root, dict(events=[], catalog={}, source={}), [], {})
        html = (self.output / 'index.html').read_text()
        payload = json.loads(html.split('id="daily-data">')[1].split('</script>')[0])
        archive_path = f'{PUBLISHED}/{self.name}'
        self.assertEqual([archive_path, None, archive_path], [
            c['media'][0]['archive_path'] if c['media'] else None for c in payload['cards']
        ])
        self.assertEqual(self.image, (self.output / archive_path).read_bytes())
        self.assertEqual(1, len(list((self.output / PUBLISHED).rglob('*.png'))))
        self.assertEqual(self.item['source_url'], payload['cards'][0]['media'][0]['url'])

    def test_index_rejects_invalid_attachment(self):
        for overrides in (dict(file='../outside.png'), dict(cards=['wrong']),
                          dict(reuse_url='http://example.org/license'),
                          dict(source_url='https://user@example.org/capture'),
                          dict(credit=' '), dict(cards=[self.cards[0]['id']] * 2)):
            with self.subTest(overrides=overrides):
                self.save([{**self.item, **overrides}])
                with self.assertRaises(ValueError):
                    attach_screenshots(self.root, self.output, self.cards)
        self.assertEqual([[], [], []], [card['media'] for card in self.cards])

    def test_rejects_orphans_hash_mismatch_and_linked_files(self):
        self.save([])
        with self.assertRaisesRegex(ValueError, 'listed'):
            attach_screenshots(self.root, self.output, self.cards)
        self.save([self.item])
        self.path.write_bytes(self.image + b'changed')
        with self.assertRaisesRegex(ValueError, 'digest'):
            attach_screenshots(self.root, self.output, self.cards)
        self.path.unlink()
        self.path.symlink_to('image-outside.png')
        with self.assertRaisesRegex(ValueError, 'linked'):
            attach_screenshots(self.root, self.output, self.cards)

    def test_rebuild_drops_stale_published_images(self):
        stale = self.output / PUBLISHED / 'stale.png'
        stale.parent.mkdir()
        stale.write_bytes(b'old')
        self.path.unlink()
        self.save([])
        attach_screenshots(self.root, self.output, self.cards)
        self.assertFalse(stale.exists())
