# 공개 데이터 빠른 시작

**날짜별 결과는 상태 파일부터, 기능 검색은 카탈로그부터 읽으세요.** 대시보드 카드 수는 수집 건수가 아닙니다. 수집 데이터는 [공개 allowlist](../config/public-dataset-allowlist.json)가 정한 경로와 형식을 사용합니다.

## 날짜별 결과: 저장소 복제 없이 읽기

1. [main의 커밋 목록](https://github.com/sangria-kim/browser-benchmark/commits/main/)에서 읽을 커밋 SHA를 하나 정합니다. 이후 모든 파일을 같은 SHA에서 읽습니다.
2. [일일 상태 예시][day]처럼 `data/daily-status/YYYY-MM-DD.json`을 한국 날짜로 찾습니다.
3. [브라우저별 상태 예시][browser]처럼 상태의 `cutoff`를 UTC로 변환해 `data/browser-status/daily/<UTC 시각>.json`을 찾습니다. 12월 5일 07:00 KST는 12월 4일 22:00 UTC입니다.

| 결과 | 표시 |
| --- | --- |
| 파일 없음 | 결과 미반영. 이전 날짜로 대체하지 않습니다. |
| `incomplete` | 수집 미완료. 전체 건수는 `null`. 개별 완료 브라우저의 건수와 확인된 기능은 표시할 수 있습니다. |
| `complete`, `change_count: 0` | 기능 변경 없음. 근거만 보강한 기능은 포함될 수 있습니다. |
| `complete`, 양의 `change_count` | 확인된 실질 변경 기능 수. 같은 기능은 한 번만 셉니다. |

고정 예시: [allowlist][allowlist] → [12월 5일 전체 상태][day] → [브라우저별 상태][browser]. 전체 미완료, Chrome 1건, Edge·Whale 0건, Firefox·Safari 미완료. 변경 근거는 [GPC 기능][feature]과 [기록 당시 출처 리비전][evidence]에서 확인합니다.

- 날짜별 근거는 `effects[].feature_id`, `item`, `revision`으로 연결합니다. 당시 리비전을 현재 최신 리비전으로 대체하지 않습니다.
- 일일과 주간은 별도입니다. 주간은 `data/weekly-status/` 또는 `data/browser-status/weekly_reconcile/`에서 읽습니다. `scope.mode`와 명시된 조사 구간을 확인하고 일일 결과와 합산하지 않습니다.

## 기능 검색: 필요한 근거만 읽기

1. [기능 카탈로그](../data/catalog/features/catalog.json)를 먼저 읽습니다. 브라우저·기능명으로 검색하고 `feature_id`를 보존합니다.
2. 선택한 기능의 `source_item_ids`만 가져옵니다. `data/source-items/*/*.json`은 근거의 **검색 범위**이지, 모든 파일을 반입하라는 뜻이 아닙니다.
3. 현재 기능의 근거는 `source_revision_ids[출처 ID]`의 마지막 리비전을 사용합니다. 리비전이 없으면 고정한 커밋의 출처로 표시합니다. 버전·플랫폼·공개 상태는 공식 근거가 없으면 미확인으로 남깁니다.

반복해서 검색한다면 소비 환경에서 `source_item_id → 파일 경로` 색인을 만들고, 읽은 커밋 SHA와 함께 저장하세요. 같은 SHA에서는 다시 만들지 않습니다. 원본 근거 전체를 챗봇에 넘기지 않고 카탈로그와 필요한 공식 링크만 전달하면 됩니다.

[공개 데이터 재사용 규칙](../README.md#공개-데이터-재사용) · [공개 데이터 계약](dataset-contract.md)

[allowlist]: https://raw.githubusercontent.com/sangria-kim/browser-benchmark/8a7fd681953e0ef9218defb6a1643dd3e9252694/config/public-dataset-allowlist.json
[day]: https://raw.githubusercontent.com/sangria-kim/browser-benchmark/8a7fd681953e0ef9218defb6a1643dd3e9252694/data/daily-status/2026-12-05.json
[browser]: https://raw.githubusercontent.com/sangria-kim/browser-benchmark/8a7fd681953e0ef9218defb6a1643dd3e9252694/data/browser-status/daily/2026-12-04T220000.000000Z.json
[feature]: https://github.com/sangria-kim/browser-benchmark/blob/8a7fd681953e0ef9218defb6a1643dd3e9252694/data/catalog/features/catalog.json#L72532-L72572
[evidence]: https://github.com/sangria-kim/browser-benchmark/blob/8a7fd681953e0ef9218defb6a1643dd3e9252694/data/source-items/chrome/chrome-platform-status.json#L133200-L133271
