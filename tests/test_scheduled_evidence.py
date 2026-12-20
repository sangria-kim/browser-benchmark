"""Check private evidence before publication and retry failed feature reviews."""
import unittest
from unittest.mock import patch

import test_collection_windows as windows
import test_feature_enrichment as enrichment
import test_scheduled as fixture
from pipeline import run_daily, scheduled
from pipeline.collectors.browser import body_store
from pipeline.collectors.browser.collector import BrowserCollector, canonical
from pipeline.feature_enrichment import read_jobs


class ScheduledEvidenceTests(unittest.TestCase):
    setUp = fixture.ScheduledTests.setUp
    configure_small_registry = fixture.ScheduledTests.configure_small_registry
    request = fixture.ScheduledTests.request

    def firefox_body(self, name):
        progress = run_daily.read(self.s.runs / name / 'work/browser/firefox-beta-progress.json')
        key = progress['responses'][self.sources['firefox-beta']['url']]['sha256']
        return self.s.runs / body_store.POOL / key[:2] / key

    def assert_blocked(self, name, action, options):
        tree = self.s.pool.tree(name)
        with patch.object(scheduled, '_invoke', wraps=scheduled._invoke) as invoke:
            with self.assertRaises(ValueError):
                self.s.action(name, action, options)
            self.assertFalse(any(options[0] in call.args[2] for call in invoke.call_args_list))
        self.assertEqual('', run_daily.git(tree, 'status', '--porcelain', '--untracked-files=all'))
        self.assertFalse((tree / 'data').exists())
        self.assertFalse(self.calls)

    def test_held_save_requires_intact_shared_evidence(self):
        name = self.s.collect('daily', fixture.DAY)['run']['run_id']
        data = windows.WindowTests()
        data.folder, data.sources = self.s.root, self.sources
        path = self.folder / 'decisions.json'
        path.write_bytes(run_daily.encoded(data.browser_choices(name, 'firefox')))
        recorded = self.s.action(name, 'record', ['--browser', 'firefox', '--record-decisions', str(path)],
                                 keep=True)
        self.assertEqual('held', recorded['run']['phase'])
        self.assertEqual(1, recorded['progress']['classification']['recorded_candidates'])
        blob = self.firefox_body(name)
        raw = blob.read_bytes()
        self.calls.clear()
        for failure in ('missing', 'corrupt'):
            with self.subTest(failure=failure):
                if failure == 'missing':
                    blob.unlink()
                else:
                    run_daily.durable(blob, bytes([raw[0] ^ 1]) + raw[1:])
                self.assert_blocked(name, 'save-browser', ['--save-browser', 'firefox'])
        run_daily.durable(blob, raw)
        saved = self.s.action(name, 'save-browser', ['--save-browser', 'firefox'])
        self.assertEqual(1, saved['progress']['publication']['completed_browsers'])

    def test_url_only_item_resolves_its_source_and_checks_evidence(self):
        name = self.s.collect('daily', fixture.DAY, keep=True)['run']['run_id']
        request = dict(browser='firefox', url=self.sources['firefox-beta']['url'],
                       canonical_key='groups', title='Tab groups')
        path = self.folder / 'item.json'
        path.write_bytes(run_daily.encoded(request))
        options = ['--save-item', str(path)]
        blob = self.firefox_body(name)
        raw = blob.read_bytes()
        self.calls.clear()
        blob.unlink()
        self.assert_blocked(name, 'save-item', options)
        run_daily.durable(blob, raw)
        saved = self.s.action(name, 'save-item', options)
        self.assertTrue(saved['result']['changed'])
        self.assertEqual([], self.calls)

    def configure_chrome(self):
        registry = run_daily.read(self.registry)
        source = next(row for row in registry['sources'] if row['source_id'] == enrichment.SID)
        source['parser'] = self.sources[enrichment.SID]['parser']
        self.registry.write_bytes(run_daily.encoded(registry))
        return registry['sources']

    def chrome_article(self, *, partial, failed_review=False):
        registry = self.configure_chrome()
        if failed_review:
            data = enrichment.FeatureReviewTests()
            data.root, data.sources = self.repo, registry
            data.select('Toolbar color')
        run_daily.commit_candidate(self.repo)
        url = enrichment.HOME + '2026/11/release.html'
        self.payloads[enrichment.HOME] = windows.WindowTests.card(url, '2026-11-14')
        self.payloads[url] = windows.WindowTests.article('2026-11-14')
        if failed_review:
            self.payloads[enrichment.HOME] += enrichment.card(enrichment.URL)
            self.payloads[enrichment.URL] = TimeoutError('synthetic detail outage')
        if partial:
            other = enrichment.HOME + '2026/11/other.html'
            self.payloads[enrichment.HOME] += windows.WindowTests.card(other, '2026-11-14')
            self.payloads[other] = TimeoutError('synthetic detail outage')
        # Keep an authentic earlier checkpoint from the same run and cutoff.
        snapshots = []
        write = BrowserCollector.write_progress

        def capture(collector):
            write(collector)
            if collector.source['source_id'] == enrichment.SID and not snapshots:
                snapshots.append(collector.progress_path.read_bytes())

        with patch.object(BrowserCollector, 'write_progress', capture):
            name = self.s.collect('daily', fixture.DAY, keep=True)['run']['run_id']
        self.calls.clear()
        run = self.s.runs / name
        state = run_daily.read(run / 'feature-run.json')
        self.assertEqual('partial' if partial else 'complete', state['source_results'][enrichment.SID]['status'])
        row, = run_daily.read(run / 'work/candidates/chrome-releases.json')
        progress = run / 'work/browser/chrome-releases-progress.json'
        key = row['evidence']['content_sha256']
        self.assertEqual(key, run_daily.read(progress)['responses'][url]['sha256'])
        blob = self.s.runs / body_store.POOL / key[:2] / key
        return name, row, progress, blob, snapshots[0], url

    def test_partial_item_requires_article_when_progress_and_body_are_missing(self):
        name, row, progress, blob, _, _ = self.chrome_article(partial=True)
        path = self.folder / 'item.json'
        path.write_bytes(run_daily.encoded(dict(browser='chrome', source_id=enrichment.SID,
                                                title='Tab groups', canonical_key='groups',
                                                source_item_id=row['source_item_id'],
                                                revision_id=row['revisions'][-1]['revision_id'])))
        options = ['--save-item', str(path)]
        checkpoint, raw = progress.read_bytes(), blob.read_bytes()
        progress.unlink()
        blob.unlink()
        self.assert_blocked(name, 'save-item', options)
        run_daily.durable(progress, checkpoint)
        run_daily.durable(blob, raw)
        self.assertTrue(self.s.action(name, 'save-item', options)['result']['changed'])
        self.assertFalse(self.calls)

    def test_complete_browser_requires_article_even_with_valid_earlier_checkpoint(self):
        name, _, progress, blob, earlier, url = self.chrome_article(partial=False)
        data = windows.WindowTests()
        data.folder, data.sources = self.s.root, self.sources
        path = self.folder / 'choices.json'
        path.write_bytes(run_daily.encoded(data.browser_choices(name, 'chrome')))
        options = ['--save-browser', 'chrome', '--save-features', str(path)]
        checkpoint, raw = progress.read_bytes(), blob.read_bytes()
        run_daily.durable(progress, earlier)
        old = run_daily.read(progress)
        self.assertNotIn(url, old['responses'])
        checksum = old.pop('checkpoint_sha256')
        self.assertEqual(checksum, run_daily.digest(canonical(old)))
        blob.unlink()
        self.assert_blocked(name, 'save-browser', options)
        run_daily.durable(progress, checkpoint)
        run_daily.durable(blob, raw)
        saved = self.s.action(name, 'save-browser', options)
        self.assertEqual(1, saved['progress']['publication']['completed_browsers'])
        self.assertFalse(self.calls)

    def test_resume_retries_only_failed_enrichment_after_complete_collection(self):
        data = enrichment.FeatureReviewTests()
        data.root, data.sources = self.repo, self.configure_chrome()
        feature_id = data.select()
        run_daily.commit_candidate(self.repo)
        self.payloads[enrichment.HOME] = enrichment.card(enrichment.URL)
        self.payloads[enrichment.URL] = TimeoutError('synthetic detail outage')
        first = self.s.collect('daily', fixture.DAY)
        self.assertTrue(first['result']['collection_complete'])
        name = first['run']['run_id']
        run = self.s.runs / name

        def review():
            state = run_daily.read(run / 'feature-run.json')
            self.assertEqual('complete', state['status'])
            job, = read_jobs(run / 'work', state, enrichment.SID)
            self.assertEqual(feature_id, job['feature_id'])
            return job

        self.assertIn('error', review())
        self.calls.clear()
        self.payloads[enrichment.URL] = enrichment.article()
        self.assertTrue(self.s.collect('daily', fixture.DAY)['result']['duplicate'])
        self.assertEqual([], self.calls)
        self.assertIn('error', review())
        self.assertTrue(self.s.action(name, 'resume')['result']['collection_complete'])
        self.assertEqual([enrichment.URL], self.calls)
        self.assertIn('candidate', review())
        self.calls.clear()
        self.s.action(name, 'resume')
        self.assertEqual([], self.calls)

    def test_enrichment_resume_cannot_replace_the_primary_inventory(self):
        name, _, progress, blob, earlier, url = self.chrome_article(partial=False, failed_review=True)
        state = self.s.runs / name / 'feature-run.json'
        original = state.read_bytes()
        checkpoint, raw = progress.read_bytes(), blob.read_bytes()
        self.payloads[enrichment.URL] = enrichment.article()
        run_daily.durable(progress, earlier)
        blob.unlink()
        with self.assertRaisesRegex(ValueError, 'inventory'):
            self.s.action(name, 'resume', keep=True)
        run_daily.durable(progress, checkpoint)
        with self.assertRaises(ValueError):
            self.s.action(name, 'resume', keep=True)
        self.assertFalse(self.calls)
        self.assertEqual(original, state.read_bytes())
        run_daily.durable(blob, raw)
        result = self.s.action(name, 'resume', keep=True)
        self.assertTrue(result['result']['collection_complete'])
        self.assertEqual([enrichment.URL], self.calls)
        self.assertEqual(run_daily.digest(raw), run_daily.read(progress)['responses'][url]['sha256'])
