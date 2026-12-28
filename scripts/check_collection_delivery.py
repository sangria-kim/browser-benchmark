"""Check a collection PR or compare a Pages response with committed receipts."""
import argparse
from collections import Counter
from datetime import date, datetime
from html.parser import HTMLParser
from http.client import HTTPException, HTTPSConnection
import json
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pipeline import browser_status, classification_progress, daily_status, receipt_history, weekly_status
from pipeline.normalize.storage import PATHS, records
from pipeline.run_daily import OUTPUTS, durable, encoded, git
from pipeline.temporal import instant, policy_day

REPORT = 'reports/collection-status.md'
COMPLETION = 'collection-report.json'
PAGES = 'https://sangria-kim.github.io/browser-benchmark/'
MAX_HTML_BYTES = 8 * 1024 * 1024
PREFIXES = OUTPUTS + tuple(folder + '/' for folder in receipt_history.FOLDERS)
RESULT = ('status', 'collected_feature_count', 'change_count')


def require_history(root):
    if git(root, 'rev-parse', '--is-shallow-repository') != 'false':
        raise ValueError('Fetch full history before checking delivery')


def commits(root, base, head):
    require_history(root)
    return [git(root, 'rev-parse', '--verify', '--end-of-options', ref + '^{commit}')
            for ref in (base, head)]


def report_parts(text):
    lines = text.splitlines()
    if lines.count('## 조사별 확인 기록') != 1:
        raise ValueError(f'{REPORT}: expected one investigation log')
    start = lines.index('## 조사별 확인 기록')
    headers = [line for line in lines[:start] if line.startswith('| 날짜 |')]
    if len(headers) != 1:
        raise ValueError(f'{REPORT}: expected one browser header')
    browsers = [v.strip() for v in headers[0].split('|')[2:-1]]
    if not browsers or len(set(browsers)) != len(browsers):
        raise ValueError(f'{REPORT}: invalid browser columns')
    rows = {}
    for index, line in enumerate(lines):
        if not re.match(r'^\|\s*\d{4}-\d\d-\d\d\s*\|', line):
            continue
        day, *cells = [v.strip() for v in line.split('|')[1:-1]]
        if day in rows:
            raise ValueError(f'{REPORT}: duplicate date {day}')
        if index >= start:
            raise ValueError(f'{REPORT}: date outside the table: {day}')
        if len(cells) != len(browsers) or set(cells) - {'수집 완료', '수집 실패', '-'}:
            raise ValueError(f'{REPORT}: invalid browser column on {day}')
        rows[day] = dict(zip(browsers, cells))
    log = [line for line in lines[start:] if re.match(r'^- \d{4}-\d\d-\d\d ', line)]
    return browsers, rows, log


def declared_results(line, browsers):
    day = line[2:12]
    results = {}
    for clause in re.split(r'[.,:]\s+', line[13:].rstrip('.')):
        match = re.fullmatch(r'([A-Za-z]+(?:·[A-Za-z]+)*) (수집 완료|수집 실패)', clause)
        if match:
            for name in match[1].split('·'):
                if name not in browsers or results.get(name, match[2]) != match[2]:
                    raise ValueError(f'{REPORT}: ambiguous result on {day} for {name}')
                results[name] = match[2]
    return results


def check_report(before, after):
    browsers, prior, history = report_parts(before)
    columns, rows, log = report_parts(after)
    if columns != browsers or prior.keys() - rows.keys() or log[:len(history)] != history:
        raise ValueError(f'{REPORT}: removed date or result, or changed browser columns')

    # Only explicit outcomes in appended entries justify a changed cell.
    seen = {' '.join(line.split()) for line in history}
    outcomes = set()
    for line in log[len(history):]:
        normalized = ' '.join(line.split())
        if normalized in seen:
            raise ValueError(f'{REPORT}: duplicate result on {line[2:12]}')
        seen.add(normalized)
        day = line[2:12]
        results = declared_results(line, browsers)
        outcomes.update((day, name, result) for name, result in results.items())

    for day, cells in rows.items():
        for name, value in cells.items():
            if prior.get(day, {}).get(name, '-') == value:
                continue
            if value == '-' or (day, name, value) not in outcomes:
                raise ValueError(f'{REPORT}: {day} {name} column needs a new matching result for {value}')
    return {line[2:12] for line in log[len(history):]}


def run_outcomes(state, progress, browsers, detail):
    selected = set(state['sources'])
    tried = set(state['attempted_sources'])
    registered = {sid for row in progress['browsers'].values() for sid in row['sources']}
    if not tried <= selected <= registered or not set(state['source_results']) <= tried:
        raise ValueError('Inconsistent source attempts')
    outcomes, stages = {}, []
    for key, row in progress['browsers'].items():
        sources = row['sources']
        if any(value == 'unknown' or (sid in tried) != (value != 'unattempted')
               for sid, value in sources.items() if sid in selected):
            raise ValueError('Cannot verify source attempts')
        if not tried.intersection(sources):
            continue
        name = next((v for v in browsers if v.lower() == key), None)
        if not name:
            raise ValueError('Missing browser column')
        if not all(value == 'complete' for value in sources.values()):
            stage = '출처 미완료'
        elif not row['classification_complete']:
            stage = '후보 판정 대기'
        elif not row['published']:
            stage = '발행 대기'
        else:
            count = detail['browsers'][key]['change_count'] if detail else None
            stage = f'기능 변경 {count}건' if count is not None else '발행 완료'
            outcomes[name] = '수집 완료'
        outcomes.setdefault(name, '수집 실패')
        stages.append(f'{name} {stage}')
    return outcomes, stages


def updated_report(text, state, progress, detail, finished):
    browsers, rows, history = report_parts(text)
    cutoff = instant(progress['cutoff']).astimezone(daily_status.KST)
    if finished < cutoff:
        raise ValueError('Finish time precedes cutoff')
    day = cutoff.date().isoformat()
    mode = {'daily': '일일', 'weekly_reconcile': '주간'}[progress['mode']]
    scope = f'- {day} {mode} {cutoff.time()} KST.'
    prefix = f'{scope} 종료 {finished.replace(tzinfo=None)} KST.'
    results, stages = run_outcomes(state, progress, browsers, detail)
    summary = ', '.join(f'{name} {value}' for name, value in results.items()) or '전체 미시도'
    entry = prefix + ' ' + summary + '.'
    if stages:
        entry += ' ' + ', '.join(stages) + '.'
    cells = rows.get(day, dict.fromkeys(browsers, '-'))
    for name, value in results.items():
        if cells[name] == '수집 실패':
            # A retry cannot resolve an older failure whose scope was not recorded.
            prior = {}
            marker = f' {name} 이전 실패 범위 미확인.'
            for line in history:
                if line.startswith(f'- {day} '):
                    if marker in line:
                        prior[marker] = '수집 실패'
                    outcome = declared_results(line, browsers).get(name)
                    if outcome:
                        match = re.match(r'^- \S+ (?:일일|주간) \d\d:\d\d:\d\d KST\.', line)
                        prior[match[0] if match else line] = outcome
            unresolved = {key for key, result in prior.items() if result == '수집 실패'}
            if not unresolved or marker in unresolved:
                entry += marker
            if value == '수집 완료' and unresolved != {scope}:
                continue
        cells[name] = value
    if entry in history:
        return text
    if any(line.startswith(prefix) for line in history):
        raise ValueError('Different result already recorded at this finish time')
    row = '| ' + ' | '.join([day, *cells.values()]) + ' |\n'
    lines = text.splitlines(keepends=True)
    insert = None
    for index, line in enumerate(lines):
        if match := re.match(r'^\|\s*(\d{4}-\d\d-\d\d)\s*\|', line):
            if match[1] >= day:
                lines[index:index + int(match[1] == day)] = [row]
                break
            insert = index + 1
        elif line.startswith('| ---'):
            insert = index + 1
    else:
        if insert is None:
            raise ValueError('Missing collection table separator')
        lines.insert(insert, row)
    updated = ''.join(lines) + '\n' + entry + '\n'
    check_report(text, updated)
    return updated


def record_after_save(root, run_dir, browser):
    """Remember actual saves in this run, not other runs' published outcomes."""
    with classification_progress.locked(root, run_dir) as (root, private):
        state, work, pin, identity, _ = classification_progress.context(root, private)
        selected = set(identity['sources'])
        targets = {name for name, sources in identity['scope']['expected'].items() if selected.intersection(sources)}
        if not pin or browser not in targets:
            raise ValueError('Unexpected save outside this scheduled run')
        path = classification_progress.private_file(work, COMPLETION)
        checkpoint = dict(workspace=state['workspace_id'], saved=[], finished=None)
        if path.exists():
            checkpoint = json.loads(path.read_bytes())
            if checkpoint['workspace'] != state['workspace_id'] or not set(checkpoint['saved']) <= targets:
                raise ValueError('Different investigation checkpoint')
        saved = set(checkpoint['saved']) | {browser}
        checkpoint['saved'] = sorted(saved)
        if saved == targets and state['status'] == 'complete':
            if set(state.get('attempted_sources', [])) != selected:
                raise ValueError('Cannot verify every selected source attempt')
            if not checkpoint['finished']:
                checkpoint['finished'] = datetime.now(daily_status.KST).isoformat()
        raw = encoded(checkpoint)
        if not path.exists() or path.read_bytes() != raw:
            durable(path, raw)
    if checkpoint['finished']:
        record(root, private, checkpoint['finished'], completion=raw)


def record(root, run_dir, finished_at, *, completion=None):
    finished = instant(finished_at).astimezone(daily_status.KST)
    root = Path(root).resolve()
    private = classification_progress.safe_private(root, run_dir)
    state_path = classification_progress.private_file(private, 'feature-run.json')
    raw = state_path.read_bytes()
    state = json.loads(raw)
    if state['status'] not in ('partial', 'complete') or 'attempted_sources' not in state or not state.get('browser_pin'):
        raise ValueError('Need a stopped, pinned scheduled run with source attempts')
    rel = browser_status.detail_path(state['mode'], state['cutoff'])
    paths = (REPORT, *receipt_history.paths_for(rel))

    def snapshot():
        files = [browser_status.safe_path(root, name) for name in paths]
        for name in (classification_progress.LEDGER, COMPLETION):
            files.append(classification_progress.private_file(private / 'work', name))
        return [path.read_bytes() if path.exists() else None for path in files]

    before = snapshot()
    progress = classification_progress.progress(root, private)
    # A public receipt may belong to an earlier run at the same cutoff.
    checkpoint = json.loads(before[-1]) if before[-1] else {'workspace': state['workspace_id'], 'saved': []}
    if checkpoint['workspace'] != state['workspace_id']:
        raise ValueError('Different investigation checkpoint')
    with classification_progress.locked(root, private):
        _, _, pin, _, _ = classification_progress.context(root, private)
    for name in set(pin['accepted']) - set(checkpoint['saved']):
        row = progress['browsers'][name]
        row['published'] = False
        row['classification_complete'] = row['classified_candidates'] is not None
    detail = json.loads(before[2]) if before[2] else None
    if before[0] is None:
        raise ValueError('Missing collection report')
    text = before[0].decode('utf-8')
    if completion is not None:
        outcomes, _ = run_outcomes(state, progress, report_parts(text)[0], detail)
        saved = json.loads(completion)['saved']
        if (before[-1] != completion or not saved or sorted(name.lower() for name in outcomes) != saved
                or any(value != '수집 완료' for value in outcomes.values())):
            raise ValueError('Cannot verify completion of this investigation')
    updated = updated_report(text, state, progress, detail, finished)
    with classification_progress.locked(root, private):
        if (raw != state_path.read_bytes() or snapshot() != before or
                git(root, 'rev-parse', 'HEAD') != state['base_commit']):
            raise ValueError('Run, report, receipts or base changed during collection')
        if updated != text:
            durable(root / REPORT, updated.encode('utf-8'))
    return 'Recorded investigation' if updated != text else 'Investigation already recorded'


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
    recorded, required = set(), set()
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
                    recorded = check_report(before, after)
        elif receipt_history.canonical_paths(rel):
            receipt = json.loads(git(root, 'show', f'{head}:{rel}'))
            required.add(receipt['date'] if daily_status.status_path(rel) else policy_day(receipt['scope']['cutoff']))
        elif not re.fullmatch(r'docs/collection-recovery/(?:README|\d{4}-\d\d-\d\d-[\w-]+/[\w-]+)\.md', rel):
            raise ValueError(f'{rel}: unexpected path in collection PR')
    if missing := required - recorded:
        raise ValueError(f'{REPORT}: missing new investigation entries for {sorted(missing)}')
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


def fetch_pages(*, example=False):
    """Send a single unauthenticated request. Never follow a redirect."""
    url = urlsplit(PAGES)
    connection = HTTPSConnection(url.hostname, timeout=30)
    try:
        connection.request('GET', url.path + ('decision-topics.html' if example else ''))
        with connection.getresponse() as response:
            if response.status != 200:
                raise ValueError(f'Pages returned HTTP {response.status}')
            data = response.read(MAX_HTML_BYTES + 1)
            if len(data) > MAX_HTML_BYTES:
                raise ValueError('Pages response exceeds size limit')
            return data.decode('utf-8')
    finally:
        connection.close()


def check_live(root, sha):
    require_history(root)
    if git(root, 'rev-parse', 'HEAD') != sha:
        raise ValueError('Checkout HEAD must match the deployment SHA')
    expected = expected_board(root, sha, [])
    statuses, _ = expected
    if not statuses:
        raise ValueError('No daily receipts to verify')
    print(datetime.now(daily_status.KST).isoformat(), sha, PAGES)
    page = parse_page(fetch_pages(), sha)
    compare_board(page, expected, [d for d in statuses if statuses[d]['has_detail']], 'live')
    for day, row in statuses.items():
        if not row['has_detail']:
            print(day, 'live all', *(row[k] for k in RESULT), 'daily browser results unknown')
    from scripts.decision_topics import example_html
    if fetch_pages(example=True) != example_html():
        raise ValueError('Deployed decision-topics.html differs from the checkout')
    print('decision-topics.html matched', sha)
    return f'Pages matched daily receipts for {len(statuses)} dates'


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
    html = args.html.read_text(encoding='utf-8') if args.html else fetch_pages()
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
    writer = commands.add_parser('record', help='Record the end of a scheduled investigation before commit')
    writer.add_argument('--run-dir', type=Path, required=True)
    writer.add_argument('--finished-at', required=True, help='ISO 8601 timestamp with timezone')
    live = commands.add_parser('live', help='Check the deployed SHA against all committed daily receipts')
    live.add_argument('--sha', required=True)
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
        if args.command == 'pr':
            print(check_pr(root, args.base, args.head))
        elif args.command == 'record':
            print(record(root, args.run_dir, args.finished_at))
        elif args.command == 'live':
            print(check_live(root, args.sha))
        else:
            print(check_pages(root, args))
    except (ValueError, KeyError, TypeError, OSError, RuntimeError, HTTPException, subprocess.CalledProcessError) as error:
        parser.exit(1, f'Delivery check failed: {error}\n')


if __name__ == '__main__':
    main()
