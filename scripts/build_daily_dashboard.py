"""Build a portable homepage while preserving the full research explorer."""
from base64 import b64encode
import json
from pipeline.reporting.newsletter import DASHBOARD, latest_reports, make_cards, make_issue, read, source_owners


def write_home(output, root, payload, reports, selection, *, features=(), sources=(), board_context=None):
    cards = make_cards(payload['events'], reports, payload['catalog'], source_owners(selection), root / 'dashboard')
    daily = DASHBOARD / 'daily'
    current = latest_reports(reports)
    initial = root / 'dashboard/daily/initial-issues.json'
    editions = {(i['day'], i['revision']): i for i in read(initial)} if initial.is_file() else {}
    archives = sorted(root.glob('reports/generated/*/newsletter-r*.json'))
    archives.extend(sorted(root.glob('dashboard/daily/editions/*/newsletter-r*.json')))
    for archive in archives:
        issue = read(archive)
        editions[issue['day'], issue['revision']] = issue
    drafts = []
    for day in sorted({c['day'] for c in cards} | set(current), reverse=True):
        report = current.get(day)
        key = (day, report['revision'] if report else 0)
        if key not in editions:
            drafts.append(make_issue(day, cards, None, report))
    from scripts.dashboard_collection import daily_board
    statuses, collected_cards = daily_board(root, features, sources)
    # Keep the legacy board where no matching per-browser receipt exists.
    # Do not feed unreviewed collection cards into the editorial newsletter.
    board_cards, detail_cards = [], []
    for card in cards:
        if statuses.get(card['day'], {}).get('has_detail'):
            # Newsletter stories still refer to these original card IDs.
            detail_cards.append(card)
        else:
            board_cards.append(card)
    from scripts.official_screenshots import attach_screenshots
    attach_screenshots(root, output, board_cards + collected_cards + detail_cards)
    # Context is separate from daily cards and frozen newsletter stories.
    context = {card['id']: board_context(card) for card in cards} if board_context else {}
    data = dict(card_context=context, cards=board_cards + collected_cards, detail_cards=detail_cards,
                daily_status=statuses, drafts=drafts,
                issues=sorted(editions.values(), key=lambda i: (i['day'], i['revision']), reverse=True),
                source=payload['source'])
    encoded = json.dumps(data, ensure_ascii=False, separators=(',', ':')).replace('<', r'\u003c')
    html = (daily / 'page.html').read_text()
    html = html.replace('<!--STYLE-->', (daily / 'style.css').read_text())
    # Keep both header themes and the light favicon in the standalone preview.
    for theme in ('light', 'dark'):
        logo = b64encode((daily / f'logo-{theme}.svg').read_bytes()).decode('ascii')
        html = html.replace(f'<!--LOGO_{theme.upper()}-->', 'data:image/svg+xml;base64,' + logo)
    html = html.replace('<!--APP-->', (daily / 'app.js').read_text())
    (output / 'index.html').write_text(html.replace('<!--DATA-->', encoded))
