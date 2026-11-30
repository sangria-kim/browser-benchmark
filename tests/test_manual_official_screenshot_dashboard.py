import base64
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from scripts.import_official_screenshot import add_entry, read_board, read_packet
from scripts.official_screenshots import ARCHIVE, attach_screenshots


class ManualOfficialScreenshotTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.archive = self.root / ARCHIVE
        self.archive.mkdir(parents=True)
        self.index = self.archive / 'index.json'
        self.index.write_text('[]\n')
        self.registration = self.root / 'registration.json'
        self.image64 = ('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/'
                        'x8AAwMCAO+aAioAAAAASUVORK5CYII=')
        self.image = base64.b64decode(self.image64)
        self.digest = sha256(self.image).hexdigest()
        self.asset = f'firefox/{self.digest}.png'
        self.card = 'daily-2026-11-29-feature-1'
        self.second = 'daily-2026-11-30-feature-1'
        self.board = {self.card: 'firefox', self.second: 'firefox', 'other': 'edge'}
        self.entry = dict(file=self.asset, cards=[self.card], label='Picker', note='Android',
                          source_url='https://example.org/source', reuse_url='https://example.org/license',
                          credit='Publisher')

    def packet(self, **overrides):
        value = dict(version=1, browser='firefox', sha256=self.digest, ext='png', entry=self.entry,
                     image_base64=self.image64)
        self.registration.write_text(json.dumps({**value, **overrides}))
        return read_packet(self.registration)

    def test_import_publishes_exact_cards_and_keeps_only_one_file(self):
        self.assertEqual('registered locally', add_entry(self.root, self.packet(), self.board))
        self.assertEqual('already registered', add_entry(self.root, self.packet(), self.board))
        add_entry(self.root, self.packet(entry={**self.entry, 'cards': [self.second]}), self.board)
        self.assertEqual([{**self.entry, 'cards': [self.card, self.second]}], json.loads(self.index.read_text()))
        cards = [dict(id=key, browser=value, media=[]) for key, value in self.board.items()]
        attach_screenshots(self.root, self.root / 'dist', cards)
        rendered = self.root / 'dist/official-screenshots' / self.asset
        self.assertEqual(self.image, rendered.read_bytes())
        self.assertEqual([1, 1, 0], [len(card['media']) for card in cards])

    def test_rejects_forged_hash_invalid_path_and_missing_card(self):
        for overrides in (dict(sha256='0' * 64), dict(image_base64='aA=='),
                          dict(entry={**self.entry, 'file': '../outside.png'})):
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                self.packet(**overrides)
        for card in ('missing', 'other'):
            with self.assertRaisesRegex(ValueError, 'Card not found'):
                add_entry(self.root, self.packet(entry={**self.entry, 'cards': [card]}), self.board)
        self.assertEqual('[]\n', self.index.read_text())
        self.assertFalse((self.archive / 'assets').exists())

    def test_keeps_original_metadata_on_duplicate(self):
        add_entry(self.root, self.packet(), self.board)
        with self.assertRaisesRegex(ValueError, 'metadata differs'):
            add_entry(self.root, self.packet(entry={**self.entry, 'cards': [self.second], 'credit': 'Other'}),
                      self.board)
        self.assertEqual([self.entry], json.loads(self.index.read_text()))

    def test_board_must_use_the_current_commit(self):
        html = self.root / 'index.html'
        payload = dict(source=dict(sha='abc'), cards=[dict(id=self.card, browser='firefox')], detail_cards=[])
        html.write_text('<script id="daily-data" type="application/json">' + json.dumps(payload) + '</script>')
        self.assertEqual({self.card: 'firefox'}, read_board(html, 'abc'))
        with self.assertRaisesRegex(ValueError, 'current commit'):
            read_board(html, 'def')

    def test_documented_recovery_handles_interruptions_before_and_after_index_replace(self):
        image = self.archive / 'assets' / self.asset
        lock = self.archive / '.import-lock'
        image.parent.mkdir(parents=True)
        image.write_bytes(self.image)
        lock.touch()
        with self.assertRaises(FileExistsError):
            add_entry(self.root, self.packet(), self.board)
        # Before index replace, put only the new unindexed file outside the archive.
        image.rename(self.root / 'interrupted-image.png')
        lock.rename(self.root / 'interrupted-lock')
        self.assertEqual('registered locally', add_entry(self.root, self.packet(), self.board))
        # After index replace, the registered file must stay in place.
        lock.touch()
        lock.rename(self.root / 'second-interrupted-lock')
        self.assertEqual('already registered', add_entry(self.root, self.packet(), self.board))
        self.assertEqual([self.entry], json.loads(self.index.read_text()))
        self.assertEqual(self.image, image.read_bytes())
