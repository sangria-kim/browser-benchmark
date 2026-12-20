"""A private Git object store with bounded, restorable, detached worktrees.

The caller holds the run lease across work. The pool serializes allocation and
return, and never touches a checkout that it did not create for this run.
"""
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from pipeline.run_daily import digest, durable, encoded, read, run_lock, sync_dir


class PoolFull(RuntimeError):
    """Keep the request pending at the original cutoff."""


def _git(path, *args, allow_missing=False):
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env.update(GIT_OPTIONAL_LOCKS='0', GIT_NO_REPLACE_OBJECTS='1', GIT_TERMINAL_PROMPT='0')
    proc = subprocess.run(['git', '-C', str(path), '-c', 'core.hooksPath=/dev/null',
                           '-c', 'core.fsmonitor=false', '-c', 'gc.auto=0', *map(str, args)],
                          env=env, capture_output=True, timeout=300)
    if allow_missing and proc.returncode == 1:
        return None
    if proc.returncode:
        raise RuntimeError('Pool git ' + args[0] + ' failed: ' + os.fsdecode(proc.stderr).strip())
    return os.fsdecode(proc.stdout).rstrip('\n')


def _directory(path):
    if not path.is_dir() or path.resolve() != path or path.stat().st_uid != os.getuid():
        raise ValueError('Unsafe pool directory: ' + str(path))


def _sha(value):
    if not re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', value):
        raise ValueError('Expected a full Git commit ID')
    return value


def _pin(run_id):
    return 'refs/benchmark-runs/' + digest(run_id.encode())


def verify_import_base(tree, store, name, parent, commit, previous):
    """Read the two pinned objects without restoring the old checkout or trusting a path in a ledger."""
    _directory(store)
    if (_git(tree, 'rev-parse', '--path-format=absolute', '--git-common-dir') != str(store)
            or _git(tree, 'rev-parse', 'HEAD') != _sha(commit)
            or _git(store, 'rev-parse', '--verify', _pin(name)) != commit
            or _git(store, 'rev-parse', '--verify', _pin(parent)) != _sha(previous)
            or _git(store, 'diff', '--name-only', previous, commit, '--',
                    'config/sources.yml', 'docs/collection-policy.md')):
        raise ValueError('Incompatible pinned repositories for ledger import')


class Pool:
    LIMIT = 3
    MAIN = 'refs/remotes/origin/main'

    def __init__(self, root, remote):
        self.root = Path(root).absolute()
        self.store = self.root / 'store.git'
        self.trees = self.root / 'trees'
        self.remote = str(remote)
        if not (re.fullmatch(r'https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', self.remote)
                or Path(self.remote).is_absolute() and '\n' not in self.remote):
            raise ValueError('Use a GitHub HTTPS URL or an absolute local repository path')

    def tree(self, run_id):
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,179}', run_id):
            raise ValueError('Invalid pool run ID')
        return self.trees / run_id

    def _check_store(self):
        for directory in (self.root, self.store, self.trees):
            _directory(directory)
        if (self.root.stat().st_mode & 0o077
                or _git(self.store, 'rev-parse', '--is-bare-repository') != 'true'
                or _git(self.store, 'config', '--local', '--get', 'benchmark.poolRoot') != str(self.root)
                or _git(self.store, 'config', '--local', '--get-all', 'remote.origin.url') != self.remote):
            raise ValueError('Different pool owner, path or origin')

    def prepare(self):
        """Initialize once. Fetch main without holding a worktree allocation lock."""
        if self.root.resolve() != self.root:
            raise ValueError('Use a pool path without links')
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        _directory(self.root)
        if self.root.stat().st_mode & 0o077:
            raise ValueError('Pool root must be private')
        with run_lock(self.root, wait=True):
            if not os.path.lexists(self.store):
                if any(self.root.iterdir()):
                    raise ValueError('Pool root must be a new dedicated directory')
                with tempfile.TemporaryDirectory(dir=self.root) as tmp:
                    stage = Path(tmp) / 'store.git'
                    _git(tmp, 'init', '--quiet', '--bare', stage)
                    _git(stage, 'config', 'benchmark.poolRoot', self.root)
                    _git(stage, 'config', 'remote.origin.url', self.remote)
                    _git(stage, 'config', 'core.logAllRefUpdates', 'true')
                    self.trees.mkdir(mode=0o700)
                    stage.rename(self.store)
            self._check_store()
        with run_lock(self.store, wait=True):
            _git(self.store, 'fetch', '--no-tags', '--no-auto-maintenance', 'origin',
                 'refs/heads/main:' + self.MAIN)
            return _sha(_git(self.store, 'rev-parse', '--verify', self.MAIN))

    def _occupied(self):
        # Include interrupted adds/removals. Never reuse a path with stale registration.
        names = {p.name for p in self.trees.iterdir()}
        for line in _git(self.store, 'worktree', 'list', '--porcelain', '-z').split('\0'):
            if line.startswith('worktree '):
                path = Path(line[len('worktree '):])
                if path == self.store:
                    continue
                if path.parent != self.trees:
                    raise ValueError('Unexpected external worktree')
                names.add(path.name)
        return names

    def count(self):
        with run_lock(self.root, wait=True):
            if not os.path.lexists(self.store) and not os.path.lexists(self.trees):
                return 0
            self._check_store()
            return len(self._occupied())

    def _admin(self, tree, head):
        _directory(tree)
        dot = tree / '.git'
        if dot.is_symlink() or not dot.is_file():
            raise ValueError('Unknown checkout at the requested path')
        admin = Path(_git(tree, 'rev-parse', '--absolute-git-dir'))
        _directory(admin)
        if (admin.parent != self.store / 'worktrees'
                or _git(tree, 'rev-parse', '--path-format=absolute', '--git-common-dir') != str(self.store)
                or (admin / 'gitdir').read_text().rstrip('\n') != str(dot)
                or (admin / 'HEAD').read_text().strip() != head):
            raise ValueError('Worktree identity, branch or HEAD changed')
        if (any(os.path.lexists(admin / name) for name in (
                'locked', 'MERGE_HEAD', 'REVERT_HEAD', 'CHERRY_PICK_HEAD', 'BISECT_LOG',
                'rebase-apply', 'rebase-merge', 'sequencer', 'info/sparse-checkout'))
                or any(admin.glob('*.lock'))):
            raise ValueError('Worktree is locked or has a pending Git operation')
        return admin

    def _owner(self, tree, commit, head):
        admin = self._admin(tree, head)
        marker = admin / 'benchmark-owner.json'
        if (marker.is_symlink() or not marker.is_file() or
                read(marker) != {'tree': str(tree), 'base': commit} or
                _git(self.store, 'rev-parse', '--verify', _pin(tree.name)) != commit):
            raise ValueError('Unowned worktree or missing recovery pin')

    def acquire(self, run_id, commit):
        tree = self.tree(run_id)
        ref = _pin(run_id)
        intent = self.root / ('allocating-' + digest(run_id.encode()) + '.json')
        owner = dict(tree=str(tree), base=commit)
        _sha(commit)
        with run_lock(self.root, wait=True):
            self._check_store()
            names = self._occupied()
            pinned = _git(self.store, 'rev-parse', '--verify', '--quiet', ref, allow_missing=True)
            allocating = os.path.lexists(intent)
            if allocating and (pinned != commit or intent.is_symlink() or not intent.is_file()
                               or read(intent) != owner):
                raise ValueError('Invalid worktree allocation intent or recovery pin')
            if run_id in names or os.path.lexists(tree):
                if allocating:
                    # Git may have finished the checkout before the owner write.
                    # Recheck the detached registration and all return guards.
                    with run_lock(tree / '.collector-owner'), run_lock(tree) as writer:
                        marker = self._admin(tree, commit) / 'benchmark-owner.json'
                        if not os.path.lexists(marker):
                            self._check_return(tree, writer, commit)
                            durable(marker, encoded(owner))
                        self._owner(tree, commit, commit)
                        intent.unlink()
                        sync_dir(self.root)
                    return tree
                self._owner(tree, commit, commit)
                return tree
            if len(names) >= self.LIMIT:
                raise PoolFull('All worktree slots are in use')
            if _git(self.store, 'rev-parse', '--verify', commit + '^{commit}') != commit:
                raise ValueError('Pool needs a commit, not a tag')
            if pinned is not None and pinned != commit:
                raise ValueError('Cannot change the base of an existing run')
            if pinned is None:
                _git(self.store, 'update-ref', ref, commit, '0' * len(commit))
            durable(intent, encoded(owner))
            _git(self.store, 'worktree', 'add', '--quiet', '--detach', tree, commit)
            admin = self._admin(tree, commit)
            durable(admin / 'benchmark-owner.json', encoded(owner))
            intent.unlink()
            sync_dir(self.root)
            return tree

    def _merged(self, commit, main_sha):
        if _git(self.store, 'rev-parse', '--verify', self.MAIN) != _sha(main_sha):
            return False
        return _git(self.store, 'merge-base', '--is-ancestor', _sha(commit),
                    main_sha, allow_missing=True) is not None

    def confirm_merged(self, commit, main_sha):
        with run_lock(self.root, wait=True):
            self._check_store()
            return self._merged(commit, main_sha)

    def release(self, run_id, commit):
        """Park a clean base checkout. Keep its commit reachable for restoration."""
        return self._return(run_id, commit, commit, None)

    def retire(self, run_id, base_commit, published_head, main_sha):
        """Return a changed checkout only after its exact history reached main."""
        return self._return(run_id, base_commit, published_head, _sha(main_sha))

    @staticmethod
    def _check_return(tree, writer, retained):
        # The legacy writer leaves the most recent transaction pointer in this lock.
        pending = writer.read().strip()
        if pending:
            txn = Path(json.loads(pending)['run_dir'])
            if (read(txn / 'publication.json')['status'] not in ('published', 'rolled_back')
                    or read(txn / 'state.json')['repository'] != str(tree)):
                raise ValueError('Unresolved publication journal')
        if (_git(tree, 'status', '--porcelain', '-z', '--ignored', '--untracked-files=all',
                 '--ignore-submodules=none')
                or any(not line.startswith('H ') for line in
                       _git(tree, 'ls-files', '-v', '-z').split('\0') if line)
                or (tree / '.gitmodules').exists()):
            raise ValueError('Preserve modified, untracked, ignored or skipped files')
        # A user may have made a detached commit and then returned to the base.
        # Removing the worktree would also remove its only reflog.
        history = _git(tree, 'reflog', 'show', '--format=%H', 'HEAD').splitlines()
        for commit in set(history) - {retained}:
            if _git(tree, 'merge-base', '--is-ancestor', _sha(commit), retained, allow_missing=True) is None:
                raise ValueError('Preserve unpublished worktree history')

    def _return(self, run_id, base, head, main_sha):
        tree = self.tree(run_id)
        _sha(base)
        _sha(head)
        with run_lock(self.root, wait=True):
            self._check_store()
            if run_id not in self._occupied() and not os.path.lexists(tree):
                return False
            with run_lock(tree / '.collector-owner'), run_lock(tree) as writer:
                self._owner(tree, base, head)
                if main_sha is not None and not (self._merged(base, main_sha)
                                                 and self._merged(head, main_sha)):
                    raise ValueError('Unverified publication on main')
                self._check_return(tree, writer, main_sha or base)
                self._owner(tree, base, head)
                _git(self.store, 'worktree', 'remove', tree)
                return True
