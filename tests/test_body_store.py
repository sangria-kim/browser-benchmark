"""Content sharing must not change per-run observation or publication semantics."""
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from pipeline import feature_enrichment
from pipeline.collectors.browser import BrowserCollector, Response, body_store
from pipeline.collectors.browser.cache import seed_cache


def put(browser):
    return body_store.store_body(browser, b'fixture')


class BodyStoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.parent = Path(tmp.name).resolve()
        self.run_a = self.parent / 'a'
        self.run_b = self.parent / 'b'
        for run in (self.run_a, self.run_b):
            run.mkdir()
            (run / body_store.MARKER).write_bytes(b'1\n')
        self.a = self.run_a / 'work/browser'
        self.b = self.run_b / 'work/browser'
        self.pool = self.parent / body_store.POOL
        self.key = hashlib.sha256(b'fixture').hexdigest()
        self.blob = self.pool / self.key[:2] / self.key

    def test_concurrent_runs_publish_one_blob(self):
        with concurrent.futures.ProcessPoolExecutor(max_workers=2) as workers:
            self.assertEqual(list(workers.map(put, [self.a, self.b, self.a, self.b])), [self.key] * 4)
        self.assertEqual(list(self.pool.glob('*/*')), [self.blob])
        self.assertEqual(self.blob.stat().st_nlink, 1)
        counts = [body_store.cache_stats(r) for r in (self.run_a, self.run_b)]
        self.assertEqual(sum(s['new_bytes'] for s in counts), 7)
        self.assertEqual(sum(s['reused_bytes'] for s in counts), 7)
        for run in (self.run_a, self.run_b):
            self.assertEqual(list(body_store.iter_references(run)), [(self.key, 7)])
            self.assertFalse((run / 'work/browser/cache').exists())

    def test_no_implicit_access_between_runs_or_forged_refs(self):
        put(self.a)
        with self.assertRaises(ValueError):
            body_store.read_body(self.b, self.key)
        ref = self.a / body_store.REFS / self.key
        target = self.b / body_store.REFS / self.key
        target.parent.mkdir(parents=True)
        target.write_bytes(ref.read_bytes())
        with self.assertRaises(ValueError):
            body_store.read_body(self.b, self.key)
        ref.write_text(json.dumps(dict(json.loads(ref.read_text()), length=1)))
        with self.assertRaisesRegex(ValueError, 'checksum'):
            body_store.read_body(self.a, self.key)
        with self.assertRaisesRegex(ValueError, 'length'):
            put(self.a)
        with self.assertRaisesRegex(ValueError, 'checksum'):
            body_store.read_body(self.a, '../../outside')

    def test_missing_invalid_and_linked_markers_fail_closed(self):
        put(self.a)
        marker = self.run_a / body_store.MARKER
        marker.write_bytes(b'2\n')
        with self.assertRaises(ValueError):
            put(self.a)
        marker.unlink()
        with self.assertRaises(ValueError):
            body_store.read_body(self.a, self.key)
        marker.symlink_to(self.run_b / body_store.MARKER)
        with self.assertRaises(ValueError):
            put(self.a)

    def test_linked_files_are_not_overwritten(self):
        self.pool.symlink_to(self.parent / 'outside')
        with self.assertRaises(ValueError):
            put(self.a)
        self.assertFalse((self.parent / 'outside').exists())
        self.pool.unlink()
        put(self.a)
        self.blob.unlink()
        other = self.parent / 'other'
        other.write_bytes(b'fixture')
        for link in (os.symlink, os.link):
            link(other, self.blob)
            with self.assertRaises(ValueError):
                put(self.a)
            with self.assertRaises(ValueError):
                body_store.read_body(self.a, self.key)
            self.blob.unlink()
        self.assertEqual(other.read_bytes(), b'fixture')

    def test_interrupt_after_blob_is_retryable(self):
        write = body_store.durable
        def fail_ref(path, raw):
            if path.parent.name == body_store.REFS:
                raise OSError('interrupted')
            write(path, raw)

        with patch.object(body_store, 'durable', side_effect=fail_ref), self.assertRaises(OSError):
            put(self.a)
        self.assertEqual(self.blob.read_bytes(), b'fixture')
        self.assertEqual(list(body_store.iter_references(self.run_a)), [])
        with self.assertRaises(ValueError):
            body_store.read_body(self.a, self.key)
        put(self.a)
        self.assertEqual(body_store.read_body(self.a, self.key), b'fixture')

    def test_corrupt_body_is_rejected_until_fresh_bytes_arrive(self):
        put(self.a)
        self.blob.write_bytes(b'altered')
        with self.assertRaisesRegex(ValueError, 'checksum'):
            feature_enrichment.verify_body(self.a.parent, {'content_sha256': self.key}, self.key)
        self.assertEqual(self.blob.read_bytes(), b'altered')
        put(self.b)
        self.assertEqual(next(self.pool.glob('.corrupt-*')).read_bytes(), b'altered')
        feature_enrichment.verify_body(self.a.parent, {'content_sha256': self.key}, self.key)
        self.assertEqual(body_store.read_body(self.b, self.key), b'fixture')

    def test_legacy_export_is_independent_and_idempotent(self):
        put(self.a)
        for _ in range(2):
            self.assertEqual(body_store.export_run_cache(self.run_a), 1)
        local = self.a / 'cache' / self.key
        self.assertNotEqual(local.stat().st_ino, self.blob.stat().st_ino)
        local.write_bytes(b'altered')
        with self.assertRaisesRegex(ValueError, 'checksum'):
            body_store.export_run_cache(self.run_a)
        self.assertEqual(body_store.read_body(self.a, self.key), b'fixture')

    def test_export_rejects_unreferenced_response_and_safari_proof(self):
        put(self.a)
        progress = self.a / 'safari-technology-preview-progress.json'
        for row in (dict(responses={'url': {'sha256': self.key}}),
                    dict(responses={}, apple_release_one={'requests': {'url': {'sha256': self.key}}})):
            progress.write_text(json.dumps(row))
            path = self.a / body_store.REFS / self.key
            path.unlink()
            with self.assertRaisesRegex(ValueError, 'reference'):
                body_store.export_run_cache(self.run_a)
            self.assertFalse((self.a / 'cache').exists())
            put(self.a)

    def test_handoff_between_legacy_and_managed_contexts(self):
        legacy = self.parent / 'original'
        put(legacy)
        progress = dict(cutoff='2026-12-20', responses={'page': dict(sha256=self.key)}, documents=['page'])
        (legacy / 'test-progress.json').write_text(json.dumps(progress))
        seed_cache(legacy, self.a, progress['cutoff'])
        with self.assertRaisesRegex(ValueError, 'cutoff mismatch'):
            seed_cache(self.a, self.b, '2026-12-21')
        self.assertFalse(self.b.exists())
        seed_cache(self.a, self.b, progress['cutoff'])
        self.assertEqual(body_store.cache_stats(self.run_b)['reused_bytes'], 7)
        self.assertFalse((self.b / 'cache').exists())
        other = self.parent / 'other'
        seed_cache(self.b, other, progress['cutoff'])
        self.assertEqual((other / 'cache' / self.key).read_bytes(), b'fixture')
        self.assertEqual(json.loads((other / 'test-progress.json').read_text())['documents'], [])

    def test_new_observations_do_not_reuse_prior_response_metadata(self):
        source = {'source_id': 'edge-stable', 'browser': 'edge', 'parser': 'html_index',
                  'url': 'https://example.test/'}
        observations = []
        calls = []

        def fetch(url):
            calls.append(url)
            return Response(url, b'fixture', 200, {'ETag': str(len(calls))},
                            f'2026-12-{16+len(calls)}T00:00:00Z')

        for browser in (self.a, self.b):
            collector = BrowserCollector(self.parent / 'repo', browser, fetch)
            collector.collect(source, '2026-12-20', '2026-11-20', review_only=True)
            collector.get(source['url'])
            observations.append(collector.progress['responses'][source['url']])
        self.assertEqual(calls, [source['url']] * 2)
        self.assertEqual(observations[0]['sha256'], observations[1]['sha256'])
        self.assertNotEqual(observations[0]['observed_at'], observations[1]['observed_at'])
        self.assertNotEqual(observations[0]['headers'], observations[1]['headers'])
        self.assertEqual(observations[0]['length'], 7)
        collector = BrowserCollector(self.parent / 'repo', self.b, fetch, resume=True)
        collector.collect(source, '2026-12-20', '2026-11-20', review_only=True)
        self.assertEqual(collector.get(source['url']).body, b'fixture')
        self.assertEqual(len(calls), 2)
        self.assertNotEqual(body_store.store_body(self.b, b'changed'), self.key)
        self.assertEqual(body_store.cache_stats(self.run_b)['body_count'], 2)
