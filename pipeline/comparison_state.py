"""Versioned, private comparison inputs for a single managed collection dataset."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import stat
import tempfile

from pipeline.run_daily import digest, durable, encoded, run_lock, sync_dir
from pipeline.temporal import instant

MARKER = '.managed-baselines-v1'
SNAPSHOT = '.comparison-input-v1.json'
STORE = '.comparison-v1'


def _private(path, *, directory=False):
    info = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if (path.absolute() != path.resolve() or not expected(info.st_mode)
            or info.st_uid != os.getuid() or (not directory and info.st_nlink != 1)):
        raise ValueError('Unsafe comparison state path')
    return path


def _legacy(private, repository):
    """Import one selected checkout. Never guess which sibling represents the dataset."""
    key = digest(str(Path(repository).resolve()).encode())
    chrome = private / ('.browser-benchmark-comparison-' + str(os.getuid())) / (key + '.json')
    folder = private / ('.feature-enrichment-' + key)
    if not os.path.lexists(chrome) and not os.path.lexists(folder):
        raise ValueError('No comparison inputs for the selected repository')
    facts, history = {}, {}
    if os.path.lexists(chrome):
        facts = json.loads(_private(chrome).read_bytes())
        if not isinstance(facts, dict):
            raise ValueError('Invalid ChromeStatus history')
        for item in facts.values():
            if (not isinstance(item, dict) or not isinstance(item.get('facts'), str)
                    or not isinstance(item.get('cutoff'), str)):
                raise ValueError('Invalid ChromeStatus facts')
            instant(item['cutoff'])
    if os.path.lexists(folder):
        for path in _private(folder, directory=True).glob('*.json'):
            rows = json.loads(_private(path).read_bytes())
            if not isinstance(rows, dict):
                raise ValueError('Invalid feature enrichment history')
            for url, row in rows.items():
                if url == 'retry_after':
                    instant(row)
                elif (not isinstance(row, dict) or not isinstance(row.get('tried', {}), dict)
                      or not isinstance(row.get('features', []), list)
                      or not all(isinstance(fid, str) for fid in row.get('features', []))):
                    raise ValueError('Invalid feature enrichment entry')
            history[path.stem] = rows
    if not facts and not history:
        raise ValueError('Empty comparison seed, use explicit empty initialization')
    return dict(repository=key, chrome=facts, history=history)


def _save(path, data):
    durable(path, encoded(dict(data=data, checksum=digest(encoded(data)))))


def _load(path):
    raw = json.loads(_private(path).read_bytes())
    if (not isinstance(raw, dict) or not isinstance(raw.get('data'), dict)
            or digest(encoded(raw['data'])) != raw.get('checksum')):
        raise ValueError('Comparison history checksum mismatch')
    return raw['data']


def _current(runs):
    folder = _private(runs / STORE, directory=True)
    if folder.stat().st_mode & 0o077:
        raise ValueError('Comparison state directory must be private')
    return folder / 'current.json'


def initialize(runs, *, legacy_private=None, legacy_repository=None):
    """Explicit setup. Repeating setup cannot reset history or merge different seeds."""
    runs = Path(runs).absolute()
    if (legacy_private is None) != (legacy_repository is None):
        raise ValueError('Specify both the legacy state and its repository')
    runs.mkdir(mode=0o700, exist_ok=True, parents=True)
    _private(runs, directory=True)
    with run_lock(runs / STORE, wait=True):
        initial = dict(repository=None, chrome={}, history={})
        if legacy_private is not None:
            # Do not capture a partially updated set from an active old collector.
            with run_lock(Path(legacy_repository).resolve() / '.collector-owner'):
                initial = _legacy(Path(legacy_private).absolute(), legacy_repository)
        seed = digest(encoded([str(runs), initial]))
        if os.path.lexists(runs / STORE):
            path = _current(runs)
            if not os.path.lexists(path):
                raise ValueError('Restore missing comparison history before initialization')
            current = _load(path)
            if legacy_private is not None and current['seed'] != seed:
                raise ValueError('Conflicting comparison seed')
            return
        if any(runs.glob('*/' + SNAPSHOT)):
            raise ValueError('Restore missing comparison history before initialization')
        # Publish only a complete seed. An interrupted write must not claim STORE.
        with tempfile.TemporaryDirectory(dir=runs, prefix='.pending-comparison-') as stage:
            folder = Path(stage)
            _save(folder / 'current.json', dict(initial, seed=seed))
            folder.rename(runs / STORE)
            sync_dir(runs)


def _enabled(run):
    marker = run / MARKER
    if not os.path.lexists(marker):
        if os.path.lexists(run / SNAPSHOT):
            raise ValueError('Missing comparison marker')
        return False
    if _private(marker).read_bytes() != b'1\n':
        raise ValueError('Invalid comparison marker')
    return True


def pin(run):
    """Freeze the input for this run before collection, or verify an existing pin."""
    run = Path(run).absolute()
    if not _enabled(run):
        raise ValueError('Managed comparison marker required')
    with run_lock(run.parent / STORE, wait=True):
        path = run / SNAPSHOT
        current = _load(_current(run.parent))
        if not os.path.lexists(path):
            if os.path.lexists(run / 'feature-run.json'):
                raise ValueError('Cannot repin an existing run')
            _save(path, dict(current, run_id=run.name))
        frozen = _load(path)
        if frozen['run_id'] != run.name or frozen['seed'] != current['seed']:
            raise ValueError('Comparison input belongs to a different run or dataset')
        return digest(encoded(frozen))


class Snapshot:
    """Use pinned evidence. Merge only incremental updates with the latest writer."""

    def __init__(self, run):
        self.current = _current(run.parent)
        self.initial = _load(run / SNAPSHOT)
        if self.initial['run_id'] != run.name:
            raise ValueError('Comparison input belongs to a different run')
        self.latest()

    def latest(self):
        current = _load(self.current)
        if self.initial['seed'] != current['seed']:
            raise ValueError('Comparison dataset changed')
        return current

    @contextmanager
    def update(self):
        with run_lock(self.current.parent, wait=True):
            current = self.latest()
            yield current
            _save(self.current, current)

    def record_chrome(self, observed):
        with self.update() as current:
            for revision, value in observed.items():
                known = current['chrome'].setdefault(revision, value)
                # Concurrent daily and weekly observations can differ in cutoff alone.
                if known['facts'] != value['facts']:
                    raise ValueError('Conflicting first ChromeStatus observation. Use a fresh run.')

    def history(self, sid):
        frozen = self.initial['history'].get(sid, {})
        # A retry restriction applies immediately, even to older runs.
        live_wait = self.latest()['history'].get(sid, {}).get('retry_after')
        return dict(frozen, retry_after=live_wait) if live_wait else frozen


def snapshot(run):
    run = Path(run).absolute()
    return Snapshot(run) if _enabled(run) else None
