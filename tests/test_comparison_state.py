"""Exercise the private comparison namespace without network or production data."""
from pathlib import Path
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

from pipeline import collect
from pipeline import comparison_state as store
from pipeline.feature_enrichment import FeatureIndex
from pipeline.run_daily import digest, encoded, read, run_lock


SOURCE = 'chrome-platform-status'
NOW = '2026-12-20T07:00:00+09:00'
FIRST = {'cutoff': NOW, 'facts': 'Chrome milestones: Desktop 155.'}


class ComparisonStateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.runs = self.root / 'runs'
        self.legacy = self.root / 'previous'
        self.repo = self.root / 'old-checkout'
        self.repo.mkdir()

    def run_dir(self, name):
        run = self.runs / name
        run.mkdir(mode=0o700, parents=True)
        (run / store.MARKER).write_bytes(b'1\n')
        return run

    def observe(self, run, repo, facts, status='complete'):
        collector = Mock()

        def collect_fake(*args):
            collector.chrome_status_baselines.update(facts)
            return {'status': status}

        collector.collect.side_effect = collect_fake
        collect.collect_one(collector, {'source_id': SOURCE},
                            dict(repository=str(repo), cutoff=NOW, start=NOW, origin='daily'), run)
        return collector.chrome_status_baselines

    def seed(self):
        key = digest(str(self.repo).encode())
        path = self.legacy / f'.browser-benchmark-comparison-{os.getuid()}' / (key + '.json')
        path.parent.mkdir(parents=True, mode=0o700)
        path.write_bytes(encoded({'revision': FIRST}))
        history = self.legacy / ('.feature-enrichment-' + key)
        history.mkdir(mode=0o700)
        (history / (SOURCE + '.json')).write_bytes(encoded({'url': {'features': ['one']}}))
        return path

    def test_import_only_selected_namespace_preserving_original(self):
        source = self.seed()
        old = self.legacy / 'manual'
        old.mkdir()
        prior = FeatureIndex(self.repo, old)
        opts = dict(legacy_private=self.legacy, legacy_repository=self.repo)
        store.initialize(self.runs, **opts)
        run = self.run_dir('daily')
        store.pin(run)
        new = FeatureIndex(self.root / 'new-checkout', run)
        self.assertEqual(prior.history(SOURCE), new.history(SOURCE))
        self.assertEqual(self.observe(old, self.repo, {}), self.observe(run, self.root / 'new-checkout', {}))
        self.observe(run, self.root / 'new-checkout', {'new': FIRST})
        self.assertEqual(read(source), {'revision': FIRST})
        store.initialize(self.runs, **opts)
        self.assertIn('new', new.managed.latest()['chrome'])
        source.write_bytes(encoded({'replaced': FIRST}))
        with self.assertRaisesRegex(ValueError, 'Conflicting'):
            store.initialize(self.runs, **opts)
        self.assertIn('new', new.managed.latest()['chrome'])
        with self.assertRaisesRegex(ValueError, 'No comparison inputs'):
            store.initialize(self.runs, legacy_private=self.legacy, legacy_repository=self.root / 'absent')

    def test_interrupted_initial_save_allows_retry_from_original_seed(self):
        source = self.seed()
        opts = dict(legacy_private=self.legacy, legacy_repository=self.repo)
        with patch.object(store, '_save', side_effect=OSError('disk full')):
            with self.assertRaisesRegex(OSError, 'disk full'):
                store.initialize(self.runs, **opts)
        self.assertFalse((self.runs / store.STORE).exists())
        self.assertFalse(list(self.runs.glob('.pending-comparison-*')))
        self.assertEqual(read(source), {'revision': FIRST})
        store.initialize(self.runs, **opts)
        run = self.run_dir('daily')
        store.pin(run)
        self.assertEqual(self.observe(run, self.repo, {}), {'revision': FIRST})

    def test_lost_history_cannot_be_reinitialized_over_an_existing_snapshot(self):
        store.initialize(self.runs)
        run = self.run_dir('daily')
        frozen = store.pin(run)
        self.observe(run, self.repo, {'new': FIRST})
        live = self.runs / store.STORE
        for lost in (live, live / 'current.json'):
            with self.subTest(lost=lost):
                backup = lost.rename(self.root / 'backup')
                with self.assertRaisesRegex(ValueError, 'Restore missing'):
                    store.initialize(self.runs)
                self.assertFalse(lost.exists())
                backup.rename(lost)
                self.assertEqual(store.pin(run), frozen)
                self.assertEqual(store.snapshot(run).latest()['chrome'], {'new': FIRST})

    def test_later_run_shares_first_facts_but_resume_uses_frozen_input(self):
        store.initialize(self.runs)
        old, new = self.run_dir('first'), self.run_dir('second')
        initial = store.pin(old)
        self.observe(old, self.repo, {'incomplete': FIRST}, status='partial')
        self.assertEqual(store.snapshot(old).latest()['chrome'], {})
        self.observe(old, self.repo, {'one': FIRST})
        store.pin(new)
        other = self.root / 'another'
        self.assertEqual(self.observe(new, other, {'two': FIRST}), {'one': FIRST, 'two': FIRST})
        self.assertEqual(store.pin(old), initial)
        self.assertEqual(self.observe(old, self.repo, {}), {})
        self.observe(old, self.repo, {'two': dict(FIRST, cutoff='2026-12-20T10:00:00+09:00')})
        with self.assertRaisesRegex(ValueError, 'Conflicting first'):
            self.observe(old, self.repo, {'two': dict(FIRST, facts='different')})
        self.assertEqual(store.snapshot(new).latest()['chrome'], {'one': FIRST, 'two': FIRST})

    def test_enrichment_snapshot_keeps_other_writers_and_respects_live_backoff(self):
        store.initialize(self.runs)
        run, other = self.run_dir('daily'), self.run_dir('weekly')
        store.pin(run)
        store.pin(other)
        one = FeatureIndex(self.repo, run)
        two = FeatureIndex(self.root / 'new', other)
        with one.update_history(SOURCE) as history:
            history['a'] = {'features': ['A']}
        with two.update_history(SOURCE) as history:
            history['b'] = {'features': ['B']}
            history['retry_after'] = NOW
        self.assertEqual(one.history(SOURCE), {'retry_after': NOW})
        next_run = self.run_dir('next')
        store.pin(next_run)
        self.assertEqual(set(FeatureIndex(self.repo, next_run).history(SOURCE)), {'a', 'b', 'retry_after'})
        self.assertFalse(list(self.runs.glob('.feature-enrichment-*')))

    def test_require_explicit_init_and_refuse_snapshot_replacement(self):
        run = self.run_dir('daily')
        with self.assertRaises(FileNotFoundError):
            store.pin(run)
        store.initialize(self.runs)
        store.pin(run)
        path = run / store.SNAPSHOT
        data = read(path)
        data['data']['history']['changed'] = {}
        path.write_bytes(encoded(data))
        with self.assertRaisesRegex(ValueError, 'checksum'):
            store.pin(run)
        path.unlink()
        (run / 'feature-run.json').write_text('{}')
        with self.assertRaisesRegex(ValueError, 'repin'):
            store.pin(run)

    def test_never_capture_active_or_corrupt_migration_inputs(self):
        source = self.seed()
        opts = dict(legacy_private=self.legacy, legacy_repository=self.repo)
        with run_lock(self.repo / '.collector-owner'):
            with self.assertRaises(RuntimeError):
                store.initialize(self.runs, **opts)
        source.write_bytes(encoded({'revision': {'facts': 'no cutoff'}}))
        with self.assertRaisesRegex(ValueError, 'ChromeStatus'):
            store.initialize(self.runs, **opts)
        self.assertFalse((self.runs / store.STORE).exists())

    def test_reject_links_missing_marker_and_incompatible_import(self):
        run = self.run_dir('daily')
        store.initialize(self.runs)
        store.pin(run)
        (run / store.MARKER).unlink()
        with self.assertRaisesRegex(ValueError, 'marker'):
            FeatureIndex(self.repo, run)
        (run / store.MARKER).symlink_to(run / store.SNAPSHOT)
        with self.assertRaisesRegex(ValueError, 'Unsafe'):
            store.pin(run)
        with self.assertRaisesRegex(ValueError, 'Specify both'):
            store.initialize(self.runs, legacy_repository=self.repo)
        source = self.seed()
        source.unlink()
        source.symlink_to(run / store.SNAPSHOT)
        with self.assertRaisesRegex(ValueError, 'Unsafe'):
            store.initialize(self.runs, legacy_repository=self.repo, legacy_private=self.legacy)


if __name__ == '__main__':
    unittest.main()
