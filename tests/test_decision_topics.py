import json
import subprocess
import sys
import unittest
from copy import deepcopy
from pathlib import Path

from scripts.decision_topics import CAPABILITIES, detect, example_html


ROOT = Path(__file__).resolve().parents[1]
PRIVATE = 'private-placeholder-🚲'


def item(state, text=PRIVATE, key='a'):
    return {'item_id': key, 'state': state, 'text': text}


def document(*states, key='doc'):
    snapshots = [
        {'version': version, 'complete': True, 'items': [] if state is None else [item(state)]}
        for version, state in enumerate(states, 1)
    ]
    return {'document_id': key, 'first_version': 1, 'last_version': len(states),
            'snapshots': snapshots}


def batch(*docs):
    return {'documents': list(docs), 'capabilities': dict.fromkeys(CAPABILITIES, True)}


def run_cli(raw):
    return subprocess.run([sys.executable, 'scripts/decision_topics.py'], cwd=ROOT,
                          input=raw, capture_output=True)


class DecisionTests(unittest.TestCase):
    def setUp(self):
        self.doc = document('검토 중', '확정')

    def assert_blocked(self, data, code):
        result = detect(data)
        self.assertEqual(result['transitions'], [])
        self.assertEqual(result['completed'], [])
        self.assertEqual([error['code'] for error in result['errors']], [code])
        self.assertNotIn(PRIVATE, str(result))

    def test_unchanged_sentence_and_simultaneous_edits(self):
        data = batch(self.doc)
        expected = detect(data)
        self.assertNotIn(PRIVATE, str(expected))
        change, = expected['transitions']
        self.assertEqual((change['from_state'], change['to_state']), ('검토 중', '확정'))
        self.doc['snapshots'][1]['items'][0]['text'] = '수정'
        self.assertEqual(detect(data), expected)
        self.doc['snapshots'][1]['items'][0]['state'] = '검토 중'
        self.assertEqual(detect(data), {'completed': ['doc'], 'errors': [], 'transitions': []})

    def test_reversal_repetition_and_restoration(self):
        doc = document('검토 중', '확정', '검토 중', '확정', None, None, '보류', '기각')
        changes = detect(batch(doc))['transitions']
        self.assertEqual([(row['from_version'], row['to_version']) for row in changes],
                         [(1, 2), (2, 3), (3, 4), (7, 8)])
        self.assertEqual(len({row['transition_key'] for row in changes}), 4)

    def test_distinct_ids_and_unambiguous_keys(self):
        self.doc['snapshots'][1]['items'][0]['item_id'] = 'b'
        self.assertEqual(detect(batch(self.doc))['transitions'], [])
        other = document('검토 중', '확정', key='a')
        for snapshot in other['snapshots']:
            snapshot['items'][0]['item_id'] = 'b:a'
        data = batch(document('검토 중', '확정', key='a:b'), other,
                     document('검토 중', '확정', key='c'))
        changes = detect(data)['transitions']
        self.assertEqual([row['document_id'] for row in changes], ['a', 'a:b', 'c'])
        self.assertEqual(len({row['transition_key'] for row in changes}), 3)

    def test_retry_reordering_and_identical_copies(self):
        for snapshot in self.doc['snapshots']:
            snapshot['items'].append(item(snapshot['items'][0]['state'], key='b'))
        expected = detect(batch(self.doc))
        self.assertEqual([row['item_id'] for row in expected['transitions']], ['a', 'b'])
        copy = deepcopy(self.doc)
        copy['snapshots'].reverse()
        copy['snapshots'].append(deepcopy(copy['snapshots'][0]))
        items = copy['snapshots'][0]['items']
        items.reverse()
        items.append(deepcopy(items[0]))
        data = batch(copy, self.doc)
        self.assertEqual(detect(data), expected)
        self.assertEqual(detect(data), expected)

    def test_bad_copy_blocks_whole_document_only(self):
        for code in ('document_conflict', 'incomplete_snapshot'):
            bad = deepcopy(self.doc)
            if code == 'document_conflict':
                bad['snapshots'][1]['items'][0]['text'] = '다른 본문'
            else:
                bad['snapshots'][0]['complete'] = False
            good = document('검토 중', '확정', key='good')
            for first, last in [(bad, self.doc), (self.doc, bad)]:
                run = run_cli(json.dumps(batch(first, good, last)).encode())
                self.assertEqual((run.returncode, run.stderr), (1, b''))
                expected = detect(batch(good))
                expected['errors'] = [{'code': code, 'indexes': [0, 2]}]
                self.assertEqual(json.loads(run.stdout), expected)

    def test_duplicate_conflicts(self):
        snapshots = self.doc['snapshots']
        snapshots.append({'version': 2, 'complete': True, 'items': []})
        self.assert_blocked(batch(self.doc), 'version_conflict')
        snapshots.pop()
        snapshots[1]['items'].append(item('보류'))
        self.assert_blocked(batch(self.doc), 'item_conflict')

    def test_history_gaps_and_bounds(self):
        for index in (0, 1, 2):
            doc = document('검토 중', '확정', '보류')
            doc['snapshots'].pop(index)
            self.assert_blocked(batch(doc), 'version_gap')
        self.assert_blocked(batch(dict(self.doc, snapshots=[])), 'version_gap')
        self.assert_blocked(batch(dict(self.doc, first_version=3)), 'invalid_bounds')
        self.assert_blocked(batch(dict(self.doc, last_version=1)), 'outside_bounds')

    def test_each_capability_must_be_explicit(self):
        for key in CAPABILITIES:
            for flag in (False, 1, 'true', None):
                data = batch(self.doc)
                if flag is None:
                    del data['capabilities'][key]
                else:
                    data['capabilities'][key] = flag
                self.assert_blocked(data, 'unverified')
                self.assertEqual(detect(data)['errors'][0]['capabilities'], [key])
        self.assert_blocked({'documents': [self.doc]}, 'unverified')

    def test_schema_and_required_values(self):
        self.assert_blocked([], 'invalid_type')
        self.assert_blocked(batch(), 'empty_batch')
        self.assert_blocked(batch(None), 'invalid_id')
        self.assert_blocked(dict(batch(self.doc), documents={}), 'invalid_type')
        self.assert_blocked(dict(batch(self.doc), extra=PRIVATE), 'unexpected_field')
        for field, value, code in [
            ('document_id', '', 'invalid_id'), ('item_id', ' a', 'invalid_id'),
            ('item_id', None, 'invalid_id'), ('version', True, 'invalid_version'),
            ('first_version', 0, 'invalid_version'), ('last_version', 2.0, 'invalid_version'),
            ('snapshots', {}, 'invalid_type'), ('complete', 1, 'incomplete_snapshot'),
            ('items', None, 'invalid_type'), ('text', ' ', 'invalid_text'),
            ('text', 1, 'invalid_text'), ('state', PRIVATE, 'invalid_state'),
            ('state', [], 'invalid_state'),
        ]:
            with self.subTest(field=field, value=value):
                doc = deepcopy(self.doc)
                snapshot = doc['snapshots'][1]
                target = next(obj for obj in (doc, snapshot, snapshot['items'][0]) if field in obj)
                target[field] = value
                self.assert_blocked(batch(doc), code)
                del target[field]
                self.assert_blocked(batch(doc), 'invalid_id' if field == 'document_id' else 'missing_field')

    def test_json_failure_is_global_and_redacted(self):
        for raw, code in [
            (b'{"a":{"x":1,"x":2}}', 'duplicate_json_key'),
            (PRIVATE.encode(), 'invalid_json'), (b'\xff', 'invalid_json'),
            (b'{"value":NaN}', 'invalid_json'),
        ]:
            run = run_cli(raw)
            self.assertEqual((run.returncode, run.stderr), (1, b''))
            self.assertEqual(json.loads(run.stdout), {'completed': [], 'transitions': [],
                                                       'errors': [{'code': code}]})

    def test_documented_example_runs_and_private_text_stays_local(self):
        doc = (ROOT / 'docs/decision-topics.md').read_text(encoding='utf-8')
        raw = doc.split("<<'JSON'\n")[1].split('\nJSON')[0].encode()
        run = run_cli(raw)
        self.assertEqual((run.returncode, run.stderr), (0, b''))
        change, = json.loads(run.stdout)['transitions']
        self.assertEqual((change['document_id'], change['item_id']), ('sample', 'a'))
        run = run_cli(json.dumps(batch(self.doc)).encode())
        self.assertEqual((run.returncode, run.stderr), (0, b''))
        self.assertNotIn(PRIVATE, str(json.loads(run.stdout)))

    def test_example_is_fixed_and_explains_exclusions(self):
        page = example_html()
        detect(batch(self.doc))
        self.assertEqual(example_html(), page)
        self.assertEqual(page.count('전환 감지'), 1)
        self.assertEqual(page.count('제외 ·'), 4)
        for marker in ('합성 예시', '실제 수집기 미연결', '검토 중 → 확정', '처음', '문장만', '삭제', '복원'):
            self.assertIn(marker, page)
        for marker in (PRIVATE, '<script', '<input', '<form', 'https:', 'http:'):
            self.assertNotIn(marker, page)
