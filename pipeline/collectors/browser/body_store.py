"""Share immutable bytes only. URLs and observations remain in each run's checkpoint."""
import json
import os
from pathlib import Path
import re
import stat
import uuid

from pipeline.run_daily import digest, durable, encoded, run_lock


MARKER = '.shared-cache-v1'
REFS = 'body-refs-v1'
POOL = '.bodies-v1'


def _unlinked(path):
    absolute = path.absolute()
    # macOS exposes temporary directories under /var and /tmp.
    if len(absolute.parts) > 1 and absolute.parts[1] in ('var', 'tmp'):
        prefix = Path('/') / absolute.parts[1]
        if prefix.resolve() == Path('/private') / prefix.name:
            absolute = Path('/private') / absolute.relative_to('/')
    return path.resolve() == absolute


def _file(path):
    if not _unlinked(path) or not path.is_file():
        raise ValueError('Missing or unsafe cache file: ' + path.name)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise ValueError('Unsafe cache file: ' + path.name)
        return stream.read()


def _directory(path):
    if not _unlinked(path):
        raise ValueError('Linked body cache directory')
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError('Unsafe body cache directory')


def shared_run(browser):
    """Only the managed <run>/work/browser layout can opt in."""
    browser = Path(browser)
    if browser.name == 'browser' and browser.parent.name == 'work':
        run = browser.parent.parent
        marker = run / MARKER
        if os.path.lexists(marker):
            if _file(marker) != b'1\n' or run.name == POOL:
                raise ValueError('Invalid shared body cache marker')
            return run
        if os.path.lexists(browser / REFS):
            raise ValueError('Missing shared body cache marker')
    return None


def _validate_key(key):
    if not isinstance(key, str) or not re.fullmatch('[0-9a-f]{64}', key):
        raise ValueError('Invalid cached response checksum')


def _reference(path, run):
    _validate_key(path.name)
    ref = json.loads(_file(path))
    if (not isinstance(ref, dict) or ref.get('version') != 1 or ref.get('run_id') != run.name
            or ref.get('sha256') != path.name or type(ref.get('new')) is not bool
            or type(ref.get('length')) is not int or ref['length'] < 0):
        raise ValueError('Invalid response body reference')
    return ref


def _verified(path, key, size=None):
    raw = _file(path)
    if (size is not None and len(raw) != size) or digest(raw) != key:
        raise ValueError('Cached response checksum mismatch')
    return raw


def read_body(browser, key):
    """A blob name alone never authorizes a read from another run."""
    _validate_key(key)
    browser = Path(browser)
    run = shared_run(browser)
    if run is None:
        return _verified(browser / 'cache' / key, key)
    ref = _reference(browser / REFS / key, run)
    return _verified(run.parent / POOL / key[:2] / key, key, ref['length'])


def store_body(browser, raw, *, stage=None):
    """Publish verified bytes before their reference. Handoffs stage refs privately."""
    browser = Path(browser)
    target = browser if stage is None else Path(stage)
    key = digest(raw)
    run = shared_run(browser)
    if run is None:
        path = target / 'cache' / key
        if os.path.lexists(path):
            _verified(path, key, len(raw))
        else:
            if not _unlinked(path.parent):
                raise ValueError('Linked local cache directory')
            durable(path, raw)
        return key

    pool = run.parent / POOL
    blob = pool / key[:2] / key
    ref = target / REFS / key
    _directory(pool)
    # No network operations under this lock. A crash before the ref write
    # leaves an unreferenced blob, never a checkpoint pointing at partial data.
    with run_lock(pool, wait=True):
        _directory(blob.parent)
        _directory(ref.parent)
        old = _reference(ref, run) if os.path.lexists(ref) else None
        if old is not None and old['length'] != len(raw):
            raise ValueError('Cached response reference length mismatch')
        created = not os.path.lexists(blob)
        if not created and _file(blob) != raw:
            # Preserve corrupt evidence separately. Repair only from freshly
            # supplied, exact bytes under the correct key, never on a read.
            blob.rename(pool / ('.corrupt-' + key + '-' + uuid.uuid4().hex))
            created = True
        if created:
            durable(blob, raw)
            _verified(blob, key, len(raw))
        if old is None:
            durable(ref, encoded(dict(version=1, run_id=run.name, sha256=key,
                                      length=len(raw), new=created)))
    return key


def _references(run):
    run = Path(run)
    browser = run / 'work/browser'
    refs = browser / REFS
    if shared_run(browser) is not None and os.path.lexists(refs):
        if not _unlinked(refs) or not refs.is_dir():
            raise ValueError('Unsafe body reference directory')
        for path in sorted(refs.iterdir()):
            if not path.name.startswith('.pending-'):
                yield _reference(path, run)


def iter_references(run):
    """List (digest, bytes) for monitoring, without opening every response."""
    for ref in _references(run):
        yield ref['sha256'], ref['length']


def verify_checkpoint_refs(run, refs):
    """An existing pool blob cannot replace a missing per-run reference."""
    browser = Path(run) / 'work/browser'
    if shared_run(browser) is None:
        return
    if not _unlinked(browser):
        raise ValueError('Linked checkpoint directory')
    for path in browser.glob('*-progress.json'):
        data = json.loads(_file(path))
        proofs = data.get('apple_release_one', {}).get('requests', {})
        for rows in (data['responses'], proofs):
            for record in rows.values():
                key = record['sha256']
                if key not in refs or record.get('length', refs[key]) != refs[key]:
                    raise ValueError('Checkpoint body reference missing or invalid')


def cache_stats(run):
    totals = dict(new_bytes=0, reused_bytes=0, body_count=0)
    for ref in _references(run):
        totals['new_bytes' if ref['new'] else 'reused_bytes'] += ref['length']
        totals['body_count'] += 1
    return totals


def export_run_cache(run):
    """Restore the legacy layout for an offline rollback; keep the refs intact."""
    browser = Path(run) / 'work/browser'
    if shared_run(browser) is None:
        raise ValueError('Expected a shared cache run')
    refs = dict(iter_references(run))
    verify_checkpoint_refs(run, refs)
    local = browser / 'cache'
    _directory(local)
    count = 0
    for key, size in refs.items():
        raw = read_body(browser, key)
        if not os.path.lexists(local / key):
            durable(local / key, raw)
        _verified(local / key, key, size)
        count += 1
    return count
