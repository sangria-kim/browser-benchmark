"""Exercise real private checkouts, publication checks, and offline recovery."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
from types import SimpleNamespace
import shutil
import tempfile
import unittest
from unittest.mock import patch

import test_collection_windows as fixtures
from pipeline import collect, run_daily, scheduled
from pipeline.run_daily import git, run_lock

DAY = fixtures.STATUS_CUTOFF
WEEK = '2026-11-29T10:00:00+09:00'


class ScheduledTests(unittest.TestCase):
    configure_small_registry = fixtures.WindowTests.configure_small_registry
    request = fixtures.WindowTests.request

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name).resolve()
        self.repo = self.folder / 'source'
        self.registry = self.repo / 'config/sources.yml'
        for name in ('config', 'schemas', 'pipeline'):
            shutil.copytree(fixtures.ROOT / name, self.repo / name,
                            ignore=shutil.ignore_patterns('__pycache__'))
        self.sources = {s['source_id']: s for s in run_daily.read(self.registry)['sources']}
        self.payloads, self.calls, self.observed_at = {}, [], fixtures.OBSERVED
        self.configure_small_registry()
        git(self.repo, 'init', '-q', '-b', 'main')
        run_daily.commit_candidate(self.repo)
        self.s = scheduled.Schedule(self.folder / 'managed', str(self.repo))
        self.s.initialize()
        invoke = scheduled._invoke

        def offline(tree, run, args):
            if '--cutoff' not in args:
                return invoke(tree, run, args)
            # Patch only the network boundary. Stages, state, Git and CLI parsing are real.
            argv = ['pipeline.run_daily', '--repository', str(tree), '--private-dir', str(run.parent),
                    '--run-id', run.name, *args]
            with patch('sys.argv', argv), patch.object(run_daily, 'CODE_REPOSITORY', tree), \
                    patch('pipeline.collectors.browser.collector.HTTPTransport', return_value=self.request), \
                    redirect_stdout(StringIO()) as out:
                self.assertIn(collect.main(daily=True), (0, 2))
            return json.loads(out.getvalue())

        patched = patch.object(scheduled, '_invoke', offline)
        patched.start()
        self.addCleanup(patched.stop)

    def test_repeat_restore_export_and_partial_ledger(self):
        first = self.s.collect('daily', DAY)
        name = first['run']['run_id']
        self.assertEqual('parked', first['run']['phase'])
        self.assertEqual(0, first['checkout_count'])
        self.assertGreater(first['run']['new_bytes'], 0)
        self.assertTrue(self.calls)
        self.calls.clear()
        self.assertGreater(self.s.action(name, 'export')['exported'], 0)
        again = self.s.collect('daily', '2026-11-23T22:00:00Z')
        self.assertTrue(again['result']['duplicate'])
        self.assertEqual(first['progress'], again['progress'])
        self.assertTrue(self.s.action(name, 'resume')['result']['duplicate'])
        self.assertEqual([], self.calls)
        self.assertEqual(1, len(list(self.s.records.glob('*.json'))))
        self.assertEqual([], scheduled.report(self.s.root)['errors'])

    def test_different_scope_and_new_head(self):
        first = self.s.collect('daily', DAY)['run']
        name = first['run_id']
        run_daily.commit_candidate(self.repo)
        with self.assertRaisesRegex(ValueError, 'advanced'):
            self.s.action(name, 'incomplete', ['--record-incomplete'])
        self.s.action(name, 'park')
        self.calls.clear()
        retry = self.s.collect('daily', DAY, parent=name, reason='new head', browsers=['firefox'])
        self.assertNotEqual(first['commit'], retry['run']['commit'])
        self.assertEqual([self.sources['firefox-beta']['url']], self.calls)
        self.assertGreater(retry['run']['reused_bytes'], 0)
        self.assertEqual(0, retry['run']['new_bytes'])
        self.assertEqual(name, retry['run']['parent'])
        self.assertEqual([], scheduled.report(self.s.root)['errors'])
        with self.assertRaisesRegex(ValueError, 'Different parent'):
            self.s.collect('weekly_reconcile', WEEK, parent=name, reason='wrong scope')

    def test_interrupted_source_resume_and_dirty_hold(self):
        url = self.sources['firefox-beta']['url']
        value = self.payloads[url]
        self.payloads[url] = TimeoutError('offline')
        initial = self.s.collect('daily', DAY)
        self.assertFalse(initial['result']['collection_complete'])
        self.assertEqual('parked', initial['run']['phase'])
        self.payloads[url] = value
        name = initial['run']['run_id']
        self.calls.clear()
        resumed = self.s.action(name, 'resume', keep=True)
        self.assertEqual([url], self.calls)
        self.assertTrue(resumed['result']['collection_complete'])
        tree = self.s.pool.tree(name)
        extra = tree / 'local-notes'
        extra.write_text('do not remove')
        with self.assertRaisesRegex(ValueError, 'Preserve'):
            self.s.action(name, 'park')
        self.assertTrue(extra.exists())
        self.assertEqual(1, self.s.pool.count())

    def test_capacity_pause_and_tampered_run(self):
        with run_lock(self.s.root / 'daily-20261124-0700'), self.assertRaises(RuntimeError):
            self.s.collect('daily', DAY)
        with patch.object(self.s.pool, 'LIMIT', 0), self.assertRaises(scheduled.PoolFull):
            self.s.collect('daily', DAY)
        self.assertFalse(self.calls)
        result = self.s.collect('daily', DAY)
        name = result['run']['run_id']
        private = self.s.runs / name
        (private / 'work/.owner').write_text('changed')
        with self.assertRaisesRegex(ValueError, 'changed'):
            self.s.action(name, 'progress')
        self.assertEqual(0, self.s.pool.count())

    def test_weekly_duplicate_skips_network(self):
        first = self.s.collect('weekly_reconcile', WEEK)
        self.assertEqual('weekly_reconcile', first['progress']['mode'])
        self.assertEqual(8, first['progress']['sources']['required'])
        self.calls.clear()
        self.s.collect('weekly_reconcile', WEEK)
        self.assertFalse(self.calls)
        self.assertEqual(0, self.s.pool.count())
        with self.assertRaisesRegex(ValueError, 'Weekly'):
            self.s.collect('weekly_reconcile', DAY)

    def test_failed_setup_and_failed_preflight_do_not_exhaust_pool(self):
        with patch.object(scheduled.comparison_state, 'pin', side_effect=OSError('interrupted')):
            with self.assertRaises(OSError):
                self.s.collect('daily', DAY)
        self.assertEqual(0, self.s.pool.count())
        (self.s.records / 'unrelated.json').write_text('{}')
        first = self.s.collect('daily', DAY)
        self.assertIn('incomplete_usage_estimate', first['budget']['warnings'])
        with self.assertRaisesRegex(ValueError, 'outside'):
            self.s.collect('daily', DAY, parent=first['run']['run_id'], reason='typo', browsers=['brave'])
        self.assertEqual(0, self.s.pool.count())
        with patch.object(self.s.pool, 'acquire', side_effect=AssertionError):
            self.assertTrue(self.s.collect('daily', DAY)['result']['duplicate'])

    def test_record_and_save_browser_then_retire_after_merge(self):
        name = self.s.collect('daily', DAY)['run']['run_id']
        self.calls.clear()
        data = fixtures.WindowTests()
        data.folder, data.sources = self.s.root, self.sources
        choices = fixtures.WindowTests.browser_choices(data, name, 'firefox')
        path = self.folder / 'decisions.json'
        path.write_bytes(run_daily.encoded(choices))
        def do(*args):
            command = scheduled.parser().parse_args(['--root', str(self.s.root), *args])
            return scheduled.dispatch(self.s, command)
        rec = do('record', name, '--browser', 'firefox', '--file', str(path))
        self.assertEqual('parked', rec['run']['phase'])
        self.assertEqual(1, rec['progress']['classification']['recorded_candidates'])
        result = do('save-browser', name, '--browser', 'firefox')
        self.assertEqual(1, result['progress']['publication']['completed_browsers'])
        self.assertEqual('held', result['run']['phase'])
        tree = self.s.pool.tree(name)
        child = self.s.collect('daily', DAY, parent=name, reason='overlap', browsers=['firefox'])
        with self.assertRaisesRegex(scheduled.PoolFull, 'Unresolved publication'):
            do('incomplete', child['run']['run_id'])
        self.s.action(child['run']['run_id'], 'park')
        self.calls.clear()
        head = run_daily.commit_candidate(tree)
        with self.assertRaisesRegex(ValueError, 'unmerged'):
            do('retire', name)
        git(self.repo, 'fetch', str(tree), head)
        git(self.repo, 'merge', '--ff-only', 'FETCH_HEAD')
        self.assertEqual('retired', do('retire', name)['run']['phase'])
        self.assertEqual(0, self.s.pool.count())
        replay = self.s.collect('daily', DAY, parent=child['run']['run_id'], reason='already saved', browsers=['firefox'])
        self.assertTrue(replay['already_published'])
        self.assertEqual([], self.calls)

    def test_legacy_and_managed_candidates_and_public_files_match(self):
        managed = self.s.collect('daily', DAY)
        name = managed['run']['run_id']
        legacy = self.folder / 'legacy' / name
        scheduled._invoke(self.repo, legacy, ['--mode', 'daily', '--cutoff', DAY, '--daily-status'])
        def inventory(root):
            return {p.relative_to(root): p.read_bytes() for p in root.rglob('*.json')}
        self.assertEqual(inventory(legacy / 'work/candidates'),
                         inventory(self.s.runs / name / 'work/candidates'))
        data = fixtures.WindowTests()
        data.folder, data.sources = self.s.root, self.sources
        choices = fixtures.WindowTests.browser_choices(data, name, 'firefox')
        path = self.folder / 'choices.json'
        path.write_bytes(run_daily.encoded(choices))
        opts = ['--save-browser', 'firefox', '--save-features', str(path)]
        self.s.action(name, 'save-browser', opts)
        scheduled._invoke(self.repo, legacy, opts)
        self.assertTrue(inventory(self.repo / 'data'))
        self.assertEqual(inventory(self.repo / 'data'), inventory(self.s.pool.tree(name) / 'data'))

    def test_low_space_waits_and_return_restarts_without_network(self):
        with patch('pipeline.scheduled.shutil.disk_usage', return_value=SimpleNamespace(free=scheduled.GIB)):
            with self.assertRaises(scheduled.PoolFull):
                self.s.collect('daily', DAY)
        self.assertFalse(self.calls)
        self.assertEqual(0, self.s.pool.count())
        store = self.s._store
        def interrupt(rec, phase, *args):
            if phase == 'parked':
                raise OSError('stopped after return')
            store(rec, phase, *args)
        with patch.object(self.s, '_store', side_effect=interrupt), self.assertRaises(OSError):
            self.s.collect('daily', DAY)
        self.assertEqual(0, self.s.pool.count())
        self.calls.clear()
        replay = self.s.collect('daily', DAY)
        self.assertEqual([], self.calls)
        self.assertEqual('parked', replay['run']['phase'])
        with patch('pipeline.scheduled.shutil.disk_usage', return_value=SimpleNamespace(free=scheduled.GIB)):
            with self.assertRaises(scheduled.PoolFull):
                self.s.action(replay['run']['run_id'], 'export')

    def test_sunday_overlap_keeps_separate_workspaces_and_cutoffs(self):
        day = '2026-11-29T07:00:00+09:00'
        request = self.request
        other = {}
        def overlap(url):
            self.request = request
            with self.assertRaises(RuntimeError):
                self.s.collect('daily', day)
            other.update(self.s.collect('weekly_reconcile', WEEK))
            return request(url)
        self.request = overlap
        daily = self.s.collect('daily', day)
        self.assertNotEqual(daily['run']['run_id'], other['run']['run_id'])
        self.assertEqual(1, other['checkout_count'])
        self.assertEqual(0, daily['checkout_count'])
        self.assertGreater(daily['run']['reused_bytes'], 0)
        self.assertEqual(2, len(scheduled.report(self.s.root)['runs']))

    def test_open_journal_or_a_link_outside_the_run_blocks_return(self):
        name = self.s.collect('daily', DAY, keep=True)['run']['run_id']
        run = self.s.runs / name
        journal = run / 'publication.json'
        journal.write_text('{"status":"preparing"}')
        with self.assertRaisesRegex(ValueError, 'journal'):
            self.s.action(name, 'park')
        journal.write_text('{"status":"rolled_back"}')
        candidate = next((run / 'work/candidates').glob('*.json'))
        outside = self.folder / 'extra'
        os.link(candidate, outside)
        with self.assertRaisesRegex(ValueError, 'external hard link'):
            self.s.action(name, 'park')
        self.assertEqual(1, self.s.pool.count())
        outside.unlink()
        self.assertEqual('parked', self.s.action(name, 'park')['run']['phase'])

    def test_import_from_parked_parent_only_reuses_identical_revisions(self):
        url = self.sources['firefox-beta']['url']
        self.payloads[url] = self.payloads[url].replace(
            '</div>', '<p id="colors">Toolbar colors added.</p></div>')
        name = self.s.collect('daily', DAY)['run']['run_id']
        data = fixtures.WindowTests()
        data.folder, data.sources = self.s.root, self.sources
        path = self.folder / 'choices.json'
        path.write_bytes(run_daily.encoded(data.browser_choices(name, 'firefox')))
        def record(run, file):
            return self.s.action(run, 'record', ['--browser', 'firefox', '--record-decisions', str(file)])
        self.assertEqual(2, record(name, path)['result']['recorded'])
        ledger = self.s.runs / name / 'work/classification-progress.json'
        original = ledger.read_bytes()
        run_daily.commit_candidate(self.repo)
        child = self.s.collect('daily', DAY, parent=name, reason='updated main')['run']
        self.assertFalse(self.s.pool.tree(name).exists())
        self.assertEqual(2, record(child['run_id'], ledger)['result']['recorded'])
        self.payloads[url] = self.payloads[url].replace('Toolbar colors added.', 'Toolbar colors and gradients added.')
        child_ledger = self.s.runs / child['run_id'] / 'work/classification-progress.json'
        grandchild = self.s.collect('daily', DAY, parent=child['run_id'], reason='corrected source')['run']
        result = record(grandchild['run_id'], child_ledger)['result']
        self.assertEqual(0, result['recorded'])
        self.assertEqual(2, len(result['excluded']))
        self.assertEqual(0, self.s.pool.count())
        self.assertEqual(original, ledger.read_bytes())
        from pipeline import classification_progress as cp
        with self.assertRaisesRegex(ValueError, 'direct parent'):
            cp._ledger_origin(self.s.pool.tree(grandchild['run_id']), self.s.runs / grandchild['run_id'],
                              self.s.runs / name, data.state(grandchild['run_id']))

    def test_first_checkpoint_failure_preserves_setup_and_releases_slot(self):
        def fail_state(path, raw):
            if path.name == 'feature-run.json':
                raise OSError('full disk before any HTTP')
            run_daily.durable(path, raw)
        with patch.object(collect, 'durable', side_effect=fail_state), self.assertRaises(OSError):
            self.s.collect('daily', DAY)
        self.assertEqual([], self.calls)
        self.assertEqual(0, self.s.pool.count())
        name = scheduled.scope('daily', DAY)[0]
        self.assertEqual('pending', self.s.action(name, 'inspect')['run']['phase'])
        backups = list((self.s.runs / name).glob('.interrupted-setup-*'))
        self.assertEqual(1, len(backups))
        self.assertTrue((backups[0] / '.owner').is_file())
        self.assertEqual('parked', self.s.collect('daily', DAY)['run']['phase'])
        self.assertEqual(0, self.s.pool.count())

    def test_killed_setup_is_retried_without_discarding_unknown_data(self):
        def abort(path, raw):
            if path.name == 'feature-run.json':
                raise KeyboardInterrupt()
            run_daily.durable(path, raw)
        with patch.object(collect, 'durable', side_effect=abort), self.assertRaises(KeyboardInterrupt):
            self.s.collect('daily', DAY)
        self.assertEqual(1, self.s.pool.count())
        work = self.s.runs / scheduled.scope('daily', DAY)[0] / 'work'
        extra = work / 'manual-note'
        extra.write_text('important')
        with self.assertRaisesRegex(ValueError, 'Unknown interrupted setup'):
            self.s.collect('daily', DAY)
        self.assertEqual('important', extra.read_text())
        self.assertEqual([], self.calls)
        extra.unlink()
        self.assertEqual('parked', self.s.collect('daily', DAY)['run']['phase'])
        self.assertEqual(0, self.s.pool.count())

    def test_interrupted_baseline_temp_is_preserved_but_never_used(self):
        with patch.object(scheduled.comparison_state, 'pin', side_effect=OSError('interrupt')):
            with self.assertRaises(OSError):
                self.s.collect('daily', DAY)
        folder = self.s.runs / scheduled.scope('daily', DAY)[0]
        pending = folder / '.pending-1abc23xy'
        pending.symlink_to(folder / scheduled.body_store.MARKER)
        with self.assertRaises(ValueError):
            self.s.collect('daily', DAY)
        pending.unlink()
        run_daily.durable(pending, b'uncommitted')
        self.assertFalse(self.calls)
        result = self.s.collect('daily', DAY)
        self.assertTrue(result['result']['collection_complete'])
        self.assertEqual(b'uncommitted', pending.read_bytes())
        self.assertEqual('parked', result['run']['phase'])
