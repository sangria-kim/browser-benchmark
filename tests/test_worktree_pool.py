"""Exercise the bounded pool using only temporary local Git repositories."""
import concurrent.futures
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from pipeline.run_daily import commit_candidate, durable, git, run_lock
from pipeline.worktree_pool import Pool, PoolFull


class WorktreePoolTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name).resolve()
        self.repo = self.folder / 'upstream'
        self.repo.mkdir()
        (self.repo / 'file').write_text('base')
        (self.repo / '.gitignore').write_text('ignored\n')
        self.base = commit_candidate(self.repo)
        git(self.repo, 'branch', '-M', 'main')
        self.pool = Pool(self.folder / 'private pool', self.repo)
        self.assertEqual(self.pool.count(), 0)
        self.assertEqual(self.pool.prepare(), self.base)

    def test_restore_pinned_tree_after_fetch_and_gc(self):
        tree = self.pool.acquire('daily', self.base)
        self.assertEqual(self.pool.acquire('daily', self.base), tree)
        self.assertEqual(self.pool.count(), 1)
        self.assertEqual(git(tree, 'rev-parse', '--abbrev-ref', 'HEAD'), 'HEAD')
        self.assertTrue(self.pool.release('daily', self.base))
        self.assertFalse(self.pool.release('daily', self.base))
        self.assertFalse(tree.exists())
        self.assertEqual(git(self.pool.store, 'for-each-ref', '--format=%(objectname)',
                             'refs/benchmark-runs/'), self.base)
        (self.repo / 'file').write_text('latest')
        new = commit_candidate(self.repo)
        self.assertEqual(self.pool.prepare(), new)
        git(self.pool.store, 'gc', '--quiet')
        with self.assertRaises(ValueError):
            self.pool.acquire('daily', new)
        self.assertEqual(self.pool.acquire('daily', self.base), tree)
        self.assertEqual((tree / 'file').read_text(), 'base')
        other = self.pool.acquire('weekly', new)
        self.assertEqual((other / 'file').read_text(), 'latest')
        self.assertEqual(git(tree, 'rev-parse', '--git-common-dir'),
                         git(other, 'rev-parse', '--git-common-dir'))
        self.assertFalse((self.repo / '.git/worktrees').exists())

    def test_reservations_are_atomic(self):
        def acquire(i):
            try:
                return self.pool.acquire('run-' + str(i), self.base)
            except PoolFull:
                return None

        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as jobs:
            trees = [p for p in jobs.map(acquire, range(5)) if p]
        self.assertEqual(3, len(trees))
        self.assertEqual(3, self.pool.count())
        self.pool.release(trees[0].name, self.base)
        self.assertIsNotNone(acquire(6))

    def test_different_remote_and_bad_paths_are_rejected(self):
        with self.assertRaises(ValueError):
            Pool(self.pool.root, self.folder).prepare()
        with self.assertRaises(ValueError):
            Pool(self.folder / 'unknown', 'relative')
        for name in ('../outside', 'outside/dir', '--flag', '.', 'a\nb'):
            with self.assertRaises(ValueError):
                self.pool.acquire(name, self.base)
        with self.assertRaises(ValueError):
            self.pool.acquire('daily', 'main')
        alias = self.folder / 'alias'
        alias.symlink_to(self.repo, target_is_directory=True)
        with self.assertRaises(ValueError):
            Pool(alias / 'nested', self.repo).prepare()
        self.assertFalse((self.repo / 'nested').exists())
        other = self.pool.tree('user')
        other.symlink_to(self.repo, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.pool.release('user', self.base)
        self.assertEqual((self.repo / 'file').read_text(), 'base')
        other.unlink()
        other.mkdir()
        with self.assertRaises(ValueError):
            self.pool.acquire('user', self.base)
        self.assertTrue(other.exists())

    def test_external_or_interrupted_worktree_is_never_reclaimed(self):
        tree = self.pool.acquire('daily', self.base)
        admin = Path(git(tree, 'rev-parse', '--absolute-git-dir'))
        (admin / 'benchmark-owner.json').unlink()
        with self.assertRaises(ValueError):
            self.pool.acquire('daily', self.base)
        with self.assertRaises(ValueError):
            self.pool.release('daily', self.base)
        self.assertTrue(tree.exists())
        user = self.folder / 'external'
        git(self.pool.store, 'worktree', 'add', '--detach', str(user), self.base)
        with self.assertRaises(ValueError):
            self.pool.acquire('more', self.base)
        self.assertTrue(user.exists())

    def interrupted_add(self):
        def interrupted(path, data):
            if path.name == 'benchmark-owner.json':
                raise OSError('interrupted owner write')
            durable(path, data)

        with patch('pipeline.worktree_pool.durable', side_effect=interrupted):
            with self.assertRaisesRegex(OSError, 'interrupted owner write'):
                self.pool.acquire('daily', self.base)
        tree = self.pool.tree('daily')
        marker = Path(git(tree, 'rev-parse', '--absolute-git-dir')) / 'benchmark-owner.json'
        self.assertFalse(marker.exists())
        self.assertEqual(self.pool.count(), 1)
        return tree, marker

    def test_retry_finalizes_interrupted_owner_write_without_another_checkout(self):
        tree, marker = self.interrupted_add()
        inode = tree.stat().st_ino
        self.assertEqual(self.pool.acquire('daily', self.base), tree)
        self.assertEqual(tree.stat().st_ino, inode)
        self.assertTrue(marker.is_file())
        self.assertTrue(self.pool.release('daily', self.base))
        self.assertEqual(self.pool.count(), 0)

    def test_interrupted_registration_preserves_dirty_tree_and_missing_pin(self):
        tree, marker = self.interrupted_add()
        extra = tree / 'ignored'
        extra.write_text('keep')
        with self.assertRaises(ValueError):
            self.pool.acquire('daily', self.base)
        self.assertFalse(marker.exists())
        self.assertEqual(extra.read_text(), 'keep')
        extra.unlink()
        ref = git(self.pool.store, 'for-each-ref', '--format=%(refname)', 'refs/benchmark-runs/')
        git(self.pool.store, 'update-ref', '-d', ref, self.base)
        with self.assertRaises(ValueError):
            self.pool.acquire('daily', self.base)
        self.assertFalse(marker.exists())
        self.assertTrue(tree.is_dir())

    def test_release_guards_local_files_and_git_state(self):
        tree = self.pool.acquire('daily', self.base)
        for name in ('ignored', 'untracked', 'file'):
            (tree / name).write_text('preserve')
            with self.assertRaises(ValueError):
                self.pool.release('daily', self.base)
            self.assertEqual((tree / name).read_text(), 'preserve')
            (tree / name).unlink()
        git(tree, 'restore', 'file')
        git(tree, 'update-index', '--assume-unchanged', 'file')
        with self.assertRaises(ValueError):
            self.pool.release('daily', self.base)
        git(tree, 'update-index', '--no-assume-unchanged', 'file')
        git(self.pool.store, 'worktree', 'lock', str(tree))
        with self.assertRaises(ValueError):
            self.pool.release('daily', self.base)
        git(self.pool.store, 'worktree', 'unlock', str(tree))
        git(tree, 'switch', '-c', 'local')
        with self.assertRaises(ValueError):
            self.pool.release('daily', self.base)
        self.assertTrue(tree.exists())

    def test_release_respects_collector_writer_and_recovery(self):
        tree = self.pool.acquire('daily', self.base)
        for key in (tree, tree / '.collector-owner'):
            with run_lock(key), self.assertRaises(RuntimeError):
                self.pool.release('daily', self.base)
        journal = self.folder / 'publication.json'
        journal.write_text(json.dumps(dict(status='writing')))
        (self.folder / 'state.json').write_text(json.dumps(dict(repository=str(tree))))
        with run_lock(tree) as lock:
            lock.write(json.dumps(dict(run_dir=str(self.folder))))
        with self.assertRaises(ValueError):
            self.pool.release('daily', self.base)
        self.assertTrue(tree.exists())
        journal.write_text(json.dumps(dict(status='published')))
        self.assertTrue(self.pool.release('daily', self.base))

    def test_detached_commits_in_the_worktree_reflog_stay_recoverable(self):
        tree = self.pool.acquire('daily', self.base)
        (tree / 'file').write_text('not published')
        abandoned = commit_candidate(tree)
        git(tree, 'checkout', '--detach', self.base)
        with self.assertRaisesRegex(ValueError, 'unpublished'):
            self.pool.release('daily', self.base)
        self.assertIn(abandoned, git(tree, 'reflog', 'show', '--format=%H', 'HEAD'))

    def test_retire_requires_the_exact_published_commit_on_current_main(self):
        tree = self.pool.acquire('daily', self.base)
        (tree / 'file').write_text('changed')
        head = commit_candidate(tree)
        self.assertFalse(self.pool.confirm_merged(head, self.base))
        with self.assertRaises(ValueError):
            self.pool.release('daily', self.base)
        with self.assertRaises(ValueError):
            self.pool.retire('daily', self.base, head, self.base)
        self.assertTrue(tree.exists())
        git(self.repo, 'fetch', str(self.pool.store), head)
        git(self.repo, 'merge', '--ff-only', head)
        new = self.pool.prepare()
        self.assertEqual(new, head)
        self.assertFalse(self.pool.confirm_merged(self.base, self.base))
        self.assertTrue(self.pool.confirm_merged(head, new))
        self.assertTrue(self.pool.retire('daily', self.base, head, new))
        self.assertFalse(tree.exists())
