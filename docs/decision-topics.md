# 의사결정 상태 전환 감지

같은 문서에서 같은 항목의 상태가 바뀌면 전환 후보를 생성한다.
문장이 그대로이거나 상태와 함께 바뀌어도 감지한다.
기존 키워드 추출은 그대로 유지한다. 이 도구는 실제 수집기와 연결되지 않았다.

## 로컬 실행

저장소 루트에서 Python 3.9 이상으로 [감지 모듈](../scripts/decision_topics.py)을 실행한다.
다음 예시는 합성 데이터다. UTF-8 JSON 한 건을 표준 입력으로 전달한다.

```sh
python3 scripts/decision_topics.py <<'JSON'
{
  "capabilities": {
    "stable_document_ids": true,
    "stable_item_ids": true,
    "source_versions": true,
    "history_bounds": true,
    "full_snapshots": true,
    "explicit_states": true
  },
  "documents": [{
    "document_id": "sample",
    "first_version": 1,
    "last_version": 2,
    "snapshots": [
      {"version": 1, "complete": true, "items": [
        {"item_id": "a", "state": "검토 중", "text": "새 탭에서 독서 목록을 표시한다."}
      ]},
      {"version": 2, "complete": true, "items": [
        {"item_id": "a", "state": "확정", "text": "새 탭에서 독서 목록을 표시한다."}
      ]}
    ]
  }]
}
JSON
```

실행하면 표준 출력에 JSON 한 건이 나온다. 위 예시에서는 `completed`에 `sample`이 들어간다.
`errors`는 비어 있다. `transitions`에는 버전 1의 검토 중에서 버전 2의 확정으로 바뀐 후보가 한 건 있다.

## 연동 전 확인

원본 제공자가 다음 조건을 보장하는지 먼저 확인한다. 확인한 항목에만 `true`를 지정한다.
도구는 공급자의 보증을 직접 확인할 수 없다. 한 조건이라도 불확실하면 전체 판정을 중단한다.

| 조건 | 필요한 근거 |
| --- | --- |
| `stable_document_ids` | 문서마다 바뀌거나 재사용되지 않는 ID가 있다. |
| `stable_item_ids` | 문서 안에서 각 항목에 고유한 ID가 있다. 문장을 편집해도 ID가 유지된다. 다른 항목에 ID를 재사용하지 않는다. |
| `source_versions` | 원본 버전이 1씩 증가한다. 수집 시각이나 입력 순서로 대체하지 않는다. |
| `history_bounds` | 원본에서 최초 버전과 조사 기준의 최종 버전을 확인할 수 있다. 수집한 목록의 최솟값과 최댓값으로 추정하지 않는다. |
| `full_snapshots` | 각 버전의 모든 항목을 확인할 수 있다. 일부 항목만 받은 경우 `complete`를 `true`로 지정하지 않는다. |
| `explicit_states` | 각 항목에 명시된 상태가 있다. 본문에서 추측하지 않는다. |

예시의 모든 필드는 필수다. 추가 필드는 허용하지 않는다. `documents`에는 문서가 하나 이상 있어야 한다.
ID는 앞뒤 공백이 없는 비어 있지 않은 인쇄 가능 문자열이다. 버전은 양의 정수다.
`first_version`부터 `last_version`까지 두 경계를 모두 포함한다.
`text`는 공백 외 문자가 있는 문자열이다. `state`는 `검토 중`, `확정`, `보류`, `기각` 중 하나다.

## 판정과 재수집

- 전체 이력을 먼저 검증한다. 같은 문서, 버전, 항목의 동일한 사본은 한 번만 처리한다. 목록 순서는 무관하다. 문서별로 여러 조각을 합쳐 이력을 채우지 않는다.
- 인접한 두 버전에 같은 항목이 있고 상태가 다를 때만 후보를 생성한다. 첫 등록과 본문만 바꾼 편집은 제외한다.
- 완전한 스냅샷에서 사라진 항목은 삭제로 본다. 빈 `items` 배열은 모든 항목이 없는 경우다. 복원 시 이전 비교를 이어 가지 않는다. 복원 다음 버전부터 다시 비교한다.
- 성공한 문서 ID는 `completed`에 남는다. 후보는 문서 ID, 도착 버전, 항목 ID 순으로 정렬한다.
  각 후보에 `document_id`, `item_id`, `from_version`, `to_version`, `from_state`, `to_state`와 이 순서의 JSON 배열로 계산한 SHA-256 값 `transition_key`를 포함한다.
  배열은 Python `json.dumps`의 `ensure_ascii=True`, `separators=(',', ':')`로 직렬화한다.
- 재수집하면 같은 키가 나온다. 상태가 돌아갔다가 다시 바뀌면 버전이 달라 새 키가 나온다. 실행 간 중복 발행을 막으려면 소비자가 처리한 키를 저장하고 확인해야 한다.

## 실패 처리

전체 성공은 종료 코드 0이다. 오류가 하나라도 있으면 종료 코드 1로 끝난다.
`errors`에서 각 오류의 `code`를 확인한다. 입력 전체 오류는 모든 후보를 차단한다.

| 범위 | 코드와 의미 |
| --- | --- |
| 전체 | `invalid_json`은 JSON을 읽을 수 없는 경우다. `duplicate_json_key`는 객체 키가 중복된 경우다. |
| 전체 | `unverified`는 확인되지 않은 조건을 `capabilities`에 나열한다. `empty_batch`는 문서가 없는 경우다. |
| 해당 객체 | `invalid_type`, `missing_field`, `unexpected_field`는 자료형, 필수 필드, 추가 필드 오류다. |
| 문서 | `invalid_id`, `invalid_version`, `invalid_state`, `invalid_text`는 해당 값이 유효하지 않은 경우다. |
| 문서 | `invalid_bounds`는 경계 역전, `outside_bounds`는 범위 이탈, `version_gap`은 버전 누락, `incomplete_snapshot`은 완전성 미확인이다. |
| 문서 | `item_conflict`, `version_conflict`, `document_conflict`는 각각 한 버전의 같은 항목, 같은 버전의 스냅샷, 같은 문서의 전체 이력이 서로 다른 경우다. |

문서 오류에는 `documents`의 0부터 시작하는 위치 목록 `indexes`를 표시한다.
같은 문서의 사본 하나라도 검증에 실패하면 그 문서의 모든 후보를 제외한다. 정상 문서의 결과는 유지한다.

입력 원문은 출력하지 않는다. 출력에 포함되는 ID와 상태도 로컬에서만 처리한다.
실제 입력과 결과는 저장소나 공개 빌드에 넣지 않는다.
[dashboard 빌드](../scripts/build_dashboard.py)는 고정된 합성 이력으로만 `decision-topics.html`을 생성한다.
