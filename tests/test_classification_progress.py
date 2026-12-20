"""Private-stage integration fixtures use real collectors with fixed HTTP responses."""
import contextlib
import copy
from io import StringIO
import json
import multiprocessing
import subprocess
import sys
from pathlib import Path
import unittest
from unittest.mock import patch

import test_collection_windows as fixtures
from pipeline import browser_status, classification_progress as progress, collect, run_daily
from pipeline.run_daily import encoded, read


def hold_lock(path, channel):
    with run_daily.run_lock(Path(path)):
        channel.send('locked')
        channel.recv()


class ProgressTests(unittest.TestCase):
    # Reuse only fixture helpers, never import/inherit another TestCase's tests.
    setUp = fixtures.WindowTests.setUp
    request = fixtures.WindowTests.request
    args = fixtures.WindowTests.args
    cli = fixtures.WindowTests.cli
    state = fixtures.WindowTests.state
    candidates = fixtures.WindowTests.candidates
    configure_small_registry = fixtures.WindowTests.configure_small_registry
    browser_choices = fixtures.WindowTests.browser_choices
    decisions = fixtures.WindowTests.decisions
    classified = fixtures.WindowTests.classified

    def start(self, name='day', *, weekly=False, android=False):
        self.configure_small_registry()
        if android:
            registry = read(self.registry)
            next(row for row in registry['sources'] if row['source_id'] == 'firefox-android')['enabled'] = True
            self.registry.write_bytes(encoded(registry))
            self.payloads[self.sources['firefox-android']['url']] = self.payloads[self.sources['firefox-beta']['url']]
        self.repo.joinpath('docs').mkdir(exist_ok=True)
        self.repo.joinpath('docs/collection-policy.md').write_text('Fixture classification policy')
        self.payloads[self.sources['firefox-beta']['url']] = self.payloads[self.sources['firefox-beta']['url']].replace(
            '</div>', '<p id="colors">Toolbar colors added.</p></div>')
        self.cli(name, cutoff='2026-11-29T10:00:00+09:00' if weekly else fixtures.STATUS_CUTOFF,
                 mode='weekly_reconcile' if weekly else None, extra=[] if weekly else ['--daily-status'])
        self.calls.clear()
        return self.folder / 'runs' / name

    def record(self, browser, value, name='day'):
        path = self.folder / 'decisions.json'
        path.write_bytes(encoded(value))
        return progress.record(self.repo, self.folder / 'runs' / name, browser, path)

    def part(self, value, index):
        row = value['dispositions'][index]
        return dict(dispositions=[row], decisions=[choice for choice in value['decisions']
            if (choice['source_item_id'], choice['revision_id']) == (row['source_item_id'], row['revision_id'])])

    def public(self):
        return {str(path.relative_to(self.repo)): path.read_bytes() for path in (self.repo / 'data').rglob('*') if path.is_file()}

    def test_partial_restart_then_finalize_preserves_published_browser_and_null_total(self):
        private = self.start()
        for browser in ('chrome',):
            collect.save_features(self.repo, private, self.browser_choices('day', browser), browser=browser)
        before = read(self.repo / browser_status.detail_path('daily', fixtures.STATUS_CUTOFF))['browsers']['chrome']
        value = self.browser_choices('day', 'firefox')
        self.assertEqual(2, len(value['dispositions']))
        self.assertEqual(1, self.record('firefox', self.part(value, 0))['recorded'])
        ledger = private / 'work' / progress.LEDGER
        original = ledger.read_bytes()
        self.assertEqual(0, self.record('firefox', self.part(value, 0))['recorded'])
        self.assertEqual(original, ledger.read_bytes())
        resumed = subprocess.run([sys.executable, '-B', '-m', 'pipeline.collect', '--repository', str(self.repo),
            '--private-dir', str(private), '--progress'], check=True, capture_output=True, text=True, cwd=fixtures.ROOT)
        result = json.loads(resumed.stdout)
        self.assertEqual(1, result['browsers']['firefox']['remaining_known_candidates'])
        self.assertEqual(1, result['publication']['completed_browsers'])
        self.assertEqual(1, result['classification']['completed_browsers'])
        self.assertIsNone(result['browsers']['chrome']['classified_candidates'])
        with self.assertRaisesRegex(ValueError, 'cover all'):
            collect.save_features(self.repo, private, browser='firefox')
        self.record('firefox', self.part(value, 1))
        collect.save_features(self.repo, private, browser='firefox')
        saved = self.public()
        collect.save_features(self.repo, private, browser='firefox')
        self.assertEqual(saved, self.public())
        day = self.repo / 'data/daily-status/2026-11-24.json'
        self.assertIsNone(read(day)['change_count'])
        for browser in ('edge', 'safari', 'whale'):
            self.record(browser, self.browser_choices('day', browser, select=False))
            collect.save_features(self.repo, private, browser=browser)
        self.assertEqual(2, read(day)['collected_feature_count'])
        detail = read(self.repo / browser_status.detail_path('daily', fixtures.STATUS_CUTOFF))
        self.assertEqual(before, detail['browsers']['chrome'])
        self.assertEqual([], self.calls)
        self.assertEqual(5, progress.progress(self.repo, private)['publication']['completed_browsers'])

    def test_head_change_allows_private_work_but_blocks_publication_and_explicit_import_needs_new_collection(self):
        private = self.start()
        collect.save_features(self.repo, private, self.browser_choices('day', 'chrome'), browser='chrome')
        choices = self.browser_choices('day', 'firefox')
        self.record('firefox', self.part(choices, 0))
        run_daily.commit_candidate(self.repo)
        before = self.public()
        self.record('firefox', self.part(choices, 1))
        result = progress.progress(self.repo, private)
        self.assertTrue(result['browsers']['firefox']['classification_complete'])
        self.assertIn('original commit', str(result['browsers']['firefox']['publication_blockers']))
        with self.assertRaisesRegex(ValueError, 'original commit'):
            collect.save_features(self.repo, private, browser='firefox')
        with self.assertRaisesRegex(ValueError, 'original commit'):
            collect.save_features(self.repo, private, choices, browser='firefox')
        self.assertEqual(before, self.public())
        self.assertEqual([], self.calls)
        self.cli('fresh', cutoff=fixtures.STATUS_CUTOFF, extra=['--daily-status'])
        self.assertGreater(len(self.calls), 0)
        fresh = self.folder / 'runs/fresh'
        self.assertEqual(0, progress.progress(self.repo, fresh)['classification']['classified_candidates'])
        result = progress.record(self.repo, fresh, 'firefox', private / 'work' / progress.LEDGER)
        self.assertEqual(2, result['recorded'])
        collect.save_features(self.repo, fresh, browser='firefox')

    def test_invalid_decisions_preserve_bytes(self):
        private = self.start()
        value = self.browser_choices('day', 'firefox')
        first = self.part(value, 0)
        self.record('firefox', first)
        ledger = private / 'work' / progress.LEDGER
        before = ledger.read_bytes()
        invalid = []
        wrong = copy.deepcopy(first); wrong['dispositions'][0]['revision_id'] = 'wrong'; invalid.append(wrong)
        wrong = copy.deepcopy(first); wrong['dispositions'] *= 2; invalid.append(wrong)
        wrong = copy.deepcopy(first); wrong['decisions'] *= 2; invalid.append(wrong)
        wrong = copy.deepcopy(first); wrong['decisions'] = []; invalid.append(wrong)
        wrong = copy.deepcopy(first); wrong['decisions'][0]['evidence_quote'] = 'missing quote'; invalid.append(wrong)
        wrong = copy.deepcopy(first); wrong['decisions'][0]['title'] = 'conflict'; invalid.append(wrong)
        wrong = copy.deepcopy(first); wrong['dispositions'][0]['disposition'] = 'excluded'; invalid.append(wrong)
        wrong = copy.deepcopy(first); wrong['dispositions'][0]['source_id'] = 'edge-beta'; invalid.append(wrong)
        for wrong in invalid:
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                self.record('firefox', wrong)
            self.assertEqual(before, ledger.read_bytes())
        with self.assertRaises(ValueError):
            self.record('edge', first)
        self.assertEqual(before, ledger.read_bytes())

    def test_unknown_evidence_only_target_is_rejected_before_commit_to_private_ledger(self):
        private = self.start()
        value = self.browser_choices('day', 'firefox')
        self.record('firefox', self.part(value, 0))
        ledger = private / 'work' / progress.LEDGER
        before = self.public(), ledger.read_bytes()
        invalid = copy.deepcopy(self.part(value, 1))
        invalid['decisions'][0]['change_kind'] = 'evidence_only'
        with self.assertRaisesRegex(ValueError, 'Evidence-only decisions require an existing feature'):
            self.record('firefox', invalid)
        self.assertEqual(before, (self.public(), ledger.read_bytes()))
        status = progress.progress(self.repo, private)['browsers']['firefox']
        self.assertFalse(status['classification_complete'])
        self.assertEqual(1, status['remaining_known_candidates'])
        self.record('firefox', self.part(value, 1))
        collect.save_features(self.repo, private, browser='firefox')
        self.assertTrue(progress.progress(self.repo, private)['browsers']['firefox']['published'])

    def test_import_skips_legacy_evidence_only_decision_for_missing_feature(self):
        private = self.start()
        value = self.browser_choices('day', 'firefox')
        self.record('firefox', value)
        ledger = private / 'work' / progress.LEDGER
        older = read(ledger)
        older['entries'][0]['decisions'][0]['change_kind'] = 'evidence_only'
        del older['checksum']
        older['checksum'] = run_daily.digest(encoded(older))
        original = encoded(older)
        ledger.write_bytes(original)
        self.assertFalse(progress.progress(self.repo, private)['browsers']['firefox']['classification_complete'])
        self.cli('fresh', cutoff=fixtures.STATUS_CUTOFF, extra=['--daily-status'])
        fresh = self.folder / 'runs/fresh'
        result = progress.record(self.repo, fresh, 'firefox', ledger)
        self.assertEqual(1, result['recorded'])
        self.assertEqual('Evidence-only decisions require an existing feature', result['excluded'][0]['reason'])
        self.assertEqual(original, ledger.read_bytes())
        self.record('firefox', self.browser_choices('fresh', 'firefox'), name='fresh')
        collect.save_features(self.repo, fresh, browser='firefox')
        self.assertTrue(progress.progress(self.repo, fresh)['browsers']['firefox']['published'])

    def test_unrelated_browser_artifact_does_not_block_scoped_record_and_save(self):
        private = self.start()
        state = self.state('day')
        manifest = private / 'work/generations/edge-beta' / state['generations']['edge-beta'] / 'manifest.json'
        manifest.unlink()
        with self.assertRaises((OSError, ValueError)):
            progress.progress(self.repo, private)
        with self.assertRaises((OSError, ValueError)):
            self.record('edge', self.browser_choices('day', 'edge'))
        self.record('firefox', self.browser_choices('day', 'firefox'))
        self.assertEqual(2, collect.save_features(self.repo, private, browser='firefox'))
        result = read(self.repo / browser_status.detail_path('daily', fixtures.STATUS_CUTOFF))
        self.assertEqual('complete', result['browsers']['firefox']['status'])
        self.assertEqual('incomplete', result['browsers']['edge']['status'])
        self.assertFalse(manifest.exists())

    def test_partial_record_rejects_changed_quote_for_accepted_effect(self):
        from pipeline.item_publication import save_item
        private = self.start()
        value = self.browser_choices('day', 'firefox')
        chosen = value['decisions'][0]
        excerpt = next(row['evidence']['excerpt'] for row in self.candidates('day', 'firefox-beta')
                       if row['source_item_id'] == chosen['source_item_id'])
        self.assertGreater(len(excerpt), 12)
        chosen['evidence_quote'] = excerpt[:12]
        request = dict(browser='firefox', source_id='firefox-beta',
                       **{k: v for k, v in chosen.items() if k != 'change_kind'})
        effect = save_item(self.repo, private, request)
        before = self.public()
        invalid = copy.deepcopy(value)
        invalid['decisions'][0]['evidence_quote'] = excerpt[-12:]
        self.assertNotEqual(chosen['evidence_quote'], invalid['decisions'][0]['evidence_quote'])
        with self.assertRaisesRegex(ValueError, 'Cannot overwrite a prior evidence quote'):
            self.record('firefox', invalid)
        self.assertFalse((private / 'work' / progress.LEDGER).exists())
        self.assertEqual(before, self.public())
        self.assertEqual(2, self.record('firefox', value)['recorded'])
        original = (private / 'work' / progress.LEDGER).read_bytes()
        self.assertEqual(2, self.record('firefox', value)['reused'])
        self.assertEqual(original, (private / 'work' / progress.LEDGER).read_bytes())
        collect.save_features(self.repo, private, browser='firefox')
        detail = read(self.repo / browser_status.detail_path('daily', fixtures.STATUS_CUTOFF))
        self.assertIn(effect, detail['browsers']['firefox']['effects'])

    def test_partial_record_cannot_exclude_an_accepted_effect(self):
        from pipeline.item_publication import save_item
        private = self.start()
        value = self.browser_choices('day', 'firefox')
        chosen = value['decisions'][0]
        request = dict(browser='firefox', source_id='firefox-beta',
                       **{k: v for k, v in chosen.items() if k != 'change_kind'})
        effect = save_item(self.repo, private, request)
        first_index = next(i for i, row in enumerate(value['dispositions'])
                           if row['source_item_id'] == chosen['source_item_id'])
        self.record('firefox', self.part(value, 1 - first_index))
        ledger = private / 'work' / progress.LEDGER
        before = ledger.read_bytes(), self.public()
        invalid = copy.deepcopy(self.part(value, first_index))
        invalid['dispositions'][0]['disposition'] = 'excluded'
        invalid['decisions'] = []
        with self.assertRaisesRegex(ValueError, 'Previously selected candidates must retain their final disposition'):
            self.record('firefox', invalid)
        self.assertEqual(before, (ledger.read_bytes(), self.public()))
        self.record('firefox', self.part(value, first_index))
        collect.save_features(self.repo, private, browser='firefox')
        detail = read(self.repo / browser_status.detail_path('daily', fixtures.STATUS_CUTOFF))
        self.assertIn(effect, detail['browsers']['firefox']['effects'])

    def test_corrupt_ledger_and_source_artifacts_are_not_repaired(self):
        private = self.start()
        self.record('firefox', self.browser_choices('day', 'firefox'))
        ledger = private / 'work' / progress.LEDGER
        original = ledger.read_bytes()
        for corrupt in (b'{broken', original.replace(b'Tab groups', b'Bad groups')):
            ledger.write_bytes(corrupt)
            with self.assertRaises(ValueError):
                progress.progress(self.repo, private)
            self.assertEqual(corrupt, ledger.read_bytes())
        ledger.write_bytes(original)
        state = self.state('day')
        paths = [private / 'work/checkpoints/firefox-beta.json', private / 'work/candidates/firefox-beta.json',
                 private / 'work/generations/firefox-beta' / state['generations']['firefox-beta'] / 'manifest.json']
        for path in paths:
            raw = path.read_bytes(); path.write_bytes(b'{}')
            with self.subTest(path=path), self.assertRaises((ValueError, KeyError)):
                progress.progress(self.repo, private)
            self.assertEqual(original, ledger.read_bytes())
            path.write_bytes(raw)

    def test_atomic_failure_preserves_ledger_and_publication_does_not_need_post_write(self):
        private = self.start()
        value = self.browser_choices('day', 'firefox')
        self.record('firefox', self.part(value, 0))
        path = private / 'work' / progress.LEDGER
        before = path.read_bytes()
        with patch('pipeline.classification_progress.durable', side_effect=OSError('before write')):
            with self.assertRaisesRegex(OSError, 'before write'):
                self.record('firefox', self.part(value, 1))
        self.assertEqual(before, path.read_bytes())
        with patch('pipeline.run_daily.os.replace', side_effect=OSError('atomic replacement')):
            with self.assertRaisesRegex(OSError, 'atomic replacement'):
                self.record('firefox', self.part(value, 1))
        self.assertEqual(before, path.read_bytes())
        self.record('firefox', self.part(value, 1))
        # No ledger post-processing can turn an accepted public transaction into failure.
        with patch('pipeline.classification_progress.durable', side_effect=OSError('after publication')):
            collect.save_features(self.repo, private, browser='firefox')
            saved = self.public()
            collect.save_features(self.repo, private, browser='firefox')
            self.assertTrue(progress.progress(self.repo, private)['browsers']['firefox']['published'])
        self.assertEqual(saved, self.public())

    def test_pending_publication_query_does_not_recover_then_finalizer_recovers_once(self):
        private = self.start()
        self.record('firefox', self.browser_choices('day', 'firefox'))
        rel = browser_status.detail_path('daily', fixtures.STATUS_CUTOFF)
        original = collect.store_changes
        def interrupted(root, txn, changes, previous, writer):
            def crash(path, raw):
                run_daily.durable(path, raw)
                if path == root / rel:
                    raise KeyboardInterrupt('publication interrupted')
            return original(root, txn, changes, previous, writer, replace=crash)
        with patch.object(collect, 'store_changes', interrupted), self.assertRaises(KeyboardInterrupt):
            collect.save_features(self.repo, private, browser='firefox')
        interrupted_public = self.public()
        with patch('pipeline.collect.pending_recovery', side_effect=AssertionError('unexpected recovery')):
            with self.assertRaises((ValueError, RuntimeError)):
                progress.progress(self.repo, private)
        self.assertEqual(interrupted_public, self.public())
        collect.save_features(self.repo, private, browser='firefox')
        final = self.public()
        collect.save_features(self.repo, private, browser='firefox')
        self.assertEqual(final, self.public())
        self.assertTrue(progress.progress(self.repo, private)['browsers']['firefox']['published'])

    def test_save_item_then_saved_classification_keeps_accepted_effect(self):
        from pipeline.item_publication import save_item
        private = self.start()
        choices = self.browser_choices('day', 'firefox')
        chosen = choices['decisions'][0]
        request = dict(browser='firefox', source_id='firefox-beta',
            **{k: v for k, v in chosen.items() if k != 'change_kind'})
        effect = save_item(self.repo, private, request)
        choices['decisions'][1]['change_kind'] = 'evidence_only'
        self.record('firefox', choices)
        collect.save_features(self.repo, private, browser='firefox')
        detail = read(self.repo / browser_status.detail_path('daily', fixtures.STATUS_CUTOFF))
        self.assertIn(effect, detail['browsers']['firefox']['effects'])
        self.assertEqual(1, detail['browsers']['firefox']['collected_feature_count'])
        public = self.public()
        collect.save_features(self.repo, private, browser='firefox')
        self.assertEqual(public, self.public())

    def test_private_owner_symlink_and_two_process_locks(self):
        private = self.start()
        self.record('firefox', self.part(self.browser_choices('day', 'firefox'), 0))
        snapshot = {str(p): p.read_bytes() for p in private.rglob('*') if p.is_file()}
        for lock in (private, self.repo):
            parent, child = multiprocessing.Pipe()
            process = multiprocessing.Process(target=hold_lock, args=(str(lock), child))
            process.start()
            try:
                self.assertTrue(parent.poll(10)); self.assertEqual('locked', parent.recv())
                with self.assertRaisesRegex(RuntimeError, 'lock'):
                    progress.progress(self.repo, private)
                with self.assertRaisesRegex(RuntimeError, 'lock'):
                    self.record('firefox', self.browser_choices('day', 'firefox'))
            finally:
                parent.send('release'); process.join(10)
                if process.is_alive(): process.terminate(); process.join()
                parent.close(); child.close()
            self.assertEqual(0, process.exitcode)
        self.assertEqual(snapshot, {str(p): p.read_bytes() for p in private.rglob('*') if p.is_file()})
        marker = private / 'work/.owner'; raw = marker.read_bytes(); marker.write_text('foreign')
        with self.assertRaisesRegex(ValueError, 'ownership'):
            progress.progress(self.repo, private)
        marker.write_bytes(raw)
        linked = self.folder / 'linked'; linked.symlink_to(private)
        with self.assertRaisesRegex(ValueError, 'Linked'):
            progress.progress(self.repo, linked)
        with self.assertRaisesRegex(ValueError, 'outside'):
            progress.progress(self.repo, self.repo / 'private')

    def test_progress_is_read_only_and_cli_has_exclusive_actions(self):
        private = self.start()
        with patch('pipeline.collect.pending_recovery', side_effect=AssertionError('recovery')):
            with patch('pipeline.classification_progress.durable', side_effect=AssertionError('write')):
                self.cli('day', cutoff=None, extra=['--progress'])
        self.assertFalse((private / 'work' / progress.LEDGER).exists())
        self.assertEqual([], self.calls)
        for options in (['--progress', '--resume'], ['--record-decisions', 'input.json'],
                        ['--browser', 'firefox'], ['--progress', '--save-browser', 'firefox']):
            with contextlib.redirect_stderr(StringIO()):
                self.cli('day', cutoff=None, extra=options, expected=2)
        input_path = self.folder / 'cli.json'; input_path.write_bytes(encoded(self.browser_choices('day', 'firefox')))
        self.cli('day', cutoff=None, extra=['--record-decisions', str(input_path), '--browser', 'firefox'])
        self.cli('day', cutoff=None, extra=['--save-browser', 'firefox'])

    def test_weekly_and_next_cutoff_are_independent(self):
        private = self.start(weekly=True)
        self.record('firefox', self.browser_choices('day', 'firefox'))
        collect.save_features(self.repo, private, browser='firefox')
        self.assertEqual(1, progress.progress(self.repo, private)['publication']['completed_browsers'])
        self.cli('next', cutoff='2026-11-30T10:00:00+09:00', mode='weekly_reconcile')
        next_run = self.folder / 'runs/next'
        self.assertEqual(0, progress.progress(self.repo, next_run)['classification']['classified_candidates'])
        with self.assertRaisesRegex(ValueError, 'scope differs'):
            progress.record(self.repo, next_run, 'firefox', private / 'work' / progress.LEDGER)

    def test_changed_revision_import_excludes_only_stale_row_and_preserves_original(self):
        private = self.start(android=True)
        value = self.browser_choices('day', 'firefox')
        self.record('firefox', value)
        old_ledger = private / 'work' / progress.LEDGER
        original = old_ledger.read_bytes()
        url = self.sources['firefox-beta']['url']
        self.payloads[url] = self.payloads[url].replace('Toolbar colors added.', 'Toolbar colors and gradients added.')
        self.cli('changed', cutoff=fixtures.STATUS_CUTOFF, extra=['--daily-status'])
        changed = self.folder / 'runs/changed'
        imported = progress.record(self.repo, changed, 'firefox', old_ledger)
        self.assertEqual(1, imported['recorded'])
        self.assertEqual(2, len(imported['excluded']))
        self.assertEqual(original, old_ledger.read_bytes())
        status = progress.progress(self.repo, changed)['browsers']['firefox']
        self.assertEqual(1, status['classified_candidates'])
        self.assertEqual(2, status['remaining_known_candidates'])
        with self.assertRaisesRegex(ValueError, 'cover all'):
            collect.save_features(self.repo, changed, browser='firefox')
        self.record('firefox', self.browser_choices('changed', 'firefox'), name='changed')
        collect.save_features(self.repo, changed, browser='firefox')

    def test_scope_policy_registry_and_other_run_ledger_are_rejected(self):
        private = self.start()
        value = self.browser_choices('day', 'firefox')
        self.record('firefox', value)
        ledger = private / 'work' / progress.LEDGER
        original = ledger.read_bytes()
        for path, modified in ((self.repo / 'docs/collection-policy.md', b'Changed policy'),
                               (self.registry, self.registry.read_bytes() + b' ')):
            raw = path.read_bytes(); path.write_bytes(modified)
            with self.assertRaises(ValueError):
                progress.progress(self.repo, private)
            with self.assertRaises(ValueError):
                self.record('firefox', value)
            self.assertEqual(original, ledger.read_bytes())
            path.write_bytes(raw)
        state_path = private / 'feature-run.json'; raw = state_path.read_bytes()
        for field, replacement in (('start', '2026-01-01T00:00:00+09:00'), ('sources', ['firefox-beta']),
                                   ('run_id', 'other'), ('cutoff', '2026-11-25T07:00:00+09:00')):
            state = json.loads(raw); state[field] = replacement; state_path.write_bytes(encoded(state))
            with self.assertRaises(ValueError):
                progress.progress(self.repo, private)
            self.assertEqual(original, ledger.read_bytes())
        state_path.write_bytes(raw)
        self.cli('other', cutoff=fixtures.STATUS_CUTOFF, extra=['--daily-status'])
        other = self.folder / 'runs/other'
        (other / 'work' / progress.LEDGER).write_bytes(original)
        with self.assertRaisesRegex(ValueError, 'identity'):
            progress.progress(self.repo, other)
        self.assertEqual(original, ledger.read_bytes())

    def test_cleaned_whole_run_keeps_public_completion_with_unknown_private_stages(self):
        private = self.start()
        collect.save_features(self.repo, private, self.decisions('day'))
        self.assertFalse((private / 'work').exists())
        result = progress.progress(self.repo, private)
        self.assertEqual(5, result['publication']['completed_browsers'])
        self.assertEqual(5, result['classification']['completed_browsers'])
        self.assertEqual(5, result['sources']['unknown'])
        self.assertIsNone(result['classification']['total_candidates'])
        self.assertIsNone(result['classification']['classified_candidates'])
        self.assertFalse((private / 'work').exists())

    def test_partial_sources_keep_known_decisions_and_unknown_is_not_unattempted(self):
        self.configure_small_registry()
        registry = read(self.registry)
        for source in registry['sources']:
            if source['browser'] != 'firefox':
                continue
            source['enabled'] = source['source_id'] in ('firefox-releases', 'firefox-beta', 'firefox-android')
            if source['enabled']:
                source['parser'] = 'html_document'
                self.payloads[source['url']] = ('<meta property="article:published_time" content="2026-11-10">'
                    '<div class="c-release-notes"><p id="tabs">Tabs.</p><p id="colors">Colors.</p></div>')
        self.registry.write_bytes(encoded(registry))
        # A crash before the third source is attempted leaves exact attempted-source evidence.
        original = collect.collect_one
        def stop(collector, source, state, private):
            if source['source_id'] == 'firefox-beta':
                raise KeyboardInterrupt('stopped after first verified source')
            return original(collector, source, state, private)
        with patch('pipeline.collect.collect_one', side_effect=stop), self.assertRaises(KeyboardInterrupt):
            self.cli('day', cutoff=fixtures.STATUS_CUTOFF, extra=['--daily-status'])
        private = self.folder / 'runs/day'
        state = self.state('day')
        completed = [sid for sid, row in state['source_results'].items()
                     if row['status'] == 'complete' and self.sources[sid]['browser'] == 'firefox']
        self.assertTrue(completed)
        sid = completed[0]
        rows = self.candidates('day', sid)
        value = dict(decisions=[], dispositions=[dict(source_id=sid, source_item_id=row['source_item_id'],
            revision_id=row['revisions'][-1]['revision_id'], disposition='excluded') for row in rows])
        self.calls.clear()
        self.record('firefox', self.part(value, 0))
        summary = progress.progress(self.repo, private)
        self.assertEqual({'firefox-releases': 'complete', 'firefox-beta': 'incomplete', 'firefox-android': 'unattempted'},
                         summary['browsers']['firefox']['sources'])
        self.assertIsNone(summary['classification']['total_candidates'])
        self.record('firefox', value)
        with self.assertRaisesRegex(ValueError, 'every pinned source'):
            collect.save_features(self.repo, private, browser='firefox')
        self.assertEqual([], self.calls)
        path = private / 'feature-run.json'; state.pop('attempted_sources'); path.write_bytes(encoded(state))
        summary = progress.progress(self.repo, private)
        self.assertEqual(2, list(summary['browsers']['firefox']['sources'].values()).count('unknown'))
        self.assertEqual(0, summary['sources']['unattempted'])
        self.cli('day', cutoff=fixtures.STATUS_CUTOFF, extra=['--daily-status', '--resume'])
        full = self.browser_choices('day', 'firefox', select=False)
        self.record('firefox', full)
        collect.save_features(self.repo, private, browser='firefox')
        self.assertEqual(1, progress.progress(self.repo, private)['publication']['completed_browsers'])


if __name__ == '__main__':
    unittest.main()
