"""Private, revision-bound candidate decisions; public receipts remain authoritative."""
from contextlib import contextmanager
import os
from pathlib import Path
import stat

from pipeline import browser_status, daily_status, weekly_status
from pipeline.run_daily import digest, durable, encoded, read, require_external, run_lock
from pipeline.temporal import instant

VERSION = 1
LEDGER = 'classification-progress.json'
FIELDS = ('source_id', 'source_item_id', 'revision_id')


def policy_fingerprint(root):
    path = root / 'docs/collection-policy.md'
    return digest(encoded(dict(version=VERSION, policy=digest(path.read_bytes()) if path.exists() else None)))


def safe_private(root, private):
    path = Path(private).absolute()
    require_external(root, path.resolve())
    for parent in (path, *path.parents):
        if parent.is_symlink():
            raise ValueError('Linked private workspace')
    if not path.is_dir() or path.stat().st_uid != os.getuid():
        raise ValueError('Invalid private workspace owner')
    return path.resolve()


def private_file(work, name):
    path = browser_status.safe_path(work, name)
    if path.exists() and (not stat.S_ISREG(path.stat().st_mode) or path.stat().st_uid != os.getuid()):
        raise ValueError('Invalid private file owner or type')
    return path


@contextmanager
def locked(repository, private_dir):
    root = Path(repository).resolve()
    private = safe_private(root, private_dir)
    # Match the existing writers. No recovery or initialization before ownership.
    with run_lock(private), run_lock(root):
        yield root, private


def _ledger_origin(root, private, previous, state):
    """Only the direct managed parent can supply decisions from another worktree."""
    from pipeline.comparison_state import MARKER
    from pipeline.worktree_pool import verify_import_base
    if not os.path.lexists(private / MARKER):
        return root
    managed = private.parent.parent
    pool = managed / 'pool'
    if (private.parent != managed / 'runs' or previous.parent != private.parent
            or root != pool / 'trees' / private.name
            or private_file(previous, MARKER).read_bytes() != b'1\n'
            or private_file(private, MARKER).read_bytes() != b'1\n'):
        raise ValueError('Ledger is outside the managed collection')
    current = read(private_file(managed / 'records', private.name + '.json'))
    parent = read(private_file(managed / 'records', previous.name + '.json'))
    origin = pool / 'trees' / previous.name
    old_state = read(private_file(previous, 'feature-run.json'))
    if (current.get('parent') != previous.name or current.get('repository') != str(root)
            or parent.get('repository') != str(origin)):
        raise ValueError('Use the direct parent ledger for this managed run')
    for descriptor, checkpoint in ((current, state), (parent, old_state)):
        if (descriptor['commit'] != checkpoint['base_commit'] or descriptor['commit'] != checkpoint['code_commit']
                or any(descriptor[k] != v for k, v in producer(checkpoint).items())):
            raise ValueError('Changed managed ledger producer')
    # The parent may already have been returned. Only use the child to read
    # config and policy once their pinned Git versions have been compared.
    verify_import_base(root, pool / 'store.git', private.name, previous.name,
                       current['commit'], parent['commit'])
    return origin


def context(root, private, *, origin=None):
    from pipeline import collect
    state = read(private_file(private, 'feature-run.json'))
    if state.get('repository') != str(origin or root) or state.get('run_id') != private.name:
        raise ValueError('Different private collection identity')
    if state.get('mode') not in browser_status.MODES:
        raise ValueError('Stage progress requires a scheduled collection')
    work = private / 'work'
    cleaned = state.get('status') in ('cleaning', 'saved') and not work.exists()
    if cleaned:
        scope = collect.browser_scope(root, state)[0]
        pin = None
    else:
        if work.stat().st_uid != os.getuid():
            raise ValueError('Invalid private workspace owner')
        collect.verify_workspace(work, state)
        pin = collect.collection_pin(root, work, state)
        scope = pin['scope'] if pin else collect.browser_scope(root, state)[0]
    if state['registry'] != collect.file_digest(root / 'config/sources.yml'):
        raise ValueError('Collection registry changed')
    identity = dict(scope=scope, sources=sorted(state['sources']), policy=policy_fingerprint(root))
    if state.get('classification_policy', identity['policy']) != identity['policy']:
        raise ValueError('Classification policy changed; use a fresh collection')
    return state, work, pin, identity, cleaned


def producer(state):
    return {key: state[key] for key in ('run_id', 'workspace_id', 'config_hash', 'code_commit', 'base_commit')}


def key(row):
    return tuple(row[field] for field in FIELDS)


def classification(entries):
    return dict(dispositions=[{field: row[field] for field in (*FIELDS, 'disposition')} for row in entries],
                decisions=[choice for row in entries for choice in row['decisions']])


def validate_entries(entries, identity):
    if not isinstance(entries, list):
        raise ValueError('Invalid classification ledger entries')
    seen = set()
    for row in entries:
        if (not isinstance(row, dict) or set(row) != {*FIELDS, 'browser', 'disposition', 'decisions'}
                or not all(isinstance(row.get(field), str) and row[field] for field in (*FIELDS, 'browser'))
                or row['source_id'] not in identity['scope']['expected'].get(row['browser'], [])
                or row['source_id'] not in identity['sources'] or key(row) in seen):
            raise ValueError('Invalid or repeated classification ledger identity')
        seen.add(key(row))
        daily_status.classified_decisions(classification([row]), {key(row)})
        validate_choices(row['decisions'])


def validate_choices(choices, candidates=None):
    allowed = {'source_item_id', 'revision_id', 'canonical_key', 'title', 'change_kind', 'evidence_quote'}
    seen = set()
    for choice in choices:
        if (set(choice) - allowed or not all(isinstance(choice.get(field), str) and choice[field].strip()
                for field in ('source_item_id', 'revision_id', 'canonical_key', 'title'))
                or choice.get('change_kind') not in ('product_change', 'evidence_only')):
            raise ValueError('Incomplete private feature decision')
        ident = (choice['source_item_id'], choice['revision_id'], choice['canonical_key'])
        if ident in seen:
            raise ValueError('Repeated feature decision')
        seen.add(ident)
        if candidates is not None:
            from pipeline.collectors.browser.collector import EXCERPT_LIMIT
            row = candidates[ident[:2]]
            excerpt = row['evidence']['excerpt']
            quote = choice.get('evidence_quote', excerpt)
            if (len(excerpt) == EXCERPT_LIMIT and 'evidence_quote' not in choice
                    or not isinstance(quote, str) or not quote.strip() or len(quote) > 1200
                    or quote not in row.get('classification_text', excerpt)):
                raise ValueError('Private decision requires a valid evidence quote')


def load_ledger(work, state, identity):
    path = private_file(work, LEDGER)
    if not path.exists():
        return dict(version=VERSION, identity=identity, producer=producer(state), entries=[])
    value = read(path)
    if (not isinstance(value, dict) or set(value) != {'version', 'identity', 'producer', 'entries', 'checksum'}
            or value['version'] != VERSION or value['identity'] != identity
            or value['producer'] != producer(state)
            or value['checksum'] != digest(encoded({k: v for k, v in value.items() if k != 'checksum'}))):
        raise ValueError('Classification ledger identity or checksum mismatch')
    validate_entries(value['entries'], identity)
    return value


def verified_sources(root, work, state, identity, *, cleaned=False, browser=None):
    from pipeline import collect
    from pipeline.item_publication import checked_source
    sources, _ = collect.registered_sources(root, None, mode=state['mode'])
    states, inventory, candidates = {}, set(), {}
    attempted = state.get('attempted_sources')
    for source in sources:
        if browser is not None and source['browser'] != browser:
            continue
        sid = source['source_id']
        result = state.get('source_results', {}).get(sid)
        if cleaned or not state.get('browser_pin'):
            states[sid] = 'unknown'
        elif result and result.get('status') == 'complete':
            # A partial sibling does not invalidate this independently sealed source.
            current = collect.candidate_inventory(work, state, [source], checkpointed=True)
            rows = checked_source(work, state, sid)
            if any((item, revision) in candidates for _, item, revision in current):
                raise ValueError('Ambiguous private candidate identity')
            inventory.update(current)
            candidates.update({(row['source_item_id'], row['revisions'][-1]['revision_id']): row for row in rows})
            states[sid] = 'complete'
        elif result or attempted is not None and sid in attempted:
            states[sid] = 'incomplete'
        elif attempted is not None:
            states[sid] = 'unattempted'
        else:
            states[sid] = 'unknown'
    return states, inventory, candidates


def existing_feature_keys(root):
    from pipeline.collect import FEATURE_CATALOG
    path = root / FEATURE_CATALOG
    return {(row['browser'], row['canonical_key']) for row in read(path)} if path.exists() else set()


def has_missing_evidence_target(choices, browser, features):
    return any(choice['change_kind'] == 'evidence_only'
               and (browser, choice['canonical_key']) not in features for choice in choices)


def active_entries(ledger, inventory, candidates, browser=None, *, features=None):
    active, excluded = [], []
    for row in ledger['entries']:
        if browser is not None and row['browser'] != browser:
            continue
        if key(row) not in inventory:
            reason = 'Latest verified source revision does not match'
        else:
            validate_choices(row['decisions'], candidates)
            if features is None or not has_missing_evidence_target(row['decisions'], row['browser'], features):
                active.append(row)
                continue
            reason = 'Evidence-only decisions require an existing feature'
        excluded.append(dict(browser=row['browser'], **{field: row[field] for field in FIELDS}, reason=reason))
    return active, excluded


def preflight(root, work, state, scope, browser, states, inventory, entries, detail):
    """Apply deterministic publication checks to available decisions without publishing."""
    from pipeline import collect
    if detail is not None:
        browser_status.check_continuation(root, detail['scope'], scope)
        browser_status.check_aggregate(root, detail, {})
    outcome = (detail or {}).get('browsers', {}).get(browser, {})
    previous = outcome.get('effects', [])
    value = classification(entries)
    source_ids = [sid for sid in scope['expected'][browser] if states[sid] == 'complete']
    complete = len(source_ids) == len(scope['expected'][browser]) and len(entries) == len(inventory)
    decisions = collect.browser_classified_decisions(value, inventory, previous, complete=complete)
    if outcome.get('status') == 'complete':
        if complete and outcome['classification'] != browser_status.value_hash(value):
            raise ValueError('This browser already has a different final classification')
        return
    if decisions or complete:
        sources, _ = collect.registered_sources(root, source_ids, mode=state['mode'])
        collect.browser_classified_delta(root, work, state, sources, browser, decisions, previous, inventory,
                                         complete=complete)


def complete_classification(root, private, state, work, browser):
    """Called under the existing private/repository writer locks, before finalization."""
    _, _, pin, identity, cleaned = context(root, private)
    if pin is None or cleaned or browser not in identity['scope']['expected']:
        raise ValueError('Saved decisions require a pinned scheduled browser')
    states, inventory, candidates = verified_sources(root, work, state, identity, browser=browser)
    if any(states[sid] != 'complete' for sid in identity['scope']['expected'][browser]):
        raise ValueError('Browser requires every pinned source complete at this cutoff')
    ledger = load_ledger(work, state, identity)
    active, _ = active_entries(ledger, inventory, candidates, browser)
    value = classification(active)
    expected = {entry for entry in inventory if entry[0] in identity['scope']['expected'][browser]}
    daily_status.classified_decisions(value, expected)
    return value


def record(repository, private_dir, browser, input_path):
    """Merge explicit partial decisions or an explicit, verified earlier-run ledger."""
    from pipeline import collect
    with locked(repository, private_dir) as (root, private):
        state, work, pin, identity, cleaned = context(root, private)
        if pin is None or cleaned or browser not in identity['scope']['expected']:
            raise ValueError('Private decisions require a pinned scheduled browser')
        states, inventory, candidates = verified_sources(root, work, state, identity, browser=browser)
        try:
            collect.browser_baseline(root, work, state, pin)
        except ValueError:
            # Preserve old pinned candidates and private work; publication still requires a fresh baseline.
            bound = False
        else:
            bound = True
        features = existing_feature_keys(root) if bound else None
        expected = {entry for entry in inventory if entry[0] in identity['scope']['expected'][browser]}
        ledger = load_ledger(work, state, identity)
        path = Path(input_path).absolute()
        if path.is_symlink():
            raise ValueError('Linked classification input')
        incoming = read(path)
        excluded = []
        if isinstance(incoming, dict) and 'version' in incoming:
            if path.name != LEDGER or path.parent.name != 'work':
                raise ValueError('Import the original private classification ledger explicitly')
            old_private = safe_private(root, path.parent.parent)
            if old_private == private:
                raise ValueError('Import requires a different verified run')
            with run_lock(old_private):
                origin = _ledger_origin(root, private, old_private, state)
                old_state, old_work, old_pin, old_identity, old_cleaned = context(root, old_private, origin=origin)
                if old_cleaned or old_pin is None or old_identity != identity:
                    raise ValueError('Imported ledger scope differs from this collection')
                old = load_ledger(old_work, old_state, old_identity)
                _, old_inventory, old_candidates = verified_sources(
                    root, old_work, old_state, old_identity, browser=browser)
                rows, stale = active_entries(old, old_inventory, old_candidates, browser)
                excluded.extend(stale)
                entries, stale = active_entries(dict(entries=rows), expected, candidates, browser, features=features)
                excluded.extend(stale)
        else:
            daily_status.classified_decisions(incoming, expected, complete=False)
            validate_choices(incoming['decisions'], candidates)
            entries = [dict(row, browser=browser, decisions=sorted(
                [choice for choice in incoming['decisions']
                 if (choice['source_item_id'], choice['revision_id']) == (row['source_item_id'], row['revision_id'])],
                key=lambda choice: choice['canonical_key'])) for row in incoming['dispositions']]
        merged = {key(row): row for row in ledger['entries']}
        added = 0
        for row in entries:
            ident = key(row)
            if ident in merged and merged[ident] != row:
                raise ValueError('Conflicting private candidate decision; original ledger preserved')
            if ident not in merged:
                merged[ident] = row
                added += 1
        ledger = dict(version=VERSION, identity=identity, producer=producer(state),
                      entries=[merged[ident] for ident in sorted(merged)])
        validate_entries(ledger['entries'], identity)
        if bound:
            active, _ = active_entries(ledger, expected, candidates, browser)
            detail_path = browser_status.detail_path(state['mode'], state['cutoff'])
            detail = browser_status.read_current(root, detail_path)
            preflight(root, work, state, identity['scope'], browser, states, expected, active, detail)
        path = private_file(work, LEDGER)
        ledger['checksum'] = digest(encoded(ledger))
        if not path.exists() or read(path) != ledger:
            durable(path, encoded(ledger))
        return dict(recorded=added, reused=len(entries) - added, excluded=excluded)


def progress(repository, private_dir):
    """Read verified stages without HTTP, recovery, ledger creation or public writes."""
    from pipeline import collect
    with locked(repository, private_dir) as (root, private):
        state, work, pin, identity, cleaned = context(root, private)
        states, inventory, candidates = verified_sources(root, work, state, identity, cleaned=cleaned)
        ledger = load_ledger(work, state, identity) if not cleaned else dict(entries=[])
        scope = identity['scope']
        from pipeline import receipt_history
        detail_path = browser_status.detail_path(state['mode'], state['cutoff'])
        receipt_history.verify_publication(root, detail_path)
        detail = browser_status.read_current(root, detail_path)
        whole = None
        if state['mode'] == 'daily':
            _, whole = daily_status.read_current(root, state['cutoff'])
        elif state['mode'] == 'weekly_reconcile':
            whole = weekly_status.read_current(root, state['cutoff'])
        if detail is not None:
            browser_status.check_continuation(root, detail['scope'], scope)
            browser_status.check_aggregate(root, detail, {})
            from pipeline.normalize import validate_graph
            browser_status.check_effects(detail, browser_status.effect_index(validate_graph(root)))
        if whole is not None and state['mode'] == 'weekly_reconcile':
            browser_status.check_continuation(root, whole['scope'], scope)
        blocked = []
        if pin is not None:
            try:
                collect.browser_baseline(root, work, state, pin)
            except ValueError as error:
                blocked.append(str(error))
        else:
            blocked.append('No active pinned publication workspace')
        active, excluded = active_entries(ledger, inventory, candidates,
                                          features=existing_feature_keys(root) if not blocked else None)
        rows = {}
        for browser, sources in scope['expected'].items():
            known = {entry for entry in inventory if entry[0] in sources}
            decisions = [row for row in active if row['browser'] == browser]
            complete = all(states[sid] == 'complete' for sid in sources)
            classified = complete and len(decisions) == len(known)
            published = (detail is not None and detail['browsers'][browser]['status'] == 'complete'
                         or whole is not None and whole.get('status', 'complete') == 'complete')
            reasons = [] if published else list(blocked)
            if not published and not complete:
                reasons.append('Required sources are not all verified')
            if not published and not classified:
                reasons.append('Candidate classification is incomplete')
            if not published and classified and not blocked:
                try:
                    preflight(root, work, state, scope, browser, states, known, decisions, detail)
                except ValueError as error:
                    reasons.append(str(error))
                    classified = False
            exact_count = len(decisions) if classified or not published else None
            rows[browser] = dict(sources={sid: states[sid] for sid in sources},
                known_candidates=len(known), total_candidates=len(known) if complete else None,
                recorded_candidates=len(decisions), classified_candidates=exact_count,
                remaining_known_candidates=len(known) - len(decisions) if exact_count is not None else None,
                classification_complete=bool(classified or published),
                classification_basis='public_receipt' if published else 'private_ledger',
                published=bool(published), publication_blockers=reasons)
        return dict(mode=state['mode'], cutoff=scope['cutoff'],
            sources=dict(required=len(states), **{name: list(states.values()).count(name)
                for name in ('complete', 'incomplete', 'unattempted', 'unknown')}),
            classification=dict(known_candidates=len(inventory),
                total_candidates=len(inventory) if all(value == 'complete' for value in states.values()) else None,
                recorded_candidates=len(active),
                classified_candidates=len(active) if all(row['classified_candidates'] is not None for row in rows.values()) else None,
                completed_browsers=sum(row['classification_complete'] for row in rows.values()),
                required_browsers=len(rows)),
            publication=dict(completed_browsers=sum(row['published'] for row in rows.values()), required_browsers=len(rows),
                             pending_browsers=[name for name, row in rows.items() if not row['published']]),
            browsers=rows, excluded=excluded)
