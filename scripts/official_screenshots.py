"""Validate and publish manually reviewed official screenshots for the daily board."""
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
from urllib.parse import urlsplit


ARCHIVE = Path('dashboard/official-media')
PUBLISHED = 'official-screenshots'
MAX_FILE = 2 * 1024 * 1024
MAX_TOTAL = 32 * 1024 * 1024
ASSET = re.compile(r'([a-z][a-z0-9-]{0,31})/([0-9a-f]{64})\.(png|jpg|webp)')
FIELDS = {'file', 'cards', 'source_url', 'reuse_url', 'credit', 'label', 'note'}


def public_https(value):
    if not isinstance(value, str) or re.search(r'[\s\\\x00-\x1f\x7f]', value):
        return False
    try:
        url = urlsplit(value)
        return url.scheme == 'https' and bool(url.hostname) and url.username is None
    except ValueError:
        return False


def image_signature(data, extension):
    if extension == 'png':
        return data.startswith(b'\x89PNG\r\n\x1a\n')
    if extension == 'jpg':
        return data.startswith(b'\xff\xd8\xff') and data.endswith(b'\xff\xd9')
    return data.startswith(b'RIFF') and data[8:12] == b'WEBP'


def attach_screenshots(root, output, cards):
    """Attach only to explicitly reviewed card IDs. Do not change receipt facts."""
    archive = root / ARCHIVE
    index = archive / 'index.json'
    entries = json.loads(index.read_text(encoding='utf-8')) if index.exists() else []
    if not isinstance(entries, list):
        raise ValueError('Official screenshot index must be an array')
    paths = {}
    media = defaultdict(list)
    card_map = {card['id']: card for card in cards}
    total = 0
    for entry in entries:
        if not isinstance(entry, dict) or entry.keys() != FIELDS:
            raise ValueError('Invalid official screenshot index fields')
        name = entry['file']
        match = ASSET.fullmatch(name) if isinstance(name, str) else None
        if not match or name in paths:
            raise ValueError(f'Invalid or repeated screenshot path: {name}')
        browser, digest, extension = match.groups()
        targets = entry['cards']
        if (not isinstance(targets, list) or not targets or
                any(not isinstance(target, str) or target not in card_map or
                    card_map[target]['browser'] != browser for target in targets) or
                len(set(targets)) != len(targets)):
            raise ValueError(f'Invalid screenshot card IDs: {name}')
        if not all(public_https(entry[key]) for key in ('source_url', 'reuse_url')):
            raise ValueError(f'Screenshot requires public HTTPS source and reuse terms: {name}')
        if not all(isinstance(entry[key], str) and entry[key].strip() for key in ('credit', 'label', 'note')):
            raise ValueError(f'Screenshot requires credit, label and scope note: {name}')
        directory = archive / 'assets'
        path = directory / name
        if (any(p.is_symlink() for p in (root / 'dashboard', archive, directory, path.parent, path)) or
                not path.is_file() or path.stat().st_size > MAX_FILE):
            raise ValueError(f'Screenshot missing, linked or larger than 2 MiB: {name}')
        total += path.stat().st_size
        if total > MAX_TOTAL:
            raise ValueError('Official screenshots exceed the 32 MiB archive budget')
        data = path.read_bytes()
        if not image_signature(data, extension) or sha256(data).hexdigest() != digest:
            raise ValueError(f'Screenshot format or digest does not match: {name}')
        paths[name] = data
        for target in targets:
            media[target].append(dict(type='image', url=entry['source_url'],
                                      archive_path=f'{PUBLISHED}/{name}', reuse_url=entry['reuse_url'],
                                      credit=entry['credit'], label=entry['label'], note=entry['note']))
    if any(p.is_file() and p.relative_to(archive / 'assets').as_posix() not in paths
           for p in (archive / 'assets').rglob('*')):
        raise ValueError('Official screenshot assets must be listed in the index')

    destination = output / PUBLISHED
    if destination.exists():
        shutil.rmtree(destination)
    for name, data in paths.items():
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    for card_id, images in media.items():
        card_map[card_id]['media'].extend(images)
