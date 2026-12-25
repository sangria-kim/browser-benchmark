"""Check a collection PR or compare a Pages response with committed receipts."""
import argparse
from collections import Counter
from datetime import date, datetime
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import subprocess
import sys
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pipeline import browser_status, daily_status, receipt_history, weekly_status
from pipeline.normalize.storage import PATHS, records
from pipeline.run_daily import OUTPUTS, git
from pipeline.temporal import policy_day

REPORT = 'reports/collection-status.md'
PAGES = 'https://sangria-kim.github.io/browser-benchmark/'
PREFIXES = OUTPUTS + tuple(folder + '/' for folder in receipt_history.FOLDERS)
RESULT = ('status', 'collected_feature_count', 'change_count')


def commits(root, base, head):
    if git(root, 'rev-parse', '--is-shallow-repository') != 'false':
        raise ValueError('Fetch full history before checking delivery')
    return [git(root, 'rev-parse', '--verify', '--end-of-options', ref + '^{commit}')
            for ref in (base, head)]


def check_report(before, after):
    # Retries can update a cell. Preserve earlier results, including repeated lines.
    def history(text):
        for line in text.splitlines():
            if match := re.match(r'^\|\s*(\d{4}-\d\d-\d\d)\s*\|', line):
                day = match[1]
                yield day
                for column, value in enumerate(line[match.end():].split('|'), 1):
                    if value.strip() in ('수집 완료', '수집 실패'):
                        yield f'{day} column {column}'
            elif line.startswith('| 날짜 |'):
                yield line  # Keep each browser in its original column.
            elif re.match(r'^- \d{4}-\d\d-\d\d\b', line):
                yield line
    missing = Counter(history(before)) - Counter(history(after))
    if missing:
        raise ValueError(f'{REPORT}: removed date or result: {next(iter(missing))}')


def check_records(rel, before, after):
    feature = rel.startswith('data/catalog/features/')
    key = 'feature_id' if feature else 'source_item_id'
    current = {row[key]: row for row in records(json.loads(after))}
    for old in records(json.loads(before)):
        ident = old[key]
        row = current.get(ident)
        if not row or row['browser'] != old['browser']:
            raise ValueError(f'{rel}: missing or reassigned {ident}')
        if feature:
            if (not set(old['source_item_ids']) <= set(row['source_item_ids'])
                    or any(not set(ids) <= set(row.get('source_revision_ids', {}).get(item, []))
                           for item, ids in old.get('source_revision_ids', {}).items())):
                raise ValueError(f'{rel}: lost evidence for {ident}')
        elif (any(row[k] != old[k] for k in ('source_id', 'item_key'))
              or row['revisions'][:len(old['revisions'])] != old['revisions']):
            raise ValueError(f'{rel}: changed source history for {ident}')


def check_pr(root, base, head):
    base, head = commits(root, base, head)
    common = git(root, 'merge-base', base, head)
    # No rename detection: a move includes a deletion. Use raw modes and NUL paths.
    raw = git(root, 'diff', '--raw', '-z', '--no-renames', common, head, '--')
    fields = raw.split('\0')
    changes = dict(zip(fields[1::2], fields[::2]))
    if not any(rel == REPORT or rel.startswith(PREFIXES) for rel in changes):
        return 'No collection changes'
    if common != base:
        raise ValueError(f'Collection head {head} does not include base {base}')
    for rel, header in changes.items():
        old, new, _, _, status = header[1:].split()
        if status not in ('A', 'M') or new != '100644' or old not in ('000000', new):
            raise ValueError(f'{rel}: deletion, move, link or mode change ({status} {old} -> {new})')
        # Anchor both paths. Path.match with a relative pattern matches suffixes.
        public = rel.startswith(OUTPUTS) and any(
            Path('/', rel).match('/' + PATHS[k]) for k in ('feature', 'source_item'))
        if rel == REPORT or public:
            if status == 'M':
                before = git(root, 'show', f'{base}:{rel}')
                after = git(root, 'show', f'{head}:{rel}')
                if public:
                    check_records(rel, before, after)
                else:
                    check_report(before, after)
        elif not (receipt_history.canonical_paths(rel) or
                  re.fullmatch(r'docs/collection-recovery/(?:README|\d{4}-\d\d-\d\d-[\w-]+/[\w-]+)\.md', rel)):
            raise ValueError(f'{rel}: unexpected path in collection PR')
    return f'Collection PR checked: {base}..{head} ({len(changes)} files)'


class DailyData(HTMLParser):
    def __init__(self):
        super().__init__()
        self.payloads = []
        self.active = False

    def handle_starttag(self, tag, attrs):
        if tag == 'script' and dict(attrs).get('id') == 'daily-data':
            self.active = True
            self.payloads.append('')

    def handle_data(self, data):
        if self.active:
            self.payloads[-1] += data

    def handle_endtag(self, tag):
        if tag == 'script':
            self.active = False


def parse_page(html, sha):
    parser = DailyData()
    parser.feed(html)
    parser.close()
    if parser.active or len(parser.payloads) != 1:
        raise ValueError('Expected one complete script#daily-data')
    page = json.loads(parser.payloads[0])
    if page['source']['sha'] != sha:
        raise ValueError(f"Expected SHA {sha}, got {page['source']['sha']}")
    if not isinstance(page['daily_status'], dict) or not isinstance(page['cards'], list):
        raise ValueError('Invalid daily_status or cards')
    return page


def card_index(page):
    cards = {}
    for card in page['cards']:
        key = card['day'], card['browser'], card['id']
        if key in cards:
            raise ValueError(f'Duplicate card: {key}')
        cards[key] = card.get('collection_kind')
    return cards


def receipt_fields(status):
    """Compare published receipt fields independently of extra display metadata."""
    fields = {k: status[k] for k in ('date', 'cutoff', 'has_detail', *RESULT) if k in status}
    if 'browser_results' in status:
        fields['browser_results'] = {
            name: {k: row[k] for k in RESULT if k in row}
            for name, row in status['browser_results'].items()
        }
    return fields


def preserve_history(previous, current):
    missing = card_index(previous).keys() - card_index(current).keys()
    if missing:
        raise ValueError(f'Missing historical card: {min(missing)}')
    for day, old in previous['daily_status'].items():
        new = receipt_fields(current['daily_status'].get(day, {}))
        old = receipt_fields(old)
        if (not new or old['cutoff'] != new['cutoff'] or old['status'] == 'complete' and old != new
                or any(name not in new.get('browser_results', {}) or
                       result['status'] == 'complete' and result != new['browser_results'][name]
                       for name, result in old.get('browser_results', {}).items())):
            raise ValueError(f'{day}: missing or changed prior status')


def expected_board(root, sha, weekly_dates):
    tracked = receipt_history.tracked_paths(root, sha)
    statuses, cards, weeks = {}, {}, set()
    for pair in sorted({receipt_history.paths_for(rel) for rel in tracked}):
        raw = [git(root, 'show', f'{sha}:{rel}') if rel in tracked else None for rel in pair]
        receipt_history.validate_snapshot(pair, raw)
        whole, detail = (json.loads(value) if value else None for value in raw)
        if weekly_status.is_receipt(pair[0]):
            result = whole or detail
            day = policy_day(result['scope']['cutoff'])
            if day in weekly_dates:
                weeks.add(day)
                if whole:
                    print(day, 'weekly', whole['status'], whole['collected_feature_count'])
                else:
                    for name, row in detail['browsers'].items():
                        print(day, 'weekly', name, *(row[k] for k in RESULT))
            continue
        day = whole['date']
        statuses[day] = dict(whole, has_detail=detail is not None)
        if detail is None:
            continue
        statuses[day]['start'] = detail['scope']['start']
        results = statuses[day]['browser_results'] = {}
        for name, row in detail['browsers'].items():
            results[name] = {k: row[k] for k in RESULT}
            for effect in row.get('effects', []):
                key = day, name, f"daily-{day}-{effect['feature_id']}"
                cards.setdefault(key, '근거 보강')
                if effect['changed']:
                    cards[key] = '기능 변경'
    if missing := set(weekly_dates) - weeks:
        raise ValueError(f'Missing weekly receipt: {sorted(missing)}')
    return statuses, cards


def compare_board(page, expected, days, label):
    statuses, cards = expected
    actual = page['daily_status']
    index = card_index(page)
    if statuses.keys() != actual.keys():
        raise ValueError(f'{label}: differing daily dates: {sorted(statuses.keys() ^ actual.keys())}')
    for day, wanted in statuses.items():
        if 'start' in actual[day] and ('start' not in wanted or actual[day]['start'] != wanted['start']):
            raise ValueError(f"{label} {day}: expected start {wanted.get('start')}, got {actual[day]['start']}")
        if json.dumps(receipt_fields(wanted), sort_keys=True) != json.dumps(receipt_fields(actual[day]), sort_keys=True):
            raise ValueError(f'{label} {day}: expected {wanted}, got {actual[day]}')
    observed = {k: v for k, v in index.items() if statuses.get(k[0], {}).get('has_detail')}
    if cards != observed:
        key = min(k for k in cards.keys() | observed.keys() if k not in cards or k not in observed
                  or cards[k] != observed[k])
        raise ValueError(f'{label} {key}: expected {cards.get(key)}, got {observed.get(key)}')
    for day in days:
        if not statuses.get(day, {}).get('has_detail'):
            raise ValueError(f'{day}: daily browser results unknown')
        for name, result in [('all', actual[day]), *actual[day]['browser_results'].items()]:
            kinds = Counter(v for (d, b, _), v in observed.items() if d == day and name in ('all', b))
            print(day, label, name, *(result[k] for k in RESULT), 'cards', kinds.total(),
                  '기능 변경', kinds['기능 변경'], '근거 보강', kinds['근거 보강'])


def check_pages(root, args):
    base, sha = commits(root, args.base, args.sha)
    if git(root, 'merge-base', base, sha) != base:
        raise ValueError(f'{sha} does not include {base}')
    previous = parse_page(args.baseline.read_text(encoding='utf-8'), base)
    build = parse_page(args.build.read_text(encoding='utf-8'), sha)
    expected = expected_board(root, sha, args.weekly_date)
    preserve_history(previous, build)
    compare_board(build, expected, args.date, 'expected')
    print(datetime.now(daily_status.KST).isoformat(), sha, args.html or PAGES)
    if args.html:
        html = args.html.read_text(encoding='utf-8')
    else:
        with urlopen(PAGES, timeout=30) as response:
            html = response.read().decode('utf-8')
    page = parse_page(html, sha)
    compare_board(page, expected, args.date, 'actual')
    if card_index(build) != card_index(page):
        raise ValueError('Published card IDs differ from build')
    return 'Local comparison passed' if args.html else 'Pages comparison passed'


def kst_date(value):
    return date.fromisoformat(value).isoformat()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    pr = commands.add_parser('pr')
    pr.add_argument('--base', required=True)
    pr.add_argument('--head', required=True)
    pages = commands.add_parser('pages')
    pages.add_argument('--base', required=True)
    pages.add_argument('--baseline', type=Path, required=True)
    pages.add_argument('--sha', required=True)
    pages.add_argument('--build', type=Path, default=Path('dist/index.html'))
    pages.add_argument('--html', type=Path, help='Read local HTML instead of the live Pages URL')
    pages.add_argument('--date', type=kst_date, action='append', default=[], help='Daily cutoff date in KST')
    pages.add_argument('--weekly-date', type=kst_date, action='append', default=[], help='Weekly KST date')
    args = parser.parse_args()
    if args.command == 'pages' and not (args.date or args.weekly_date):
        parser.error('Specify --date or --weekly-date')
    root = Path.cwd()
    try:
        print(check_pr(root, args.base, args.head) if args.command == 'pr' else check_pages(root, args))
    except (ValueError, KeyError, TypeError, OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f'Delivery check failed: {error}\n')


if __name__ == '__main__':
    main()
