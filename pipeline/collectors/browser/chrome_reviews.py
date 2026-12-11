"""Private, explicitly reviewed Chrome article templates. Never infer approval."""
import copy
import hashlib
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit


POLICY_VERSION = 'chrome-signoff-v1'
HASH = re.compile(r'[0-9a-f]{64}')


def parser_sha256():
    # Bind the DOM reader and review policy, not the changing Git commit or page.
    # An unrelated edit in html.py also expires reviews; this is conservative.
    root = Path(__file__).parent
    return hashlib.sha256(b'\0'.join((root / name).read_bytes()
                                   for name in ('html.py', 'chrome_reviews.py'))).hexdigest()


def official_article(url):
    if not isinstance(url, str):
        return False
    parts = urlsplit(url)
    return (parts.scheme == 'https' and parts.netloc == 'chromereleases.googleblog.com'
            and not parts.query and not parts.fragment
            and re.fullmatch(r'/20\d{2}/(?:0[1-9]|1[0-2])/[A-Za-z0-9_-]+\.html', parts.path) is not None)


class ChromeReviews:
    def __init__(self, value):
        if (not isinstance(value, dict) or set(value) != {'version', 'reviews'}
                or type(value['version']) is not int or value['version'] != 1
                or not isinstance(value['reviews'], list)):
            raise ValueError('Invalid Chrome review ledger')
        self.value = copy.deepcopy(value)
        self.active, self.revoked = {}, set()
        ids = set()
        required = {'review_id', 'source_id', 'url', 'template_sha256', 'parser_sha256',
                    'policy_version', 'decision', 'reviewer', 'reviewed_at', 'evidence_sha256'}
        for row in self.value['reviews']:
            if not isinstance(row, dict) or set(row) != required:
                raise ValueError('Invalid Chrome review fields')
            if not all(isinstance(row[k], str) and row[k].strip() for k in required):
                raise ValueError('Empty Chrome review field')
            if (row['source_id'] != 'chrome-releases' or not official_article(row['url'])
                    or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,79}', row['review_id'])
                    or row['review_id'] in ids
                    or any(not HASH.fullmatch(row[k]) for k in
                           ('template_sha256', 'parser_sha256', 'evidence_sha256'))
                    or row['decision'] not in {'signoff_only', 'revoked'}):
                raise ValueError('Invalid or duplicate Chrome review')
            try:
                when = datetime.fromisoformat(row['reviewed_at'].replace('Z', '+00:00'))
                if when.tzinfo is None or when.utcoffset() is None:
                    raise ValueError('Timezone required')
            except ValueError as error:
                raise ValueError('Invalid Chrome review timestamp') from error
            ids.add(row['review_id'])
            if row['decision'] == 'revoked':
                self.revoked.add(row['url'])
            else:
                if row['url'] in self.active:
                    raise ValueError('Conflicting active Chrome reviews for one URL')
                self.active[row['url']] = row
        self.parser = parser_sha256()

    def resolve(self, url, template_sha256):
        row = self.active.get(url)
        if row is None:
            return False, 'revoked' if url in self.revoked else 'missing_review', None
        if row['policy_version'] != POLICY_VERSION:
            return False, 'policy_changed', row['review_id']
        if row['parser_sha256'] != self.parser:
            return False, 'parser_changed', row['review_id']
        if row['template_sha256'] != template_sha256:
            return False, 'article_changed', row['review_id']
        return True, 'review_matched', row['review_id']
