"""Read-only audit of a managed collection root. Never use age as permission to delete."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import time

from pipeline.collectors.browser import body_store

GIB = 1024 ** 3
DAY = 86400
GRACE_DAYS = {'daily': 7, 'weekly_reconcile': 28}


def budget(free_bytes, tree_bytes, cache_bytes):
    """Cheap check for the runner. Only optional work may be deferred here."""
    warnings = []
    if free_bytes < 20 * GIB:
        warnings.append('check_required_space' if free_bytes < 10 * GIB else 'low_free_space')
    if tree_bytes >= 8 * GIB:
        warnings.append('defer_optional_trees' if tree_bytes >= 12 * GIB else 'large_worktrees')
    if cache_bytes >= 4 * GIB:
        warnings.append('review_unreferenced_bodies' if cache_bytes >= 6 * GIB else 'large_cache')
    return dict(free_bytes=free_bytes, tree_bytes=tree_bytes, cache_bytes=cache_bytes,
                allow_optional=free_bytes >= 10 * GIB and tree_bytes < 12 * GIB, warnings=warnings)


def _directories(parent):
    if parent.is_symlink():
        raise ValueError('Linked storage directory: ' + parent.name)
    if not parent.exists():
        return []
    result = []
    for path in parent.iterdir():
        if path.is_symlink():
            raise ValueError('Linked storage entry: ' + path.name)
        if path.is_dir():
            result.append(path)
    return sorted(result)


def _size(folder):
    """Logical bytes. Skip links, including links in checked-out code."""
    with os.scandir(folder) as entries:
        total = 0
        for entry in entries:
            if entry.is_dir(follow_symlinks=False):
                total += _size(entry.path)
            elif entry.is_file(follow_symlinks=False):
                total += entry.stat(follow_symlinks=False).st_size
        return total


def _metadata(path, name):
    if path.is_symlink():
        raise ValueError('Linked storage metadata')
    if not path.exists():
        return {}
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError('Invalid storage metadata')
    data = json.loads(path.read_bytes())
    if not isinstance(data, dict) or data.get('run_id') != name:
        raise ValueError('Unexpected run identity: ' + name)
    return data


def _digest(path):
    sha = hashlib.sha256()
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError('Nonregular body')
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            sha.update(block)
    return sha.hexdigest()


def report(root):
    """Audit referenced bytes across all phases, including parked worktrees.

    This is a point-in-time diagnostic. The age of a blob is not the time
    since its last reference. No part of this report is a deletion list.
    """
    root = Path(root).absolute()
    if root.resolve() != root or not root.is_dir():
        raise ValueError('Invalid storage root')
    runs, records, pool = root / 'runs', root / 'records', root / 'pool'
    store = pool / 'store.git'
    if records.is_symlink() or pool.is_symlink() or store.is_symlink():
        raise ValueError('Linked management directory')
    trees = {p.name: _size(p) for p in _directories(pool / 'trees')}
    run_dirs = {p.name: p for p in _directories(runs) if not p.name.startswith('.')}
    names = set(trees) | set(run_dirs) | {p.stem for p in records.glob('*.json')}
    inventory, references, errors = [], {}, []
    for name in sorted(names):
        rec = _metadata(records / (name + '.json'), name)
        row = {key: rec.get(key) for key in ('mode', 'cutoff', 'parent', 'reason', 'phase',
                                             'commit', 'head', 'last_error', 'free_bytes')}
        row.update(run_id=name, worktree_bytes=trees.get(name, 0), materialized=name in trees,
                   private_bytes=_size(run_dirs[name]) if name in run_dirs else 0)
        inventory.append(row)
        if name not in run_dirs:
            errors.append(dict(run_id=name, issue='missing_run_directory'))
            continue
        run = run_dirs[name]
        state = _metadata(run / 'feature-run.json', name)
        row['status'] = state.get('status')
        row['mode'] = row['mode'] or state.get('mode')
        row['cutoff'] = row['cutoff'] or state.get('cutoff')
        row['grace_days'] = GRACE_DAYS.get(row['mode'], max(GRACE_DAYS.values()))
        try:
            refs = dict(body_store.iter_references(run))
            for sha, size in refs.items():
                if references.setdefault(sha, size) != size:
                    errors.append(dict(run_id=name, sha256=sha, issue='conflicting_reference_lengths'))
            row.update(body_store.cache_stats(run))
            body_store.verify_checkpoint_refs(run, refs)
        except (ValueError, OSError, KeyError, TypeError, AttributeError):
            errors.append(dict(run_id=name, issue='invalid_references'))

    now = time.time()
    bodies = runs / body_store.POOL
    shards = _directories(bodies)
    quarantine = sum(p.lstat().st_size for p in bodies.glob('.corrupt-*') if p.is_file())
    cache_bytes = quarantine
    blob_count = protected_bytes = 0
    orphan = []
    for shard in shards:
        for path in sorted(shard.iterdir()):
            info = path.lstat()
            sha = path.name
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid()
                    or not re.fullmatch('[0-9a-f]{64}', sha) or shard.name != sha[:2]):
                errors.append(dict(issue='unexpected_cache_entry'))
                continue
            blob_count += 1
            cache_bytes += info.st_size
            expected = references.pop(sha, None)
            if _digest(path) != sha or (expected is not None and expected != info.st_size):
                errors.append(dict(sha256=sha, issue='body_mismatch'))
            elif expected is None:
                age = max(0, int((now - info.st_mtime) / DAY))
                orphan.append(dict(sha256=sha, bytes=info.st_size, age_days=age))
            else:
                protected_bytes += info.st_size
    errors.extend(dict(sha256=sha, issue='missing_body') for sha in sorted(references))
    result = budget(shutil.disk_usage(root).free, sum(trees.values()), cache_bytes)
    # There is no release timestamp or known last scope for an orphan.
    # Apply the longest grace even for review, and hold all on any error.
    review = [o for o in orphan if o['age_days'] >= max(GRACE_DAYS.values())] if not errors else []
    result.update(worktree_count=len(trees), runs=inventory, body_count=blob_count,
                  git_store_bytes=_size(store) if store.exists() else 0, quarantine_bytes=quarantine,
                  private_run_bytes=sum(row['private_bytes'] for row in inventory),
                  referenced_bytes=protected_bytes, errors=errors,
                  unreferenced_count=len(orphan), unreferenced_bytes=sum(o['bytes'] for o in orphan),
                  review_only=review, deletion_enabled=False)
    return result
