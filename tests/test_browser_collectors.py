import copy
import json
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
from urllib.error import HTTPError

from pipeline.collectors.browser import BrowserCollector, Response
from pipeline.collectors.browser.collector import digest, minimal, docc_items, markdown_items
from pipeline.collectors.browser.html import date_value, Tree, boundary, blocks
from pipeline.collectors.browser.cache import seed_cache
from schemas.validate import load_config, validate_dataset

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / 'tests/fixtures/browser'
REGISTRY = load_config(ROOT / 'config/sources.yml')
CUTOFF = '2026-11-16T00:00:00Z'


def source(name):
    return copy.deepcopy(next(s for s in REGISTRY['sources'] if s['source_id'] == name))


def response(url, value, headers=None, status=200):
    body = value.encode() if isinstance(value, str) else json.dumps(value).encode()
    return Response(url, body, status, headers or {})


class Transport:
    def __init__(self, mapping):
        self.mapping = mapping
        self.calls = []

    def __call__(self, url):
        self.calls.append(url)
        result = self.mapping[url]
        if isinstance(result, Exception):
            raise result
        return result


class CollectorsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / 'repo'
        self.root.mkdir()
        self.private = Path(self.tmp.name) / 'private'

    def tearDown(self):
        self.tmp.cleanup()

    def collect(self, s, mapping, cutoff=CUTOFF, since='2026-10-28', *, mode=None):
        self.transport = Transport(mapping)
        collector = BrowserCollector(self.root, self.private, self.transport)
        collector.collection_mode = mode
        if mode in ('manual', 'weekly_reconcile'):
            collector.window_start = since + 'T00:00:00+09:00'
        state = collector.collect(s, cutoff, since)
        records = json.loads((self.root / 'data/source-items' / s['browser'] / (s['source_id'] + '.json')).read_text())
        validate_dataset({'source_item': records}, {s['source_id']})
        self.assertEqual(state['discovered'], state['processed'] + state['duplicate'] + state['unparsed'])
        return state, records

    def release(self, url, body=None):
        return response(url, body or (FIXTURES / 'releases.html').read_text())

    def index(self, s, urls, next_url=None):
        text = ''.join('<h2><a href="%s">Release</a></h2>' % u for u in urls)
        if next_url:
            text += '<a rel="next" href="%s">next</a>' % next_url
        return response(s['url'], text)

    def test_safari_security_skips_only_explicit_apple_tv_rows_before_request(self):
        s = source('safari-security')
        tv, ios, mac, safari, mixed, unknown, shared = (
            f'https://support.apple.com/en-us/{n}' for n in range(149720, 149727))

        def row(url, title, devices):
            return (f'<tr><td><p><a href="{url}">{title}</a></p></td>'
                    f'<td><p>{devices}</p></td><td>13 Nov 2026</td></tr>')

        body = ''.join([
            row(tv, 'tvOS 27.2.1', 'Apple TV 4K 2nd generation and later'),
            row(ios, 'iOS 27.2.1 and iPadOS 27.2.1', 'iPhone and iPad'),
            row(mac, 'macOS 27.2.1', 'Mac'),
            row(safari, 'Safari 27.2.1', 'macOS Sequoia'),
            row(mixed, 'tvOS 27.2.1', 'Apple TV 4K and Mac'),
            row(unknown, 'tvOS 27.2.1', 'All supported devices'),
            row(shared, 'tvOS 27.2.1', 'Apple TV HD and Apple TV 4K'),
            row(shared, 'iOS and tvOS 27.2.1', 'iPhone and Apple TV 4K'),
        ])
        mapping = {s['url']: response(s['url'], '<table>' + body + '</table>')}
        for url in (ios, mac, safari, mixed, unknown, shared):
            mapping[url] = self.release(url, '<main id="article-body"><h2>WebKit</h2>'
                                             '<p>Improved WebKit validation.</p></main>')
        state, _ = self.collect(s, mapping)
        self.assertEqual('complete', state['status'])
        self.assertEqual([s['url'], ios, mac, safari, mixed, unknown, shared], self.transport.calls)

    def test_safari_security_tv_only_index_is_valid_empty_coverage(self):
        s = source('safari-security')
        mapping = {s['url']: response(s['url'], '<table><tr><td><a href="/en-us/149721">'
                   'tvOS 27.2.1</a></td><td>Apple TV 4K 2nd generation and later</td>'
                   '<td>13 Nov 2026</td></tr></table>')}
        state, records = self.collect(s, mapping)
        self.assertEqual('complete', state['status'])
        self.assertEqual([], records)
        self.assertEqual([s['url']], self.transport.calls)

    def test_safari_security_excludes_only_explicit_non_target_platform_rows(self):
        s = source('safari-security')
        entries = [
            ('vision', 'visionOS 27.3.1', 'Apple Vision Pro (all models)', True),
            ('watch', 'watchOS 26.6.2', 'Apple Watch Series 6, Apple Watch SE (1st generation and 2nd generation), Apple Watch Series 8, and Apple Watch Ultra', True),
            ('watch_major', 'watchOS 27', 'Apple Watch Series 9 and later', True),
            ('homepod', 'HomePod Software Version 27.3.1', 'Apple HomePod (all models) and Apple HomePod mini (all models)', True),
            ('homeview', 'HomeView Software Version 27.3.1', 'Apple HomeView', True),
            ('tv', 'tvOS 27.3.1', 'Apple TV 4K 2nd generation and later', True),
            ('tv_all', 'tvOS 27', 'Apple TV HD and Apple TV 4K (all models)', True),
            ('beats', 'Beats Firmware Update 1B211', 'Beats Studio Buds', True),
            ('airpods', 'AirPods Firmware Update 6A326, AirPods Firmware Update 6F8, and Beats Firmware Update 6F8', 'AirPods (2nd generation and later), AirPods Pro (all models), AirPods Max, Powerbeats Pro, and Beats Fit Pro', True),
            ('audio_mixed', 'AirPods Firmware Update 6A326', 'AirPods Pro (all models) and iPhone', False),
            ('ios', 'iOS 27.3.1 and iPadOS 27.3.1', 'iPhone and iPad', False),
            ('ipad', 'iPadOS 26.7.5', 'iPad Pro', False),
            ('mac', 'macOS Golden Gate 27.3.1', 'macOS Golden Gate', False),
            ('safari', 'Safari 27.3.1', 'macOS Sequoia and macOS Tahoe', False),
            ('xcode', 'Xcode 27.3', 'macOS Tahoe 26.6 and later', False),
            ('mixed_title', 'visionOS 27.3.1 and iOS 27.3.1', 'Apple Vision Pro and iPhone', False),
            ('mixed_device', 'visionOS 27.3.1', 'Apple Vision Pro (all models) and iPad', False),
            ('unknown', 'visionOS 27.3.1', 'All supported devices', False),
            ('watch_mixed', 'watchOS 27.3.1', 'Apple Watch Series 9 and iPhone', False),
            ('malformed_date', 'visionOS 27.3.1', 'Apple Vision Pro (all models)', False),
            ('malformed_cells', 'visionOS 27.3.1', 'Apple Vision Pro (all models)', False),
            ('shared', 'visionOS 27.3.1', 'Apple Vision Pro (all models)', True),
            ('shared', 'iOS 27.3.1', 'iPhone', False),
        ]
        urls = {key: f'https://support.apple.com/en-us/{150300+n}'
                for n, (key, _, _, _) in enumerate(entries)}
        rows, expected, excluded = [], [], []
        mapping = {}
        for key, title, devices, skip in entries:
            url = urls[key]
            date = 'not a valid date' if key == 'malformed_date' else '13 Nov 2026'
            extra = '<td>extra</td>' if key == 'malformed_cells' else ''
            rows.append(f'<tr><td><a href="{url}">{title}</a></td><td>{devices}</td>'
                        f'<td>{date}</td>{extra}</tr>')
            if skip:
                excluded.append(url)
            else:
                expected.append(url)
                mapping[url] = self.release(url, '<main id="article-body"><h2>WebKit</h2>'
                                                  '<p>Improved WebKit validation.</p></main>')
        index = response(s['url'], '<table>' + ''.join(rows) + '</table>')
        mapping[s['url']] = index
        state, _ = self.collect(s, mapping)
        self.assertEqual('complete', state['status'])
        self.assertEqual([s['url']] + expected, self.transport.calls)
        self.assertEqual(excluded, [entry['url'] for entry in state['scope_excluded_rows']])
        self.assertTrue(all(row['index_sha256'] == digest(index.body)
                            and row['index_url'] == s['url']
                            and row['date'] == '2026-11-13'
                            for row in state['scope_excluded_rows']))
        self.assertIn(urls['shared'], self.transport.calls)

    def test_safari_security_in_scope_404_still_incomplete(self):
        s = source('safari-security')
        vision = 'https://support.apple.com/en-us/150292'
        safari = 'https://support.apple.com/en-us/150293'
        mac = 'https://support.apple.com/en-us/150294'
        index = ('<table>'
                 f'<tr><td><a href="{vision}">visionOS 27.3.1</a></td>'
                 '<td>Apple Vision Pro (all models)</td><td>13 Nov 2026</td></tr>'
                 f'<tr><td><a href="{safari}">Safari 27.3.1</a></td>'
                 '<td>macOS Sequoia</td><td>13 Nov 2026</td></tr>'
                 f'<tr><td><a href="{mac}">macOS 27.3.1</a></td>'
                 '<td>Mac</td><td>13 Nov 2026</td></tr></table>')
        state, _ = self.collect(s, {
            s['url']: response(s['url'], index),
            safari: HTTPError(safari, 404, 'Not Found', {}, None),
            mac: self.release(mac, '<main id="article-body"><h2>WebKit</h2>'
                                   '<p>Improved WebKit validation.</p></main>'),
        })
        self.assertEqual('partial', state['status'])
        self.assertNotIn(vision, self.transport.calls)
        self.assertIn(safari, self.transport.calls)
        self.assertEqual([safari], [error['url'] for error in state['errors']])

    def test_all_types_pagination_language_duplicates_and_idempotence(self):
        s = source('vivaldi-desktop')
        en, ko = 'https://vivaldi.com/blog/release-en/', 'https://vivaldi.com/blog/release-ko/'
        second = s['url'] + 'page/2/'
        mapping = {s['url']: self.index(s, [en], second), second: self.index(s, [en, ko]),
                   en: self.release(en), ko: self.release(ko)}
        state, records = self.collect(s, mapping)
        self.assertEqual('complete', state['status'])
        self.assertEqual(8, len(records))
        self.assertEqual({'general', 'security', 'fix'}, {r['item_type'] for r in records})
        self.assertTrue(all('Navigation' not in str(r) and 'Personal reply' not in str(r) for r in records))
        again, same = self.collect(s, mapping, '2026-11-16T01:00:00Z')
        self.assertEqual(records, same)
        self.assertEqual(8, again['duplicate'])

    def test_chrome_releases_reads_inert_post_templates_once(self):
        s = source('chrome-releases')
        url = s['url'] + '2026/11/chromeos.html'
        future = s['url'] + '2026/11/future.html'
        fragment = '''
            <h2>ChromeOS changes</h2>
            <p id="rollout">Stable rollout for ChromeOS &amp; ChromeOS Flex.</p>
            <ul><li id="fix">Fixed a startup crash.</li></ul>
            <p>Example Signoff<br><a href="/team">Google ChromeOS</a></p>
            <span itemprop="author"><p>Author metadata</p></span>
            <nav><p>Template navigation</p></nav>
        '''
        html = '''
            <script type="text/template"><p>Outside the post body</p></script>
            <div class="post-header">
                <span class="publishdate" itemprop="datePublished">Friday, November 13, 2026</span>
            </div>
            <div class="post-body entry-content">
                <script type="text/template"><p>Outside the post content</p></script>
                <div class="post-content">
                    <script type="text/template">{fragment}</script>
                    <noscript>{fragment}</noscript>
                    <script><p>Inline script</p></script>
                    <script type="text/javascript"><p>Executable script</p></script>
                    <script type="text/template" src="example"><p>External script</p></script>
                    <nav><script type="text/template"><p>Navigation template</p></script></nav>
                    <p id="normal">Updated release notes.</p>
                </div>
            </div>
        '''.format(fragment=fragment)
        state, records = self.collect(s, {
            s['url']: self.index(s, [url, future]),
            url: self.release(url, html),
            future: self.release(future, html.replace('November 13', 'November 20')),
        })
        self.assertEqual('partial', state['status'])
        self.assertEqual(4, state['discovered'])
        self.assertEqual(1, state['unparsed'])
        self.assertEqual([future], state['excluded_by_date'])
        self.assertEqual({'2026-11-13'}, {r['published_at'] for r in records})
        self.assertEqual({
            'rollout': 'Stable rollout for ChromeOS & ChromeOS Flex.',
            'fix': 'Fixed a startup crash.',
            'normal': 'Updated release notes.',
            'chrome-post-signoff': None,
        }, {r['item_key']: r['title'] for r in records})

        s = source('vivaldi-desktop')
        url = 'https://vivaldi.com/blog/release/'
        _, records = self.collect(s, {s['url']: self.index(s, [url]), url: self.release(url, html)})
        self.assertEqual(['normal'], [r['item_key'] for r in records])

    def test_chrome_release_archive_keeps_boundary_day_and_stops_before_it(self):
        s = source('chrome-releases')
        home = s['url']
        archive = home + 'search?updated-max='
        boundary_page = archive + '2026-10-28T00:00:00-07:00'
        unknown_page = archive + '2026-10-27T23:59:59'
        before_boundary = archive + '2026-10-27T23:59:59-07:00'
        release_urls = [home + '2026/10/' + path + '.html'
                        for path in ('latest', 'boundary-1', 'boundary-2')]
        requests = [(home, boundary_page), (boundary_page, unknown_page),
                    (unknown_page, before_boundary)]
        mapping = {}
        for (page, next_page), release_url in zip(requests, release_urls):
            mapping[page] = response(page, '''
                <a href="{release}">Release</a>
                <a id="Blog1_blog-pager-older-link" href="{next_page}">Older Posts</a>
            '''.format(release=release_url, next_page=next_page))
            mapping[release_url] = self.release(release_url, '''
                <div class="post-header">
                    <span class="publishdate" itemprop="datePublished">October 28, 2026</span>
                </div>
                <div class="post-body"><p>Release evidence.</p></div>
            ''')
        state, records = self.collect(s, mapping)
        self.assertEqual('complete', state['status'])
        self.assertTrue(state['pagination_exhausted'])
        self.assertEqual(3, state['pages'])
        self.assertEqual(3, len(records))
        self.assertCountEqual(list(mapping), self.transport.calls)

    def test_partial_failure_preserves_previous_and_minimum_record(self):
        s = source('opera-desktop')
        url = 'https://blogs.opera.com/desktop/2026/11/test/'
        mapping = {s['url']: self.index(s, [url]), url: self.release(url)}
        _, before = self.collect(s, mapping)
        mapping[url] = RuntimeError('source unavailable')
        state, after = self.collect(s, mapping)
        self.assertEqual('partial', state['status'])
        self.assertTrue(all(r in after for r in before))
        self.assertEqual(1, state['unparsed'])
        self.assertIn(url, state['pending'])
        self.assertEqual(1, len([r for r in after if r['record_status'] == 'unparsed']))

    def test_changed_text_same_anchor_appends_snapshot(self):
        s = source('edge-stable')
        html = '<div class="content"><h2 id="a">Changes</h2><p id="fixed">Fixed crash.</p></div>'
        _, first = self.collect(s, {s['url']: response(s['url'], html)})
        _, second = self.collect(s, {s['url']: response(s['url'], html.replace('crash', 'freeze'))})
        self.assertEqual(first[0]['source_item_id'], second[0]['source_item_id'])
        self.assertEqual(first[0]['revisions'], second[0]['revisions'][:1])
        self.assertEqual(2, len(second[0]['revisions']))

    def test_edge_versions_and_channels_follow_each_visible_release_heading(self):
        s = source('edge-stable')
        html = '''<div class="content">
          <h2 id="version-1580437033">Version 158.0.4370.33: November 19, 2026 (Stable) - Main Release</h2>
          <h3 id="features">Feature Updates</h3><p id="pin">Pin workspaces.</p>
          <h2 id="version-1560431484">Version 156.0.4314.84: November 12, 2026 (Extended Stable) - Update 6</h2>
          <p id="update">Update summary.</p>
          <h2 id="other">See also</h2><p id="more">Release resources.</p></div>'''
        mapping = {s['url']: response(s['url'], html)}
        _, rows = self.collect(s, mapping, cutoff='2026-11-20T00:00:00Z')
        by_key = {r['item_key']: r for r in rows}
        for key, version, channel in [('pin', '158.0.4370.33', 'stable'),
                                      ('update', '156.0.4314.84', 'extended_stable'),
                                      ('more', None, 'unknown')]:
            row = by_key[key]
            for snapshot in (row, row['revisions'][-1]):
                self.assertEqual((version, channel), (snapshot['version'], snapshot['channel']))
        _, again = self.collect(s, mapping, cutoff='2026-11-20T00:00:00Z')
        self.assertEqual(rows, again)

    def test_vivaldi_snapshot_build_comes_from_the_release_title(self):
        for sid, title, build in [
            ('vivaldi-desktop', 'Ad Blocker and Extension fixes — Desktop Snapshot 4238.3', '4238.3'),
            ('vivaldi-ios', 'iPhone duo support – Vivaldi iOS Browser snapshot 4236.3 | Vivaldi Browser', '4236.3'),
        ]:
            with self.subTest(source=sid):
                s = source(sid)
                url = s['url'] + 'release/'
                html = f'<title>{title}</title><div class="entry-content"><h2>Changelog</h2><p id="kagi">Add Kagi search.</p></div>'
                mapping = {s['url']: self.index(s, [url]), url: response(url, html)}
                _, rows = self.collect(s, mapping)
                row, = rows
                for snapshot in (row, row['revisions'][-1]):
                    self.assertEqual((build, 'snapshot'), (snapshot['version'], snapshot['channel']))
                _, again = self.collect(s, mapping)
                self.assertEqual(rows, again)

    def test_safari_every_topic_every_item_including_unknown(self):
        s = source('safari-release-notes')
        base = 'https://developer.apple.com/tutorials/data/documentation/safari-release-notes'
        data = json.loads((FIXTURES / 'apple-release.json').read_text())
        mapping = {base + '.json': response(base + '.json', json.loads((FIXTURES / 'apple.json').read_text()))}
        for version in ('27', '26'):
            u = base + '/safari-' + version + '-release-notes.json'
            mapping[u] = response(u, data)
        legacy_url = base + '/safari-13_1-release_notes.json'
        mapping[legacy_url] = response(legacy_url, data)
        state, records = self.collect(s, mapping)
        self.assertEqual(12, len(records))
        self.assertEqual(3, state['unparsed'])
        self.assertEqual('partial', state['status'])
        self.assertEqual({'general', 'security', 'fix', 'unknown'}, {r['item_type'] for r in records})
        self.assertTrue(all(r['published_at'] == '2026-11-10' for r in records))

    def test_chromestatus_real_api_total_and_personal_metadata_excluded(self):
        s = source('chrome-platform-status')
        base = 'https://chromestatus.com/api/v0/features?num=100&start='
        row = {'id': 1, 'name': 'Feature', 'summary': 'Product fact', 'owner': 'private@example.org'}
        mapping = {base+'0': response(base+'0', {'total_count': 2, 'features': [row]}),
                   base+'1': response(base+'1', {'total_count': 2, 'features': [dict(row, id=2)]})}
        state, records = self.collect(s, mapping)
        self.assertEqual('complete', state['status'])
        self.assertEqual(2, len(records))
        self.assertNotIn('private@example.org', json.dumps(records))
        self.assertNotIn(s['url'], self.transport.calls)
        self.assertEqual(digest(mapping[base+'0'].body), next(r for r in records if r['item_key'] == '1')['evidence']['content_sha256'])

    def test_chromestatus_total_changed_repeated_ids_and_empty_page_partial(self):
        s = source('chrome-platform-status')
        base = 'https://chromestatus.com/api/v0/features?num=100&start='
        row = {'id': 1, 'name': 'Feature', 'summary': 'Product fact'}
        for rows, total in [([], 2), ([row], 2), ([dict(row, id=2)], 3)]:
            with self.subTest(rows=rows, total=total):
                mapping = {base+'0': response(base+'0', {'total_count': 2, 'features': [row]}),
                           base+'1': response(base+'1', {'total_count': total, 'features': rows})}
                state, _ = self.collect(s, mapping)
                self.assertEqual('partial', state['status'])

    def test_github_link_pagination_and_markdown_security(self):
        s = source('brave-releases')
        first = 'https://api.github.com/repos/brave/brave-browser/releases?per_page=100&page=1'
        second = first.replace('page=1', 'page=2')
        row = {'id': 1, 'html_url': s['url'] + '/tag/v1', 'tag_name': 'v1', 'published_at': '2026-11-10T00:00:00Z',
               'body': '## Security\n- Fixed CVE-2026-12345\n## General\n- Improved performance\n', 'author': {'login': 'private-name'}}
        state, records = self.collect(s, {first: response(first, [row], {'link':'<%s>; rel="next"' % second}), second: response(second, [])})
        self.assertEqual('complete', state['status'])
        self.assertEqual(2, len(records))
        self.assertNotIn('private-name', json.dumps(records))

    def test_whale_languages_kept_separate_api_total(self):
        s = source('whale-release-history')
        base = 'https://notice.naver.com/api/v1/services/whalehomepage/notices/'
        rows = [{'id': 1, 'regDate': '2026-11-10T00:00:00', 'modDate': 'v1'}, {'id': 2, 'regDate': '2026-11-10T00:00:00', 'modDate': 'v1'}]
        page = base + '?sectionId=199&page=1&pageSize=20'
        mapping = {page: response(page, {'item': rows, 'pageInfo': {'pageNum': 1, 'totalSize':2, 'totalPageSize':1}})}
        for row, text in zip(rows, ['Fixed crash', '충돌 수정']):
            mapping[base+str(row['id'])] = response(base+str(row['id']), {'item': {'content': '<p id="fix">'+text+'</p>'}})
        state, records = self.collect(s, mapping)
        self.assertEqual('complete', state['status'])
        self.assertEqual(2, len(records))
        self.assertEqual(2, len({r['source_item_id'] for r in records}))

    def test_caps_loop_empty_index_spa_and_unknown_body_are_partial(self):
        s = source('vivaldi-desktop')
        url = 'https://vivaldi.com/blog/example/'
        cases = [
            {s['url']: self.index(s, [url], s['url']), url: self.release(url)},
            {s['url']: response(s['url'], '<div id="app"></div>')},
            {s['url']: self.index(s, [url]), url: response(url, '<main><p>Not a recognized source body</p></main>')},
        ]
        for mapping in cases:
            with self.subTest(mapping=list(mapping)):
                state, _ = self.collect(s, mapping)
                self.assertEqual('partial', state['status'])
        s['discovery']['max_documents'] = 1
        state, _ = self.collect(s, {s['url']: self.index(s, [url,'https://vivaldi.com/blog/other/']), url:self.release(url)})
        self.assertEqual('partial', state['status'])
        self.assertTrue(state['pending'])

    def test_page_cap_and_partial_http_response(self):
        s = source('vivaldi-desktop');s['discovery']['max_pages'] = 1
        url = 'https://vivaldi.com/blog/release/'
        state, _ = self.collect(s, {s['url']: self.index(s, [url], s['url']+'page/2/'), url:self.release(url)})
        self.assertFalse(state['pagination_exhausted'])
        self.assertEqual('partial', state['status'])
        s = source('edge-stable')
        state, _ = self.collect(s, {s['url']: response(s['url'], 'truncated', status=206)})
        self.assertEqual('partial', state['status'])

    def test_capped_mutable_api_resume_refreshes_whole_epoch_and_finishes(self):
        s = source('chrome-platform-status');s['discovery']['max_documents'] = 1
        url = 'https://chromestatus.com/api/v0/features?num=100&start=0'
        mapping = {url: response(url, {'total_count': 2, 'features': [{'id':1,'name':'A'}, {'id':2,'name':'B'}]})}
        state, records = self.collect(s, mapping)
        self.assertEqual('partial', state['status'])
        self.assertEqual(1, len(records))
        fresh = Transport(mapping)
        resumed = BrowserCollector(self.root, self.private, fresh, resume=True).collect(s, CUTOFF, '2026-10-28')
        self.assertEqual('complete', resumed['status'])
        self.assertEqual(2, resumed['stored_records'])
        self.assertEqual([url], fresh.calls)

    def test_iso_and_publisher_dates_preserve_day_and_upper_bound(self):
        self.assertEqual('2026-01-01', date_value('2026-01-01T00:00:00+09:00'))
        self.assertEqual('2026-01-01', date_value('01 Jan 2026'))
        self.assertEqual('2026-11-04', date_value('Nov 4, 2026'))
        self.assertIsNone(date_value('2026-01-011'))
        s = source('vivaldi-desktop')
        urls = ['https://vivaldi.com/blog/' + v + '/' for v in ('old', 'new', 'future')]
        mapping = {s['url']: self.index(s, urls)}
        for url, day in zip(urls, ('2025-12-31', '2026-11-01', '2026-11-20')):
            mapping[url] = response(url, '<meta property="article:published_time" content="' + day + 'T12:00:00Z"><div class="entry-content"><p>Product change.</p></div>')
        state, rows = self.collect(s, mapping)
        self.assertEqual('complete', state['status'])
        self.assertEqual(1, len(rows))
        self.assertEqual(1, state['temporal_coverage']['in_period'])
        self.assertEqual([urls[0], urls[2]], state['excluded_by_date'])

    def test_html_publication_timestamps_survive_index_and_document_filters(self):
        s = source('vivaldi-desktop')
        urls = ['https://vivaldi.com/blog/' + name + '/'
                for name in ('before', 'start', 'indexed-start', 'cutoff', 'after', 'day', 'naive')]
        before, start, indexed_start, cutoff, after, day, naive = urls
        start_time = '2025-12-31T15:00:00Z'
        cutoff_time = '2026-11-16T12:53:40Z'
        index_dates = {indexed_start: start_time, cutoff: '2026-11-16'}
        index = ''.join('<article><h2><a href="%s">Release</a></h2>%s</article>' % (
            url, '<time datetime="%s"></time>' % index_dates[url] if url in index_dates else '') for url in urls)

        def article(url, metadata, heading=''):
            return response(url, metadata + '<div class="entry-content">' + heading + '<p>Product change.</p></div>')

        state, rows = self.collect(s, {
            s['url']: response(s['url'], index),
            before: article(before, '<meta property="article:published_time" content="2025-12-31T14:59:59Z">'),
            start: article(start, '<meta property="article:published_time" content="' + start_time + '">',
                           '<h2>Dec 31, 2025</h2>'),
            indexed_start: article(indexed_start, ''),
            cutoff: article(cutoff, '<time datetime="2026-11-16T21:53:40+09:00">Nov 16, 2026</time>'),
            after: article(after, '<meta property="article:published_time" content="2026-11-16T12:53:41Z">'),
            day: article(day, '<meta property="article:published_time" content="2026-11-16">'),
            naive: article(naive, '<meta property="article:published_time" content="2026-11-16T12:53:41">'),
        }, cutoff=cutoff_time, since='2026-01-01')
        self.assertEqual('complete', state['status'])
        self.assertEqual([before, after], state['excluded_by_date'])
        scopes = {r['evidence']['url']: r['temporal_scope'] for r in rows}
        self.assertEqual({start, indexed_start, cutoff, day, naive}, set(scopes))
        for url, value, precision in [(start, start_time, 'timestamp'),
                                      (indexed_start, start_time, 'timestamp'),
                                      (cutoff, '2026-11-16T21:53:40+09:00', 'timestamp'),
                                      (day, '2026-11-16', 'day')]:
            self.assertEqual(('in_period', value, precision),
                             tuple(scopes[url][key] for key in ('status', 'evidence_date', 'precision')))
        self.assertEqual('unknown', scopes[naive]['status'])

    def test_nested_docc_code_lists_and_inline_html(self):
        rows = docc_items({'primaryContentSections': [{'kind': 'content', 'content': [
            {'type': 'unorderedList', 'items': [{'content': [{'type': 'paragraph', 'inlineContent': [
                {'type': 'text', 'text': 'Fixed'}, {'type': 'codeVoice', 'code': ['first', 'second']}]}]}]}]}]})
        self.assertEqual('Fixed first second', rows[0]['text'])
        self.assertTrue(rows[0]['parsed'])
        body = Tree('<div><span>Updated <u>underlined</u> text.</span><custom>Unknown content</custom></div>').root
        rows = blocks(body)
        self.assertTrue(any(r['parsed'] and 'underlined' in r['text'] for r in rows))
        self.assertTrue(any(not r['parsed'] for r in rows))

    def test_forum_body_inside_form_omits_replies_and_inactive_next(self):
        s = source('whale-notices')
        url = 'https://forum.whale.naver.com/topic/123/'
        index = '<a href="' + url + '">Release</a><li class="ipsPagination_inactive"><a rel="next" href="' + s['url'] + '">Next</a></li>'
        html = '<form><div data-role="commentContent"><p>Official change.</p></div><div data-role="commentContent"><p>Private reply.</p></div></form>'
        state, rows = self.collect(s, {s['url']: response(s['url'], index), url: response(url, html)})
        self.assertEqual('complete', state['status'])
        self.assertEqual(['Official change.'], [r['title'] for r in rows])

    def test_reviewed_signoff_requires_document_and_line_hash(self):
        s = source('chrome-releases')
        url = s['url'] + '2026/11/test.html'
        html = '<div class="post-body"><div class="post-content"><script type="text/template"><p>Product change.</p><p>Example Person</p><p>Google Chrome</p><span itemprop="author"></span></script></div></div>'
        mapping = {s['url']: self.index(s, [url]), url: response(url, html)}
        review = {digest(html.encode()): [digest(b'Example Person')]}
        collector = BrowserCollector(self.root, self.private, Transport(mapping), reviewed_attributions=review)
        state = collector.collect(s, CUTOFF, '2026-01-01')
        self.assertEqual('complete', state['status'])
        self.assertNotIn('Example Person', collector.destination.read_text())
        mapping[url] = response(url, html.replace('Example Person', 'Fixed crash'))
        state = BrowserCollector(self.root, self.private, Transport(mapping), reviewed_attributions=review).collect(s, CUTOFF, '2026-01-01')
        self.assertEqual('partial', state['status'])
        self.assertEqual(1, state['unparsed'])

    def test_cache_handoff_reparses_and_rejects_corruption(self):
        s = source('edge-stable')
        self.collect(s, {s['url']: response(s['url'], '<div class="content"><p>Product change.</p></div>')})
        target = self.private.parent / 'new-cache'
        provenance = seed_cache(self.private, target, CUTOFF)
        self.assertTrue(provenance['blobs'])
        self.assertFalse((target / (s['source_id'] + '.json')).exists())
        progress = json.loads((target / (s['source_id'] + '-progress.json')).read_text())
        self.assertEqual([], progress['documents'])
        next((self.private / 'cache').iterdir()).write_bytes(b'changed')
        bad = self.private.parent / 'bad-cache'
        with self.assertRaisesRegex(ValueError, 'checksum'):
            seed_cache(self.private, bad, CUTOFF)
        self.assertFalse(bad.exists())

    def test_explicit_security_attribution_is_not_published(self):
        self.assertNotIn('Example Person', minimal('CVE-2026-12345: Example Person'))
        self.assertNotIn('Example Person', minimal('Fixed crash. Reported by Example Person on 2026-11-01'))

    def test_google_custom_feed_total_and_product_body(self):
        s = source('chrome-blog')
        api = 'https://blog.google/api/v2/latest/?tags=chrome&site_id=2&paginate=50'
        article = 'https://blog.google/products-and-platforms/products/chrome/new/'
        mapping = {
            s['url']: response(s['url'], '<uni-latest-news-feed tag-slugs=\'[{"slug":"chrome"}]\' site-id="2"></uni-latest-news-feed>'),
            api: response(api, {'meta': {'total_count': 3}, 'next_page': None, 'results': [
                {'page_id': 1, 'url': '/products-and-platforms/products/chrome/old/', 'published': '2025-12-31T14:59:59Z'},
                {'page_id': 2, 'url': article, 'published': '2025-12-31T15:00:00Z'},
                {'page_id': 3, 'url': '/products-and-platforms/products/chrome/future/', 'published': '2026-11-16T12:53:41Z'}]}),
            article: response(article, '<section class="uni-article-hero"><p>Personal author.</p></section><section class="article-container"><uni-article-paragraph><p>New browser feature.</p></uni-article-paragraph></section>')}
        state, rows = self.collect(s, mapping, cutoff='2026-11-16T12:53:40Z', since='2026-01-01')
        self.assertEqual('complete', state['status'])
        self.assertEqual(3, state['api_total'])
        self.assertEqual('2026-11-16', state['latest_publication_date'])
        self.assertEqual(2, len(state['excluded_by_date']))
        self.assertEqual('chrome', state['index_evidence']['tag'])
        self.assertEqual(['New browser feature.'], [r['title'] for r in rows])
        self.assertEqual(('in_period', 'timestamp', '2025-12-31T15:00:00Z'),
                         tuple(rows[0]['temporal_scope'][key] for key in ('status', 'precision', 'evidence_date')))

    def test_google_resume_refreshes_same_total_changed_membership(self):
        s = source('chrome-blog')
        api = 'https://blog.google/api/v2/latest/?tags=chrome&site_id=2&paginate=50'
        page2 = 'https://blog.google/api/v2/latest?cursor=2'
        index = '<uni-latest-news-feed tag-slugs=\'[{"slug":"chrome"}]\' site-id="2"></uni-latest-news-feed>'
        def page(ident, following):
            return {'meta': {'total_count': 2}, 'next_page': following,
                    'results': [{'page_id': ident, 'url': '/products/chrome/' + str(ident) + '/',
                                 'published': '2026-11-01T12:00:00Z'}]}
        def article(ident):
            return 'https://blog.google/products/chrome/' + str(ident) + '/'
        state, _ = self.collect(s, {
            s['url']: response(s['url'], index), api: response(api, page(1, page2)),
            article(1): response(article(1), '<section class="article-container"><p>Old product fact.</p></section>'),
            page2: RuntimeError('Interrupted second page')})
        self.assertEqual('partial', state['status'])
        # Same count, different membership. A cached first page would silently
        # produce IDs 1+3 instead of the available current enumeration 2+3.
        fresh_pages = {s['url']: response(s['url'], index), api: response(api, page(2, page2)),
                       page2: response(page2, page(3, None))}
        transport = Transport(dict(fresh_pages, **{
            article(i): response(article(i), '<section class="article-container"><p>Current fact %s.</p></section>' % i)
            for i in (2, 3)}))
        collector = BrowserCollector(self.root, self.private, transport, resume=True)
        resumed = collector.collect(s, CUTOFF, '2026-10-28')
        self.assertEqual('complete', resumed['status'])
        self.assertEqual(2, resumed['api_total'])
        self.assertEqual({article(2), article(3)}, {collector.records[k]['evidence']['url'] for k in collector.seen})
        self.assertEqual([s['url'], api, article(2), page2, article(3)], transport.calls)
        # Another retry still refreshes enumeration, but reuses article bodies.
        cached_articles = Transport(fresh_pages)
        again = BrowserCollector(self.root, self.private, cached_articles, resume=True).collect(s, CUTOFF, '2026-10-28')
        self.assertEqual('complete', again['status'])
        self.assertEqual([s['url'], api, page2], cached_articles.calls)

    def test_nested_attribution_omitted_from_ancestors_and_section_labels(self):
        examples = [
            '<div><span>Browser update.</span><span itemprop="author">Example Person</span></div>',
            '<span>Browser update.<a rel="author noopener">Example Person</a></span>',
            '<p>Browser update.<span itemprop="author"><b>Example Person</b></span> Fixed crash.</p>',
            '<blockquote>Browser update.<dl><dt>Reporter</dt><dd><span>Example Person</span></dd><dt>Impact</dt><dd>High</dd></dl></blockquote>',
            '<div><h2>Changes <span itemprop="author">Example Person</span></h2><p>Browser update.</p></div>',
        ]
        for html in examples:
            with self.subTest(html=html):
                rows = blocks(Tree(html).root)
                self.assertNotIn('Example Person', json.dumps(rows))
                self.assertTrue(any('Browser update.' in r['text'] for r in rows))
                self.assertTrue(all(r['parsed'] for r in rows))
        s = source('edge-stable')
        state, records = self.collect(s, {s['url']: response(s['url'], '<div class="content">' + ''.join(examples) + '</div>')})
        self.assertEqual('complete', state['status'])
        self.assertNotIn('Example Person', json.dumps(records))
        self.assertTrue(any('Fixed crash.' in (r['summary'] or '') for r in records))
        self.assertTrue(any('Impact High' in (r['summary'] or '') for r in records))

    def test_explicit_image_credits_preserve_units_and_product_text(self):
        examples = [
            '<p><em>Main photo by</em> <a href="https://unsplash.com/@example">Example Person</a></p>',
            '<p><em>Main photo by <a href="https://unsplash.com/@example"><b>Example Person</b></a></em>.</p>',
            '<p>New tabs. Photo by <a href="https://example.com/credit">Example Person</a>. Fixed crash.</p>',
            '<p>New tabs. <span class="image-credit"><b>Example Person</b></span> Fixed crash.</p>',
            '<div><h2>Photo credit: <a href="https://example.com/credit">Example Person</a></h2><p>New tabs.</p></div>',
            '<div><h2>Changes <span class="photo-credit">Example Person</span></h2><p>New tabs.</p></div>',
            '<blockquote><p>Main photo by <a href="https://example.com/credit">Example Person</a></p><p>New tabs.</p></blockquote>',
        ]
        for html in examples:
            with self.subTest(html=html):
                rows = blocks(Tree(html).root)
                self.assertEqual(1, len(rows))
                self.assertNotIn('Example Person', json.dumps(rows))
                self.assertIn('[image attribution omitted]', json.dumps(rows))
                self.assertTrue(all(r['parsed'] for r in rows))
                if 'New tabs.' in html:
                    self.assertIn('New tabs.', rows[0]['text'])
                if 'Fixed crash.' in html:
                    self.assertIn('Fixed crash.', rows[0]['text'])
        product = '<p>Supply an image by <a href="https://example.com/help">uploading a file</a>.</p><p>Photo by date sorting is available.</p>'
        self.assertEqual(['Supply an image by uploading a file .', 'Photo by date sorting is available.'],
                         [r['text'] for r in blocks(Tree(product).root)])
        s = source('edge-stable')
        state, records = self.collect(s, {s['url']: response(s['url'], '<div class="content">' + ''.join(examples) + product + '</div>')})
        self.assertEqual('complete', state['status'])
        self.assertNotIn('Example Person', json.dumps(records))
        self.assertTrue(any('Fixed crash.' in (r['summary'] or '') for r in records))
        self.assertTrue(any('uploading a file' in (r['summary'] or '') for r in records))

    def test_explicit_standalone_byline_preserves_surrounding_product_text(self):
        html = '<blockquote><p>New tabs.</p><p>Written by: Dr. Example M. Person</p><p>Fixed crash.</p></blockquote>'
        rows = blocks(Tree(html).root)
        self.assertEqual(1, len(rows))
        self.assertEqual('New tabs. [author attribution omitted] Fixed crash.', rows[0]['text'])
        self.assertNotIn('Example', json.dumps(rows))
        for label in ('Authored by:', 'Posted by:'):
            self.assertEqual('[author attribution omitted]', blocks(Tree('<p>' + label + ' Example Person</p>').root)[0]['text'])
        for role in ('Manager', 'Director'):
            html = '<p><strong>By Example Person, Product ' + role + '</strong></p><p>New tabs.</p>'
            self.assertEqual(['[author attribution omitted]', 'New tabs.'], [r['text'] for r in blocks(Tree(html).root)])
        product = '<p>Code written by extensions now runs in isolation.</p><p>New tabs. Written by extensions, scripts use isolated worlds.</p>'
        self.assertNotIn('attribution omitted', json.dumps(blocks(Tree(product).root)))
        product = '<p><strong>By default, Product Manager integration is disabled.</strong></p>'
        self.assertNotIn('attribution omitted', json.dumps(blocks(Tree(product).root)))

    def test_attribution_markup_keeps_public_source_units_and_product_links(self):
        s = source('edge-stable')
        html = """<div class><p>Change outside the release notes.</p></div>
        <div class="content">
          <p class id="release">New tabs<br><em>Photo by</em>
            <a href="/people/one">Example Person</a> and <a href="/people/two">Another Person</a>.
            <a href="/help">Read the tab guide.</a></p>
          <p id="credited"><strong>Written by:</strong> <a href="/people/one">Example Person</a></p>
          <p id="bold">
            <strong>By Example Person, Product Manager</strong>
          </p>
          <p id="help">Written by: the test renderer<br>New tabs open instantly.</p>
        </div>"""
        state, records = self.collect(s, {s['url']: response(s['url'], html)})
        self.assertEqual('complete', state['status'])
        summaries = {r['item_key']: r['summary'] for r in records}
        self.assertEqual({'release', 'credited', 'bold', 'help'}, summaries.keys())
        self.assertNotIn('Example Person', json.dumps(records))
        self.assertNotIn('Another Person', json.dumps(records))
        self.assertIn('New tabs', summaries['release'])
        self.assertIn('Read the tab guide.', summaries['release'])
        self.assertIn('New tabs open instantly.', summaries['help'])
        self.assertEqual('[author attribution omitted]', summaries['credited'])
        self.assertEqual('[author attribution omitted]', summaries['bold'])

    def test_html_page_and_document_caps_resume_without_repeating_requests(self):
        s = source('vivaldi-desktop');s['discovery']['max_pages'] = 1;s['discovery']['max_documents'] = 1
        one, two = 'https://vivaldi.com/blog/one/', 'https://vivaldi.com/blog/two/'
        page2 = s['url']+'page/2/'
        state, _ = self.collect(s, {s['url']:self.index(s,[one],page2), one:self.release(one)})
        self.assertEqual('partial', state['status'])
        transport = Transport({page2:self.index(s,[two]), two:self.release(two)})
        resumed = BrowserCollector(self.root, self.private, transport, resume=True).collect(s, CUTOFF, '2026-10-28')
        self.assertEqual('complete', resumed['status'])
        self.assertEqual(8, resumed['stored_records'])
        self.assertEqual({page2,two}, set(transport.calls))

    def test_unknown_api_rows_and_image_only_items_remain_unparsed(self):
        s = source('chrome-platform-status')
        url = 'https://chromestatus.com/api/v0/features?num=100&start=0'
        state, records = self.collect(s,{url:response(url,{'total_count':3,'features':[{}, None, {'id':1,'name':'Feature'}]})})
        self.assertEqual(3,len(records));self.assertEqual(2,state['unparsed'])
        self.assertEqual('partial',state['status'])
        s = source('edge-stable')
        state, records = self.collect(s,{s['url']:response(s['url'],'<div class="content"><ul><li id="one"><img src="x"></li><li id="two">Fixed crash</li></ul></div>')})
        self.assertEqual(2,len(records));self.assertEqual(1,state['unparsed'])

    def test_redirect_uses_canonical_release_url_and_version(self):
        s = source('firefox-beta')
        url = 'https://www.firefox.com/en-US/firefox/161.0beta/releasenotes/'
        html = '<html><head><title>Firefox 161.0beta release notes</title></head><body><section class="c-release-notes"><li id="note-1">Fixed crash.</li></section></body></html>'
        state, records = self.collect(s, {s['url']:response(url,html)})
        self.assertEqual('complete',state['status'])
        self.assertEqual(url,records[0]['evidence']['url'])
        self.assertEqual('161.0beta',records[0]['version'])

    def test_truncated_http_200_html_cannot_claim_complete(self):
        s = source('edge-stable')
        html = '<html><div class="content"><p id="one">Fixed crash.</p></div>'
        state, records = self.collect(s,{s['url']:response(s['url'],html)})
        self.assertEqual('partial',state['status'])
        self.assertEqual(1,len(records))

    def test_minimal_evidence_preserves_css_rules_and_omits_contacts(self):
        value = minimal('Fixed @container queries and @font-face. Thanks @alice, contact a@example.com')
        self.assertIn('@container',value);self.assertIn('@font-face',value)
        self.assertNotIn('@alice',value);self.assertNotIn('a@example.com',value)

    def test_repeated_cve_keeps_every_html_source_location_and_stable_corrections(self):
        s = source('edge-stable')
        html = '<div class="content"><h2 id="security">Security</h2><ul><li>Fixed renderer CVE-2026-12345</li><li>Fixed network CVE-2026-12345</li></ul></div>'
        state, records = self.collect(s,{s['url']:response(s['url'],html)})
        self.assertEqual('complete',state['status'])
        self.assertEqual(2,state['discovered']);self.assertEqual(2,state['processed'])
        self.assertEqual(0,state['duplicate']);self.assertEqual(2,len(records))
        self.assertEqual(2,len({r['item_key'] for r in records}))
        corrected = html.replace('network CVE','network stack CVE')
        _, new = self.collect(s,{s['url']:response(s['url'],corrected)})
        self.assertEqual({r['source_item_id'] for r in records},{r['source_item_id'] for r in new})
        self.assertEqual(2,len(new))

    def test_reused_docc_and_markdown_issue_ids_have_distinct_locations(self):
        paragraphs = [{'content':[{'type':'paragraph','inlineContent':[{'text':text}]}]} for text in
                      ['Fixed renderer. (12345678)','Fixed network. (12345678)']]
        data = {'primaryContentSections':[{'kind':'content','content':[
            {'type':'heading','anchor':'Security'}, {'type':'unorderedList','items':paragraphs},
            {'type':'heading','anchor':'General'}, {'type':'unorderedList','items':[paragraphs[0]]}]}]}
        units = docc_items(data)
        self.assertEqual(3,len(units));self.assertEqual(3,len({u['key'] for u in units}))
        units = markdown_items('## Security\n- Fixed renderer (#1234)\n- Fixed network (#1234)')
        self.assertEqual(2,len(units));self.assertEqual(2,len({u['key'] for u in units}))
        s = source('safari-release-notes')
        base = 'https://developer.apple.com/tutorials/data/documentation/safari-release-notes'
        index = {'topicSections':[{'identifiers':['doc://release']}], 'references':{'doc://release':{'url':'/documentation/safari-release-notes/safari-27-release-notes'}}}
        state, records = self.collect(s,{base+'.json':response(base+'.json',index),base+'/safari-27-release-notes.json':response(base+'/safari-27-release-notes.json',data)})
        self.assertEqual('complete',state['status']);self.assertEqual(3,len(records))
        self.assertEqual(3,state['processed']);self.assertEqual(0,state['duplicate'])

    def test_distinct_observations_with_colliding_record_ids_fail_explicitly(self):
        s = source('edge-stable')
        html = '<div class="content"><p id="first">First change</p><p id="second">Second change</p></div>'
        with patch('pipeline.collectors.browser.collector.identity', side_effect=lambda prefix, fields:prefix+'-forced-collision'):
            state, records = self.collect(s,{s['url']:response(s['url'],html)})
        self.assertEqual('partial',state['status'])
        self.assertTrue(any('identity collision' in e['reason'] for e in state['errors']))
        self.assertEqual('First change',records[0]['summary'])

    def test_truncated_index_preserves_known_items_and_cannot_exhaust_pagination(self):
        s = source('vivaldi-desktop');url='https://vivaldi.com/blog/release/'
        index = '<html><body><h2><a href="'+url+'">Release</a></h2>'
        state, records = self.collect(s,{s['url']:response(s['url'],index),url:self.release(url)})
        self.assertEqual('partial',state['status'])
        self.assertFalse(state['pagination_exhausted'])
        self.assertEqual(5,len(records));self.assertEqual(1,state['unparsed'])
        self.assertEqual(4,state['processed']);self.assertIn(s['url'],state['pending'])
        self.assertTrue(any(r['item_key']=='index-truncated' for r in records))

    def test_private_state_cannot_be_in_public_repository(self):
        with self.assertRaises(ValueError):
            BrowserCollector(self.root, self.root / '.private')

    def test_all_html_document_registry_adapters_have_recognized_boundary(self):
        wrappers = {'edge': '<div class="content">%s</div>', 'chrome': '<div class="article-content">%s</div>',
                    'firefox': '<section class="c-release-notes">%s</section>'}
        for s in REGISTRY['sources']:
            if s['parser'] != 'html_document' or s['source_id'] == 'chrome-enterprise':
                continue
            with self.subTest(source=s['source_id']):
                html = wrappers[s['browser']] % '<h2>Fixed</h2><ul><li id="note-1">Fixed crash</li><li id="note-2">Security update</li></ul>'
                state, records = self.collect(s, {s['url']:response(s['url'], html)})
                self.assertEqual('complete', state['status'])
                self.assertEqual(2, len(records))


class RollingWeeklyArchiveTest(unittest.TestCase):
    setUp = CollectorsTest.setUp
    tearDown = CollectorsTest.tearDown
    cutoff = '2026-12-06T10:00:00+09:00'
    start = '2026-11-29T10:00:00+09:00'

    def article_url(self, s, name):
        if s['browser'] == 'opera':
            section = s['source_id'].removeprefix('opera-')
            return 'https://blogs.opera.com/' + section + '/2026/11/' + name + '/'
        return 'https://vivaldi.com/blog/' + name + '/'

    def article(self, url, day='2026-12-05', *, changed=None, related=None):
        metadata = '<meta property="article:published_time" content="' + day + '">' if day else ''
        if changed:
            metadata += '<meta property="article:modified_time" content="' + changed + '">'
        link = '<a href="' + related + '">Full changelog</a>' if related else ''
        return response(url, metadata + '<div class="entry-content"><h2>Features</h2>'
                        '<p id="tabs">Add tab controls.</p>' + link + '</div>')

    def archive(self, s, number, entries, *, next_number=None, showcase='', footer='', later=None, columns=False):
        """Reduced publisher markup; dates and titles below are test inputs.

        Opera wrappers, article.post, h2.post-title and time[datetime] were
        checked against /desktop/ and /desktop/page/2/ on 2026-12-02. Its first
        posts-wrapper is a showcase, not the chronological list. Vivaldi's
        blogcard shape is the existing adapter contract; its current live DOM
        could not be verified because the publisher returned HTTP 403.
        """
        cards = []
        for entry in entries:
            url, day, *options = entry
            opts = options[0] if options else {}
            sticky = ' sticky' if opts.get('sticky') else ''
            tag = 'article' if s['browser'] == 'opera' else 'div'
            cls = 'post type-post' if s['browser'] == 'opera' else 'blogcard'
            date = '<time datetime="' + day + '">' + day + '</time>' if day else ''
            if opts.get('changed'):
                date += '<meta itemprop="dateModified" content="' + opts['changed'] + '">'
            cards.append('<' + tag + ' class="' + cls + sticky + '"><div class="post-body">'
                         '<h2 class="post-title"><a href="' + url + '">Release</a></h2>'
                         + date + '</div></' + tag + '>')
        if s['browser'] == 'opera':
            wrapper = 'posts-wrapper-small' if number == 1 else 'posts-wrapper'
            content = '<div id="opera">' + showcase + '<div class="' + wrapper + '">'
            content += ''.join(cards) + '</div></div>'
        elif columns:
            # Live /blog/desktop/ markup checked 2026-12-13: one blogcard per
            # div.column wrapper, all columns inside a single div.row, with
            # post-categories links that also match the article pattern.
            wrapped = ''.join('<div class="column w50 w100-mobile">'
                              + card.replace('</h2>', '</h2><ul class="post-categories"><li>'
                                             '<a href="https://vivaldi.com/blog/desktop/updates/">'
                                             'Desktop Updates</a></li></ul>', 1)
                              + '</div>' for card in cards)
            content = '<main><div class="row">' + wrapped + '</div></main>' + showcase
        else:
            content = '<main><div class="posts">' + ''.join(cards) + '</div></main>' + showcase
        next_url = s['url'] + 'page/' + str(next_number) + '/' if next_number else None
        if next_url:
            content += '<link rel="next" href="' + next_url + '">'
            content += '<nav class="pagination"><a class="next page-numbers" href="' + next_url + '">Next</a></nav>'
        if later:
            content += '<nav class="pagination"><a href="' + s['url'] + 'page/' + str(later) + '/">Later</a></nav>'
        url = s['url'] if number == 1 else s['url'] + 'page/' + str(number) + '/'
        return response(url, '<html><body>' + content + footer + '</body></html>')

    def weekly(self, s, mapping, *, resume=False, checkpoint=False, rolling=True):
        self.transport = Transport(mapping)
        collector = BrowserCollector(self.root, self.private, self.transport, resume=resume, write_records=False)
        collector.rolling_weekly = rolling
        collector.collection_mode = 'weekly_reconcile'
        collector.window_start = self.start
        if checkpoint:
            collector.checkpoint_context = 'f' * 64
        self.collector = collector
        state = collector.collect(s, self.cutoff, self.start[:10])
        return state, list(collector.records.values())

    def test_150_old_pages_stop_after_the_confirmed_boundary(self):
        for sid in ('vivaldi-desktop', 'opera-desktop'):
            with self.subTest(source=sid):
                s = source(sid)
                recent, old = (self.article_url(s, n) for n in ('recent', 'old'))
                mapping = {s['url']: self.archive(s, 1, [(recent, '2026-12-05'), (old, '2026-11-27')],
                                                   next_number=2, later=150),
                           recent: self.article(recent)}
                for number in range(2, 151):
                    page = s['url'] + 'page/' + str(number) + '/'
                    url = self.article_url(s, 'old-' + str(number))
                    mapping[page] = self.archive(s, number, [(url, '2026-11-26')],
                                                 next_number=number + 1 if number < 150 else None)
                    mapping[url] = HTTPError(url, 404, 'Old page is gone', {}, None)
                mapping[old] = HTTPError(old, 404, 'Old page is gone', {}, None)
                state, rows = self.weekly(s, mapping)
                self.assertEqual('complete', state['status'])
                self.assertEqual(2, state['pages'])
                self.assertEqual([s['url'], s['url'] + 'page/2/', recent], self.transport.calls)
                self.assertEqual({recent}, {row['evidence']['url'] for row in rows})
                self.assertEqual('confirmed_before_window', state['weekly_discovery']['termination'])
                self.assertEqual(s['url'], state['weekly_discovery']['boundary_page'])
                self.assertEqual([], state['errors'])

    def test_sticky_old_card_and_opera_showcases_do_not_end_the_list(self):
        for sid in ('vivaldi-desktop', 'opera-desktop'):
            with self.subTest(source=sid):
                s = source(sid)
                pinned, recent, old, confirm = (self.article_url(s, name) for name in ('pinned', 'recent', 'old', 'confirm'))
                showcase = ('<div class="carousel"><h2><a href="' + pinned + '">Old stable</a></h2></div>'
                            '<div class="posts-wrapper"><article><h2><a href="' + pinned + '">Featured</a></h2>'
                            '<time datetime="2025-01-01"></time></article></div>') if sid == 'opera-desktop' else ''
                footer = '<footer><article><h2><a href="' + pinned + '">Footer</a></h2></article></footer>'
                first = self.archive(s, 1, [(pinned, '2025-01-01', {'sticky': True}),
                                             (recent, '2026-12-05'), (old, '2026-11-27')],
                                     next_number=2, showcase=showcase, footer=footer)
                state, _ = self.weekly(s, {s['url']: first,
                    s['url'] + 'page/2/': self.archive(s, 2, [(confirm, '2026-11-26')], next_number=3),
                    recent: self.article(recent)})
                self.assertEqual('complete', state['status'])
                self.assertNotIn(pinned, self.transport.calls)
                self.assertEqual(1, state['weekly_discovery']['pages'][0]['sticky_count'])

    def test_one_old_card_does_not_hide_recent_cards_or_page_order_changes(self):
        for sid in ('vivaldi-desktop', 'opera-desktop'):
            for next_page in (False, True):
                with self.subTest(source=sid, next_page=next_page):
                    s = source(sid)
                    old, recent = (self.article_url(s, n) for n in ('old', 'recent'))
                    if next_page:
                        mapping = {s['url']: self.archive(s, 1, [(old, '2026-11-27')], next_number=2),
                                   s['url'] + 'page/2/': self.archive(s, 2, [(recent, '2026-12-05')], next_number=3)}
                    else:
                        mapping = {s['url']: self.archive(s, 1, [(old, '2026-11-27'), (recent, '2026-12-05')], next_number=2)}
                    state, _ = self.weekly(s, mapping)
                    self.assertEqual('partial', state['status'])
                    self.assertFalse(state['pagination_exhausted'])
                    self.assertTrue(any('not descending' in item['reason'] for item in state['errors']))

    def test_missing_card_date_is_checked_once_on_its_own_article(self):
        s = source('vivaldi-desktop')
        recent, old, confirm = (self.article_url(s, n) for n in ('recent', 'old', 'confirm'))
        s['discovery']['max_documents'] = 1
        state, rows = self.weekly(s, {
            s['url']: self.archive(s, 1, [(recent, None), (old, '2026-11-27')], next_number=2),
            s['url'] + 'page/2/': self.archive(s, 2, [(confirm, '2026-11-26')], next_number=3),
            recent: self.article(recent)})
        self.assertEqual('complete', state['status'])
        self.assertEqual(1, self.transport.calls.count(recent))
        self.assertEqual(1, self.collector.new_documents)
        self.assertEqual({recent}, {row['evidence']['url'] for row in rows})

    def test_missing_article_date_cannot_establish_a_boundary(self):
        s = source('vivaldi-desktop')
        url = self.article_url(s, 'unknown')
        state, _ = self.weekly(s, {s['url']: self.archive(s, 1, [(url, None)], next_number=2),
                                  url: self.article(url, day=None)})
        self.assertEqual('partial', state['status'])
        self.assertFalse(state['pagination_exhausted'])
        self.assertIn(url, state['pending'])
        self.assertNotIn('termination', state['weekly_discovery'])

    def test_visible_recent_modification_is_collected_on_old_and_sticky_cards(self):
        for sticky in (False, True):
            with self.subTest(sticky=sticky):
                s = source('vivaldi-desktop')
                old, confirm = (self.article_url(s, n) for n in ('old', 'confirm'))
                entries = [(old, '2026-11-20', {'sticky': sticky, 'changed': '2026-12-04'})]
                if sticky:
                    entries.append((self.article_url(s, 'ordered'), '2026-11-19'))
                state, rows = self.weekly(s, {
                    s['url']: self.archive(s, 1, entries, next_number=2),
                    s['url'] + 'page/2/': self.archive(s, 2, [(confirm, '2026-11-18')], next_number=3),
                    old: self.article(old, day='2026-11-20', changed='2026-12-04')})
                self.assertEqual('complete', state['status'])
                self.assertEqual({old}, {row['evidence']['url'] for row in rows})
                self.assertTrue(all(row['temporal_scope']['evidence_date'] == '2026-12-04' for row in rows))

    def test_date_probe_preserves_a_recent_official_modification(self):
        s = source('opera-desktop')
        old, confirm = (self.article_url(s, n) for n in ('old', 'confirm'))
        state, rows = self.weekly(s, {
            s['url']: self.archive(s, 1, [(old, None)], next_number=2),
            s['url'] + 'page/2/': self.archive(s, 2, [(confirm, '2026-11-18')], next_number=3),
            old: self.article(old, day='2026-11-20', changed='2026-12-04')})
        self.assertEqual('complete', state['status'])
        self.assertEqual(1, self.transport.calls.count(old))
        self.assertEqual({old}, {row['evidence']['url'] for row in rows})

    def test_related_changelog_retains_its_own_dates_and_404_blocks_completion(self):
        s = source('opera-desktop')
        recent, old, confirm = (self.article_url(s, n) for n in ('recent', 'old', 'confirm'))
        related = 'https://blogs.opera.com/desktop/changelog-for-141/'
        mapping = {s['url']: self.archive(s, 1, [(recent, '2026-12-05'), (old, '2026-11-27')], next_number=2),
                   s['url'] + 'page/2/': self.archive(s, 2, [(confirm, '2026-11-26')], next_number=3),
                   recent: self.article(recent, related=related),
                   related: HTTPError(related, 404, 'Missing changelog', {}, None)}
        state, _ = self.weekly(s, mapping)
        self.assertEqual('partial', state['status'])
        self.assertIn(related, state['pending'])
        mapping[related] = self.article(related, day=None)
        state, rows = self.weekly(s, mapping)
        self.assertEqual('complete', state['status'])
        linked = [row for row in rows if row['evidence']['url'] == related]
        self.assertTrue(linked)
        self.assertTrue(all(row['temporal_scope']['precision'] == 'unknown' for row in linked))
        self.assertTrue(all(row['temporal_scope']['evidence_date'] is None for row in linked))

    def test_rolling_related_evidence_is_one_hop_and_other_modes_keep_recursion(self):
        for sid in ('vivaldi-desktop', 'opera-desktop'):
            with self.subTest(source=sid):
                s = source(sid)
                recent = self.article_url(s, 'recent')
                direct = ('https://blogs.opera.com/desktop/changelog-for-141/' if sid == 'opera-desktop'
                          else self.article_url(s, 'changelog'))
                distant = ('https://blogs.opera.com/desktop/changelog-for-80/' if sid == 'opera-desktop'
                           else self.article_url(s, 'old-history'))
                mapping = {s['url']: self.archive(s, 1, [(recent, '2026-12-05')]),
                           recent: self.article(recent, related=direct),
                           direct: self.article(direct, day=None, related=distant),
                           distant: HTTPError(distant, 404, 'Old history is gone', {}, None)}
                state, rows = self.weekly(s, mapping)
                self.assertEqual('complete', state['status'])
                self.assertNotIn(distant, self.transport.calls)
                linked = [row for row in rows if row['evidence']['url'] == direct]
                self.assertTrue(linked)
                self.assertTrue(all(row['temporal_scope']['evidence_date'] is None for row in linked))
                state, _ = self.weekly(s, mapping, rolling=False)
                self.assertEqual('partial', state['status'])
                self.assertIn(distant, self.transport.calls)

    def test_day_only_boundary_guard_preserves_detail_timezone_and_precision(self):
        s = source('vivaldi-desktop')
        day, offset, old, confirm = (self.article_url(s, n) for n in ('day', 'offset', 'old', 'confirm'))
        state, rows = self.weekly(s, {
            s['url']: self.archive(s, 1, [(day, '2026-11-29'), (offset, '2026-11-28'), (old, '2026-11-27')], next_number=2),
            s['url'] + 'page/2/': self.archive(s, 2, [(confirm, '2026-11-26')], next_number=3),
            day: self.article(day, day='2026-11-29'),
            offset: self.article(offset, day='2026-11-28T23:30:00-08:00')})
        self.assertEqual('complete', state['status'])
        dates = {row['evidence']['url']: row['temporal_scope'] for row in rows}
        self.assertEqual('day', dates[day]['precision'])
        self.assertEqual('timestamp', dates[offset]['precision'])
        self.assertEqual('2026-11-28T23:30:00-08:00', dates[offset]['evidence_date'])

    def test_unknown_layout_ambiguous_list_and_bad_next_link_fail_closed(self):
        s = source('vivaldi-desktop')
        url = self.article_url(s, 'old')
        normal = self.archive(s, 1, [(url, '2026-11-20')], next_number=2).text()
        cases = [
            '<h2><a href="' + url + '">Unrecognized list</a></h2>',
            normal.replace('</main>', '<aside><article><h2><a href="' + url + '">Aside</a></h2></article></aside></main>')
                  .replace('</body>', '<div><article><h2><a href="' + url + '">Another list</a></h2></article></div></body>'),
            normal.replace('page/2/', 'page/1/'),
            normal.replace('page/2/', 'page/4/'),
            normal.replace('https://vivaldi.com/blog/desktop/page/2/', 'https://example.invalid/page/2/'),
            self.archive(s, 1, [(url, '2026-11-20')], later=2).text(),
        ]
        for html in cases:
            with self.subTest(html=html[:100]):
                state, _ = self.weekly(s, {s['url']: response(s['url'], html)})
                self.assertEqual('partial', state['status'])
                self.assertFalse(state['pagination_exhausted'])
        opera = source('opera-desktop')
        opera_url = self.article_url(opera, 'old')
        html = self.archive(opera, 1, [(opera_url, '2026-11-20')]).text().replace('posts-wrapper-small', 'posts-wrapper')
        state, _ = self.weekly(opera, {opera['url']: response(opera['url'], html)})
        self.assertEqual('partial', state['status'])

    def test_unrecognized_card_cannot_be_hidden_beside_a_recognized_old_card(self):
        for sid in ('vivaldi-desktop', 'opera-desktop'):
            with self.subTest(source=sid):
                s = source(sid)
                old, recent = (self.article_url(s, name) for name in ('old', 'recent'))
                unknown = ('<div class="new-card-layout"><h2><a href="' + recent + '">Recent release</a></h2>'
                           '<time datetime="2026-12-02"></time></div>')
                html = self.archive(s, 1, [(old, '2026-11-20')]).text()
                if sid == 'opera-desktop':
                    html = html.replace('</article>', '</article>' + unknown)
                else:
                    html = html.replace('</main>', unknown + '</main>')
                state, rows = self.weekly(s, {s['url']: response(s['url'], html)})
                self.assertEqual('partial', state['status'])
                self.assertFalse(state['pagination_exhausted'])
                self.assertTrue(any('outside the recognized cards' in error['reason'] for error in state['errors']))
                self.assertNotIn('termination', state['weekly_discovery'])

    def test_changed_title_markup_cannot_hide_a_recent_post_in_the_latest_list(self):
        for sid in ('opera-desktop', 'vivaldi-desktop'):
            for title_tag in ('h4', 'h1', 'div', 'image_only'):
                with self.subTest(source=sid, title_tag=title_tag):
                    s = source(sid)
                    old, recent = (self.article_url(s, name) for name in ('old', 'recent'))
                    if title_tag == 'image_only':
                        title = '<a href="' + recent + '"><img src="recent.png" alt="Recent release"></a>'
                    else:
                        title = ('<' + title_tag + ' class="post-title"><a href="' + recent + '">Recent release</a>'
                                 '</' + title_tag + '>')
                    unknown = '<div class="post-card">' + title + '<time datetime="2026-12-02"></time></div>'
                    html = self.archive(s, 1, [(old, '2026-11-20')]).text()
                    if sid == 'opera-desktop':
                        html = html.replace('</article>', '</article>' + unknown, 1)
                    else:
                        html = html.replace('</div></main>', unknown + '</div></main>', 1)
                    state, rows = self.weekly(s, {s['url']: response(s['url'], html)})
                    self.assertEqual('partial', state['status'])
                    self.assertFalse(state['pagination_exhausted'])
                    self.assertTrue(state['errors'])
                    self.assertIn(s['url'], state['pending'])
                    self.assertNotIn('termination', state['weekly_discovery'])
                    self.assertEqual([s['url']], self.transport.calls)

    def test_registered_links_must_belong_to_their_recognized_article_card(self):
        for sid in ('opera-desktop', 'vivaldi-desktop'):
            for placement in ('same_url_outside_card', 'different_url_inside_card'):
                with self.subTest(source=sid, placement=placement):
                    s = source(sid)
                    old, recent = (self.article_url(s, name) for name in ('old', 'recent'))
                    html = self.archive(s, 1, [(old, '2026-11-20')]).text()
                    if placement == 'same_url_outside_card':
                        unknown = '<div class="post-card"><a href="' + old + '"><img src="recent.png"></a></div>'
                        if sid == 'opera-desktop':
                            html = html.replace('</article>', '</article>' + unknown, 1)
                        else:
                            html = html.replace('</div></main>', unknown + '</div></main>', 1)
                    else:
                        other = '<a class="read-more" href="' + recent + '">A different recent release</a>'
                        html = html.replace('</h2>', '</h2>' + other, 1)
                    state, _ = self.weekly(s, {s['url']: response(s['url'], html)})
                    self.assertEqual('partial', state['status'])
                    self.assertFalse(state['pagination_exhausted'])
                    self.assertTrue(state['errors'])
                    self.assertIn(s['url'], state['pending'])
                    self.assertNotIn('termination', state['weekly_discovery'])
                    self.assertEqual([s['url']], self.transport.calls)

    def test_same_article_thumbnail_and_read_more_links_are_valid_duplicates(self):
        for sid in ('opera-desktop', 'vivaldi-desktop'):
            with self.subTest(source=sid):
                s = source(sid)
                url, navigation = (self.article_url(s, name) for name in ('recent', 'navigation-only'))
                html = self.archive(s, 1, [(url, '2026-12-05')]).text()
                html = html.replace('<h2 class="post-title">',
                                    '<a class="post-image" href="' + url + '"><img src="thumbnail.png"></a>'
                                    '<h2 class="post-title">', 1)
                html = html.replace('</h2>', '</h2><a class="read-more" href="' + url + '">Read more</a>', 1)
                nav = '<nav><h4><a href="' + navigation + '">Navigation only</a></h4></nav>'
                if sid == 'opera-desktop':
                    html = html.replace('</article>', '</article>' + nav, 1)
                else:
                    html = html.replace('</div></main>', nav + '</div></main>', 1)
                state, rows = self.weekly(s, {s['url']: response(s['url'], html), url: self.article(url)})
                self.assertEqual('complete', state['status'])
                self.assertEqual('publisher_pagination_end', state['weekly_discovery']['termination'])
                self.assertEqual(1, state['documents'])
                self.assertEqual([s['url'], url], self.transport.calls)
                self.assertEqual({url}, {row['evidence']['url'] for row in rows})

    def test_opera_changed_showcase_markup_stays_outside_the_latest_list(self):
        s = source('opera-desktop')
        recent, featured = (self.article_url(s, name) for name in ('recent', 'featured-only'))
        showcase = ('<div class="carousel"><h4 class="post-title"><a href="' + featured + '">Featured</a></h4></div>'
                    '<div class="posts-wrapper"><div class="post-card"><h4 class="post-title">'
                    '<a href="' + featured + '">Featured</a></h4><time datetime="2026-12-05"></time></div></div>')
        state, rows = self.weekly(s, {s['url']: self.archive(s, 1, [(recent, '2026-12-05')], showcase=showcase),
                                    recent: self.article(recent)})
        self.assertEqual('complete', state['status'])
        self.assertEqual([s['url'], recent], self.transport.calls)
        self.assertEqual({recent}, {row['evidence']['url'] for row in rows})

    def test_vivaldi_general_link_outside_the_card_list_remains_outside_coverage(self):
        s = source('vivaldi-desktop')
        recent, unrelated = (self.article_url(s, name) for name in ('recent', 'site-information'))
        html = self.archive(s, 1, [(recent, '2026-12-05')]).text()
        outside = '<p class="site-information"><a href="' + unrelated + '">About this blog</a></p>'
        html = html.replace('</main>', outside + '</main>', 1)
        state, rows = self.weekly(s, {s['url']: response(s['url'], html), recent: self.article(recent)})
        self.assertEqual('complete', state['status'])
        self.assertEqual([s['url'], recent], self.transport.calls)
        self.assertEqual({recent}, {row['evidence']['url'] for row in rows})

    def test_after_cutoff_revision_still_blocks_a_recent_publication(self):
        s = source('vivaldi-desktop')
        url = self.article_url(s, 'recent')
        state, _ = self.weekly(s, {s['url']: self.archive(s, 1, [
            (url, '2026-12-05', {'changed': '2026-12-06T10:00:01+09:00'})])})
        self.assertEqual('partial', state['status'])
        self.assertTrue(any('after cutoff' in error['reason'] for error in state['errors']))

    def test_101_pages_inside_the_week_still_hit_the_cap_then_resume(self):
        s = source('vivaldi-desktop')
        mapping = {}
        for number in range(1, 102):
            page = s['url'] if number == 1 else s['url'] + 'page/' + str(number) + '/'
            url = self.article_url(s, 'recent-' + str(number))
            mapping[page] = self.archive(s, number, [(url, '2026-12-05')],
                                         next_number=number + 1 if number < 101 else None)
            mapping[url] = self.article(url)
        state, _ = self.weekly(s, mapping, checkpoint=True)
        self.assertEqual('partial', state['status'])
        self.assertEqual(100, state['pages'])
        self.assertIn(s['url'] + 'page/101/', state['pending'])
        state, rows = self.weekly(s, mapping, resume=True, checkpoint=True)
        self.assertEqual('complete', state['status'])
        self.assertEqual(101, state['pages'])
        self.assertEqual(101, len({row['evidence']['url'] for row in rows}))
        self.assertEqual('publisher_pagination_end', state['weekly_discovery']['termination'])

    def test_resume_refuses_a_changed_cached_listing(self):
        s = source('vivaldi-desktop')
        s['discovery']['max_pages'] = 1
        recent, old = (self.article_url(s, n) for n in ('recent', 'old'))
        mapping = {s['url']: self.archive(s, 1, [(recent, '2026-12-05')], next_number=2),
                   recent: self.article(recent)}
        state, _ = self.weekly(s, mapping, checkpoint=True)
        self.assertEqual('partial', state['status'])
        mapping[s['url']] = self.archive(s, 1, [(recent, '2026-12-04')], next_number=2)
        mapping[s['url'] + 'page/2/'] = self.archive(s, 2, [(old, '2026-11-20')])
        state, _ = self.weekly(s, mapping, resume=True, checkpoint=True)
        self.assertEqual('partial', state['status'])
        self.assertTrue(any('Mutable enumeration changed' in item['reason'] for item in state['errors']))

    def test_vivaldi_column_wrappers_form_one_latest_list(self):
        s = source('vivaldi-desktop')
        recent, old, confirm = (self.article_url(s, n) for n in ('recent', 'old', 'confirm'))
        state, rows = self.weekly(s, {
            s['url']: self.archive(s, 1, [(recent, '2026-12-05'), (old, '2026-11-27')],
                                   next_number=2, columns=True),
            s['url'] + 'page/2/': self.archive(s, 2, [(confirm, '2026-11-26')],
                                               next_number=3, columns=True),
            recent: self.article(recent)})
        self.assertEqual('complete', state['status'])
        self.assertEqual([s['url'], s['url'] + 'page/2/', recent], self.transport.calls)
        self.assertEqual({recent}, {row['evidence']['url'] for row in rows})
        self.assertEqual('confirmed_before_window', state['weekly_discovery']['termination'])
        self.assertEqual([], state['errors'])

    def test_vivaldi_cards_in_different_rows_are_not_one_list(self):
        s = source('vivaldi-desktop')
        recent, old = (self.article_url(s, n) for n in ('recent', 'old'))
        html = self.archive(s, 1, [(recent, '2026-12-05'), (old, '2026-11-27')],
                            columns=True).text()
        html = html.replace('</div><div class="column', '</div></div><div class="row"><div class="column', 1)
        state, _ = self.weekly(s, {s['url']: response(s['url'], html)})
        self.assertEqual('partial', state['status'])
        self.assertFalse(state['pagination_exhausted'])
        self.assertTrue(any('different lists' in item['reason'] for item in state['errors']))

    def test_vivaldi_category_class_cannot_hide_an_unrecognized_article(self):
        # Regression for the PR #75 review: the post-categories exemption
        # covered every link under that class, so an in-window article in
        # an unrecognized block passed as complete once the class was added.
        s = source('vivaldi-desktop')
        recent, hidden = (self.article_url(s, n) for n in ('recent', 'hidden'))
        base = self.archive(s, 1, [(recent, '2026-12-05')], columns=True).text()
        for label, block in (
                ('plain block', '<div class="latest-extra"><h2><a href="' + hidden + '">Hidden</a></h2></div>'),
                ('category class block', '<div class="post-categories"><h2><a href="' + hidden + '">Hidden</a></h2></div>'),
                ('category class list', '<ul class="post-categories"><li><h2><a href="' + hidden + '">Hidden</a></h2></li></ul>')):
            with self.subTest(block=label):
                html = base.replace('</main>', block + '</main>', 1)
                state, _ = self.weekly(s, {s['url']: response(s['url'], html),
                                           recent: self.article(recent)})
                self.assertEqual('partial', state['status'])
                self.assertNotIn(hidden, self.transport.calls)
                self.assertTrue(any('outside the recognized cards' in item['reason']
                                    for item in state['errors']))

    def test_vivaldi_article_url_inside_card_categories_still_fails(self):
        # The exemption is for confirmed category URLs only. An article
        # URL under post-categories inside a recognized card is not one.
        s = source('vivaldi-desktop')
        recent, hidden = (self.article_url(s, n) for n in ('recent', 'hidden'))
        html = self.archive(s, 1, [(recent, '2026-12-05')], columns=True).text()
        html = html.replace('https://vivaldi.com/blog/desktop/updates/', hidden, 1)
        state, _ = self.weekly(s, {s['url']: response(s['url'], html),
                                   recent: self.article(recent)})
        self.assertEqual('partial', state['status'])
        self.assertNotIn(hidden, self.transport.calls)
        self.assertTrue(any('outside the recognized cards' in item['reason']
                            for item in state['errors']))

    def test_vivaldi_confirmed_category_links_inside_cards_pass(self):
        # Category archives confirmed on the live desktop list on
        # 2026-12-13. Each one matches the article pattern and must pass
        # only from post-categories inside a recognized card.
        s = source('vivaldi-desktop')
        recent, old, confirm = (self.article_url(s, n) for n in ('recent', 'old', 'confirm'))
        html = self.archive(s, 1, [(recent, '2026-12-05'), (old, '2026-11-27')],
                            next_number=2, columns=True).text()
        html = html.replace('https://vivaldi.com/blog/desktop/updates/',
                            'https://vivaldi.com/blog/desktop/snapshots/', 1)
        html = html.replace('https://vivaldi.com/blog/desktop/updates/',
                            'https://vivaldi.com/blog/news/', 1)
        state, rows = self.weekly(s, {
            s['url']: response(s['url'], html),
            s['url'] + 'page/2/': self.archive(s, 2, [(confirm, '2026-11-26')],
                                               next_number=3, columns=True),
            recent: self.article(recent)})
        self.assertEqual('complete', state['status'])
        self.assertEqual([], state['errors'])
        self.assertEqual({recent}, {row['evidence']['url'] for row in rows})

    def mobile_archives(self, platform):
        registered = source('vivaldi-' + platform)
        archive = dict(registered, url='https://vivaldi.com/blog/' + platform + '/')
        return registered, archive

    def mobile_card_page(self, archive, number, entries, **kwargs):
        # Actual mobile cards use the same column wrapper as Desktop.
        # Shared mobile releases can link both sets of platform categories.
        page = self.archive(archive, number, entries, columns=True, **kwargs)
        categories = ''.join(
            '<li><a href="https://vivaldi.com/blog/' + path + '/">Category</a></li>'
            for path in ('android', 'android/updates', 'android/snapshots', 'android/releases',
                         'ios', 'ios/updates', 'ios/snapshots', 'ios/releases', 'news'))
        return response(page.url, page.text().replace(
            '<li><a href="https://vivaldi.com/blog/desktop/updates/">Desktop Updates</a></li>', categories))

    def test_vivaldi_mobile_weekly_uses_both_channels_and_confirmed_boundary(self):
        for platform in ('android', 'ios'):
            with self.subTest(platform=platform):
                registered, archive = self.mobile_archives(platform)
                base = archive['url']
                recent = base + 'minor-update-8-3/'
                snapshot = base + platform + '-8-4-4254-120/'
                shared = 'https://vivaldi.com/blog/vivaldi-on-mobile-8-3/'
                old, confirmation = base + 'old/', base + 'confirmation/'
                other = 'ios' if platform == 'android' else 'android'
                other_url = 'https://vivaldi.com/blog/' + other + '/other-release/'
                snapshot_doc = self.article(snapshot).text().replace(
                    '<div class="entry-content">', '<title>New UI – Vivaldi ' +
                    ('Android' if platform == 'android' else 'iOS') +
                    ' Browser snapshot 4254.120 | Vivaldi Browser</title><div class="entry-content">')
                state, rows = self.weekly(registered, {
                    base: self.mobile_card_page(archive, 1, [
                        (recent, '2026-12-05'), (snapshot, '2026-12-04'),
                        (shared, '2026-12-03'), (old, '2026-11-27')], next_number=2),
                    base + 'page/2/': self.mobile_card_page(archive, 2, [
                        (confirmation, '2026-11-26')], next_number=3),
                    recent: self.article(recent, related=other_url),
                    snapshot: response(snapshot, snapshot_doc),
                    shared: self.article(shared, day='2026-12-03', related=base),
                })
                self.assertEqual('complete', state['status'], state['errors'])
                self.assertEqual('confirmed_before_window', state['weekly_discovery']['termination'])
                self.assertEqual([base, base + 'page/2/', recent, snapshot, shared], self.transport.calls)
                self.assertEqual({recent, snapshot, shared}, {row['evidence']['url'] for row in rows})
                row, = [row for row in rows if row['evidence']['url'] == snapshot]
                self.assertEqual(('4254.120', 'snapshot'), (row['version'], row['channel']))
                self.assertEqual(source('vivaldi-' + platform), registered)

    def test_vivaldi_mobile_weekly_hidden_links_fail_closed(self):
        for platform in ('android', 'ios'):
            registered, archive = self.mobile_archives(platform)
            base = archive['url']
            recent, hidden = base + 'recent/', base + 'hidden/'
            html = self.mobile_card_page(archive, 1, [(recent, '2026-12-05')]).text()
            for label, modified in (
                    ('hidden outside cards', html.replace('</main>', '<div class="post-categories">'
                     '<h2><a href="' + hidden + '">Hidden release</a></h2></div></main>')),
                    ('hidden in sibling column', html.replace('</div></main>',
                     '<div class="column"><a href="' + hidden + '">Hidden release</a></div></div></main>')),
                    ('hidden inside card taxonomy', html.replace(
                        '<li><a href="https://vivaldi.com/blog/news/">Category</a></li>',
                        '<li><a href="' + hidden + '">Hidden release</a></li>')),
                    ('taxonomy as a title', html.replace(recent, base, 1)),
                    ('taxonomy outside card', html.replace('</main>', '<div class="post-categories">'
                     '<h2><a href="' + base + '">Category</a></h2></div></main>')),
                    ('opposite platform as a title', html.replace(recent, 'https://vivaldi.com/blog/' +
                        ('ios' if platform == 'android' else 'android') + '/other-release/', 1))):
                with self.subTest(platform=platform, label=label):
                    state, _ = self.weekly(registered, {base: response(base, modified)})
                    self.assertEqual('partial', state['status'])
                    self.assertFalse(state['pagination_exhausted'])
                    self.assertNotIn(hidden, self.transport.calls)

    def test_vivaldi_mobile_boundary_rejects_invalid_next_and_late_dates(self):
        for platform in ('android', 'ios'):
            registered, archive = self.mobile_archives(platform)
            base = archive['url']
            old, recent = base + 'old/', base + 'recent/'
            first = self.mobile_card_page(archive, 1, [(old, '2026-11-27')], next_number=2)
            second = self.mobile_card_page(archive, 2, [(recent, '2026-12-05')])
            for label, mapping in (
                    ('non-sequential', {base: self.mobile_card_page(
                        archive, 1, [(old, '2026-11-27')], next_number=3)}),
                    ('redirect', {base: first, base + 'page/2/': response(
                        base + 'page/3/', second.text())}),
                    ('repeated', {base: first, base + 'page/2/': self.mobile_card_page(
                        archive, 2, [(old, '2026-11-27')])}),
                    ('date inversion', {base: first, base + 'page/2/': second}),
                    ('empty tail', {base: first, base + 'page/2/': response(
                        base + 'page/2/', '<html><body>No posts</body></html>')})):
                with self.subTest(platform=platform, label=label):
                    state, _ = self.weekly(registered, mapping)
                    self.assertEqual('partial', state['status'])
                    self.assertFalse(state['pagination_exhausted'])

    def test_vivaldi_mobile_weekly_article_redirect_does_not_pass(self):
        for platform in ('android', 'ios'):
            registered, archive = self.mobile_archives(platform)
            base = archive['url']
            recent = base + 'recent/'
            wrong = 'https://vivaldi.com/blog/' + ('ios' if platform == 'android' else 'android') + '/wrong/'
            for day in ('2026-12-05', None):
                with self.subTest(platform=platform, day=day):
                    state, rows = self.weekly(registered, {
                        base: self.mobile_card_page(archive, 1, [(recent, day)]),
                        recent: self.article(wrong),
                    })
                    self.assertEqual('partial', state['status'])
                    self.assertFalse(any(row['evidence']['url'] == wrong for row in rows))
                    self.assertTrue(any('redirected' in error['reason'] for error in state['errors']))

    def test_vivaldi_android_legacy_keeps_registered_release_index(self):
        s = source('vivaldi-android')
        recent = 'https://vivaldi.com/blog/android/recent/'
        first = response(s['url'], '<html><body><h2><a href="' + recent +
                         '">Release</a></h2></body></html>')
        state, rows = self.weekly(s, {s['url']: first, recent: self.article(recent)}, rolling=False)
        self.assertEqual('complete', state['status'], state['errors'])
        self.assertEqual(s['url'], self.transport.calls[0])
        self.assertNotIn('weekly_discovery', state)
        self.assertEqual({recent}, {row['evidence']['url'] for row in rows})

    def test_opera_mobile_and_news_stop_at_the_confirmed_boundary(self):
        # Their WordPress pagination keeps serving empty pages past the last
        # post (mobile 31+, news 57+ on 2026-12-13). The dated latest list
        # must prove the lower boundary before those pages are reached.
        for sid in ('opera-mobile', 'opera-news'):
            with self.subTest(source=sid):
                s = source(sid)
                recent, old, confirm = (self.article_url(s, n) for n in ('recent', 'old', 'confirm'))
                state, rows = self.weekly(s, {
                    s['url']: self.archive(s, 1, [(recent, '2026-12-05'), (old, '2026-11-27')],
                                           next_number=2),
                    s['url'] + 'page/2/': self.archive(s, 2, [(confirm, '2026-11-26')],
                                                       next_number=3),
                    recent: self.article(recent)})
                self.assertEqual('complete', state['status'])
                self.assertEqual([s['url'], s['url'] + 'page/2/', recent], self.transport.calls)
                self.assertEqual({recent}, {row['evidence']['url'] for row in rows})
                self.assertEqual('confirmed_before_window', state['weekly_discovery']['termination'])
                self.assertEqual([], state['errors'])

    def test_opera_empty_tail_page_fails_closed_without_a_boundary(self):
        s = source('opera-mobile')
        empty = ('<html><body><div id="opera"><div class="posts-wrapper"></div></div>'
                 '<nav class="pagination"><a class="next page-numbers" href="'
                 + s['url'] + 'page/32/">Next</a></nav></body></html>')
        state, _ = self.weekly(s, {s['url'] + 'page/31/': response(s['url'] + 'page/31/', empty),
                                   s['url']: response(s['url'], empty.replace('page/32/', 'page/2/'))})
        self.assertEqual('partial', state['status'])
        self.assertFalse(state['pagination_exhausted'])
        self.assertTrue(state['errors'])

    def test_opera_backfill_stops_at_the_confirmed_boundary(self):
        # Manual backfill since 2026-01-01 must not follow next links into
        # the empty tail pages (mobile 31+, news 57+ on 2026-12-13). The
        # boundary page plus one whole confirmation page before the lower
        # bound end pagination; the empty page is never requested.
        for sid in ('opera-mobile', 'opera-news'):
            with self.subTest(source=sid):
                s = source(sid)
                recent, old, confirm = (self.article_url(s, n) for n in ('recent', 'old', 'confirm'))
                mapping = {s['url']: self.archive(s, 1, [(recent, '2026-11-10'), (old, '2025-12-20')],
                                                  next_number=2),
                           s['url'] + 'page/2/': self.archive(s, 2, [(confirm, '2025-12-10')],
                                                              next_number=3),
                           recent: self.article(recent, day='2026-11-10')}
                state, records = CollectorsTest.collect(self, s, mapping, since='2026-01-01', mode='manual')
                self.assertEqual('complete', state['status'])
                self.assertEqual([], state['errors'])
                self.assertTrue(state['pagination_exhausted'])
                self.assertNotIn(s['url'] + 'page/3/', self.transport.calls)
                self.assertEqual('confirmed_before_since', state['archive_boundary']['termination'])
                self.assertEqual(s['url'], state['archive_boundary']['boundary_page'])
                self.assertEqual(s['url'] + 'page/2/', state['archive_boundary']['confirmation_page'])
                self.assertEqual({recent}, {row['evidence']['url'] for row in records})

    def test_opera_backfill_boundary_is_only_used_in_manual_mode(self):
        s = source('opera-desktop')
        recent, old, confirm, older = (self.article_url(s, n) for n in ('recent', 'old', 'confirm', 'older'))
        page2, page3 = (s['url'] + f'page/{n}/' for n in (2, 3))
        mapping = {
            s['url']: self.archive(s, 1, [(recent, '2026-11-10'), (old, '2025-12-20')], next_number=2),
            page2: self.archive(s, 2, [(confirm, '2025-12-10')], next_number=3),
            page3: self.archive(s, 3, [(older, '2025-12-01')]),
            recent: self.article(recent, day='2026-11-10'),
        }
        for mode in ('manual', 'legacy', 'weekly_reconcile'):
            with self.subTest(mode=mode):
                state, records = CollectorsTest.collect(self, s, mapping, since='2026-01-01', mode=mode)
                self.assertEqual('complete', state['status'])
                self.assertEqual(mode != 'manual', page3 in self.transport.calls)
                self.assertEqual(mode == 'manual', 'archive_boundary' in state)
                self.assertEqual({recent}, {row['evidence']['url'] for row in records})

    def test_opera_backfill_repeated_article_cannot_confirm_boundary(self):
        for sid in ('opera-mobile', 'opera-news'):
            with self.subTest(source=sid):
                s = source(sid)
                recent, old, unseen = (self.article_url(s, n) for n in ('recent', 'old', 'unseen'))
                page2, page3 = (s['url'] + f'page/{n}/' for n in (2, 3))
                mapping = {
                    s['url']: self.archive(s, 1, [(recent, '2026-11-10'), (old, '2025-12-20')], next_number=2),
                    page2: self.archive(s, 2, [(old, '2025-12-20')], next_number=3),
                    page3: self.archive(s, 3, [(unseen, '2026-11-09')]),
                    recent: self.article(recent, day='2026-11-10'),
                    unseen: self.article(unseen, day='2026-11-09'),
                }
                state, records = CollectorsTest.collect(self, s, mapping, since='2026-01-01', mode='manual')
                self.assertEqual('partial', state['status'])
                self.assertNotIn('archive_boundary', state)
                self.assertTrue(any('Repeated article in Opera backfill' in item['reason']
                                    for item in state['errors']))
                self.assertIn(page3, self.transport.calls)
                self.assertEqual({recent, unseen}, {row['evidence']['url'] for row in records})

    def test_opera_backfill_invalid_pagination_cannot_confirm_boundary(self):
        s = source('opera-news')
        recent, old, confirm, unseen = (self.article_url(s, n) for n in ('recent', 'old', 'confirm', 'unseen'))
        page2, page3, page4 = (s['url'] + f'page/{n}/' for n in (2, 3, 4))
        for variant, invalid, page in (
                ('skipped next link', self.archive(s, 2, [(confirm, '2025-12-10')], next_number=4), page4),
                ('redirected page', response(page3, self.archive(s, 2, [(confirm, '2025-12-10')],
                                                                next_number=3).text()), page3)):
            with self.subTest(variant=variant):
                mapping = {
                    s['url']: self.archive(s, 1, [(recent, '2026-11-10'), (old, '2025-12-20')], next_number=2),
                    page2: invalid,
                    page: self.archive(s, int(page.split('/')[-2]), [(unseen, '2026-11-09')]),
                    recent: self.article(recent, day='2026-11-10'),
                    unseen: self.article(unseen, day='2026-11-09'),
                }
                state, records = CollectorsTest.collect(self, s, mapping, since='2026-01-01', mode='manual')
                self.assertEqual('partial', state['status'])
                self.assertNotIn('archive_boundary', state)
                self.assertIn(page, self.transport.calls)
                self.assertEqual({recent, unseen}, {row['evidence']['url'] for row in records})

    def test_opera_backfill_empty_tail_fails_without_a_boundary(self):
        # An empty page reached before any boundary evidence is still a
        # failure, not a list end.
        for sid in ('opera-mobile', 'opera-news'):
            with self.subTest(source=sid):
                s = source(sid)
                recent = self.article_url(s, 'recent')
                empty = ('<html><body><div id="opera"><div class="posts-wrapper"></div></div>'
                         '<nav class="pagination"><a class="next page-numbers" href="'
                         + s['url'] + 'page/3/">Next</a></nav></body></html>')
                mapping = {s['url']: self.archive(s, 1, [(recent, '2026-11-10')], next_number=2),
                           s['url'] + 'page/2/': response(s['url'] + 'page/2/', empty),
                           recent: self.article(recent, day='2026-11-10')}
                state, _ = CollectorsTest.collect(self, s, mapping, since='2026-01-01', mode='manual')
                self.assertEqual('partial', state['status'])
                self.assertFalse(state['pagination_exhausted'])
                self.assertTrue(any('No registered document links in index' in item['reason']
                                    for item in state['errors']))

    def test_nonrolling_collection_keeps_existing_pagination_behavior(self):
        s = source('vivaldi-desktop')
        old, older, oldest = (self.article_url(s, n) for n in ('old', 'older', 'oldest'))
        mapping = {s['url']: self.archive(s, 1, [(old, '2026-11-20')], next_number=2),
                   s['url'] + 'page/2/': self.archive(s, 2, [(older, '2026-11-19')], next_number=3),
                   s['url'] + 'page/3/': self.archive(s, 3, [(oldest, '2026-11-18')])}
        state, _ = self.weekly(s, mapping, rolling=False)
        self.assertEqual('complete', state['status'])
        self.assertEqual(3, state['pages'])
        self.assertNotIn('weekly_discovery', state)


if __name__ == '__main__':
    unittest.main()
