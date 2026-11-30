"""Add a privately reviewed screenshot form export to the local media archive."""
import argparse
import base64
import binascii
from hashlib import sha256
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import subprocess
from tempfile import NamedTemporaryFile

from scripts.official_screenshots import ARCHIVE, ASSET, FIELDS, MAX_FILE, MAX_TOTAL, image_signature, public_https


LIMITS = {'source_url': 2000, 'reuse_url': 2000, 'credit': 300, 'label': 300, 'note': 1000}
MAX_PACKET = 3 * 1024 * 1024


class BoardData(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_data = False
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag == 'script' and dict(attrs).get('id') == 'daily-data':
            self.in_data = True

    def handle_endtag(self, tag):
        if tag == 'script':
            self.in_data = False

    def handle_data(self, data):
        if self.in_data:
            self.parts.append(data)


def read_packet(path):
    with path.open('rb') as f:
        raw = f.read(MAX_PACKET + 1)
    if len(raw) > MAX_PACKET:
        raise ValueError('Registration file exceeds 3 MiB')
    packet = json.loads(raw)
    if (not isinstance(packet, dict) or
            packet.keys() != {'version', 'browser', 'sha256', 'ext', 'entry', 'image_base64'} or
            type(packet['version']) is not int or packet['version'] != 1):
        raise ValueError('Invalid registration file format')
    entry = packet['entry']
    if not isinstance(entry, dict) or entry.keys() != FIELDS:
        raise ValueError('Invalid screenshot fields')
    match = ASSET.fullmatch(entry['file']) if isinstance(entry['file'], str) else None
    if not match or match.groups() != (packet['browser'], packet['sha256'], packet['ext']):
        raise ValueError('Invalid screenshot filename')
    cards = entry['cards']
    if not isinstance(cards, list) or len(cards) != 1 or not isinstance(cards[0], str) or not cards[0]:
        raise ValueError('Select exactly one rendered card')
    for field, limit in LIMITS.items():
        value = entry[field]
        if not isinstance(value, str) or not value.strip() or len(value) > limit:
            raise ValueError(f'Invalid {field}')
    if not all(public_https(entry[key]) for key in ('source_url', 'reuse_url')):
        raise ValueError('Use public HTTPS source and reuse URLs')
    try:
        image = base64.b64decode(packet['image_base64'], validate=True)
    except (ValueError, binascii.Error, TypeError) as error:
        raise ValueError('Invalid screenshot bytes') from error
    if (not image or len(image) > MAX_FILE or sha256(image).hexdigest() != packet['sha256'] or
            not image_signature(image, packet['ext'])):
        raise ValueError('Incorrect image type, size or SHA-256')
    return entry, packet['browser'], image


def read_board(path, head):
    reader = BoardData()
    reader.feed(path.read_text(encoding='utf-8'))
    if not reader.parts:
        raise ValueError('Build the dashboard before importing')
    board = json.loads(''.join(reader.parts))
    if board['source']['sha'] != head:
        raise ValueError('Build the dashboard again on the current commit')
    return {card['id']: card['browser'] for card in board['cards'] + board['detail_cards']}


def add_entry(root, packet, board):
    entry, browser, image = packet
    target = entry['cards'][0]
    if board.get(target) != browser:
        raise ValueError('Card not found in the current board or browser differs')
    archive = root / ARCHIVE
    assets = archive / 'assets'
    index = archive / 'index.json'
    path = assets / entry['file']
    if any(p.is_symlink() for p in (root / 'dashboard', archive, assets, index, path.parent, path)):
        raise ValueError('The archive, index and asset cannot be symbolic links')
    lock = archive / '.import-lock'
    with lock.open('x'):
        pass
    created = False
    temp_path = None
    try:
        index_text = index.read_text(encoding='utf-8')
        entries = json.loads(index_text)
        if not isinstance(entries, list):
            raise ValueError('Invalid official screenshot index')
        found = next((item for item in entries if item['file'] == entry['file']), None)
        if found:
            if path.read_bytes() != image:
                raise ValueError('The archived bytes do not match this submission')
            if any(found[key] != entry[key] for key in ('source_url', 'reuse_url', 'credit')):
                raise ValueError('Source or reuse metadata differs from the archived entry; review it manually')
            if target in found['cards']:
                return 'already registered'
            found['cards'].append(target)
        else:
            total = sum(item.stat().st_size for item in assets.rglob('*') if item.is_file())
            if total + len(image) > MAX_TOTAL:
                raise ValueError('Official screenshots exceed the 32 MiB archive budget')
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open('xb') as f:
                created = True
                f.write(image)
            entries.append(entry)
        with NamedTemporaryFile('w', encoding='utf-8', dir=archive, delete=False) as f:
            temp_path = Path(f.name)
            f.write(json.dumps(entries, ensure_ascii=False, indent=2) + '\n')
        if index.read_text(encoding='utf-8') != index_text:
            raise ValueError('The archive changed during import; review the latest version and retry')
        os.replace(temp_path, index)
        created = False
        return 'registered locally'
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
        if created:
            path.unlink()
        lock.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('registration', type=Path)
    parser.add_argument('--board', type=Path, default=Path('dist/index.html'))
    parser.add_argument('--confirm-reviewed', action='store_true',
                        help='Confirm the image, official source, reuse terms, scope and privacy were reviewed')
    args = parser.parse_args()
    if not args.confirm_reviewed:
        parser.error('Review the image and reuse terms before passing --confirm-reviewed')
    root = Path(__file__).resolve().parents[1]
    try:
        head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=root, text=True).strip()
        print(add_entry(root, read_packet(args.registration), read_board(args.board, head)))
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()
