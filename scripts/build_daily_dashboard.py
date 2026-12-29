"""Build a portable homepage while preserving the full research explorer."""
from base64 import b64encode
import json
from pipeline.reporting.newsletter import (
    DASHBOARD, latest_reports, make_cards, make_issue, read, safe_url, source_owners,
)
from scripts.dashboard_topics import api_topic


def write_home(output, root, payload, reports, selection, *, features=(), sources=(), board_context=None):
    cards = make_cards(payload['events'], reports, payload['catalog'], source_owners(selection), root / 'dashboard')
    event_titles = {e['event_id']: e.get('title') for e in payload['events']}
    hidden = {c['id'] for c in cards if api_topic(c['title'], c['original'], event_titles.get(c['id']))}
    visible = [c for c in cards if c['id'] not in hidden]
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
            drafts.append(make_issue(day, visible, None, report))
    # Project archived stories for display without rewriting the published editions.
    for issue in editions.values():
        removed = [c for c in cards if c['day'] == issue['day'] and c['id'] in hidden]
        excluded = {s['id'] for s in issue['stories'] if s['id'] in hidden or api_topic(s['title'])}
        if removed or excluded:
            issue['stories'] = [s for s in issue['stories'] if s['id'] not in excluded]
            excluded.update(c['id'] for c in removed)
            issue['count'] = max(len(issue['stories']), issue['count'] - len(excluded))
            issue['pending'] = max(0, issue.get('pending', 0) - sum(c['title_pending'] for c in removed))
    from scripts.dashboard_collection import daily_board
    statuses, collected_cards = daily_board(root, features, sources)
    for card in collected_cards:
        if api_topic(card.get('title'), card.get('original'), excerpt=card.get('delta')):
            hidden.add(card['id'])
        entry = payload['catalog'].get('sources', {}).get(card['id'], {})
        card['media'].extend(m for m in entry.get('media', [])
                             if m['type'] in ('image', 'video') and safe_url(m['url']))
        # A device observation applies only to this card. Keep the release facts intact.
        if entry.get('device_test'):
            card['device_test'] = entry['device_test']
            card['condition'] = entry['condition']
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
    # Delivery checks compare the complete cards and receipts to the original effects.
    data = dict(card_context=context, cards=board_cards + collected_cards, detail_cards=detail_cards,
                api_topics=sorted(hidden),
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
