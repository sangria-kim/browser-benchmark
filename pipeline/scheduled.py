"""Bounded private workspace for scheduled collection. Never push or merge."""
import argparse
from contextlib import nullcontext
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import uuid

from pipeline import browser_status, collect, comparison_state, daily_status, receipt_history, weekly_status
from pipeline.collectors.browser import body_store
from pipeline.run_daily import CODE_REPOSITORY, digest, durable, encoded, git, require_external, run_lock, sync_dir
from pipeline.storage_report import GIB, budget, report
from pipeline.temporal import SEOUL, instant
from pipeline.worktree_pool import Pool, PoolFull

ORIGIN = 'https://github.com/sangria-kim/browser-benchmark.git'
INPUTS = ('chrome-review-ledger', 'reviewed-attributions', 'brave-release-metadata')
WRITES = ('save-browser', 'save-item', 'incomplete')
MODES = ('daily', 'weekly_reconcile')


def _check(condition, message):
    if not condition:
        raise ValueError(message)


def _folder(path, create=False):
    _check(path.resolve() == path, 'Use an absolute private path without links')
    if create:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.stat()
    _check(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077,
           'Private directory must be owned by the current user and mode 0700')
    return path


def _raw(path, *, internal_links=None):
    info = path.lstat()
    _check(path.resolve() == path and stat.S_ISREG(info.st_mode)
           and info.st_uid == os.getuid(), 'Unsafe private input: ' + path.name)
    if info.st_nlink != 1:
        _check(internal_links is not None, 'Linked private input: ' + path.name)
        key = (info.st_dev, info.st_ino, info.st_nlink)
        internal_links[key] = internal_links.get(key, 0) + 1
    return path.read_bytes()


def scope(mode, cutoff):
    when = instant(cutoff).astimezone(SEOUL)
    _check(mode in MODES and not re.search(r'[.,]\d*[1-9]', cutoff), 'Invalid scheduled mode or cutoff')
    if mode == 'daily':
        daily_status.scheduled_cutoff(cutoff)
    else:
        _check(when.weekday() == 6 and when.hour == 10 and not (when.minute or when.second or when.microsecond),
               'Weekly cutoff must be Sunday 10:00 KST')
    name = ('daily' if mode == 'daily' else 'weekly') + when.strftime('-%Y%m%d-%H%M')
    return name, when.isoformat()


def _invoke(tree, run, options):
    # Both code and data must use the pinned Git commit, even after the launcher updates.
    env = {k: v for k, v in os.environ.items() if not k.startswith(('GIT_', 'PYTHON'))}
    args = [sys.executable, '-B', '-E', '-m', 'pipeline.run_daily', '--repository', str(tree),
            '--private-dir', str(run.parent), '--run-id', run.name, *options]
    proc = subprocess.run(args, cwd=tree, env=env, stdout=subprocess.PIPE, text=True)
    if proc.returncode == 2 and '--cutoff' in options:
        result = json.loads(proc.stdout)
        if result.get('collection_complete') is False:
            return result
    proc.check_returncode()
    return json.loads(proc.stdout) if proc.stdout.startswith('{') else proc.stdout.strip()


def _fingerprint(run):
    files, links = {}, {}
    for path in sorted(run.rglob('*')):
        _check(not path.is_symlink(), 'Unexpected link inside private run')
        if not path.is_dir():
            if path.parent == run / 'work/browser/cache':
                # A verified rollback export may be requested after parking.
                _check(digest(_raw(path)) == path.name, 'Exported body changed')
                continue
            # seal_source links snapshots to their immutable generation in this same run.
            rel = path.relative_to(run)
            internal = len(rel.parts) >= 3 and rel.parts[0] == 'work' and rel.parts[1] in (
                'candidates', 'enrichment', 'windows', 'generations')
            files[rel.as_posix()] = digest(_raw(path, internal_links=links if internal else None))
    _check(all(key[2] == count for key, count in links.items()), 'Unexpected external hard link')
    refs = dict(body_store.iter_references(run))
    body_store.verify_checkpoint_refs(run, refs)
    for key in refs:
        body_store.read_body(run / 'work/browser', key)
    return digest(encoded(files))


def _verify_source_bodies(tree, run, state, action, options):
    """Validate the selected writer's real responses even if its tree stayed open."""
    from pipeline.collectors.browser.collector import canonical
    sources, _ = collect.registered_sources(tree, state['sources'], mode=state['mode'])
    browser = run / 'work/browser'
    if action == 'save-browser':
        selected = options[options.index('--save-browser') + 1]
        sources = [s for s in sources if s['browser'] == selected]
    elif action == 'save-item':
        item = collect.load_config(Path(options[options.index('--save-item') + 1]))
        if item.get('source_id') is None:
            from pipeline.feature_item import selected_source
            sources = [selected_source(sources, item, None)[0]]
        else:
            sources = [s for s in sources if s['source_id'] == item['source_id']]
        _check(sources, 'Source outside the scheduled run')
    seen = {}
    for source in sources:
        sid = source['source_id']
        path = browser / (sid + '-progress.json')
        expected = state.get('response_digests', {}).get(sid)
        if action == 'resume' and sid not in state['source_results']:
            # The collector validates in-flight responses for a first attempt.
            continue
        if not os.path.lexists(path):
            _check(action in ('incomplete', 'resume') and expected is None
                   and state['source_results'].get(sid, {}).get('status') != 'complete',
                   'Missing response checkpoint: ' + sid)
            continue
        raw = _raw(path)
        _check(expected and digest(raw) == expected, 'Response inventory changed: ' + sid)
        data = json.loads(raw)
        checksum = data.pop('checkpoint_sha256', None)
        _check(checksum == digest(canonical(data)) and data['cutoff'] == state['cutoff']
               and data.get('context') == digest(encoded([state['workspace_id'], state['config_hash'], sid])),
               'Invalid response checkpoint: ' + sid)
        proofs = data.get('apple_release_one', {}).get('requests', {})
        for entries in (data['responses'], proofs):
            for row in entries.values():
                key = row['sha256']
                if key not in seen:
                    seen[key] = len(body_store.read_body(browser, key))
                _check(row.get('length', seen[key]) == seen[key], 'Invalid checkpoint body length')


def _needs_resume(run, state):
    if state['status'] != 'complete':
        return True
    return any('error' in job for sid in state['sources']
               for job in collect.read_jobs(run / 'work', state, sid))


def _published(tree, mode, cutoff, browsers):
    rel = browser_status.detail_path(mode, cutoff)
    receipt_history.verify_publication(tree, rel)
    detail = browser_status.read_current(tree, rel)
    if detail:
        browser_status.check_aggregate(tree, detail, {})
        from pipeline.normalize import validate_graph
        browser_status.check_effects(detail, browser_status.effect_index(validate_graph(tree)))
    if mode == 'daily':
        _, whole = daily_status.read_current(tree, cutoff)
    else:
        whole = weekly_status.read_current(tree, cutoff)
    return bool(whole and whole['status'] == 'complete' or
                detail and all(detail['browsers'][b]['status'] == 'complete' for b in (browsers or detail['browsers'])))


class Schedule:
    def __init__(self, root, remote=ORIGIN):
        self.root = Path(root).expanduser().absolute()
        require_external(CODE_REPOSITORY.resolve(), self.root.resolve())
        self.runs = self.root / 'runs'
        self.records = self.root / 'records'
        self.pool = Pool(self.root / 'pool', remote)
        self.identity = dict(version=1, root=str(self.root), remote=str(remote))

    def initialize(self, legacy_private=None, legacy_repository=None):
        _folder(self.root, create=True)
        if not self.pool.store.exists() and shutil.disk_usage(self.root).free < 3 * GIB:
            raise PoolFull('Not enough space to initialize the managed repository')
        with run_lock(self.root):
            marker = self.root / 'schedule.json'
            if os.path.lexists(marker):
                _check(json.loads(_raw(marker)) == self.identity, 'Different scheduler identity')
            else:
                _check(not any(self.root.iterdir()), 'Use a new dedicated private directory')
                durable(marker, encoded(self.identity))
            _folder(self.runs, True)
            _folder(self.records, True)
            comparison_state.initialize(self.runs, legacy_private=legacy_private, legacy_repository=legacy_repository)
            return dict(root=str(self.root), main=self.pool.prepare())

    def check(self):
        for path in (self.root, self.runs, self.records):
            _folder(path)
        _check(json.loads(_raw(self.root / 'schedule.json')) == self.identity, 'Wrong scheduler directory')

    def _path(self, name):
        _check(re.fullmatch(r'(daily|weekly)-[0-9]{8}-[0-9]{4}(-[0-9a-f]{20})?', name), 'Invalid managed ID')
        return self.records / (name + '.json')

    def _load(self, name):
        rec = json.loads(_raw(self._path(name)))
        prefix, cutoff = scope(rec['mode'], rec['cutoff'])
        _check(rec['run_id'] == name and name.startswith(prefix) and cutoff == rec['cutoff']
               and rec['repository'] == str(self.pool.tree(name)), 'Wrong run descriptor')
        return rec

    def _store(self, rec, phase, error=None):
        rec.update(phase=phase, last_error=error, free_bytes=shutil.disk_usage(self.root).free)
        durable(self._path(rec['run_id']), encoded(rec))

    def _budget(self):
        trees = cache = 0
        unknown = []
        for path in self.records.glob('*.json'):
            try:
                item = self._load(path.stem)
                if self.pool.tree(path.stem).is_dir():
                    trees += item.get('tree_bytes', 0)
                cache += item.get('new_bytes', 0)
            except (ValueError, OSError, TypeError, KeyError):
                # Never discard a damaged run or block unrelated scheduled work.
                unknown.append(path.name)
        result = budget(shutil.disk_usage(self.root).free, trees, cache)
        if unknown:
            result.update(unknown_records=sorted(unknown), allow_optional=False)
            result['warnings'].append('incomplete_usage_estimate')
        return result

    def _initialize_run(self, rec, payloads):
        run = _folder(self.runs / rec['run_id'], True)
        expected = {comparison_state.MARKER: b'1\n', body_store.MARKER: b'1\n'}
        expected.update({key + '.json': value for key, value in payloads.items()})
        for path in run.iterdir():
            if path.name in expected or path.name == comparison_state.SNAPSHOT:
                continue
            # A killed durable() can leave its private mkstemp file. Preserve
            # it without treating it as a committed input or following links.
            _check(re.fullmatch(r'\.pending-[a-zA-Z0-9_-]+', path.name)
                   and not path.lstat().st_mode & 0o077, 'Unknown data in unfinished setup')
            _raw(path)
        for key, raw in expected.items():
            if os.path.lexists(run / key):
                _check(_raw(run / key) == raw, 'Setup input changed')
            else:
                durable(run / key, raw)
        rec['baseline'] = comparison_state.pin(run)
        self._store(rec, 'pending')

    def collect(self, mode, cutoff, *, parent=None, reason=None, browsers=(), inputs=None, keep=False):
        self.check()
        prefix, cutoff = scope(mode, cutoff)
        _check(bool(parent) == bool(reason) and (parent or not browsers), 'Name the parent and reason for a retry')
        payloads = {}
        for key, source in (inputs or {}).items():
            _check(key in INPUTS, 'Unknown collection input')
            payloads[key] = _raw(Path(source).absolute())
        request = dict(mode=mode, cutoff=cutoff, parent=parent, browsers=sorted(set(browsers)),
                       inputs={k: digest(v) for k, v in payloads.items()})
        with run_lock(self.root / prefix):
            name = prefix
            if parent:
                previous = self._load(parent)
                _check((previous['mode'], previous['cutoff']) == (mode, cutoff), 'Different parent cutoff')
                name += '-' + digest(encoded(request))[:20]
            if os.path.lexists(self._path(name)):
                rec = self._load(name)
                _check(all(rec[k] == value for k, value in request.items()),
                       'Changed inputs require an explicit follow-up at the same cutoff')
                if rec['phase'] == 'settling':
                    return self._settle(rec)
                if rec['phase'] in ('retired', 'settled'):
                    return dict(run=rec, duplicate=True)
            else:
                run = self.runs / name
                _check(not os.path.lexists(run), 'Unowned run directory')
                commit = self.pool.prepare()
                rec = dict(request, run_id=name, reason=reason, commit=commit, head=commit,
                           repository=str(self.pool.tree(name)), free_before=shutil.disk_usage(self.root).free)
                self._store(rec, 'initializing')
            if rec['phase'] == 'initializing':
                self._initialize_run(rec, payloads)
            return self._execute(rec, 'collect', [], keep)

    def _settle(self, rec):
        # Persist the verified disposition before a potentially interrupted return.
        self._store(rec, 'settling')
        self.pool.release(rec['run_id'], rec['commit'])
        self._store(rec, 'settled')
        return dict(run=rec, already_published=True)

    def _save_during_collection(self, rec, options):
        # Only the single-item writer can run alongside collection. It verifies
        # the sealed source generation again under the repository writer lock.
        name = rec['run_id']
        run = _folder(self.runs / name)
        tree = self.pool.tree(name)
        _check(len(options) == 2 and options[0] == '--save-item', 'Expected one item input')
        try:
            with run_lock(tree / '.collector-owner'):
                raise PoolFull('Collector has stopped. Retry through the normal writer')
        except RuntimeError as error:
            if not isinstance(error.__cause__, BlockingIOError):
                raise
        state = self._state(rec, run)
        if not state or state['status'] != 'collecting':
            raise PoolFull('Wait for a verified source checkpoint')
        if shutil.disk_usage(self.root).free < GIB:
            raise PoolFull('Leave space for recovery before continuing')
        _check(tree.is_dir() and self.pool.prepare() == rec['commit'], 'Collection base changed')
        self.pool.acquire(name, rec['commit'])
        _check(not git(tree, 'status', '--porcelain', '--ignored', '--untracked-files=all', '--',
                       'pipeline', 'schemas', 'config', 'docs/collection-policy.md'),
               'Managed collector or policy was edited')
        _check(_raw(run / body_store.MARKER) == b'1\n' and comparison_state.pin(run) == rec['baseline'],
               'Comparison or cache marker changed')
        _verify_source_bodies(tree, run, state, 'save-item', options)
        self._claim_publication(rec)
        result = _invoke(tree, run, options)
        return dict(run=rec, result=result, collecting=True, checkout_count=self.pool.count())

    def action(self, name, action, options=(), *, keep=False):
        self.check()
        rec = self._load(name)
        prefix, _ = scope(rec['mode'], rec['cutoff'])
        if action == 'save-item' and rec['phase'] in ('starting', 'resuming'):
            with run_lock(self.root / 'publication'):
                rec = self._load(name)
                if rec['phase'] in ('starting', 'resuming'):
                    return self._save_during_collection(rec, list(options))
        with run_lock(self.root / prefix):
            rec = self._load(name)
            if action == 'inspect':
                return dict(run=rec, budget=self._budget())
            if action == 'export':
                run = _folder(self.runs / name)
                with run_lock(run):
                    if not self._budget()['allow_optional']:
                        raise PoolFull('Defer optional local cache export until space is available')
                    count = body_store.export_run_cache(run)
                    if rec['phase'] in ('parked', 'returning'):
                        # Export only adds verified local copies. The original seal stays intact.
                        rec['exported'] = True
                        self._store(rec, rec['phase'])
                    return dict(exported=count)
            _check(rec['phase'] not in ('retired', 'settled', 'settling'), 'Closed run. Inspect or start a follow-up')
            if action == 'retire':
                return self._retire(rec)
            return self._execute(rec, action, list(options), keep)

    def _retire(self, rec):
        name, base = rec['run_id'], rec['commit']
        with run_lock(self.root / 'publication'), run_lock(self.runs / name):
            run = _folder(self.runs / name)
            self._check_journals(run)
            state = self._state(rec, run)
            _check(state and state['status'] in ('partial', 'complete'), 'Collection not safely stopped')
            _fingerprint(run)
            tree = self.pool.tree(name)
            if rec['phase'] != 'retiring':
                head = git(tree, 'rev-parse', 'HEAD')
                _check(head != base, 'Use park for a base checkout')
                rec['head'] = head
            latest = self.pool.prepare()
            _check(self.pool.confirm_merged(rec['head'], latest), 'Keep unmerged work')
            self._store(rec, 'retiring')
            self.pool.retire(name, base, rec['head'], latest)
            rec['publication_open'] = False
            self._store(rec, 'retired')
            return dict(run=rec)

    def _claim_publication(self, rec):
        # The lock serializes commands. This claim also spans the gap between
        # preparing files in a detached checkout and their arrival on main.
        prefix, _ = scope(rec['mode'], rec['cutoff'])
        for path in self.records.glob(prefix + '*.json'):
            if path.stem != rec['run_id']:
                other = self._load(path.stem)
                if other.get('publication_open') and other['phase'] not in ('retired', 'parked'):
                    raise PoolFull('Unresolved publication for this cutoff: ' + path.stem)
        rec['publication_open'] = True
        self._store(rec, rec['phase'])

    def _collection_flags(self, rec, tree, run):
        options = ['--mode', rec['mode'], '--cutoff', rec['cutoff']]
        if rec['mode'] == 'daily':
            options.append('--daily-status')
        if rec['browsers']:
            enabled, _ = collect.registered_sources(tree, None, mode=rec['mode'])
            _check(set(rec['browsers']) <= {s['browser'] for s in enabled}, 'Browser outside this schedule')
            for source in enabled:
                if source['browser'] in rec['browsers']:
                    options.extend(['--source', source['source_id']])
        for key, checksum in rec['inputs'].items():
            _check(key in INPUTS, 'Unexpected pinned input')
            path = run / (key + '.json')
            _check(digest(_raw(path)) == checksum, 'Pinned input changed')
            options.extend(['--' + key, str(path)])
        return options

    @staticmethod
    def _preserve_setup(rec, run):
        # Only before the very first feature-run.json can the collector write
        # pins without having issued any requests. Keep those files for audit.
        work = run / 'work'
        if not os.path.lexists(work):
            return
        _check(rec['phase'] == 'starting' and not rec.get('workspace_id')
               and not os.path.lexists(run / 'feature-run.json'), 'Missing run checkpoint')
        allowed = {'.owner', 'browser-pin.json', 'item-pin.json', 'chrome-review-ledger.json'}
        for item in _folder(work).iterdir():
            _check(item.name in allowed or item.name.startswith('.pending-'), 'Unknown interrupted setup')
            _raw(item)
        work.rename(run / ('.interrupted-setup-' + uuid.uuid4().hex))
        sync_dir(run)

    def _state(self, rec, run):
        path = run / 'feature-run.json'
        if not os.path.lexists(path):
            _check(not rec.get('workspace_id') and not (run / 'work').exists(), 'Missing run checkpoint')
            return None
        state = json.loads(_raw(path))
        for key in ('mode', 'run_id', 'repository', 'cutoff'):
            _check(state[key] == rec[key], 'Unexpected checkpoint ' + key)
        _check(state['base_commit'] == state['code_commit'] == rec['commit'], 'Changed code or data commit')
        for key in ('workspace_id', 'config_hash', 'base_commit', 'code_commit'):
            _check(rec.setdefault(key, state[key]) == state[key], 'Checkpoint identity changed')
        return state

    @staticmethod
    def _check_journals(run):
        for journal in run.rglob('publication.json'):
            _check(json.loads(_raw(journal))['status'] in ('published', 'rolled_back'),
                   'Resolve the publication journal before returning this checkout')

    def _park(self, rec, run, progress):
        # Do not destroy any part of the private execution. The saved seal also
        # detects a different inventory being substituted between return and reuse.
        with run_lock(run):
            state = self._state(rec, run)
            _check(state and state['status'] in ('partial', 'complete'), 'Collection not safely stopped')
            _check(not progress['sources']['unknown'], 'Unverified source checkpoint')
            self._check_journals(run)
            durable(run / '.parked-progress.json', encoded(progress))
            rec.update(seal=_fingerprint(run), progress_hash=digest(encoded(progress)))
            self._store(rec, 'returning')
            self.pool.release(run.name, rec['commit'])
            rec['publication_open'] = False
            self._store(rec, 'parked')

    def _execute(self, rec, action, options, keep):
        name, base = rec['run_id'], rec['commit']
        _check(rec['phase'] != 'retiring', 'Finish the interrupted retirement')
        _check(rec['phase'] != 'initializing', 'Repeat the original collection request to finish setup')
        run = _folder(self.runs / name)
        _raw(run / comparison_state.SNAPSHOT)
        _check(_raw(run / body_store.MARKER) == b'1\n' and comparison_state.pin(run) == rec['baseline'],
               'Comparison or cache marker changed')
        if rec['phase'] == 'starting' and not os.path.lexists(run / 'feature-run.json'):
            with run_lock(run):
                self._preserve_setup(rec, run)
                self._store(rec, 'pending')
        state = self._state(rec, run)
        before = self._budget()
        tree = self.pool.tree(name)
        existing = tree.exists()
        restoring = rec['phase'] in ('returning', 'parked')
        if restoring:
            _check(_fingerprint(run) == rec['seal'], 'Private data changed while parked')
            if (action == 'collect' and not keep and not existing and rec['phase'] == 'parked'):
                # Repeating a trigger needs neither a checkout nor any network request.
                progress = json.loads(_raw(run / '.parked-progress.json'))
                _check(digest(encoded(progress)) == rec['progress_hash'], 'Invalid progress snapshot')
                return dict(run=rec, result=dict(duplicate=True, collection_complete=state['complete']),
                            progress=progress, budget=before, checkout_count=self.pool.count())
        if existing and action in (*WRITES, 'resume', 'collect') and before['free_bytes'] < GIB:
            raise PoolFull('Leave space for recovery before continuing')
        if not existing and before['free_bytes'] < 10 * GIB:
            # Reserve headroom for journals, temporary responses and filesystem metadata.
            required = rec.get('tree_bytes', 2 * GIB) + GIB
            if before['free_bytes'] < required:
                self._store(rec, rec['phase'], 'insufficient_space')
                raise PoolFull('Not enough space for a checkout and recovery')
        _check(existing or restoring or rec['phase'] == 'pending', 'Checkout vanished outside a managed return')
        try:
            tree = self.pool.acquire(name, base)
        except PoolFull:
            self._store(rec, rec['phase'], 'capacity')
            raise
        try:
            _check(all((tree / f).is_file() for f in ('pipeline/comparison_state.py',
                       'pipeline/collectors/browser/body_store.py', 'pipeline/scheduled.py')),
                   'Selected main does not support managed collection yet')
            _check(not git(tree, 'status', '--porcelain', '--ignored', '--untracked-files=all', '--',
                           'pipeline', 'schemas', 'config', 'docs/collection-policy.md'),
                   'Managed collector or policy was edited')
            if 'tree_bytes' not in rec:
                entries = git(tree, 'ls-tree', '-rl', 'HEAD')
                rec['tree_bytes'] = sum(int(row.split(None, 4)[3]) for row in entries.splitlines()
                                        if ' blob ' in row and row.split(None, 4)[1] == 'blob')
            progress = None
            if restoring:
                progress = _invoke(tree, run, ['--progress'])
                _check(digest(encoded(progress)) == rec['progress_hash'], 'Restored stage progress changed')
            self._store(rec, 'active')
            result = None
            if action in ('collect', 'resume'):
                flags = self._collection_flags(rec, tree, run)
                if state is None:
                    _check(action == 'collect', 'Nothing to resume')
                    if _published(tree, rec['mode'], rec['cutoff'], rec['browsers']):
                        return self._settle(rec)
                if state is None or (action == 'resume' and _needs_resume(run, state)):
                    if state is not None:
                        # Do not let a retry bless a rolled-back inventory.
                        _verify_source_bodies(tree, run, state, 'resume', ())
                        flags.append('--resume')
                    self._store(rec, 'starting' if state is None else 'resuming')
                    try:
                        result = _invoke(tree, run, flags)
                    finally:
                        # Join any in-flight item save before inspecting or returning this tree.
                        with run_lock(self.root / 'publication', wait=True):
                            if self._load(name).get('publication_open'):
                                rec['publication_open'] = True
                            if os.path.lexists(run / 'feature-run.json'):
                                self._store(rec, 'active')
                    progress = None
                else:
                    result = dict(duplicate=True, collection_complete=state['complete'])
            elif action not in ('park', 'progress'):
                _check(state is not None, 'Collect first')
                lock = run_lock(self.root / 'publication') if action in WRITES else nullcontext()
                with lock:
                    if action in WRITES:
                        _check(self.pool.prepare() == base,
                               'Remote main advanced. Preserve this run and use a same-cutoff follow-up')
                        _verify_source_bodies(tree, run, state, action, options)
                        self._claim_publication(rec)
                    result = _invoke(tree, run, options)
                progress = None
            state = self._state(rec, run)
            _check(state is not None, 'Missing checkpoint after collection')
            progress = progress or _invoke(tree, run, ['--progress'])
            rec.update(body_store.cache_stats(run))
            rec.update(collection_status=state['status'], head=git(tree, 'rev-parse', 'HEAD'))
            if (keep or action in WRITES or state['status'] == 'collecting'
                    or rec.get('publication_open') and action != 'park'):
                self._store(rec, 'held')
            else:
                try:
                    self._park(rec, run, progress)
                except (ValueError, RuntimeError, OSError) as error:
                    if not tree.exists() or action == 'park':
                        raise
                    self._store(rec, 'held', str(error))
            return dict(run=rec, result=result, progress=progress, budget=self._budget(),
                        checkout_count=self.pool.count())
        except Exception as error:
            if tree.exists() and rec['phase'] != 'settling':
                if state is None and not os.path.lexists(run / 'feature-run.json'):
                    with run_lock(run):
                        self._check_journals(run)
                        self._preserve_setup(rec, run)
                        self._store(rec, 'pending', str(error))
                        self.pool.release(name, base)
                else:
                    self._store(rec, 'held', str(error))
            raise


def parser():
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument('--root', type=Path, required=True, help='Dedicated private managed directory')
    actions = cli.add_subparsers(dest='action', required=True)
    init = actions.add_parser('init')
    seed = init.add_mutually_exclusive_group(required=True)
    seed.add_argument('--fresh', action='store_true')
    seed.add_argument('--legacy-private', type=Path)
    init.add_argument('--legacy-repository', type=Path)
    actions.add_parser('report')
    start = actions.add_parser('collect')
    start.add_argument('--cutoff', required=True)
    start.add_argument('--mode', required=True, choices=MODES)
    start.add_argument('--parent')
    start.add_argument('--reason')
    start.add_argument('--only-browser', action='append', default=[])
    for key in INPUTS:
        start.add_argument('--' + key, type=Path)
    start.add_argument('--keep', action='store_true')
    for name in ('inspect', 'resume', 'progress', 'park', 'record', 'save-browser', 'save-item',
                 'incomplete', 'retire', 'export'):
        op = actions.add_parser(name)
        op.add_argument('run_id')
        if name in ('progress', 'resume', 'record'):
            op.add_argument('--keep', action='store_true')
        if name in ('record', 'save-browser'):
            op.add_argument('--browser', required=True)
        if name in ('record', 'save-browser', 'save-item'):
            op.add_argument('--file', type=Path, required=name != 'save-browser')
    return cli


def dispatch(scheduler, args):
    action = args.action
    if action == 'init':
        return scheduler.initialize(args.legacy_private, args.legacy_repository)
    if action == 'report':
        scheduler.check()
        return report(scheduler.root)
    if action == 'collect':
        inputs = {key: getattr(args, key.replace('-', '_')) for key in INPUTS}
        return scheduler.collect(args.mode, args.cutoff, parent=args.parent, reason=args.reason,
                                 browsers=args.only_browser, inputs={k: v for k, v in inputs.items() if v},
                                 keep=args.keep)
    options = []
    if action == 'incomplete':
        options = ['--record-incomplete']
    if action == 'save-browser':
        options = ['--save-browser', args.browser]
    if action == 'record':
        options = ['--browser', args.browser]
    if getattr(args, 'file', None):
        flag = {'save-item': '--save-item', 'record': '--record-decisions', 'save-browser': '--save-features'}
        options.extend([flag[action], str(args.file.absolute())])
    return scheduler.action(args.run_id, action, options, keep=getattr(args, 'keep', False))


def main():
    args = parser().parse_args()
    try:
        result = dispatch(Schedule(args.root), args)
    except PoolFull as error:
        print(json.dumps(dict(waiting=True, reason=str(error))))
        return 75
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError, KeyError) as error:
        if isinstance(error.__cause__, BlockingIOError):
            print(json.dumps(dict(waiting=True, reason='Run lock busy')))
            return 75
        print(str(error), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    if args.action == 'report' and result['errors']:
        return 1
    if args.action in ('collect', 'resume') and (result.get('result') or {}).get('collection_complete') is False:
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
