"""Vivaldi Android/iOS seven-day archive discovery.

Reuse the Desktop layout and coverage checks without changing the shared HTML
parser (its exact hash pins the separately reviewed Chrome attribution policy).
"""
import re

from .html import links, rolling_archive_cards


VIVALDI_MOBILE_ARCHIVES = {
    'vivaldi-android': 'https://vivaldi.com/blog/android/',
    'vivaldi-ios': 'https://vivaldi.com/blog/ios/',
}
# Confirmed in official Android and iOS pages 1–3 on 2026-12-27, including
# shared Mobile release cards. These exact URLs are taxonomy, not articles.
VIVALDI_MOBILE_CATEGORY_URLS = frozenset({
    'https://vivaldi.com/blog/news/',
    *(base + suffix for base in VIVALDI_MOBILE_ARCHIVES.values()
      for suffix in ('', 'releases/', 'updates/', 'snapshots/')),
})


def mobile_article_pattern(source_id, registered):
    platform = source_id.removeprefix('vivaldi-')
    # Keep the registry constraint, intersected with this platform and
    # shared top-level article URLs. Preserve historical generic slugs.
    mobile = r'https://vivaldi\.com/blog/(?:' + platform + r'/)?[^/#?]+/$'
    return re.compile(r'(?=' + mobile + ')' + registered.pattern, registered.flags)


def mobile_archive_cards(tree, base, pattern):
    # Desktop's recognized-card/column, single-title, duplicate-link and
    # unknown-markup checks also apply to these official mobile archives.
    # Exclude confirmed taxonomy from its title/coverage candidate matcher,
    # then independently enforce the same *inside-card* category exception.
    categories = '|'.join(re.escape(url) for url in sorted(VIVALDI_MOBILE_CATEGORY_URLS))
    articles = re.compile(r'(?!(?:' + categories + r')$)' + pattern.pattern, pattern.flags)
    result = rolling_archive_cards(tree, base, 'vivaldi-desktop', articles)

    def is_card(node):
        return node.tag == 'article' or node.has_class('blogcard')

    cards = [next(parent for parent in reversed(list(node.ancestors())) if is_card(parent))
             for _, node, _ in result]
    titles = {id(card): title for card, (title, _, _) in zip(cards, result)}
    list_root = cards[0].parent
    if list_root.has_class('column') and list_root.parent is not None:
        # Even a one-card page must cover sibling columns in this row.
        # Desktop has already verified common parents/column layout.
        list_root = list_root.parent

    for url, _, node in links(tree, base):
        if not pattern.fullmatch(url):
            continue
        ancestors = list(node.ancestors())
        if any(parent.tag in {'nav', 'footer', 'header', 'aside'} for parent in ancestors):
            continue
        if list_root not in ancestors and not any(parent.tag in {'h2', 'h3'} for parent in ancestors):
            continue
        in_categories = False
        for parent in ancestors:
            if id(parent) in titles:
                if url == titles[id(parent)] or (in_categories and url in VIVALDI_MOBILE_CATEGORY_URLS):
                    break
                raise ValueError('Registered latest-list article link is outside the recognized cards')
            if parent.has_class('post-categories'):
                in_categories = True
        else:
            raise ValueError('Registered latest-list article link is outside the recognized cards')
    return result
