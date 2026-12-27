"""All-item browser collection. PM selection is intentionally absent.

Coverage is conservative: explicit pagination exhaustion plus recognized content
is required. Limits, changing totals, unresolved blocks and HTTP failures leave
partial coverage. Re-run the same cutoff to retry; successful records survive.
"""
import copy
import hashlib
import json
import os
import re
from time import monotonic
import calendar
from pathlib import Path
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urljoin, urlparse, urldefrag, urlencode
from urllib.error import HTTPError

from schemas.validate import validate_record, validate_transition, validate_dataset
from .html import Node, Tree, boundary, blocks, links, next_links, published, modification, reconcile_modification, chrome_post_header, publication_value, date_value, item_type, unique_unit_keys, rolling_archive_cards, rolling_archive_next
from .vivaldi_mobile import VIVALDI_MOBILE_ARCHIVES, VIVALDI_MOBILE_CATEGORY_URLS, mobile_archive_cards, mobile_article_pattern
from .body_store import read_body, shared_run, store_body
from .firefox_ios import collect_firefox_ios
from .safari_preview import collect_safari_preview, safari_request
from .transport import HTTPTransport, Response
from .chrome_reviews import ChromeReviews, parser_sha256
from pipeline.temporal import SEOUL, dated_scope, instant, window_status
from pipeline.source_item_shards import edge_policy_shards, read_edge_policies


GITHUB_REST_CAP = 1000
DOCUMENT_VERSION = re.compile(r'(?:version|firefox|chrome|safari|opera|vivaldi|brave)[ -]+(\d+(?:[.][\w]+)+)', re.I)
EDGE_RELEASE_VERSION = re.compile(r'^Version\s+(\d+(?:\.\d+){3})(?=[:\s]|$)', re.I)
VIVALDI_SNAPSHOT = re.compile(
    r'(?:^|[–—-]\s*)(?:Vivaldi\s+)?(Desktop|iOS|Android)(?:\s+Browser)?\s+snapshot\s+'
    r'(\d+\.\d+(?:/\d+)*)(?=\s*(?:\||$))', re.I)
TVOS_RELEASE = re.compile(r'tvOS \d+(?:\.\d+)*', re.I)
APPLE_TV_MODEL = r'Apple TV (?:HD|4K(?: \d+(?:st|nd|rd|th) generation)?)(?: \(all models\))?'
APPLE_TV_ONLY = re.compile(
    rf'{APPLE_TV_MODEL}(?:(?:, (?:and )?| and ){APPLE_TV_MODEL})*(?: and later)?', re.I)
APPLE_WATCH_MODEL = (r'Apple Watch (?:Series \d+|Ultra(?: \d+)?|'
                     r'SE(?: \(\d+(?:st|nd|rd|th) generation'
                     r'(?: and \d+(?:st|nd|rd|th) generation)?\))?)')
APPLE_WATCH_ONLY = re.compile(
    rf'{APPLE_WATCH_MODEL}(?:(?:, (?:and )?| and ){APPLE_WATCH_MODEL})*(?: and later)?', re.I)
APPLE_HOMEPOD_MODEL = r'Apple HomePod(?: mini)?(?: \(all models\))?'
APPLE_HOMEPOD_ONLY = re.compile(
    rf'{APPLE_HOMEPOD_MODEL}(?:(?:, (?:and )?| and ){APPLE_HOMEPOD_MODEL})*', re.I)
APPLE_AUDIO_FIRMWARE = r'(?:AirPods|Beats) Firmware Update [A-Z0-9]+'
APPLE_AUDIO_MODEL = (r'(?:AirPods(?: Pro| Max)?(?: \(all models\)|'
                     r' \(\d+(?:st|nd|rd|th) generation(?: and later)?\))?'
                     r'|Powerbeats(?: Pro)?|Beats (?:Fit Pro|Studio Buds(?: \+)?))')
APPLE_AUDIO_RELEASE = re.compile(
    rf'{APPLE_AUDIO_FIRMWARE}(?:(?:, (?:and )?| and ){APPLE_AUDIO_FIRMWARE})*', re.I)
APPLE_AUDIO_ONLY = re.compile(
    rf'{APPLE_AUDIO_MODEL}(?:(?:, (?:and )?| and ){APPLE_AUDIO_MODEL})*', re.I)
# Pair each explicit non-target release name with its own exclusive device column.
APPLE_SECURITY_OUT_OF_SCOPE = (
    ('tvOS', TVOS_RELEASE, APPLE_TV_ONLY),
    ('watchOS', re.compile(r'watchOS \d+(?:\.\d+)*', re.I), APPLE_WATCH_ONLY),
    ('visionOS', re.compile(r'visionOS \d+(?:\.\d+)*', re.I),
     re.compile(r'Apple Vision Pro(?: \(all models\))?', re.I)),
    ('HomePod', re.compile(r'HomePod Software(?: Version)? \d+(?:\.\d+)*', re.I),
     APPLE_HOMEPOD_ONLY),
    ('HomeView', re.compile(r'HomeView Software(?: Version)? \d+(?:\.\d+)*', re.I),
     re.compile(r'Apple HomeView(?: \(all models\))?', re.I)),
    ('Audio firmware', APPLE_AUDIO_RELEASE, APPLE_AUDIO_ONLY),
)


def apple_security_out_of_scope_row(link):
    """Return verified row evidence for an explicitly non-target platform."""
    row = next((node for node in link.ancestors() if node.tag == 'tr'), None)
    if not row:
        return None
    cells = [cell for cell in row.children if isinstance(cell, Node) and cell.tag == 'td']
    if (len(cells) != 3 or cells[0] not in link.ancestors()
            or link.text() != cells[0].text()):
        return None
    release, devices = cells[0].text(), cells[1].text()
    date = date_value(cells[2].text())
    if date is None:
        return None
    for platform, release_pattern, devices_pattern in APPLE_SECURITY_OUT_OF_SCOPE:
        if release_pattern.fullmatch(release) and devices_pattern.fullmatch(devices):
            return dict(platform=platform, release=release, devices=devices, date=date)
    return None


def apple_tv_only_index_row(link):
    """Retain the original predicate for callers and regression fixtures."""
    evidence = apple_security_out_of_scope_row(link)
    return evidence is not None and evidence['platform'] == 'tvOS'

def edge_release_metadata(headings):
    for heading in reversed(headings):
        version = EDGE_RELEASE_VERSION.match(heading)
        if version:
            channel = re.search(r'\((Extended Stable|Stable)\)', heading, re.I)
            return version[1], channel[1].lower().replace(' ', '_') if channel else None
    return None, None


def chromestatus_date(revision):
    # The API also returns local timestamps without an offset. Only the printed day is known.
    return revision if re.search(r'(Z|[+-]\d\d:\d\d)$', revision) else date_value(revision)


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def identity(prefix, fields):
    return prefix + '-' + digest(canonical(fields))[:24]


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode('utf-8')


def atomic_bytes(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name('.' + path.name + '.tmp')
    try:
        with open(temporary, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def atomic_json(path, value):
    atomic_bytes(path, json_bytes(value))


def write_edge_shards(root, candidate, *, write=atomic_bytes):
    # Build every change before the first write. In-process failures restore
    # exact previous bytes; daily orchestration also isolates this candidate.
    changes = []
    for rel, rows in edge_policy_shards(candidate).items():
        path = root / rel
        prior, new = path.read_bytes(), json_bytes(rows)
        if prior != new:
            changes.append((path, prior, new))
    written = []
    try:
        for path, prior, new in changes:
            write(path, new)
            written.append((path, prior))
    except BaseException:
        for path, prior in reversed(written):
            atomic_bytes(path, prior)
        raise


EXCERPT_LIMIT = 220


def minimal(text, limit=EXCERPT_LIMIT):
    # Do not expose API owners, handles, author signatures or contact addresses.
    text = re.sub(r'\S+@\S+', '[contact omitted]', text)
    text = re.sub(r'(?i)\breported by\b.*', '[reporter attribution omitted]', text)
    text = re.sub(r'^(CVE-\d{4}-\d+(?:\s*,\s*CVE-\d{4}-\d+)*):.*', r'\1 [reporter attribution omitted]', text)
    text = re.sub(r'(?i)^we would like to acknowledge\b.*', 'Contributor attribution omitted.', text)
    css_rules = {'container', 'media', 'supports', 'font-face', 'function', 'scope', 'import', 'page',
                 'keyframes', 'layer', 'property', 'starting-style', 'view-transition', 'charset',
                 'namespace', 'custom-media', 'when', 'else', 'result', 'apply', 'nest', 'document',
                 'counter-style', 'font-feature-values', 'color-profile', 'position-try'}
    text = re.sub(r'(?<!\w)@([\w-]+)', lambda m: m[0] if m[1] in css_rules else '[contributor omitted]', text)
    text = re.sub(r'https?://\S+', '', text)
    return ' '.join(text.split())[:limit]


def json_body(response):
    text = response.text()
    if text.startswith(")]}'"):
        text = text.split('\n', 1)[1]
    return json.loads(text)


def markdown_items(text):
    section, counters, result = 'document', {}, []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith('#'):
            section = line.lstrip('# ').strip() or section
            continue
        counters[section] = counters.get(section, 0) + 1
        issue = re.search(r'\(#(\d+)\)|\b(CVE-\d{4}-\d+)\b', line)
        key = (issue[1] or issue[2]) if issue else str(counters[section])
        # Keep prose and unrecognized syntax too; no feature/security allowlist.
        result.append({'key': section + ':' + key, 'text': line.lstrip('-* '),
                       'section': section, 'parsed': not line.startswith(('```', '<'))})
    return unique_unit_keys(result)


def docc_text(value):
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return ' '.join(docc_text(v) for v in value)
    if not isinstance(value, dict):
        return ''
    if 'text' in value:
        return docc_text(value['text'])
    if 'code' in value:
        return docc_text(value['code'])
    return ' '.join(docc_text(value[k]) for k in ('inlineContent', 'content', 'items') if k in value)


def docc_items(data):
    result, section, count = [], 'document', {}
    def walk(content):
        nonlocal section
        for node in content:
            kind = node.get('type')
            if kind == 'heading':
                section = node.get('anchor') or node.get('text') or section
            elif kind in ('unorderedList', 'orderedList'):
                for entry in node.get('items', []):
                    add(entry, True)
            elif kind == 'paragraph':
                add(node, True)
            elif kind in ('aside', 'section') and 'content' in node:
                walk(node['content'])
            else:
                add(node, False)
    def add(node, parsed):
        count[section] = count.get(section, 0) + 1
        text = docc_text(node)
        issue = re.search(r'\((\d{7,})\)', text)
        key = issue[1] if issue else section + ':' + str(count[section])
        result.append({'key': key, 'section': section, 'text': text if parsed else '',
                       'parsed': parsed and bool(text)})
    for content_section in data.get('primaryContentSections', []):
        if content_section.get('kind') == 'content':
            walk(content_section.get('content', []))
        else:
            add(content_section, False)
    return unique_unit_keys(result)


class BrowserCollector:
    """One source per instance; transport is callable(url) -> Response.

    `private_dir` must be outside `repository`. Public files are arrays at
    data/source-items/<browser>/<source_id>.json, or the fixed Edge policy shards.
    The private checkpoint contains
    pending URLs, reconciliation counts, errors and last successful cutoff.
    """
    def __init__(self, repository, private_dir, transport=None, resume=False, reviewed_attributions=None, brave_release_metadata=None, *, write_records=True, chrome_review_ledger=None):
        self.write_records = write_records
        self.collection_mode = None
        self.rolling_weekly = False
        self.fact_index = self.fact_review = None
        self.enrichment_blocked = False
        self.policy_since = self.window_start = self.checkpoint_context = self.attempt_seconds = None
        self.deadline = None
        self.repository = Path(repository).resolve()
        self.private_dir = Path(private_dir).expanduser().resolve()
        if self.private_dir == self.repository or self.repository in self.private_dir.parents:
            raise ValueError('Private collection state must be outside the repository')
        self.transport = transport or HTTPTransport()
        self.resume = resume
        self.reviewed_attributions = reviewed_attributions or {}
        self.chrome_reviews = ChromeReviews(chrome_review_ledger) if chrome_review_ledger is not None else None
        self.brave_release_metadata = brave_release_metadata
        self.pending_selections = set()
        self.window_exclusions = {}
        self.unit_windows = {}
        self.passage_windows = {}
        self.brave_metadata_rows = None
        self.chrome_status_baselines = None
        self.github_covered, self.github_publications = set(), {}
        for content_hash, attributions in self.reviewed_attributions.items():
            if not re.fullmatch('[0-9a-f]{64}', content_hash) or not isinstance(attributions, list) or not all(isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value) for value in attributions):
                raise ValueError('Invalid content-bound attribution review')

    def collect(self, source, cutoff, since, origin='baseline', *, review_only=False):
        self.source, self.cutoff, self.since, self.origin = source, cutoff, since, origin
        self.observed_at = datetime.now(timezone.utc).isoformat()
        self.progress_path = self.private_dir / (source['source_id'] + '-progress.json')
        prior_progress = json.loads(self.progress_path.read_text()) if self.resume and self.progress_path.exists() else {}
        if self.checkpoint_context and prior_progress:
            checksum = prior_progress.pop('checkpoint_sha256', None)
            if (prior_progress.get('context') != self.checkpoint_context
                    or checksum != digest(canonical(prior_progress))):
                raise ValueError('Source response checkpoint mismatch; start a fresh run')
        self.deadline = monotonic() + self.attempt_seconds if self.attempt_seconds else None
        self.progress = prior_progress if prior_progress.get('cutoff') == cutoff else {'cutoff': cutoff, 'responses': {}, 'documents': []}
        self.new_pages, self.new_documents = 0, 0
        self.checkpoint_count = 0

        self.destination = self.repository / 'data/source-items' / source['browser'] / (source['source_id'] + '.json')
        self.sharded = False
        if source['browser'] == 'edge' and source['source_id'] == 'edge-policies':
            self.previous, self.sharded = read_edge_policies(self.repository)
        else:
            self.previous = json.loads(self.destination.read_text()) if self.destination.exists() else []
        self.records = {r['source_item_id']: r for r in self.previous}
        self.seen = {}
        self.parsed_ids = set()
        self.classification_text = {}
        state_path = self.private_dir / (source['source_id'] + '.json')
        prior_state = json.loads(state_path.read_text()) if state_path.exists() else {}
        self.state = {'source_id': source['source_id'], 'cutoff': cutoff, 'since': since,
                      'status': 'partial', 'discovered': 0, 'processed': 0, 'duplicate': 0,
                      'unparsed': 0, 'documents': 0, 'pages': 0, 'errors': [], 'pending': [],
                      'excluded_by_date': [], 'pagination_exhausted': False,
                      'last_successful_cutoff': prior_state.get('last_successful_cutoff')}
        self.edge_content, self.edge_documents = {}, {}
        self.cache = {}
        self.replayed_pages = []
        self.state_path = state_path
        if self.fact_index is not None:
            self.fact_review = self.fact_index.source(self, self.previous)
        self.github_prior_formats = {}
        if review_only:
            return
        if self.window_start and source['parser'] == 'github_releases':
            for prior in self.previous:
                key = prior['item_key']
                if ':' in key:
                    release, _, unit = key.partition(':')
                    self.github_prior_formats.setdefault(release, set()).add(
                        'html' if unit.startswith('html:') else 'markdown')
        try:
            if source['source_id'] == 'edge-policies':
                for cached in self.progress['responses'].values():
                    if not isinstance(cached.get('observed_at'), str):
                        raise ValueError('Edge response cache has no observation time. Start a fresh collection.')
                    instant(cached['observed_at'])
            parser = source['parser']
            if source['source_id'] == 'whale-release-history':
                self.collect_whale()
            elif source['source_id'] == 'chrome-enterprise':
                self.collect_enterprise()
            elif source['source_id'] == 'firefox-ios':
                collect_firefox_ios(self)
            elif source['source_id'] == 'safari-technology-preview':
                collect_safari_preview(self)
            elif source['source_id'] == 'chrome-blog':
                self.collect_google_blog()
            elif parser == 'chromestatus':
                self.collect_chromestatus()
            elif parser == 'github_releases':
                self.collect_github()
            elif parser == 'github_markdown':
                self.collect_markdown()
            elif parser == 'apple_documentation':
                self.collect_apple()
            else:
                self.collect_html()
        except Exception as error:
            self.problem(source['url'], type(error).__name__ + ': ' + str(error))
        assert self.state['discovered'] == sum(self.state[k] for k in ('processed', 'duplicate', 'unparsed'))
        if self.state['pagination_exhausted'] and not self.state['errors'] and not self.state['unparsed'] and not self.state['pending'] and not any(r['record_status'] == 'unparsed' for k, r in self.records.items() if k in self.seen):
            self.state['status'] = 'complete'
            self.state['last_successful_cutoff'] = cutoff
        candidate = sorted(self.records.values(), key=lambda r: r['source_item_id'])
        validate_dataset({'source_item': candidate}, {source['source_id']})
        if self.write_records:
            if self.sharded:
                write_edge_shards(self.repository, candidate)
            else:
                atomic_json(self.destination, candidate)
        self.state['pending'] = list(dict.fromkeys(self.state['pending'] + [e['url'] for e in self.state['errors']]))
        self.state['stored_records'] = len(candidate)
        temporal = {'in_period': 0, 'before_period': 0, 'after_cutoff': 0, 'date_unknown': 0}
        for ident in self.seen:
            record = self.records.get(ident)
            if record is None:
                temporal['date_unknown'] += 1
                continue
            status = record.get('temporal_scope', {}).get('status', 'unknown')
            temporal['date_unknown' if status == 'unknown' else status] += 1
        self.state['temporal_coverage'] = temporal
        self.state['temporal_basis'] = 'Item publication date; ChromeStatus also uses its item updated timestamp. Unknown dates do not establish an in-period change.'
        if source['source_id'] == 'edge-policies':
            # Keep the current observation set separate from retained historical rows.
            self.state['observed_ids'] = sorted(self.seen)
            self.state['documents_seen'] = self.edge_documents
            self.state['visible_content'] = self.edge_content
        atomic_json(state_path, self.state)
        return copy.deepcopy(self.state)

    def problem(self, url, error):
        self.state['errors'].append({'url': url, 'reason': error})
        if re.search(r'HTTP Error|HTTP status|retry.after|timeout|time budget|limit reached|publisher refused', error, re.I):
            self.enrichment_blocked = True

    def write_progress(self):
        if self.checkpoint_context:
            self.progress['context'] = self.checkpoint_context
            checkpoint = dict(self.progress, checkpoint_sha256=digest(canonical(self.progress)))
        else:
            checkpoint = self.progress
        atomic_json(self.progress_path, checkpoint)

    def check_time(self):
        if self.deadline is not None and monotonic() >= self.deadline:
            raise TimeoutError('Source attempt time budget reached')

    def get_page(self, url):
        """Verify a cached mutable prefix before extending it with a new page."""
        if self.resume and self.checkpoint_context:
            if url in self.progress['responses']:
                self.replayed_pages.append(url)
            else:
                for page in self.replayed_pages:
                    self.get(page, refresh=True)
                self.replayed_pages.clear()
        return self.get(url)

    def get(self, url, refresh=False, *, direct=False):
        self.check_time()
        if url in self.cache and not refresh:
            return self.cache[url]
        cached = self.progress['responses'].get(url)
        if cached and not refresh:
            raw = read_body(self.private_dir, cached['sha256'])
            response = Response(cached['url'], raw, 200, cached['headers'], cached.get('observed_at'))
            self.cache[url] = response
            return response
        if self.fact_review is not None and self.fact_review.wait:
            raise ValueError('Publisher requested retry after ' + self.fact_review.wait)
        if self.source['source_id'] == 'safari-technology-preview':
            options = {'direct': True} if direct and hasattr(self.transport, 'get_once') else {}
            response = safari_request(self, url, before_send=self.check_time, **options)
        elif direct and hasattr(self.transport, 'get_once'):
            response = self.transport.get_once(url, self.check_time, direct=True)
        else:
            response = self.transport(url)
        if response.status != 200:
            if direct:
                raise HTTPError(url, response.status, 'Publisher refused reinspection', response.headers, None)
            raise ValueError('Unexpected HTTP status %s' % response.status)
        if not response.body:
            raise ValueError('Empty response')
        if self.checkpoint_context and self.resume and cached and refresh:
            prior_link = cached['headers'].get('link', cached['headers'].get('Link'))
            next_link = response.headers.get('link', response.headers.get('Link'))
            if (digest(response.body), response.url, next_link) != (cached['sha256'], cached['url'], prior_link):
                raise ValueError('Mutable enumeration changed on resume; start a fresh run')
            response.observed_at = cached.get('observed_at')
        self.cache_body(response.body)
        self.cache[url] = response
        # Direct urllib responses retain HTTPMessage for proof checks. Cache
        # the serializable header view used by ordinary response replay.
        headers = {key.lower(): value for key, value in response.headers.items()}
        self.progress['responses'][url] = {'url': response.url, 'sha256': digest(response.body), 'headers': headers}
        shared = shared_run(self.private_dir) is not None
        if shared:
            self.progress['responses'][url].update(status=response.status, length=len(response.body))
        if shared or self.checkpoint_context or self.source['source_id'] == 'edge-policies':
            response.observed_at = response.observed_at or datetime.now(timezone.utc).isoformat()
            self.progress['responses'][url]['observed_at'] = response.observed_at
        self.write_progress()
        self.check_time()
        return response

    def cache_body(self, body, *, verify=False):
        # Existing responses are now verified for every caller.
        return store_body(self.private_dir, body)

    def budget(self, url, kind):
        self.check_time()
        cached = url in self.progress['responses'] if kind == 'pages' else url in self.progress['documents']
        if kind == 'documents' and self.rolling_weekly:
            cached = cached or url in self.progress.get('weekly_date_documents', [])
        if cached:
            return True
        field = 'new_' + kind
        if getattr(self, field) >= self.source['discovery']['max_' + kind]:
            self.problem(url, ('Page' if kind == 'pages' else 'Document') + ' limit reached')
            self.state['pending'] = [url]
            return False
        setattr(self, field, getattr(self, field) + 1)
        return True

    def document_done(self, url):
        if url not in self.progress['documents']:
            self.progress['documents'].append(url)
            self.write_progress()

    def allowed_date(self, date, current=False):
        return self.allowed_publication(date, current)

    def publication_status(self, value):
        start = self.window_start or self.since + 'T00:00:00+09:00'
        return window_status(start, self.cutoff, value)

    def possible_index_date(self, value):
        # A printed date near a boundary can resolve to an offset timestamp on the detail.
        if self.window_start and value and len(value) == 10:
            day = datetime.strptime(value, '%Y-%m-%d').date()
            start = instant(self.window_start).astimezone(SEOUL).date()
            end = instant(self.cutoff).astimezone(SEOUL).date()
            return start - timedelta(days=1) <= day <= end + timedelta(days=1)
        return self.allowed_publication(value)

    def revision_in_scope(self, url, publication, modified):
        # A release published after cutoff could not have existed in the window.
        if self.publication_status(publication) == 'after_cutoff':
            self.window_exclusions[url] = 'after_cutoff'
            if self.fact_review:
                self.fact_review.after_cutoff(url)
            return False
        if modified and self.publication_status(modified) == 'after_cutoff':
            self.window_exclusions[url] = 'after_cutoff'
            if self.fact_review:
                self.fact_review.after_cutoff(url)
            self.problem(url, 'Only a revision after cutoff is available')
            return False
        eligible = self.allowed_publication(modified or publication) or self.publication_status(publication) == 'in_period'
        if not eligible:
            self.window_exclusions.setdefault(url, 'before_period')
        return eligible

    def allowed_publication(self, value, current=False):
        status = self.publication_status(value)
        return status != 'after_cutoff' and (current or status != 'before_period')

    def record_passage_window(self, url, status, text, anchors):
        """Record a publisher-verified unit from a shared evidence URL, including excluded units."""
        if self.window_start and not self.write_records:
            self.passage_windows.setdefault(url, []).append([status, text, anchors])
            self.unit_windows.setdefault(url, set()).add(status)
            for anchor in anchors:
                self.unit_windows.setdefault(url + '#' + quote(anchor, safe=''), set()).add(status)

    def emit(self, url, response, unit, date=None, revision=None, title=None, channel=None, platform=None, version=None, date_evidence=None, modified=None, window_anchors=None, reviewed_document=False):
        self.check_time()
        observed_at = self.observed_at
        if self.checkpoint_context or self.source['source_id'] == 'edge-policies':
            observed_at = response.observed_at or observed_at
        key = unit['key']
        if self.github_prior_formats and ':' in key:
            release, _, location = key.partition(':')
            prior_formats = self.github_prior_formats.get(release)
            layout = 'html' if location.startswith('html:') else 'markdown'
            if prior_formats and prior_formats != {layout}:
                self.problem(url, 'Release evidence layout changed; verify the existing item identities')
                return
        ident = identity('src', [self.source['source_id'], url, key])
        fingerprint = digest(canonical([self.source['source_id'], url, key, unit,
                                        digest(response.body), date, revision, title, channel, platform, version]))
        if ident in self.seen and self.seen[ident] != fingerprint:
            raise ValueError('Source identity collision between distinct observations: ' + ident)
        self.state['discovered'] += 1
        if ident in self.seen:
            self.state['duplicate'] += 1
            return
        self.seen[ident] = fingerprint
        if self.fact_review is not None:
            self.fact_review.observe(url, response, unit, title, dates=(date_evidence or date, modified))
        parsed = unit['parsed']
        self.state['processed' if parsed else 'unparsed'] += 1
        content_hash = digest(response.body)
        text = minimal(unit['text'], None) if parsed else ''
        if not self.write_records and len(text) > EXCERPT_LIMIT:
            self.classification_text[ident] = text
        evidence = {'url': url, 'section': minimal(unit['section']) or None,
                    'source_revision': revision, 'content_sha256': content_hash,
                    'observed_at': observed_at, 'excerpt': text[:EXCERPT_LIMIT]}
        source_channels = self.source['channels']
        source_platforms = self.source['platforms']
        record = {'schema_version': 2, 'source_item_id': ident, 'source_id': self.source['source_id'],
                  'browser': self.source['browser'], 'item_key': key,
                  'item_type': item_type(unit['section'] + ' ' + unit['text']) if parsed else 'unknown',
                  'title': minimal(title or unit['text'], 160) or None,
                  'summary': evidence['excerpt'] or None,
                  'channel': channel or (source_channels[0] if len(source_channels) == 1 else 'unknown'),
                  'platform': platform or (source_platforms if len(source_platforms) == 1 else ['unknown']),
                  'version': version, 'published_at': date, 'observed_at': observed_at,
                  'evidence': evidence, 'record_status': 'parsed' if parsed else 'unparsed',
                  'origin': self.origin, 'lifecycle': 'unknown', 'revisions': [],
                  'experiment_kind': None, 'source_location': url + '#' + key, 'source_symbol': None}
        record['temporal_scope'] = dated_scope(self.since, self.cutoff, date_evidence or date, 'publication')
        if modified and not (self.publication_status(modified) == 'before_period'
                             and self.publication_status(date_evidence or date) == 'in_period'):
            record['temporal_scope'] = dated_scope(self.since, self.cutoff, modified, 'item_change')
        if self.source['source_id'] == 'chrome-platform-status' and revision:
            # This API timestamp belongs to one feature, not its enclosing page.
            value = chromestatus_date(revision)
            if not (self.publication_status(value) == 'before_period' and self.publication_status(date_evidence) == 'in_period'):
                record['temporal_scope'] = dated_scope(self.since, self.cutoff, value, 'item_change',
                    'Official per-feature update; a timestamp without timezone supplies its printed calendar day only.')
        if parsed and not self.write_records:
            status = self.publication_status(record['temporal_scope']['evidence_date'])
            self.unit_windows.setdefault(url, set()).add(status)
            if window_anchors is not None:
                passage = ' '.join(filter(None, (title, unit['text'])))
                self.record_passage_window(url, status, passage, window_anchors)
        # Hash the full item, not its truncated public excerpt or sibling document bytes.
        if reviewed_document:
            # This observation identifies verified publisher bytes without claiming
            # a parsed product passage, release date or DOM location.
            record.update(item_type='unknown', source_location=url, source_symbol=None)
        elif parsed:
            record['item_content_sha256'] = digest(canonical([unit['section'], unit['text']]))
        old = self.records.get(ident)
        if old:
            if (old['item_key'], old['source_id'], old['evidence']['url']) != (key, self.source['source_id'], url):
                raise ValueError('Source ID hash collision')
            # A temporarily unresolved parser never erases valid facts.
            if not parsed and old['record_status'] == 'parsed':
                return
            comparison = ['title', 'summary', 'published_at', 'record_status', 'channel', 'platform', 'version', 'item_type', 'item_content_sha256']
            same_item = all(old.get(k) == record.get(k) for k in comparison)
            if not self.write_records and parsed and same_item:
                # The daily classifier needs item changes, not a sibling edit or a new page hash.
                self.state['processed'] -= 1
                self.state['duplicate'] += 1
                if (ident, old['revisions'][-1]['revision_id']) in self.pending_selections:
                    # One selected feature did not settle this whole observation.
                    # Use the original revision with this run's verified scope.
                    self.parsed_ids.add(ident)
                    self.records[ident] = dict(old, temporal_scope=record['temporal_scope'])
                return
            if (same_item and
                    old['evidence']['content_sha256'] == content_hash and old['evidence']['source_revision'] == revision):
                if parsed:
                    self.parsed_ids.add(ident)
                self.state['processed' if parsed else 'unparsed'] -= 1
                self.state['duplicate'] += 1
                from pipeline.temporal import scope_semantics
                if scope_semantics(old.get('temporal_scope')) != scope_semantics(record['temporal_scope']):
                    old['temporal_scope'] = record['temporal_scope']
                return
            record['revisions'] = copy.deepcopy(old['revisions'])
            record['origin'] = old['origin']
            # Older revisions did not freeze product metadata. Preserve the last
            # complete head before changing it; never edit existing snapshots.
            if any(k not in old['revisions'][-1] for k in ('channel', 'platform', 'version', 'item_type', 'record_status', 'lifecycle')):
                prior = copy.deepcopy(old['revisions'][-1])
                for field in ('channel', 'platform', 'version', 'item_type', 'record_status', 'lifecycle', 'item_content_sha256'):
                    if field in old:
                        prior[field] = copy.deepcopy(old[field])
                prior['restores_revision_id'] = prior['revision_id']
                prior['revision_id'] = identity('sr', [ident, 'complete-head', prior])
                record['revisions'].append(prior)
        snapshot = {k: copy.deepcopy(record[k]) for k in ('title', 'summary', 'evidence', 'published_at', 'observed_at',
                    'channel', 'platform', 'version', 'item_type', 'record_status', 'lifecycle',
                    'item_content_sha256') if k in record}
        revision_facts = {k: v for k, v in snapshot.items() if k != 'observed_at'}
        revision_facts['evidence'] = {k: v for k, v in evidence.items() if k != 'observed_at'}
        revision_id = identity('sr', [ident, revision_facts])
        if any(r['revision_id'] == revision_id for r in record['revisions']):
            # A->B->A is another occurrence of the same upstream content.
            revision_id = identity('sr', [ident, revision_facts, record['revisions'][-1]['revision_id']])
        snapshot.update(revision_id=revision_id, content_sha256=content_hash, source_revision=revision)
        record['revisions'].append(snapshot)
        validate_record('source_item', record)
        if old:
            validate_transition('source_item', old, record)
        self.records[ident] = record
        if parsed:
            self.parsed_ids.add(ident)

    def unresolved(self, url, response, key='document', section='document'):
        self.emit(url, response, {'key': key, 'section': section, 'text': '', 'parsed': False})

    def persist_checkpoint(self, pending):
        self.state['pending'] = list(pending)
        # Raw responses and document progress are durable after each document.
        # Replay reconstructs recent records after an interruption. Each record
        # is validated on emit; whole-source validation runs once at completion.
        self.checkpoint_count += 1
        if self.write_records and not self.sharded and self.checkpoint_count % 50 == 0:
            atomic_json(self.destination, sorted(self.records.values(), key=lambda r: r['source_item_id']))
        atomic_json(self.state_path, self.state)

    def exclude_document(self, url, *dates):
        self.state['excluded_by_date'].append(url)
        future = any(self.publication_status(d) == 'after_cutoff' for d in dates if d)
        if future:
            self.window_exclusions[url] = 'after_cutoff'
            if self.fact_review:
                self.fact_review.after_cutoff(url)
        else:
            self.window_exclusions.setdefault(url, 'before_period')

    def rolling_revision_after_cutoff(self, root, url):
        if self.window_start:
            modified = modification(root, page_metadata_only=True)
            if self.publication_status(modified) == 'after_cutoff':
                self.problem(url, 'Only a rolling document revision after cutoff is available')
                self.exclude_document(url, modified)
                return True
        return False

    def document(self, url, response=None, current=False, publication_date=None, modified=None, *, publication_verified=False):
        response = response or self.get(url)
        text = response.text()
        root = Tree(text).root
        canonical_url = urldefrag(response.url)[0]
        if self.rolling_weekly and self.source['source_id'] in VIVALDI_MOBILE_ARCHIVES and canonical_url != url:
            raise ValueError('Weekly mobile Vivaldi document redirected to a different URL')
        if '<html' in text.lower() and '</html>' not in text.lower():
            self.problem(url, 'Truncated HTML document')
        # Rolling release/policy pages contain independently dated sections.
        # A page's metadata or first <time> cannot date all of them.
        multi = self.source['source_id'].startswith('edge-') or self.source['source_id'] == 'chrome-enterprise' or '/changelog-for-' in url
        if multi and self.rolling_revision_after_cutoff(root, url):
            return root
        reviewed = self.reviewed_attributions.get(digest(response.body), []) if self.source['source_id'] == 'chrome-releases' else ()
        diagnostics = [] if self.source['source_id'] == 'chrome-releases' else None
        body = boundary(root, self.source['source_id'], reviewed, document_url=canonical_url,
                        chrome_reviews=self.chrome_reviews, review_diagnostics=diagnostics)
        if diagnostics is not None:
            for entry in diagnostics:
                entry['response_sha256'] = digest(response.body)
                entry['parser_sha256'] = self.chrome_reviews.parser if self.chrome_reviews else parser_sha256()
            self.state.setdefault('chrome_reviews', []).extend(diagnostics)
        publication = None if multi else publication_date
        if not multi and not publication_verified and (not publication or len(publication) == 10):
            page_date = published(root, self.source['source_id'], product_body=body if self.window_start else None)
            if not publication or (page_date and len(page_date) > 10):
                publication = page_date
        if not multi and self.window_start and not publication_verified:
            page_modified = modification(root, body)
            modified = reconcile_modification((modified, page_modified), 'index and document modification dates')
        if modified:
            eligible = self.revision_in_scope(url, publication, modified)
        else:
            eligible = self.allowed_publication(publication, current)
        if not eligible:
            self.exclude_document(url, publication, modified)
            if canonical_url != url:
                self.exclude_document(canonical_url, publication, modified)
            return root
        if body is None:
            self.unresolved(url, response)
            self.problem(url, 'Recognized product content boundary missing')
            return root
        edge_policy = self.source['source_id'] == 'edge-policies'
        if edge_policy and not re.fullmatch(self.source['discovery']['include_url_pattern'], canonical_url):
            raise ValueError('Unexpected final Edge policy URL')
        edge_stable = self.source['source_id'] in ('edge-stable', 'edge-stable-archive')
        units = blocks(body, visible_sections=edge_policy or edge_stable,
                       window_anchors=self.window_start and not self.write_records)
        if not units:
            self.unresolved(url, response)
            self.problem(url, 'No source units in product content')
        document_title = ' '.join(n.text() for n in root.walk() if n.tag == 'title')
        snapshot_build = None
        if (self.source['source_id'] in ('vivaldi-desktop', 'vivaldi-ios')
                or self.rolling_weekly and self.source['source_id'] == 'vivaldi-android'):
            release = VIVALDI_SNAPSHOT.search(document_title)
            if release and self.source['source_id'] == 'vivaldi-' + release[1].lower():
                snapshot_build = release[2]
        timestamp = publication if publication and len(publication) > 10 else None
        publication_day = date_value(timestamp) if timestamp else publication
        for unit in units:
            version, channel = None, None
            if edge_stable:
                version, channel = edge_release_metadata(unit.get('visible_headings', []))
            elif snapshot_build:
                version, channel = snapshot_build, 'snapshot'
            if version is None:
                version_match = DOCUMENT_VERSION.search(unit['section'] + ' ' + document_title)
                version = version_match[1] if version_match else None
            section_day = None if timestamp or publication_verified else unit.get('date') or date_value(unit['section'])
            self.emit(canonical_url, response, unit, date=section_day or publication_day, date_evidence=timestamp,
                      version=version, channel=channel, modified=modified, window_anchors=unit.pop('window_anchors', None))
            if edge_policy and unit['parsed']:
                # Use visible source text for comparison. Preserve the public location key and row hash.
                headings = unit['visible_headings']
                visible_version = DOCUMENT_VERSION.search(' '.join([*headings, document_title]))
                ident = identity('src', [self.source['source_id'], canonical_url, unit['key']])
                self.edge_content[ident] = digest(canonical([headings, unit['text'], unit.get('date'),
                                                            visible_version[1] if visible_version else None]))
        if len(self.unit_windows.get(canonical_url, ())) <= 1:
            self.passage_windows.pop(canonical_url, None)
        if edge_policy and units and all(unit['parsed'] for unit in units):
            content_hash = digest(response.body)
            if self.edge_documents.setdefault(canonical_url, content_hash) != content_hash:
                raise ValueError('Inconsistent responses for one Edge policy URL')
        return root

    def index_link(self, node):
        if self.source['source_id'] == 'safari-security':
            return any(a.tag == 'tr' for a in node.ancestors())
        if self.source['browser'] in {'opera', 'vivaldi'}:
            return any(a.tag in {'h2', 'h3'} for a in node.ancestors())
        return True

    def index_date(self, node, url):
        if self.source['source_id'] == 'chrome-releases' and self.window_start:
            header = chrome_post_header(node)
            if header:
                return published(header, 'chrome-releases')
        if self.source['source_id'] == 'safari-security':
            row = next((a for a in node.ancestors() if a.tag == 'tr'), None)
            return date_value(row.text()) if row else None
        if self.source['source_id'] == 'firefox-releases':
            version = re.search(r'/firefox/([^/]+)/releasenotes/', url)
            if version:
                return self.release_dates.get(version[1].removesuffix('esr'))
        for ancestor in node.ancestors():
            if ancestor.tag == 'article' or ancestor.has_class('ipsDataItem') or ancestor.has_class('blogcard'):
                for child in ancestor.walk():
                    if child.attrs.get('itemprop') == 'dateModified':
                        continue
                    if child.tag == 'time' or child.has_class('date'):
                        date = publication_value(child.attrs.get('datetime')) or publication_value(child.text())
                        if date:
                            return date
                break
        return None

    def weekly_index_dates(self, node, url):
        """Resolve a missing card date from its own cached official article."""
        card = next((parent for parent in node.ancestors()
                     if parent.tag == 'article' or parent.has_class('blogcard')), None)
        changed = modification(card) if card is not None else None
        value = self.index_date(node, url)
        if value:
            return value, changed
        if not self.budget(url, 'documents'):
            raise ValueError('Weekly listing date could not be checked within the document budget')
        response = self.get(url)
        if self.source['source_id'] in VIVALDI_MOBILE_ARCHIVES and response.url != url:
            raise ValueError('Weekly mobile Vivaldi date document redirected to a different URL')
        text = response.text()
        if '<html' in text.lower() and '</html>' not in text.lower():
            raise ValueError('Truncated weekly listing date document: ' + url)
        root = Tree(text).root
        body = boundary(root, self.source['source_id'])
        value = published(root, self.source['source_id'], product_body=body) if body is not None else None
        if not value:
            self.problem(url, 'Weekly listing publication date is unknown')
            raise ValueError('Weekly listing publication date is unknown: ' + url)
        changed = reconcile_modification((changed, modification(root, body)),
                                         'weekly index and document modification dates')
        checked = self.progress.setdefault('weekly_date_documents', [])
        if url not in checked:
            checked.append(url)
            self.write_progress()
        return value, changed

    def weekly_before_start(self, value):
        if len(value) == 10:
            # Date-only index entries can resolve to an offset timestamp on
            # the article. Keep the same one-day guard as possible_index_date.
            return datetime.strptime(value, '%Y-%m-%d').date() < (
                instant(self.window_start).astimezone(SEOUL).date() - timedelta(days=1))
        return instant(value) < instant(self.window_start)

    def before_since(self, value):
        # Backfill lower bound, with the same one-day guard for printed
        # dates as weekly_before_start. The bound day itself stays in scope.
        if len(value) == 10:
            return datetime.strptime(value, '%Y-%m-%d').date() < (
                datetime.strptime(self.since[:10], '%Y-%m-%d').date() - timedelta(days=1))
        return instant(value) < instant(self.since[:10] + 'T00:00:00+09:00')

    @staticmethod
    def weekly_date_increases(previous, value):
        if len(previous) > 10 and len(value) > 10:
            return instant(value) > instant(previous)
        # A publisher's printed date has day precision. Do not invent a time
        # for equal-day cards; mixed precision retains that publisher day.
        return value[:10] > previous[:10]

    def collect_html(self):
        source = self.source
        if source['parser'] == 'html_document':
            self.state['documents'] += 1
            try:
                self.document(source['url'], current=True)
                self.state['pagination_exhausted'] = True
            except Exception as error:
                self.problem(source['url'], str(error))
            return
        pattern = re.compile(source['discovery']['include_url_pattern'])
        self.release_dates = {}
        if source['source_id'] == 'firefox-releases':
            for name in ('major', 'stability'):
                history = self.get_page('https://product-details.mozilla.org/1.0/firefox_history_' + name + '_releases.json')
                self.release_dates.update(json_body(history))
        chrome_releases_since = self.since if source['source_id'] == 'chrome-releases' else None
        mobile_rolling = self.rolling_weekly and source['source_id'] in VIVALDI_MOBILE_ARCHIVES
        archive_url = source['url']
        if mobile_rolling:
            # The Android registry historically points at major releases.
            # In the fixed rolling window the parent index enumerates both
            # registered channels. Keep the registry and old runs pinned;
            # this adapter change requires a fresh run, not an old checkpoint.
            if source['source_id'] == 'vivaldi-android' and archive_url == VIVALDI_MOBILE_ARCHIVES['vivaldi-android'] + 'releases/':
                archive_url = VIVALDI_MOBILE_ARCHIVES['vivaldi-android']
            # Both platforms also publish shared articles at /blog/<slug>/.
            # Do not follow the other platform's dedicated article paths.
            pattern = mobile_article_pattern(source['source_id'], pattern)
        pending_pages, visited_pages, documents, document_set = [archive_url], set(), [], set()
        primary_documents = set()
        enumeration_valid = True
        rolling = mobile_rolling or (self.rolling_weekly and source['source_id'] in {
            'vivaldi-desktop', 'opera-desktop', 'opera-mobile', 'opera-news'})
        previous_date, ordered_urls, boundary_page = None, set(), None
        # Opera archive pages past the list end return HTTP 200 with no
        # registered links, so a manual backfill that follows next links
        # to the end always fails on the empty tail. Reuse the weekly
        # termination evidence instead: descending card dates, a boundary
        # page, then one whole confirmation page before the lower bound.
        # Without that evidence the empty page still fails as before.
        archive_boundary = (self.collection_mode == 'manual' and not rolling
                            and source['source_id'] in {'opera-desktop', 'opera-mobile', 'opera-news'}
                            and source['discovery']['pagination'] == 'next_link')
        archive_previous_date, archive_boundary_page, archive_boundary_disabled = None, None, False
        archive_expected_page, archive_ordered_urls = source['url'], set()
        if rolling:
            if not self.window_start:
                raise ValueError('Rolling weekly archive requires its fixed window start')
            self.state['weekly_discovery'] = dict(
                version=1, basis='latest_published_list_and_direct_evidence',
                start=self.window_start, cutoff=self.cutoff, pages=[])
        while pending_pages:
            if not self.budget(pending_pages[0], 'pages'):
                break
            url = pending_pages.pop(0)
            if url in visited_pages:
                self.problem(url, 'Pagination loop')
                continue
            visited_pages.add(url)
            try:
                response = self.get_page(url)
                self.state['pages'] += 1
                index_text = response.text()
                root = Tree(index_text).root
                if '<html' in index_text.lower() and '</html>' not in index_text.lower():
                    self.unresolved(url, response, key='index-truncated')
                    self.problem(url, 'Truncated HTML index')
                    enumeration_valid = False
                stop_at_boundary = False
                weekly_dates = {}
                if rolling:
                    if response.url != url:
                        raise ValueError('Weekly archive redirected to a different page')
                    cards = (mobile_archive_cards(root, response.url, pattern) if mobile_rolling
                             else rolling_archive_cards(root, response.url, source['source_id'], pattern))
                    following = rolling_archive_next(root, response.url, archive_url)
                    ordered_dates = []
                    for doc, node, ordered in cards:
                        date, changed = self.weekly_index_dates(node, doc)
                        weekly_dates[doc] = date, changed
                        if ordered:
                            if doc in ordered_urls:
                                raise ValueError('Repeated article in weekly latest-post pagination: ' + doc)
                            if previous_date and self.weekly_date_increases(previous_date, date):
                                raise ValueError('Weekly latest-post dates are not descending: ' + doc)
                            previous_date = date
                            ordered_urls.add(doc)
                            ordered_dates.append(date)
                    all_before = all(self.weekly_before_start(date) for date in ordered_dates)
                    # Check a whole additional page beyond the first boundary.
                    # One old card, or one all-old first page, is insufficient.
                    stop_at_boundary = boundary_page is not None and all_before
                    proof = self.state['weekly_discovery']
                    proof['pages'].append(dict(url=url, sha256=digest(response.body),
                                               first_date=ordered_dates[0], last_date=ordered_dates[-1],
                                               ordered_count=len(ordered_dates),
                                               sticky_count=len(cards) - len(ordered_dates)))
                    if stop_at_boundary:
                        proof.update(termination='confirmed_before_window', boundary_page=boundary_page,
                                     confirmation_page=url, older_pages=following)
                    elif not following:
                        proof.update(termination='publisher_pagination_end')
                    if boundary_page is None and self.weekly_before_start(ordered_dates[-1]):
                        boundary_page = url
                    found = [(doc, node) for doc, node, _ in cards]
                else:
                    found = [(u, n) for u, text, n in links(root, response.url) if pattern.search(u) and u != source['url'] and self.index_link(n)]
                    if archive_boundary and not archive_boundary_disabled:
                        try:
                            cards = rolling_archive_cards(root, response.url, source['source_id'], pattern)
                        except ValueError:
                            # Unrecognized markup gives no boundary evidence.
                            # Keep legacy pagination; an empty tail page
                            # reached without evidence still fails below.
                            cards = None
                            archive_boundary_disabled = True
                        if cards:
                            ordered_cards = [(doc, node) for doc, node, ordered in cards if ordered]
                            urls = {doc for doc, _ in ordered_cards}
                            try:
                                if response.url != url or url != archive_expected_page:
                                    raise ValueError('Opera backfill archive page did not advance as expected')
                                following = rolling_archive_next(root, response.url, source['url'])
                                if len(urls) != len(ordered_cards) or urls & archive_ordered_urls:
                                    raise ValueError('Repeated article in Opera backfill archive')
                                archive_expected_page = following[0] if following else None
                            except ValueError as error:
                                self.problem(url, str(error))
                                enumeration_valid = False
                                archive_boundary_disabled = True
                            archive_ordered_urls.update(urls)
                            dates = [self.index_date(node, doc) for doc, node in ordered_cards]
                            chain = [archive_previous_date] + dates if archive_previous_date else dates
                            if not dates or any(not date for date in dates) or any(
                                    self.weekly_date_increases(chain[i], chain[i + 1])
                                    for i in range(len(chain) - 1)):
                                archive_boundary_disabled = True
                            if not archive_boundary_disabled:
                                archive_previous_date = dates[-1]
                                if archive_boundary_page is not None and all(
                                        self.before_since(date) for date in dates):
                                    stop_at_boundary = True
                                    self.state['archive_boundary'] = dict(
                                        termination='confirmed_before_since',
                                        boundary_page=archive_boundary_page,
                                        confirmation_page=url)
                                elif archive_boundary_page is None and self.before_since(dates[-1]):
                                    archive_boundary_page = url
                if source['source_id'] == 'whale-notices':
                    found = [(urlparse(u)._replace(query='').geturl(), n) for u, n in found]
                if not found:
                    self.unresolved(url, response, key='index')
                    self.problem(url, 'No registered document links in index')
                    enumeration_valid = False
                for doc, node in found:
                    # Exclude only an explicit non-target index row. Do not
                    # exclude the URL globally: another in-scope row may link it.
                    if source['source_id'] == 'safari-security':
                        excluded = apple_security_out_of_scope_row(node)
                        if excluded:
                            self.state.setdefault('scope_excluded_rows', []).append(dict(
                                excluded, url=doc, index_url=response.url,
                                index_sha256=digest(response.body)))
                            continue
                    date = weekly_dates[doc][0] if rolling else self.index_date(node, doc)
                    article = next((a for a in node.ancestors() if a.tag == 'article'), None)
                    metadata = chrome_post_header(node) if source['source_id'] == 'chrome-releases' else article
                    changed = weekly_dates[doc][1] if rolling else modification(metadata) if metadata and self.window_start else None
                    year = re.search(r'/mfsa(\d{4})-', doc) if source['source_id'] == 'firefox-security' else None
                    if changed and self.publication_status(changed) == 'after_cutoff':
                        self.revision_in_scope(doc, date, changed)
                        continue
                    relevant = self.possible_index_date(changed or date) or (date and self.possible_index_date(date))
                    if not relevant or (year and not changed and not date and int(year[1]) < int(self.since[:4])):
                        self.exclude_document(doc, date, changed)
                        continue
                    if doc not in document_set:
                        document_set.add(doc)
                        documents.append((doc, response, date, changed))
                    primary_documents.add(doc)
                if source['discovery']['pagination'] == 'next_link':
                    next_pages = [] if stop_at_boundary else following if rolling else next_links(root, url, chrome_releases_since, self.window_start)
                    for next_url in next_pages:
                        if urlparse(next_url).netloc != urlparse(source['url']).netloc:
                            self.problem(next_url, 'Unexpected pagination host')
                        elif next_url in visited_pages:
                            self.problem(next_url, 'Pagination loop')
                        elif next_url not in pending_pages:
                            pending_pages.append(next_url)
                # Do not infer completion from an SPA load-more button.
                if any(n.tag == 'button' and re.search(r'load more|show more|더 보기', n.text(), re.I) for n in root.walk()):
                    self.problem(url, 'Dynamic pagination requires another adapter')
            except Exception as error:
                enumeration_valid = False
                self.problem(url, str(error))
            self.persist_checkpoint(pending_pages + [d[0] for d in documents])
        self.state['pagination_exhausted'] = not pending_pages and enumeration_valid
        done = set()
        while documents:
            if not self.budget(documents[0][0], 'documents'):
                break
            url, discovery_response, discovery_date, changed = documents.pop(0)
            if url in done:
                continue
            done.add(url)
            self.state['documents'] += 1
            try:
                root = self.document(url, publication_date=discovery_date, modified=changed)
                self.document_done(url)
                if (source['discovery']['follow_related_documents'] and url not in self.state['excluded_by_date']
                        and source['source_id'] != 'safari-security' and (not rolling or url in primary_documents)):
                    body = boundary(root, source['source_id'])
                    if body:
                        for related, _, _ in links(body, url):
                            if (pattern.search(related) and related not in document_set and related != source['url']
                                    and not (mobile_rolling and related in VIVALDI_MOBILE_CATEGORY_URLS)):
                                document_set.add(related)
                                documents.append((related, self.cache[url], None, None))
            except Exception as error:
                replacement = self.verified_document_replacement(url, error)
                if replacement:
                    if replacement not in done:
                        self.document(replacement, publication_date='2026-03-23')
                        self.document_done(replacement)
                        done.add(replacement)
                else:
                    self.problem(url, str(error))
                    self.unresolved(url, discovery_response, key='discovered-document')
            self.persist_checkpoint(pending_pages + [d[0] for d in documents])
        self.state['pending'] = pending_pages + [d[0] for d in documents]

    def verified_document_replacement(self, url, error):
        """One reviewed upstream typo, verified again against both official pages."""
        broken = 'https://blogs.opera.com/desktop/2026/03/opera-130-0-5823-0-developer-update/'
        replacement = 'https://blogs.opera.com/desktop/2026/03/opera-130-0-5846-0-developer-update/'
        if self.source['source_id'] != 'opera-desktop' or url != broken or not isinstance(error, HTTPError) or error.code != 404:
            return None
        evidence_url = 'https://blogs.opera.com/desktop/changelog-for-130/'
        try:
            evidence = self.get(evidence_url)
            heading = next((n for n in Tree(evidence.text()).root.walk() if n.tag == 'h4'
                            and re.fullmatch(r'130\.0\.5846\.0\s*[–—-]\s*2026-03-23\s*blog post', n.text().strip())
                            and any(u == broken for u, _, _ in links(n, evidence_url))), None)
            if heading is None:
                return None
            response = self.get(replacement)
            root = Tree(response.text()).root
            title = ' '.join(n.text() for n in root.walk() if n.tag == 'title')
            if '130.0.5846.0' not in title or date_value(published(root, self.source['source_id'])) != '2026-03-23':
                return None
            self.state.setdefault('corrected_links', []).append(dict(original_url=url, original_error=str(error),
                evidence_url=evidence_url, evidence_sha256=digest(evidence.body), heading=heading.text(),
                replacement_url=replacement, replacement_sha256=digest(response.body)))
            return replacement
        except Exception:
            return None

    def collect_google_blog(self):
        # The current official index renders uni-latest-news-feed. Its public
        # API provides an explicit total and next_page, including tagged posts
        # outside the old /products/chrome/ URL shape.
        # The index and offset feed are mutable. Start each attempt with fresh
        # enumeration inputs, even when total_count has not changed. Immutable
        # article evidence may still be replayed from the content cache.
        index = self.get(self.source['url'], refresh=True)
        feed = next((n for n in Tree(index.text()).root.walk() if n.tag == 'uni-latest-news-feed'), None)
        if feed is None:
            raise ValueError('Google blog index feed definition missing')
        tags = json.loads(feed.attrs['tag-slugs'])
        if not any(tag.get('slug') == 'chrome' for tag in tags):
            raise ValueError('Google blog index no longer identifies the Chrome feed')
        site = feed.attrs['site-id']
        self.state['index_evidence'] = {'url': index.url, 'sha256': digest(index.body), 'tag': 'chrome', 'site_id': site}
        url = 'https://blog.google/api/v2/latest/?' + urlencode({'tags': 'chrome', 'site_id': site, 'paginate': 50})
        visited, ids, total, dates = set(), set(), None, []
        while url:
            if url in visited:
                raise ValueError('Google blog pagination loop')
            if not self.budget(url, 'pages'):
                return
            visited.add(url)
            response = self.get(url, refresh=True)
            data = json_body(response)
            rows, observed = data['results'], data['meta']['total_count']
            if not isinstance(rows, list) or not isinstance(observed, int):
                raise ValueError('Google blog API shape changed')
            if total is not None and observed != total:
                self.problem(url, 'Google blog API total changed')
            total = observed
            self.state['pages'] += 1
            for row in rows:
                ident = str(row['page_id'])
                if ident in ids:
                    raise ValueError('Duplicate Google blog API ID')
                ids.add(ident)
                document_url = urljoin('https://blog.google', row['url'])
                if urlparse(document_url).netloc != 'blog.google':
                    raise ValueError('Unexpected Google blog document host')
                date = publication_value(row.get('published'))
                if date:
                    dates.append(date_value(date))
                if not self.possible_index_date(date):
                    self.exclude_document(document_url, date)
                    continue
                if not self.budget(document_url, 'documents'):
                    return
                self.state['documents'] += 1
                self.document(document_url, publication_date=date)
                self.document_done(document_url)
            next_page = data.get('next_page')
            url = urljoin('https://blog.google', next_page) if next_page else None
            if url and (urlparse(url).netloc != 'blog.google' or not urlparse(url).path.startswith('/api/v2/latest')):
                raise ValueError('Unexpected Google blog pagination URL')
            self.persist_checkpoint([url] if url else [])
        if len(ids) != total:
            self.problem(self.source['url'], 'Google blog IDs differ from total')
        self.state['pagination_exhausted'] = True
        self.state['pending'] = []
        self.state['api_total'] = total
        self.state['latest_publication_date'] = max(dates, default=None)

    def collect_enterprise_archive(self):
        from pipeline.official_reference import ENTERPRISE_ARCHIVE
        archive = ENTERPRISE_ARCHIVE
        response = self.get(archive)
        root = Tree(response.text()).root
        if self.rolling_revision_after_cutoff(root, archive):
            return 0
        dates = {}
        for node in root.walk():
            href = node.attrs.get('href', '')
            if node.tag == 'a' and '#' in href:
                anchor = href.rsplit('#', 1)[-1]
                date = date_value(node.text())
                if anchor.isdigit() and date:
                    if anchor in dates and dates[anchor] != date:
                        raise ValueError('Conflicting enterprise release dates')
                    dates[anchor] = date
        for anchor, day in dates.items():
            if not self.allowed_date(day):
                self.exclude_document(archive + '#' + anchor, day)
        panels = 0
        recognized_panels = 0
        for node in root.walk():
            anchor = node.attrs.get('name', '')
            if node.tag != 'a' or not node.has_class('zippy') or not anchor.isdigit():
                continue
            siblings = node.parent.children
            panel = next((v for v in siblings[siblings.index(node) + 1:] if not isinstance(v, str)), None)
            if panel is None or panel.tag != 'div':
                self.problem(archive + '#' + anchor, 'Enterprise release panel is missing')
                continue
            recognized_panels += 1
            day = dates.get(anchor)
            in_scope = not day or self.allowed_date(day)
            if self.window_start and not self.write_records:
                self.record_passage_window(archive, self.publication_status(day), panel.text(), [anchor])
            if in_scope:
                panels += 1
            elif not self.fact_review or not self.fact_review.archive_targets(anchor):
                continue
            for unit in blocks(panel):
                unit['key'] = 'release:' + anchor + ':' + unit['key']
                if in_scope:
                    self.emit(archive, response, unit, date=day, version=anchor)
                else:
                    self.fact_review.observe(archive, response, unit, dates=(day,))
        if not recognized_panels or not dates:
            self.problem(archive, 'Enterprise dated archive inventory is not recognized')
        self.state['documents'] += 1
        self.document_done(archive)
        return panels

    def collect_enterprise(self):
        """Official dated archive panels plus the publisher's current API."""
        self.state['enterprise_archive_panels'] = self.collect_enterprise_archive()
        api = 'https://release-notes-787862449254.us-central1.run.app'
        response = self.get(api + '/versions', refresh=True)
        versions = json_body(response).get('versions')
        if not isinstance(versions, list) or not versions:
            raise ValueError('Missing enterprise version inventory')
        excluded = 0
        for version in versions:
            version = version['value']
            if not re.fullmatch(r'\d+', version):
                raise ValueError('Invalid enterprise version identity')
            url = api + '/features?' + urlencode({'version': version, 'lang': 'en'})
            response = self.get(url, refresh=True)
            data = json_body(response)
            # Only this parser knows the publisher's per-row visibility gates.
            # Never offer the unfiltered JSON or reparse it as HTML.
            if self.fact_review:
                self.fact_review.begin_enterprise_page(url)
            rows = data.get('features')
            if not isinstance(rows, list) or data.get('total_count') != len(rows):
                raise ValueError('Enterprise API inventory count mismatch')
            self.state['documents'] += 1
            for row in rows:
                # Match the publisher's public UI gates; reject internal-only
                # flags even if an upstream API happens to return those rows.
                if (not row.get('is_releasenotes_publish_ready') or not row.get('is_releasenotes_content_reviewed')
                        or any(row.get(k) for k in ('confidential', 'unlisted', 'deleted'))):
                    excluded += 1
                    continue
                ident, name, summary = row.get('id'), row.get('name'), row.get('summary')
                if not isinstance(ident, int) or not isinstance(name, str) or not isinstance(summary, str):
                    self.unresolved(url, response, key='feature:' + str(ident))
                    continue
                changed = row.get('updated', {}).get('when')
                # Match the public ChromeStatus item's full-body hash. The
                # observed milestone remains in version and the evidence URL.
                unit = {'key': str(ident), 'section': 'feature', 'text': summary, 'parsed': True}
                created = chromestatus_date(row.get('created', {}).get('when') or '')
                modified = chromestatus_date(changed) if changed else None
                target = url + '#' + str(ident)
                if self.window_start and not self.revision_in_scope(target, created, modified):
                    self.record_passage_window(url, self.window_exclusions[target], name + ' ' + summary, [str(ident)])
                    if self.fact_review:
                        self.fact_review.observe(url, response, unit, name, dates=(created, modified))
                    continue
                self.emit(url, response, unit, date=date_value(created), date_evidence=created,
                          revision=changed, title=name, version=version, modified=modified, window_anchors=[str(ident)])
            self.document_done(url)
            self.persist_checkpoint([])
        self.state['enterprise_publication_excluded'] = excluded
        self.state['pagination_exhausted'] = True

    def collect_chromestatus(self):
        total, start, seen_ids = None, 0, set()
        while True:
            url = 'https://chromestatus.com/api/v0/features?num=100&start=%s' % start
            if not self.budget(url, 'pages'):
                return
            # Mutable offset pages cannot safely mix an interrupted older API
            # snapshot with fresh pages. Refresh the whole enumeration; retain
            # the old content-addressed blobs as private evidence.
            response = self.get(url, refresh=True)
            self.state['pages'] += 1
            data = json_body(response)
            rows = data['features']
            observed_total = data['total_count']
            if not isinstance(rows, list) or not isinstance(observed_total, int):
                raise ValueError('ChromeStatus API shape changed')
            if total is not None and total != observed_total:
                self.problem(url, 'API total changed during enumeration')
            total = observed_total
            if not rows and start < total:
                self.problem(url, 'Empty API page before total')
                return
            for row_index, row in enumerate(rows):
                row = row if isinstance(row, dict) else {}
                ident = row.get('id')
                marker = 'chromestatus:' + (str(ident) if ident is not None else 'unparsed-' + str(start + row_index))
                if not self.budget(marker, 'documents'):
                    return
                self.state['documents'] += 1
                if ident is None:
                    self.unresolved(url, response, 'api-row:' + str(start + row_index))
                    self.document_done(marker)
                    continue
                seen_ids.add(str(ident))
                feature_url = 'https://chromestatus.com/feature/' + str(ident)
                # Do not copy raw API metadata: it includes personal owner emails.
                revision = row.get('updated', {}).get('when')
                created = chromestatus_date(row.get('created', {}).get('when') or '')
                updated = chromestatus_date(revision or '')
                if self.window_start and not self.revision_in_scope(feature_url, created, updated):
                    if self.fact_review and feature_url in self.fact_review.links:
                        unit = self.chromestatus_unit(row, feature_url, revision, compare=False)
                        self.fact_review.observe(feature_url, response, unit, row.get('name'), dates=(created, updated))
                    self.document_done(marker)
                    continue
                unit = self.chromestatus_unit(row, feature_url, revision)
                self.emit(feature_url, response, unit, title=row.get('name'),
                          date=date_value(created), date_evidence=created, revision=revision)
                self.document_done(marker)
            start += len(rows)
            self.persist_checkpoint([url])
            if start >= total:
                self.state['pagination_exhausted'] = True
                self.state['pending'] = []
                if len(seen_ids) != total:
                    self.problem(url, 'Unique API IDs do not match total')
                return
        self.problem(url, 'Page limit reached')

    def chromestatus_unit(self, row, url, revision, *, compare=True):
        key = str(row['id'])
        summary = row.get('summary') or row.get('name') or ''
        chrome = (row.get('browsers') or {}).get('chrome') or {}
        status = (chrome.get('status') or {}).get('text')
        stage_text = f'Chrome status: {status.strip()}. ' if isinstance(status, str) and status.strip() else ''
        milestones = []
        for platform, label in [('desktop', 'Desktop'), ('android', 'Android'), ('ios', 'iOS'), ('webview', 'WebView')]:
            value = chrome.get(platform)
            if (type(value) is int or isinstance(value, str) and value.isascii() and value.isdecimal()) and int(value) > 0:
                milestones.append(f'{label} {int(value)}')
        facts = stage_text + (f"Chrome milestones: {', '.join(milestones)}. " if milestones else '')
        unit = dict(key=key, section='ChromeStatus feature', text=facts + summary, parsed=bool(row.get('name')))
        if not compare:
            return unit
        old = self.records.get(identity('src', [self.source['source_id'], url, key]))
        if (not old or old['evidence']['section'] != 'feature' or self.chrome_status_baselines is None
                or not unit['parsed'] or old['title'] != minimal(row['name'], 160)
                or old['published_at'] != date_value(row.get('created', {}).get('when', ''))):
            return unit
        # A legacy hash can prove summary (or summary and stage) equality, but
        # it cannot tell us which unrecorded milestones existed at that time.
        for legacy_text in (summary, stage_text + summary):
            if old.get('item_content_sha256') != digest(canonical(['feature', legacy_text])):
                continue
            if revision and self.publication_status(chromestatus_date(revision)) == 'after_cutoff':
                return unit
            old_head = old['revisions'][-1]['revision_id']
            first = self.chrome_status_baselines.setdefault(old_head, {'cutoff': self.cutoff, 'facts': facts})
            if facts == first['facts'] or instant(self.cutoff) < instant(first['cutoff']):
                unit.update(section='feature', text=legacy_text)
            break
        return unit

    def collect_apple(self):
        base = self.source['url']
        endpoint = lambda u: 'https://developer.apple.com/tutorials/data' + urlparse(u).path.lower().removesuffix('.md') + '.json'
        response = self.get(endpoint(base))
        data = json_body(response)
        self.state['pages'] = 1
        pending, seen = [], set()
        refs = data.get('references', {})
        for section in data['topicSections']:
            for ident in section['identifiers']:
                reference = refs.get(ident, {})
                path = reference.get('url') or '/documentation/' + ident.split('/documentation/')[-1]
                url = urljoin('https://developer.apple.com', path).lower()
                if re.search(self.source['discovery']['include_url_pattern'], url):
                    pending.append(url)
                else:
                    self.unresolved(base, response, key='topic:' + ident)
        if not pending:
            self.unresolved(base, response, key='index')
            self.problem(base, 'No Safari release topics')
        self.state['pagination_exhausted'] = True
        while pending:
            if not self.budget(pending[0], 'documents'):
                break
            url = pending.pop(0)
            if url in seen:
                continue
            seen.add(url)
            self.state['documents'] += 1
            try:
                document = self.get(endpoint(url))
                data = json_body(document)
                date = date_value(docc_text(data.get('abstract', [])))
                if self.allowed_date(date, current=True):
                    units = docc_items(data)
                    if not units:
                        self.unresolved(url, document)
                    for unit in units:
                        self.emit(url, document, unit, date=date)
                else:
                    self.exclude_document(url, date)
                self.document_done(url)
                # A topic's publication does not establish the dates of its children.
                for section in data.get('topicSections', []):
                    for ident in section.get('identifiers', []):
                        ref = data.get('references', {}).get(ident, {})
                        related = urljoin('https://developer.apple.com', ref.get('url', '')).lower()
                        if re.search(self.source['discovery']['include_url_pattern'], related) and related not in seen:
                            pending.append(related)
            except Exception as error:
                self.unresolved(url, response, key='discovered-document')
                self.problem(url, str(error))
            self.persist_checkpoint(pending)
        self.state['pending'] = pending

    def collect_github(self):
        self.github_covered, self.github_publications = set(), {}
        self.brave_metadata_rows = None
        self.brave_inventory = {}
        if self.source['source_id'] == 'brave-releases' and self.brave_release_metadata is not None:
            from .brave_metadata import validate
            self.brave_metadata_rows = validate(self.brave_release_metadata, self.cutoff)
            self.brave_inventory = {str(row['id']): row for row in self.brave_metadata_rows}
        parts = urlparse(self.source['url']).path.strip('/').split('/')
        url = 'https://api.github.com/repos/%s/%s/releases?per_page=100&page=1' % tuple(parts[:2])
        visited, release_ids = set(), set()
        while url:
            if url in visited:
                self.problem(url, 'Pagination loop or page limit')
                self.state['pending'] = [url]
                return
            if not self.budget(url, 'pages'):
                return
            visited.add(url)
            try:
                response = self.get_page(url)
            except HTTPError as error:
                if error.code != 422 or len(release_ids) < GITHUB_REST_CAP:
                    raise
                self.state['github_rest_limit'] = {'status': 422, 'enumerated': len(release_ids), 'url': url}
                break
            self.state['pages'] += 1
            rows = json_body(response)
            if not isinstance(rows, list):
                raise ValueError('GitHub release response is not a list')
            for row_index, row in enumerate(rows):
                if not isinstance(row, dict) or not row.get('html_url') or 'id' not in row:
                    self.unresolved(url, response, key='release-row:' + str(row_index))
                    continue
                document_url = row['html_url']
                if str(row['id']) in release_ids:
                    raise ValueError('Duplicate release ID across GitHub pages')
                release_ids.add(str(row['id']))
                self.github_publications[str(row['id'])] = row.get('published_at')
                if not self.budget(document_url, 'documents'):
                    return
                self.state['documents'] += 1
                date = date_value(row.get('published_at'))
                changed = self.github_update(str(row['id']), document_url, row.get('published_at'), row.get('updated_at'))
                if not self.revision_in_scope(document_url, row.get('published_at'), changed):
                    self.state['excluded_by_date'].append(document_url)
                    self.document_done(document_url)
                    continue
                units = markdown_items(row.get('body') or '')
                if not units:
                    self.unresolved(document_url, response)
                for unit in units:
                    unit['key'] = str(row['id']) + ':' + unit['key']
                    self.emit(document_url, response, unit, date=date, date_evidence=row.get('published_at'), modified=changed, revision=row.get('tag_name'), version=row.get('tag_name'))
                if units:
                    self.github_covered.add(str(row['id']))
                self.document_done(document_url)
            link = response.headers.get('link', response.headers.get('Link', ''))
            next_urls = re.findall(r'<([^>]+)>;\s*rel="next"', link)
            url = next_urls[0] if next_urls else None
            if url and urlparse(url).netloc != 'api.github.com':
                raise ValueError('Unexpected GitHub pagination host')
            self.persist_checkpoint([url] if url else [])
        self.github_rest_ids = release_ids
        if self.source['source_id'] == 'brave-releases' and len(release_ids) >= GITHUB_REST_CAP:
            self.collect_github_months(release_ids)
        else:
            self.state['pagination_exhausted'] = True
            if self.brave_metadata_rows is not None:
                self.collect_github_complement()

    def github_update(self, ident, url, published, updated=None):
        if not self.window_start:
            return None
        record = self.brave_inventory.get(ident)
        if self.brave_metadata_rows is not None:
            if record is None:
                raise ValueError('Observed public release absent from frozen metadata: ' + ident)
            if (record['is_draft'] or url != record['url'] or not published or not record['published_at']
                    or instant(published) != instant(record['published_at'])):
                raise ValueError('Release identity/publication differs from frozen metadata: ' + ident)
        frozen = record.get('updated_at') if record else None
        if frozen and updated and instant(frozen) != instant(updated):
            raise ValueError('Release modification differs from frozen metadata: ' + ident)
        return publication_value(updated or frozen)

    def collect_github_months(self, api_ids):
        """Reconcile official month partitions beyond GitHub REST's 1,000 cap.

        Search membership is not a publication date. Each unseen release uses
        the release's own displayed timestamp and ID, never its version number.
        The live search payload must echo the requested qualifier and page.
        """
        base = self.source['url']
        # GitHub's created-date search partitions use UTC calendar months.
        first = instant(self.window_start).astimezone(timezone.utc) if self.window_start else datetime.fromisoformat(self.since)
        last = instant(self.cutoff).astimezone(timezone.utc)
        year, month = first.year, first.month
        months = set()
        while (year, month) <= (last.year, last.month):
            months.add((year, month))
            year, month = (year + 1, 1) if month == 12 else (year, month + 1)
        # A release created in an older policy month can be published or edited recently.
        # Consult that specific HTML partition to preserve its historical source-unit keys.
        if self.window_start and self.brave_metadata_rows:
            for entry in self.brave_metadata_rows:
                ident = str(entry['id'])
                if entry['is_draft'] or not entry['published_at'] or ident in api_ids:
                    continue
                if not any(self.publication_status(entry.get(k)) == 'in_period' for k in ('published_at', 'updated_at')):
                    continue
                created = instant(entry['created_at']).astimezone(timezone.utc)
                if created.date().isoformat() >= (self.policy_since or self.since) or self.github_prior_formats.get(ident) == {'html'}:
                    months.add((created.year, created.month))
        seen, partitions = set(), []
        for year, month in sorted(months):
            start = f'{year:04d}-{month:02d}-01'
            end = f'{year:04d}-{month:02d}-{calendar.monthrange(year, month)[1]:02d}'
            query = 'created:' + start + '..' + end
            url = base + '?' + urlencode({'q': query})
            visited, count = set(), 0
            while url:
                if url in visited:
                    raise ValueError('GitHub release search pagination loop')
                if not self.budget(url, 'pages'):
                    return
                visited.add(url)
                response = self.get(url, refresh=True)
                self.state['pages'] += 1
                rendered = response.text()
                routes = []
                if rendered.lstrip().startswith('{'):
                    payload = json_body(response).get('payload', {})
                    route = payload.get('releasesIndexRoute')
                    rendered = payload.get('releasesIndexRoute.Results', {}).get('value')
                    if not isinstance(route, dict) or not isinstance(rendered, str):
                        raise ValueError('Unknown GitHub release search response')
                    routes.append(route)
                root = Tree(rendered).root
                for node in root.walk():
                    if node.tag == 'script' and node.attrs.get('type') == 'application/json':
                        try:
                            value = json.loads(''.join(c for c in node.children if isinstance(c, str)))
                        except ValueError:
                            continue
                        route = value.get('payload', {}).get('releasesIndexRoute')
                        if route:
                            routes.append(route)
                if len(routes) != 1 or routes[0].get('filterPhrase') != query or routes[0].get('page') != len(visited):
                    raise ValueError('GitHub search did not confirm the requested date partition/page')
                route = routes[0]
                if not isinstance(route.get('toc'), list):
                    raise ValueError('Missing GitHub release search inventory')
                for entry in route['toc']:
                    ident = str(entry['id'])
                    if ident in seen:
                        raise ValueError('GitHub release appeared twice in date partitions')
                    seen.add(ident)
                    count += 1
                    if self.window_start and self.brave_metadata_rows is not None and ident not in self.brave_inventory:
                        raise ValueError('Observed public release absent from frozen metadata: ' + ident)
                    if ident in api_ids:
                        continue
                    sections = [n for n in root.walk() if n.tag == 'section' and n.attrs.get('id') == entry['anchorId']]
                    if len(sections) != 1:
                        raise ValueError('Missing GitHub release search body')
                    section = sections[0]
                    urls = sorted({urljoin(base, n.attrs['href']) for n in section.walk() if n.tag == 'a' and '/releases/tag/' in n.attrs.get('href', '')})
                    # The release header's no-wrap time is publication. Commit
                    # popovers also contain relative-time values; those are not
                    # release dates and can precede the year boundary.
                    dates = {n.attrs['datetime'] for n in section.walk() if n.tag == 'relative-time' and n.has_class('no-wrap') and n.attrs.get('datetime')}
                    bodies = [n for n in section.walk() if n.has_class('markdown-body')]
                    if len(urls) != 1 or len(dates) != 1 or len(bodies) != 1:
                        raise ValueError('Ambiguous GitHub release identity/date/body')
                    document_url, timestamp = urls[0], next(iter(dates))
                    self.github_publications[ident] = timestamp
                    if not self.budget(document_url, 'documents'):
                        return
                    self.state['documents'] += 1
                    day = date_value(timestamp)
                    changed = self.github_update(ident, document_url, timestamp)
                    if self.revision_in_scope(document_url, timestamp, changed):
                        version = document_url.rsplit('/', 1)[-1]
                        units = blocks(bodies[0])
                        if not units:
                            self.unresolved(document_url, response, key=ident + ':document')
                        for unit in units:
                            unit['key'] = ident + ':html:' + unit['key']
                            self.emit(document_url, response, unit, date=day, date_evidence=timestamp, modified=changed, revision=version, version=version)
                        if units:
                            self.github_covered.add(ident)
                    else:
                        self.state['excluded_by_date'].append(document_url)
                    self.document_done(document_url)
                following = sorted(set(next_links(root, url)))
                if len(following) > 1 or any(not u.startswith(base + '?') for u in following):
                    raise ValueError('Unexpected GitHub release search pagination')
                url = following[0] if following else None
                self.persist_checkpoint([url] if url else [])
            partitions.append({'query': query, 'pages': len(visited), 'releases': count})
        self.state['release_search_partitions'] = partitions
        self.state['release_search_unique'] = len(seen)
        self.state['pagination_exhausted'] = True
        if self.brave_metadata_rows is not None:
            self.collect_github_complement()
        else:
            self.problem(base, 'Release creation-date partitions do not enumerate older-created releases published in this window; a full published-date metadata inventory is still required.')

    def collect_github_complement(self):
        from pipeline.temporal import instant
        inventory_ids = {str(row['id']) for row in self.brave_metadata_rows}
        absent = [ident for ident, published in self.github_publications.items() if published
                  and self.publication_status(published) == 'in_period'
                  and ident not in inventory_ids]
        if absent:
            self.problem(self.source['url'], 'Observed public releases are absent from frozen metadata; capture a new inventory/run')
        expected = [row for row in self.brave_metadata_rows if not row['is_draft'] and row['published_at']
                    and self.revision_in_scope(row['url'], row['published_at'], row.get('updated_at') if self.window_start else None)]
        if self.window_start and self.brave_release_metadata['version'] == 2:
            unknown = sum(not row['is_draft'] and bool(row['published_at'])
                          and self.publication_status(row['published_at']) == 'before_period'
                          and str(row['id']) not in self.github_rest_ids for row in self.brave_metadata_rows)
            if unknown:
                self.problem(self.source['url'], f'{unknown} older releases lack verified modification times outside REST; capture v3 metadata')
        for row in expected:
            ident = str(row['id'])
            known = self.github_publications.get(ident)
            if known and instant(known) != instant(row['published_at']):
                self.problem(row['url'], 'Release publication changed relative to frozen metadata; capture a new inventory/run')
                continue
            if ident in self.github_covered and known:
                continue
            url = 'https://api.github.com/repos/brave/brave-browser/releases/' + ident
            if not self.budget(url, 'documents'):
                return
            self.state['documents'] += 1
            try:
                response = self.get(url)
                release = json_body(response)
                if (release.get('id') != row['id'] or release.get('tag_name') != row['tag_name'] or release.get('html_url') != row['url']
                        or release.get('draft') is not False or not release.get('published_at')
                        or instant(release['published_at']) != instant(row['published_at'])):
                    raise ValueError('Release body identity/publication differs from frozen metadata')
                changed = self.github_update(ident, row['url'], release['published_at'], release.get('updated_at'))
                if not self.revision_in_scope(row['url'], row['published_at'], changed):
                    self.github_covered.add(ident)
                    self.document_done(url)
                    continue
                units = markdown_items(release.get('body') or '')
                if not units:
                    self.unresolved(row['url'], response, key=ident + ':document')
                for unit in units:
                    unit['key'] = ident + ':' + unit['key']
                    self.emit(row['url'], response, unit, date=date_value(row['published_at']), date_evidence=row['published_at'],
                              revision=row['tag_name'], version=row['tag_name'], modified=changed)
                if units:
                    self.github_covered.add(ident)
                self.document_done(url)
            except Exception as error:
                self.problem(url, str(error))
            self.persist_checkpoint([r['url'] for r in expected if str(r['id']) not in self.github_covered])
        missing = sorted(str(row['id']) for row in expected if str(row['id']) not in self.github_covered)
        self.state['brave_metadata'] = {'sha256': digest(canonical(self.brave_release_metadata)), 'inventory_count': len(self.brave_metadata_rows),
                                      'eligible_count': len(expected), 'missing_release_ids': missing}
        if missing:
            self.problem(self.source['url'], 'Frozen metadata still has releases without parsed public bodies')

    def collect_markdown(self):
        source_url = self.source['url']
        path = urlparse(source_url).path.replace('/blob/', '/', 1)
        response = self.get('https://raw.githubusercontent.com' + path)
        self.state['documents'] = 1
        units = markdown_items(response.text())
        if not units:
            self.unresolved(source_url, response)
        for unit in units:
            self.emit(source_url, response, unit, date=date_value(unit['section']), window_anchors=[])
        self.state['pagination_exhausted'] = True

    def collect_whale(self):
        # Official homepage script chunks/866-*.js calls this service/section.
        # https://v1.whale.naver.com/ko/whats_new/notice/ embeds the same notice board.
        base = 'https://notice.naver.com/api/v1/services/whalehomepage/notices/'
        total, seen = None, set()
        page = 1
        while True:
            url = base + '?sectionId=199&page=%s&pageSize=20' % page
            if not self.budget(url, 'pages'):
                return
            response = self.get_page(url)
            self.state['pages'] += 1
            data = json_body(response)
            rows, info = data['item'], data['pageInfo']
            if total is not None and total != info['totalSize']:
                self.problem(url, 'Whale API total changed')
            total = info['totalSize']
            if info['pageNum'] != page or (not rows and len(seen) < total):
                raise ValueError('Whale pagination mismatch')
            for row_index, row in enumerate(rows):
                if not isinstance(row, dict) or 'id' not in row:
                    self.unresolved(url, response, key='notice-row:' + str(row_index))
                    continue
                ident = str(row['id'])
                if not self.budget(base + ident, 'documents'):
                    return
                seen.add(ident)
                self.state['documents'] += 1
                public_url = self.source['url'] + '?id=' + ident
                publication = chromestatus_date(row.get('regDate') or '')
                changed = chromestatus_date(row.get('modDate') or '') if self.window_start else None
                date = date_value(publication)
                if not self.revision_in_scope(public_url, publication, changed):
                    self.state['excluded_by_date'].append(public_url)
                    self.document_done(base + ident)
                    continue
                try:
                    detail = self.get(base + ident)
                    payload = json_body(detail)
                    payload = payload.get('item', payload)
                    changed = (chromestatus_date(payload.get('modDate') or '') or changed) if self.window_start else None
                    if not self.revision_in_scope(public_url, publication, changed):
                        self.document_done(base + ident)
                        continue
                    content = payload.get('renderHtml') or payload.get('content') or payload.get('contents') or ''
                    root = Tree(content).root
                    units = blocks(root)
                    if not units:
                        self.unresolved(public_url, detail)
                    for unit in units:
                        self.emit(public_url, detail, unit, date=date, date_evidence=publication,
                                  revision=row.get('modDate'), modified=changed)
                    self.document_done(base + ident)
                except Exception as error:
                    self.unresolved(public_url, response, 'notice:' + ident)
                    self.problem(public_url, str(error))
            if page >= info['totalPageSize']:
                self.state['pagination_exhausted'] = True
                self.state['pending'] = []
                if len(seen) != total:
                    self.problem(url, 'Whale unique IDs differ from total')
                return
            self.persist_checkpoint([base + '?sectionId=199&page=%s&pageSize=20' % (page + 1)])
            page += 1
        self.problem(url, 'Page limit reached')
