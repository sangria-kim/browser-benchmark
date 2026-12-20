"""Check private evidence before publication and retry failed feature reviews."""
import unittest
from unittest.mock import patch

import test_collection_windows as windows
import test_feature_enrichment as enrichment
import test_scheduled as fixture
from pipeline import run_daily, scheduled
from pipeline.collectors.browser import body_store
from pipeline.feature_enrichment import read_jobs


class ScheduledEvidenceTests(unittest.TestCase):
    setUp = fixture.ScheduledTests.setUp
    configure_small_registry = fixture.ScheduledTests.configure_small_registry
    request = fixture.ScheduledTests.request

    def firefox_body(self, name):
        progress = run_daily.read(self.s.runs / name / 'work/browser/firefox-beta-progress.json')
        key = progress['responses'][self.sources['firefox-beta']['url']]['sha256']
        return self.s.runs / body_store.POOL / key[:2] / key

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
        tree = self.s.pool.tree(name)
        blob = self.firefox_body(name)
        raw = blob.read_bytes()
        self.calls.clear()
        for failure in ('missing', 'corrupt'):
            with self.subTest(failure=failure):
                if failure == 'missing':
                    blob.unlink()
                else:
                    run_daily.durable(blob, bytes([raw[0] ^ 1]) + raw[1:])
                with patch.object(scheduled, '_invoke', wraps=scheduled._invoke) as invoke:
                    with self.assertRaises(ValueError):
                        self.s.action(name, 'save-browser', ['--save-browser', 'firefox'])
                    self.assertFalse(any('--save-browser' in call.args[2] for call in invoke.call_args_list))
                self.assertEqual('', run_daily.git(tree, 'status', '--porcelain', '--untracked-files=all'))
                self.assertFalse((tree / 'data').exists())
                self.assertFalse(self.calls)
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
        with self.assertRaises(ValueError):
            self.s.action(name, 'save-item', options)
        self.assertFalse((self.s.pool.tree(name) / 'data').exists())
        run_daily.durable(blob, raw)
        saved = self.s.action(name, 'save-item', options)
        self.assertTrue(saved['result']['changed'])
        self.assertEqual([], self.calls)

    def test_resume_retries_only_failed_enrichment_after_complete_collection(self):
        registry = run_daily.read(self.registry)
        source = next(row for row in registry['sources'] if row['source_id'] == enrichment.SID)
        source['parser'] = self.sources[enrichment.SID]['parser']
        self.registry.write_bytes(run_daily.encoded(registry))
        data = enrichment.FeatureReviewTests()
        data.root, data.sources = self.repo, registry['sources']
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
