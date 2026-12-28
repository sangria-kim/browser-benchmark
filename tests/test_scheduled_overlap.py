"""Exercise publication during collection and recovery after a redundant checkout."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
import unittest
from unittest.mock import patch

import test_scheduled as fixture
from pipeline import browser_status, scheduled
from pipeline.run_daily import encoded, git, read


class ScheduledOverlapTests(unittest.TestCase):
    setUp = fixture.ScheduledTests.setUp
    configure_small_registry = fixture.ScheduledTests.configure_small_registry
    request = fixture.ScheduledTests.request

    def test_save_completed_firefox_item_while_safari_is_waiting(self):
        name, _ = scheduled.scope('daily', fixture.DAY)
        run = self.s.runs / name
        tree = self.s.pool.tree(name)
        catalog = tree / 'data/catalog/features/catalog.json'
        detail = tree / browser_status.detail_path('daily', fixture.DAY)
        waiting, release = Event(), Event()
        request = self.request

        def pause_safari(url):
            if url == self.sources['safari-security']['url']:
                waiting.set()
                if not release.wait(45):
                    raise TimeoutError('Synthetic Safari response was not released')
            return request(url)

        self.request = pause_safari
        writer = scheduled.Schedule(self.s.root, str(self.repo))
        item = self.folder / 'item.json'
        options = ['--save-item', str(item)]
        with ThreadPoolExecutor(max_workers=1) as worker:
            task = worker.submit(self.s.collect, 'daily', fixture.DAY)
            try:
                self.assertTrue(waiting.wait(30))
                state = read(run / 'feature-run.json')
                self.assertEqual('collecting', state['status'])
                self.assertEqual('complete', state['source_results']['firefox-beta']['status'])
                row, = read(run / 'work/candidates/firefox-beta.json')
                item.write_bytes(encoded(dict(browser='firefox', source_id='firefox-beta',
                                              canonical_key='tab-groups', title='Tab groups',
                                              source_item_id=row['source_item_id'],
                                              revision_id=row['revisions'][-1]['revision_id'])))
                with self.assertRaises(RuntimeError):
                    writer.collect('daily', fixture.DAY)
                with self.assertRaises(RuntimeError):
                    writer.action(name, 'park')
                saved = writer.action(name, 'save-item', options)['result']
                self.assertTrue(saved['changed'])
                self.assertFalse(task.done())
                self.assertEqual([saved['feature_id']], [f['feature_id'] for f in read(catalog)])
                self.assertTrue(read(self.s.records / (name + '.json'))['publication_open'])
            finally:
                release.set()
            finished = task.result(timeout=30)

        self.assertTrue(finished['result']['collection_complete'])
        self.assertEqual('held', finished['run']['phase'])
        self.assertEqual(1, finished['checkout_count'])
        self.assertTrue(git(tree, 'status', '--porcelain'))
        self.assertTrue(writer.action(name, 'inspect')['run']['publication_open'])
        self.calls.clear()
        again = writer.action(name, 'save-item', options)['result']
        self.assertEqual(saved['feature_id'], again['feature_id'])
        self.assertFalse(again['changed'])
        self.assertEqual([saved['feature_id']], [f['feature_id'] for f in read(catalog)])
        self.assertEqual(1, len(read(detail)['browsers']['firefox']['effects']))
        self.assertEqual([], self.calls)

    def test_interrupted_settlement_retries_without_checkout_or_network(self):
        store = self.s._store

        def interrupt(rec, phase, *args):
            if phase == 'settled':
                self.assertEqual(0, self.s.pool.count())
                raise OSError('stopped after checkout return')
            store(rec, phase, *args)

        with patch.object(scheduled, '_published', return_value=True), \
                patch.object(self.s, '_store', side_effect=interrupt), \
                self.assertRaisesRegex(OSError, 'stopped after checkout return'):
            self.s.collect('daily', fixture.DAY)
        self.assertEqual(0, self.s.pool.count())
        with patch.object(self.s.pool, 'prepare', side_effect=AssertionError('unexpected fetch')), \
                patch.object(self.s.pool, 'acquire', side_effect=AssertionError('unexpected checkout')):
            replay = self.s.collect('daily', fixture.DAY)
        self.assertEqual('settled', replay['run']['phase'])
        self.assertTrue(replay['already_published'])
        self.assertEqual(0, self.s.pool.count())
        self.assertEqual([], self.calls)
