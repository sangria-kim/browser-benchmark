"""Storage auditing is read-only, including orphan and damaged body cases."""
import json
import os
from pathlib import Path
import tempfile
import time
import unittest

from pipeline import storage_report as storage
from pipeline.collectors.browser import body_store


class StorageTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        (self.root / 'records').mkdir()

    def run_dir(self, name, mode='daily', phase='parked'):
        run = self.root / 'runs' / name
        run.mkdir(parents=True)
        (run / body_store.MARKER).write_bytes(b'1\n')
        state = dict(run_id=name, mode=mode, status='partial')
        (run / 'feature-run.json').write_text(json.dumps(state))
        (self.root / 'records' / (name + '.json')).write_text(json.dumps(dict(state, phase=phase)))
        return run / 'work/browser'

    def blob(self, key):
        return self.root / 'runs' / body_store.POOL / key[:2] / key

    def test_thresholds_in_logical_bytes(self):
        g = storage.GIB
        self.assertEqual([], storage.budget(20*g, 8*g-1, 4*g-1)['warnings'])
        soft = storage.budget(20*g-1, 8*g, 4*g)
        self.assertTrue(soft['allow_optional'])
        self.assertEqual(3, len(soft['warnings']))
        self.assertFalse(storage.budget(10*g-1, 0, 0)['allow_optional'])
        self.assertFalse(storage.budget(20*g, 12*g, 0)['allow_optional'])
        self.assertIn('review_unreferenced_bodies', storage.budget(20*g, 0, 6*g)['warnings'])

    def test_parked_and_live_share_one_body(self):
        first = self.run_dir('a')
        second = self.run_dir('b', 'weekly_reconcile', 'active')
        tree = self.root / 'pool/trees/b'
        tree.mkdir(parents=True)
        (tree / 'code').write_bytes(b'code')
        (tree / 'link').symlink_to(self.root)
        key = body_store.store_body(first, b'text')
        body_store.store_body(second, b'text')
        os.utime(self.blob(key), (100, 100))
        result = storage.report(self.root)
        self.assertEqual(1, result['worktree_count'])
        self.assertEqual(4, result['tree_bytes'])
        self.assertEqual(4, result['cache_bytes'])
        self.assertEqual(4, result['referenced_bytes'])
        self.assertEqual([], result['review_only'])
        self.assertEqual([], result['errors'])
        a, b = result['runs']
        self.assertEqual((False, 7, 4), (a['materialized'], a['grace_days'], a['new_bytes']))
        self.assertEqual((True, 28, 4), (b['materialized'], b['grace_days'], b['reused_bytes']))
        self.assertEqual(result, json.loads(json.dumps(result)))

    def test_unreferenced_body_is_only_a_review_candidate_after_longest_grace(self):
        browser = self.run_dir('a')
        key = body_store.store_body(browser, b'orphan')
        (browser / body_store.REFS / key).unlink()
        then = time.time() - 8 * storage.DAY
        os.utime(self.blob(key), (then, then))
        self.assertEqual([], storage.report(self.root)['review_only'])
        os.utime(self.blob(key), (100, 100))
        result = storage.report(self.root)
        self.assertFalse(result['deletion_enabled'])
        self.assertEqual(key, result['review_only'][0]['sha256'])
        self.assertEqual(6, result['unreferenced_bytes'])
        self.assertEqual(b'orphan', self.blob(key).read_bytes())

    def test_missing_mismatched_and_broken_refs_fail_closed(self):
        browser = self.run_dir('a')
        missing = body_store.store_body(browser, b'missing')
        self.blob(missing).unlink()
        corrupt = body_store.store_body(browser, b'abc')
        self.blob(corrupt).write_bytes(b'xyz')
        orphan = body_store.store_body(browser, b'orphan')
        (browser / body_store.REFS / orphan).unlink()
        os.utime(self.blob(orphan), (100, 100))
        result = storage.report(self.root)
        self.assertEqual({'body_mismatch', 'missing_body'}, {e['issue'] for e in result['errors']})
        self.assertEqual([], result['review_only'])
        (browser / body_store.REFS / missing).write_text('invalid')
        self.assertIn('invalid_references', {e['issue'] for e in storage.report(self.root)['errors']})

    def test_missing_checkpoint_reference_suppresses_orphan_review(self):
        browser = self.run_dir('a')
        key = body_store.store_body(browser, b'cached')
        (browser / 'site-progress.json').write_text(json.dumps(
            {'responses': {'https://example.org': {'sha256': key, 'length': 6}}}))
        self.assertFalse(storage.report(self.root)['errors'])
        (browser / body_store.REFS / key).unlink()
        os.utime(self.blob(key), (100, 100))
        result = storage.report(self.root)
        self.assertIn('invalid_references', {e['issue'] for e in result['errors']})
        self.assertEqual([], result['review_only'])

    def test_quarantined_corrupt_body_is_still_counted(self):
        browser = self.run_dir('a')
        key = body_store.store_body(browser, b'text')
        self.blob(key).write_bytes(b'damaged')
        body_store.store_body(browser, b'text')
        result = storage.report(self.root)
        self.assertEqual(7, result['quarantine_bytes'])
        self.assertEqual(11, result['cache_bytes'])
        self.assertEqual(4, result['referenced_bytes'])

    def test_rejects_linked_inventory(self):
        (self.root / 'runs').symlink_to(self.root.parent)
        with self.assertRaises(ValueError):
            storage.report(self.root)
