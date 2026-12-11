"""Private article reviews through the real parser, CLI, resume and publisher."""
import contextlib
import copy
import hashlib
from io import StringIO
import json
from pathlib import Path
import runpy
import shutil
import tempfile
import unittest
from unittest.mock import patch

from pipeline import collect
from pipeline.collectors.browser import Response
from pipeline.collectors.browser.chrome_reviews import ChromeReviews, POLICY_VERSION, parser_sha256
from pipeline.collectors.browser.html import Tree, boundary, blocks
from pipeline.normalize import validate_graph


ROOT = Path(__file__).resolve().parents[1]
HOME = 'https://chromereleases.googleblog.com/'
URL = HOME + '2026/12/test.html'
CUTOFF = '2026-12-11T07:00:00+09:00'
PROFILE = '<meta itemprop="url" content="https://plus.google.com/116899029375914044550">'


def sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


def document(line='<p>Example Editor</p>', *, product='<p id="tabs">Pin tabs.</p>', fields=PROFILE,
             publisher='Google ChromeOS', suffix=''):
    return ('<meta property="article:published_time" content="2026-12-08">'
            '<div class="post-body"><div class="post-content"><script type="text/template">'
            + product + line + '<p>' + publisher + '</p>' + suffix
            + '<span itemprop="author" itemscope itemtype="http://schema.org/Person">'
            + fields + '</span></script></div></div>')


def ledger(markup, url=URL):
    script, = [n for n in Tree(markup).root.walk() if n.tag == 'script']
    return dict(version=1, reviews=[dict(review_id='synthetic-review', source_id='chrome-releases', url=url,
        template_sha256=sha(''.join(script.children)), parser_sha256=parser_sha256(), policy_version=POLICY_VERSION,
        decision='signoff_only', reviewer='Synthetic reviewer', reviewed_at='2026-12-11T09:00:00+09:00',
        evidence_sha256=sha(markup))])


def units(markup, review=None, url=URL):
    diagnostics = []
    rows = blocks(boundary(Tree(markup).root, 'chrome-releases', document_url=url,
        chrome_reviews=ChromeReviews(review) if review is not None else None, review_diagnostics=diagnostics))
    return rows, diagnostics


def unresolved(rows):
    return [r for r in rows if not r['parsed']]


class ChromeReviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.repo = self.base / 'repo'
        shutil.copytree(ROOT / 'config', self.repo / 'config')
        self.markup = document()
        self.review = ledger(self.markup)

    def scan(self, name, markup=None, review=None, **options):
        body = self.markup if markup is None else markup
        pages = {HOME: '<h2><a href="' + URL + '">Update</a></h2>', URL: body}
        run = self.base / name
        state = collect.collect_sources(self.repo, run, source_ids=['chrome-releases'], cutoff=CUTOFF,
            mode='manual', chrome_review_ledger=review, transport=lambda u: Response(u, pages[u].encode()), **options)
        source = json.loads((run / 'work/browser/chrome-releases.json').read_text())
        rows = json.loads((run / 'work/candidates/chrome-releases.json').read_text())
        return state, source, rows

    def test_unknown_metadata_stays_unresolved_and_explicit_name_already_works(self):
        for fields, count in [(PROFILE, 1), ('<meta itemprop="name" content="Google">', 1),
                ('<meta itemprop="name" content="Example Editor">', 0),
                ('<meta itemprop="name" content="Example Editor"><meta itemprop="name" content="Other">', 1)]:
            with self.subTest(fields=fields):
                self.assertEqual(count, len(unresolved(units(document(fields=fields))[0])))

    def test_footer_changes_reuse_review_and_preserve_all_product_units(self):
        before, _ = units(self.markup, self.review)
        after, diag = units(self.markup + '<footer>Archive changed</footer>', self.review)
        self.assertEqual(before, after)
        self.assertEqual(['tabs'], [r['key'] for r in after])
        self.assertEqual('review_matched', diag[0]['review_status'])

    def test_article_and_metadata_changes_expire_review(self):
        for old, new in [('Pin tabs.', 'Share tabs.'), ('Example Editor', 'Another Editor'),
                ('Google ChromeOS', 'Google Chrome OS'), ('Pin tabs.', 'Pin  tabs.'),
                ('Pin tabs.', 'Pin <a href="/feature">tabs</a>.'), ('116899029375914044550', '123')]:
            with self.subTest(old=old, new=new):
                rows, diag = units(self.markup.replace(old, new), self.review)
                self.assertTrue(unresolved(rows))
                self.assertEqual('article_changed', diag[0]['review_status'])

    def test_other_url_and_policy_or_parser_change_cannot_reuse(self):
        rows, diag = units(self.markup, self.review, HOME + '2026/12/copy.html')
        self.assertTrue(unresolved(rows))
        self.assertEqual('missing_review', diag[0]['review_status'])
        for field, value, reason in [('policy_version', 'next-policy', 'policy_changed'),
                                     ('parser_sha256', '0'*64, 'parser_changed'),
                                     ('decision', 'revoked', 'revoked')]:
            row = copy.deepcopy(self.review); row['reviews'][0][field] = value
            rows, diag = units(self.markup, row)
            self.assertTrue(unresolved(rows))
            self.assertEqual(reason, diag[0]['review_status'])

    def test_invalid_review_provenance_and_url_are_rejected(self):
        for field, value in [('review_id', ''), ('reviewer', ''), ('reviewed_at', '2026-12-11'),
                ('reviewed_at', 'nonsense'), ('source_id', 'other'), ('evidence_sha256', 'broken'),
                ('url', URL + '?copy=1'), ('url', URL + '#feature'),
                ('url', URL.replace('googleblog.com', 'googleblog.com.evil.test')),
                ('decision', 'pending'), ('template_sha256', 'x'*64)]:
            with self.subTest(field=field, value=value):
                value_ledger = copy.deepcopy(self.review); value_ledger['reviews'][0][field] = value
                with self.assertRaises(ValueError): ChromeReviews(value_ledger)
        for value in [None, {}, {'version': True, 'reviews': []}, {'version': 2, 'reviews': []}]:
            with self.assertRaises(ValueError): ChromeReviews(value)

    def test_duplicate_reviews_reject_and_revoked_history_is_preserved(self):
        duplicate = copy.deepcopy(self.review)
        duplicate['reviews'].append(copy.deepcopy(duplicate['reviews'][0]))
        with self.assertRaises(ValueError): ChromeReviews(duplicate)
        duplicate['reviews'][1]['review_id'] = 'second'
        with self.assertRaisesRegex(ValueError, 'Conflicting'): ChromeReviews(duplicate)
        duplicate['reviews'][1]['decision'] = 'revoked'
        review = ChromeReviews(duplicate)
        self.assertEqual(duplicate, review.value)
        duplicate['reviews'][0]['decision'] = 'revoked'
        self.assertFalse(unresolved(units(self.markup, review.value)[0]))

    def test_product_ids_links_and_lists_survive_review(self):
        for line in ['<p id="product">Example Editor</p>',
                     '<p><a href="/feature">Example Editor</a></p>',
                     '<ul><li id="product">Example Editor</li></ul>']:
            body = document(line)
            rows, _ = units(body, ledger(body))
            self.assertIn('Example Editor', [r['text'] for r in rows])
            if 'id="product"' in line: self.assertIn('product', [r['key'] for r in rows])

    def test_short_product_and_mid_article_content_are_not_dropped(self):
        self.assertTrue(unresolved(units(document('<p>Share tabs.</p>'), self.review)[0]))
        body = document(product='<p id="first">Example Editor</p>',
                        suffix='<p id="last">Share tabs.</p>')
        rows, _ = units(body, ledger(body))
        self.assertIn(('first', 'Example Editor'), [(r['key'], r['text']) for r in rows])
        self.assertIn(('last', 'Share tabs.'), [(r['key'], r['text']) for r in rows])

    def test_review_does_not_override_missing_or_conflicting_author(self):
        card = '<span itemprop="author" itemscope itemtype="http://schema.org/Person">' + PROFILE + '</span>'
        for body in [self.markup.replace(card, ''), self.markup.replace(card, card + card),
                     self.markup.replace(card, '<div>'+card+'</div>'),
                     document(fields=PROFILE.replace('116899029375914044550', '123')),
                     document(fields=PROFILE + '<meta itemprop="name" content="Someone Else">')]:
            self.assertTrue(unresolved(units(body, ledger(body))[0]))

    def test_ambiguous_template_or_body_does_not_get_new_approval(self):
        script, = [n for n in Tree(self.markup).root.walk() if n.tag == 'script']
        second = '<script type="text/template">' + ''.join(script.children) + '</script>'
        for body in [self.markup.replace('</script>', '</script>' + second), self.markup + self.markup]:
            rows, diag = units(body, self.review)
            self.assertTrue(unresolved(rows))
            self.assertEqual('ambiguous_templates', diag[0]['review_status'])

    def test_actual_collector_preserves_ids_and_hashes_across_runs(self):
        one, source, before = self.scan('one', review=self.review)
        two, _, after = self.scan('two', markup=self.markup+'<footer>Later</footer>', review=self.review)
        self.assertTrue(one['complete'] and two['complete'])
        self.assertEqual([(r['source_item_id'], r['item_content_sha256']) for r in before],
                         [(r['source_item_id'], r['item_content_sha256']) for r in after])
        self.assertEqual('review_matched', source['chrome_reviews'][0]['review_status'])
        self.assertEqual(parser_sha256(), source['chrome_reviews'][0]['parser_sha256'])
        self.assertEqual(sha(self.markup), source['chrome_reviews'][0]['response_sha256'])
        self.assertFalse((self.repo / 'data').exists())
        three, source, changed = self.scan('three', markup=self.markup.replace('Pin tabs.', 'Share tabs.'), review=self.review)
        self.assertFalse(three['complete'])
        self.assertEqual(1, source['unparsed'])
        self.assertEqual(before[0]['source_item_id'], changed[0]['source_item_id'])
        self.assertNotEqual(before[0]['item_content_sha256'], changed[0]['item_content_sha256'])

    def test_legacy_response_bound_reviews_still_work_and_expire(self):
        legacy = {sha(self.markup): [sha('Example Editor')]}
        self.assertTrue(self.scan('old', reviewed_attributions=legacy)[0]['complete'])
        self.assertFalse(self.scan('old-footer', markup=self.markup+'<footer>Later</footer>',
                                   reviewed_attributions=legacy)[0]['complete'])

    def test_resume_requires_original_ledger_and_verifies_snapshot(self):
        self.scan('run', review=self.review)
        original = (self.base / 'run/feature-run.json').read_bytes()
        for supplied in [None, dict(version=1, reviews=[]), ledger(self.markup.replace('Pin tabs.', 'Share tabs.'))]:
            with self.assertRaisesRegex(ValueError, 'original commit.*metadata'):
                self.scan('run', review=supplied, resume=True)
            self.assertEqual(original, (self.base / 'run/feature-run.json').read_bytes())
        self.assertTrue(self.scan('run', review=self.review, resume=True)[0]['complete'])
        with patch('pipeline.collectors.browser.chrome_reviews.parser_sha256', return_value='0'*64):
            with self.assertRaisesRegex(ValueError, 'original commit.*metadata'):
                self.scan('run', review=self.review, resume=True)
        snapshot = self.base / 'run/work/chrome-review-ledger.json'
        self.assertEqual(self.review, json.loads(snapshot.read_text()))
        snapshot.write_text('{}')
        with self.assertRaisesRegex(ValueError, 'Pinned Chrome review'):
            self.scan('run', review=self.review, resume=True)

    def test_missing_or_linked_snapshot_cannot_resume(self):
        for name in ['missing', 'linked']:
            with self.subTest(name=name):
                self.scan(name, review=self.review)
                snapshot = self.base/name/'work/chrome-review-ledger.json'
                content = snapshot.read_bytes()
                snapshot.unlink()
                if name == 'linked':
                    target = self.base/'same-ledger.json'; target.write_bytes(content)
                    snapshot.symlink_to(target)
                with self.assertRaisesRegex(ValueError, 'Pinned Chrome review'):
                    self.scan(name, review=self.review, resume=True)

    def test_changed_input_is_rejected_before_network_on_partial_resume(self):
        pending = dict(version=1, reviews=[])
        self.assertFalse(self.scan('pending', review=pending)[0]['complete'])
        with patch('pipeline.collectors.browser.collector.HTTPTransport') as network:
            with self.assertRaisesRegex(ValueError, 'metadata'):
                collect.collect_sources(self.repo, self.base/'pending', resume=True, chrome_review_ledger=self.review)
            network.assert_not_called()

    def test_cli_wires_external_ledger_without_overriding_global_daily_status(self):
        path = self.base/'reviews.json'; path.write_text(json.dumps(self.review))
        pages = {HOME: '<a href="'+URL+'">Update</a>', URL:self.markup}
        argv = ['pipeline.run_daily', '--repository', str(self.repo), '--private-dir', str(self.base/'runs'),
                '--run-id', 'cli', '--source', 'chrome-releases', '--cutoff', CUTOFF, '--daily-status',
                '--chrome-review-ledger', str(path)]
        with patch('sys.argv', argv), patch('pipeline.collectors.browser.collector.HTTPTransport',
                return_value=lambda u:Response(u,pages[u].encode())), contextlib.redirect_stdout(StringIO()):
            with self.assertRaises(SystemExit) as result:
                runpy.run_path(str(ROOT/'pipeline/run_daily.py'),run_name='__main__')
        self.assertEqual(0, result.exception.code)
        self.assertFalse((self.repo/'data/daily-status').exists())
        state = json.loads((self.base/'runs/cli/feature-run.json').read_text())
        self.assertEqual(['chrome-releases'], state['sources'])
        self.assertEqual(21, len(state['daily_status']['enabled']))

    def test_feature_and_revision_history_survive_saved_reobservation(self):
        def save(name, rows):
            choices = [dict(source_item_id=row['source_item_id'], revision_id=row['revisions'][-1]['revision_id'],
                            canonical_key='pin-tabs', title='Pin tabs') for row in rows]
            collect.save_features(self.repo,self.base/name,choices)
            return json.loads((self.repo/'data/catalog/features/catalog.json').read_text())[0]
        _, _, rows = self.scan('initial',review=self.review)
        first = save('initial', rows)
        source_path = self.repo/'data/source-items/chrome/chrome-releases.json'
        old_source = json.loads(source_path.read_text())[0]
        historical = self.repo/'data/daily-status/2026-12-11.json'
        historical.parent.mkdir(parents=True)
        historical.write_text(json.dumps(dict(date='2026-12-11',cutoff=CUTOFF,status='incomplete',
                                              collected_feature_count=None,change_count=None)))
        history = historical.read_bytes()
        _, _, rows = self.scan('footer',markup=self.markup+'<footer>New footer</footer>',review=self.review)
        second = save('footer', rows)
        new_source = json.loads(source_path.read_text())[0]
        self.assertEqual(first['feature_id'],second['feature_id'])
        self.assertEqual(old_source['source_item_id'],new_source['source_item_id'])
        self.assertEqual(old_source['item_content_sha256'],new_source['item_content_sha256'])
        for revision in old_source['revisions']: self.assertIn(revision,new_source['revisions'])
        for sid, revisions in first['source_revision_ids'].items():
            self.assertTrue(set(revisions) <= set(second['source_revision_ids'][sid]))
        self.assertEqual(history,historical.read_bytes())
        validate_graph(self.repo)
        before = {str(p.relative_to(self.repo)):p.read_bytes() for p in (self.repo/'data').rglob('*.json')}
        state, _, _ = self.scan('changed',markup=self.markup.replace('Pin tabs.','Share tabs.'),review=self.review)
        self.assertFalse(state['complete'])
        with self.assertRaises(ValueError): collect.save_features(self.repo,self.base/'changed',[])
        self.assertEqual(before,{str(p.relative_to(self.repo)):p.read_bytes() for p in (self.repo/'data').rglob('*.json')})
