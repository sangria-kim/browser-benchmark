"""Detect explicit decision changes in complete, normalized document histories."""
import hashlib
import json
import sys
from html import escape
from typing import NamedTuple


CAPABILITIES = (
    'stable_document_ids', 'stable_item_ids', 'source_versions',
    'history_bounds', 'full_snapshots', 'explicit_states',
)
STATES = ('검토 중', '확정', '보류', '기각')


class InvalidInput(ValueError):
    """Only fixed codes can reach the error channel."""


class Item(NamedTuple):
    state: str
    text: str


def _fields(value, *required):
    if not isinstance(value, dict):
        raise InvalidInput('invalid_type')
    if set(required) - value.keys():
        raise InvalidInput('missing_field')
    if value.keys() - set(required):
        raise InvalidInput('unexpected_field')


def _identifier(value):
    if not isinstance(value, str) or not value or value.strip() != value or not value.isprintable():
        raise InvalidInput('invalid_id')
    return value


def _version(value):
    if type(value) is not int or value < 1:
        raise InvalidInput('invalid_version')
    return value


def _items(snapshot):
    if snapshot['complete'] is not True:
        raise InvalidInput('incomplete_snapshot')
    if not isinstance(snapshot['items'], list):
        raise InvalidInput('invalid_type')
    items = {}
    for row in snapshot['items']:
        _fields(row, 'item_id', 'state', 'text')
        key = _identifier(row['item_id'])
        if row['state'] not in STATES:
            raise InvalidInput('invalid_state')
        if not isinstance(row['text'], str) or not row['text'].strip():
            raise InvalidInput('invalid_text')
        item = Item(row['state'], row['text'])
        if items.setdefault(key, item) != item:
            raise InvalidInput('item_conflict')
    return items


def _history(document):
    _fields(document, 'document_id', 'first_version', 'last_version', 'snapshots')
    first = _version(document['first_version'])
    last = _version(document['last_version'])
    if first > last:
        raise InvalidInput('invalid_bounds')
    if not isinstance(document['snapshots'], list):
        raise InvalidInput('invalid_type')
    history = {}
    for snapshot in document['snapshots']:
        _fields(snapshot, 'version', 'complete', 'items')
        version = _version(snapshot['version'])
        if not first <= version <= last:
            raise InvalidInput('outside_bounds')
        items = _items(snapshot)
        if history.setdefault(version, items) != items:
            raise InvalidInput('version_conflict')
    # Counting distinct, in-range versions also catches missing endpoints.
    if len(history) != last - first + 1:
        raise InvalidInput('version_gap')
    return history


def _changes(history):
    previous = {}
    seen = set()
    for version in sorted(history):
        current = history[version]
        for key in sorted(previous.keys() | current.keys()):
            before, after = previous.get(key), current.get(key)
            if after is None:
                reason = 'deleted'
            elif before is None:
                reason = 'restored' if key in seen else 'first'
            elif before.state != after.state:
                reason = 'transition'
            else:
                reason = 'same_state'
            yield version, key, before, after, reason
        seen.update(current)
        previous = current


def _transitions(document_id, history):
    for version, key, before, after, reason in _changes(history):
        if reason != 'transition':
            continue
        identity = [document_id, key, version - 1, version, before.state, after.state]
        encoded = json.dumps(identity, separators=(',', ':')).encode('ascii')
        yield {
            'transition_key': hashlib.sha256(encoded).hexdigest(),
            'document_id': document_id, 'item_id': key,
            'from_version': version - 1, 'to_version': version,
            'from_state': before.state, 'to_state': after.state,
        }


def _result(errors):
    return {'errors': errors, 'completed': [], 'transitions': []}


def detect(data):
    """Validate all copies of a document before emitting any of its transitions."""
    if not isinstance(data, dict):
        return _result([{'code': 'invalid_type'}])
    capabilities = data.get('capabilities')
    missing = [key for key in CAPABILITIES
               if not isinstance(capabilities, dict) or capabilities.get(key) is not True]
    if missing:
        return _result([{'code': 'unverified', 'capabilities': missing}])
    try:
        _fields(data, 'capabilities', 'documents')
        _fields(capabilities, *CAPABILITIES)
        if not isinstance(data['documents'], list):
            raise InvalidInput('invalid_type')
        if not data['documents']:
            raise InvalidInput('empty_batch')
    except InvalidInput as error:
        return _result([{'code': str(error)}])

    result = _result([])
    groups = {}
    for index, doc in enumerate(data['documents']):
        try:
            if not isinstance(doc, dict) or 'document_id' not in doc:
                raise InvalidInput('invalid_id')
            groups.setdefault(_identifier(doc['document_id']), []).append(index)
        except InvalidInput as error:
            result['errors'].append({'code': str(error), 'indexes': [index]})

    for document_id, indexes in sorted(groups.items()):
        try:
            history = _history(data['documents'][indexes[0]])
            for index in indexes[1:]:
                if _history(data['documents'][index]) != history:
                    raise InvalidInput('document_conflict')
        except InvalidInput as error:
            result['errors'].append({'code': str(error), 'indexes': indexes})
            continue
        result['completed'].append(document_id)
        result['transitions'].extend(_transitions(document_id, history))
    return result


def _unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise InvalidInput('duplicate_json_key')
        obj[key] = value
    return obj


def _reject_constant(_):
    raise InvalidInput('invalid_json')


def main():
    try:
        data = json.loads(sys.stdin.buffer.read().decode('utf-8'),
                          object_pairs_hook=_unique_object, parse_constant=_reject_constant)
        result = detect(data)
    except InvalidInput as error:
        result = _result([{'code': str(error)}])
    except (ValueError, RecursionError):
        result = _result([{'code': 'invalid_json'}])
    print(json.dumps(result))
    return 1 if result['errors'] else 0


def example_html():
    """Render only this fixed example. No caller or dashboard data enters the page."""
    original = '새 탭에서 독서 목록을 표시한다.'
    edited = '새 탭 상단에 독서 목록을 표시한다.'
    history = {
        1: {'sample': Item('검토 중', original)},
        2: {'sample': Item('확정', original)},
        3: {'sample': Item('확정', edited)},
        4: {},
        5: {'sample': Item('검토 중', edited)},
    }
    reasons = {
        'first': '처음 등록해 비교할 이전 상태가 없습니다.',
        'transition': '문장은 같지만 상태가 바뀌었습니다.',
        'same_state': '문장만 바뀌고 상태는 그대로입니다.',
        'deleted': '항목이 삭제되어 비교를 중단합니다.',
        'restored': '복원한 항목은 이 버전부터 다시 비교합니다.',
    }
    rows = []
    for version, _, before, after, reason in _changes(history):
        change = reason == 'transition'
        states = f'{before.state if before else "없음"} → {after.state if after else "없음"}'
        sentence = escape(after.text) if after else '항목 없음'
        rows.append(f"""
        <li class="{'change' if change else ''}">
          <span>버전 {version}</span>
          <div><strong>{states}</strong><p>{sentence}</p>
            <small>{'전환 감지' if change else '제외'} · {reasons[reason]}</small>
          </div>
        </li>""")
    return """<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>의사결정 상태 전환 예시</title>
<style>
* {box-sizing:border-box}
body {margin:0;background:#f6f8fb;color:#17283d;font:1rem/1.65 system-ui,sans-serif;word-break:keep-all}
main {max-width:46rem;margin:auto;padding:clamp(2rem,6vw,4rem) 1rem}
header {color:#086454;font-weight:700}
h1 {font-size:clamp(1.65rem,5vw,2.4rem);letter-spacing:-.04em;margin:.25rem 0}
p {margin:.2rem 0}
ol {padding:0;margin:1.7rem 0;list-style:none;background:white;border:1px solid #dbe3eb;border-radius:1rem;overflow:hidden}
li {display:grid;grid-template-columns:5rem 1fr;padding:1.2rem;border-left:.3rem solid transparent}
li + li {border-top:1px solid #e0e7ee}
span, small, footer {color:#4c5e75;font-size:.92rem}
strong {font-size:1.15rem}
.change {background:#e2f7ef;border-left-color:#078360}
.change strong, .change small {color:#075640;font-weight:700}
@media (max-width:30rem) {li {display:block;padding:1rem} span {display:block;margin-bottom:.25rem}}
</style>
</head>
<body>
<main>
<header>합성 예시 · 실제 수집기 미연결</header>
<h1>의사결정 상태 전환</h1>
<p>문장이 같아도 상태가 바뀌면 전환으로 감지합니다.
한 항목의 기록을 바로 앞 버전과 비교해 보세요.</p>
<ol>""" + ''.join(rows) + """
</ol>
<footer>문서와 항목의 ID가 같아야 비교할 수 있습니다.
전체 이력에 빠진 버전이 있으면 해당 문서의 판정을 보류합니다.</footer>
</main>
</body>
</html>
"""


if __name__ == '__main__':
    sys.exit(main())
