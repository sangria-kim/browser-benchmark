# Browser Benchmark

- **사람이 보기:** [브라우저 대시보드](https://sangria-kim.github.io/browser-benchmark/)에서 브라우저·수집일을 선택하고, 기능 카드에서 공식 근거를 확인합니다.
- **에이전트가 읽기:** [공개 데이터 빠른 시작](docs/read-public-data.md)에서 저장소 복제 없이 날짜별 결과를 확인하거나, 카탈로그에서 필요한 기능과 근거만 찾습니다.

지정된 공식 출처에서 브라우저별 업데이트를 수집하고, 실제 기능 변화를 분류해 저장합니다. 대상은 Chrome, Edge, Firefox, Safari, Brave, Whale, Opera, Vivaldi입니다. 수집할 사이트와 채널은 [출처 설정](config/sources.yml)에서 확인할 수 있습니다.

일일 수집은 기존 최근 30일 범위를 유지합니다. 새 주간 조사는 8개 브라우저의 활성 출처에서 마감 직전 7일을 확인합니다. 최근 공식 목록·피드에서 확인할 수 있는 신규 게시와 기간 내 수정, 필요한 연결 근거를 조사합니다. 과거 문서의 알려지지 않은 수정까지 모두 찾는 조사는 아닙니다.

누락한 주는 자동으로 주간 범위에 합치지 않습니다. 공백을 별도로 기록하고, 필요한 기간은 수동 backfill로 지정합니다. 2026년 11월 29일을 포함한 기존 주간 기록은 당시 범위와 상태를 유지합니다. [기간과 재개 규칙](pipeline/OPERATIONS.md#수집-기간과-재개)

출처 검증, 후보 판정, 공개 파일 발행은 별도 단계입니다. 기존 비공개 실행의 `--progress`로 단계별 상태를 확인하고, `--record-decisions FILE --browser BROWSER`로 일부 판정을 저장할 수 있습니다. 같은 cutoff의 검증된 최신 revision만 재사용합니다. HEAD가 바뀌면 조회·판정은 이어갈 수 있지만 발행은 새 실행의 실제 수집 검증이 필요합니다. [진행 조회와 재개](pipeline/OPERATIONS.md#출처판정발행-진행-확인)

공개 화면의 `조사 미완료`는 저장된 기능만 표시한다는 뜻이며 출처 수집 실패를 단정하지 않습니다. 전체 기능 합계 `null`은 미확정이고, `0`은 검증을 마친 0건입니다.

정기 수집 운영자는 [저장 공간 관리와 재개 절차](docs/scheduled-storage.md)를 따릅니다.

## 수집 결과

- [기능 목록](data/catalog/features/catalog.json)에서 브라우저와 기능 이름을 찾습니다. 각 기능의 `source_item_ids`는 [공식 출처 근거](data/source-items/)로 연결됩니다.
- 수집 에이전트는 원문을 읽고 기능의 추가·변경·지원 확대·제거를 식별합니다. 보안 패치, 일반 오류 수정, 배포 공지, 홍보 문구, 근거가 불명확한 항목은 새 공개 자료에서 제외합니다. 적용 기준과 저장 명령은 [수집 기준](docs/collection-policy.md)과 [실행 안내](pipeline/OPERATIONS.md)에 있습니다.
- 사내 반입 준비, 패키징, 동기화, 사내 분석과 배포는 소비 환경에서 담당합니다. 이 저장소의 수집 작업은 기능과 출처 근거를 저장하면 끝납니다.

## 공개 데이터 재사용

[공개 데이터 allowlist](config/public-dataset-allowlist.json)는 기능 목록과 공식 근거의 읽기 범위를 정의합니다. 소비자는 `main`의 커밋 SHA를 한 번 확인하고, 목록과 모든 데이터를 같은 SHA에서 읽습니다. 다음 예시는 저장소에서 Git과 jq로 첫 기능의 ID와 근거 ID를 조회합니다.

```sh
git fetch origin main
sha=$(git rev-parse origin/main)
catalog=$(git show "${sha}:config/public-dataset-allowlist.json" | jq -er '.catalog.path')
git show "${sha}:$catalog" | jq '.[0] | {feature_id, title, source_item_ids}'
```

- 기능의 식별자는 `feature_id`입니다. 근거 파일 패턴은 저장소 루트 기준이고, 각 `*`는 한 경로 구성요소 안에서만 일치합니다. Edge 정책의 분할 파일도 이 패턴에 포함됩니다. 각 파일에서 기능의 `source_item_ids`에 들어 있는 `source_item_id`만 읽습니다. 한 근거를 여러 기능이 참조하면 각 연결을 유지합니다.
- 현재 근거는 기능의 `source_revision_ids[출처 ID]`에서 마지막 ID를 골라 출처의 `revisions`에서 같은 `revision_id`를 찾아 읽습니다. 인용문은 기능의 `source_revision_excerpts[리비전 ID]`를 우선하고, 생략된 경우 해당 리비전의 `evidence.excerpt`를 씁니다. 과거 연결에 리비전 ID 목록이 없으면 고정한 커밋의 출처 항목에서 `evidence`를 읽고 ‘커밋 시점 근거’로 구분합니다.
- 소비자는 모든 출처 ID와 지정된 리비전 ID가 연결되는지 확인하고, 읽기와 저장이 성공하면 사용한 SHA를 기록합니다. 반입 주기와 저장 형식은 소비 환경에서 관리합니다.

### 일일 수집 상태

선택 경로 `data/daily-status/YYYY-MM-DD.json`은 수집 결과만 전달합니다. 기능 목록이나 보고서가 아닙니다. 소비자는 오늘 한국 날짜의 파일과 기능·근거를 같은 `main` 커밋에서 읽습니다.

새 결과의 마감은 한국시간 07:00입니다. 기존 08:00 결과도 같은 형식으로 읽습니다.

`{"date":"2026-11-24","cutoff":"2026-11-24T07:00:00+09:00","status":"complete","collected_feature_count":1,"change_count":0}`

- `collected_feature_count`: 분류 후 채택한 고유 기능 수입니다. 공식 근거만 보강한 기능도 포함합니다. 제외한 후보나 기존 전체 카탈로그는 세지 않습니다.
- `complete` + `change_count: 0`: 오늘 업데이트 없음. 일일 대상 출처의 수집과 분류·검증이 끝났습니다. Brave, Vivaldi, Opera는 주간 대조와 수동 수집에서 확인합니다.
- `complete` + 양의 `change_count`: 확인된 실질 변경이 있는 기능 수입니다. 여러 근거가 한 기능을 설명하면 한 번만 셉니다.
- `incomplete` + 두 건수 모두 `null`: 수집 또는 분류·검증 미완료입니다. 변경 없음으로 표시하지 않습니다.
- 파일 없음, 아직 미병합 또는 미동기화: 오늘 결과 미반영입니다. 이전 날짜의 결과를 오늘의 결과로 쓰지 않습니다.

Allowlist의 `daily_status`는 기능 근거와 별개입니다. 파일명과 날짜·마감·상태·건수 조합이 맞는 파일만 읽으세요.

브라우저별 중간 결과를 읽는 소비자는 동일한 커밋의 `data/browser-status/<mode>/<UTC 시각>.json`을 함께 읽습니다. `scope.expected`에는 필수 출처가, `browsers`에는 브라우저별 완료 상태와 두 건수가 들어 있습니다. 일일 전체가 미완료여도 개별 완료 브라우저의 기능과 근거는 사용할 수 있습니다. [저장과 재시도 절차](pipeline/OPERATIONS.md#브라우저별-저장과-재시도)

주간 조사를 한 번에 저장한 완료 기록은 별도 경로 `data/weekly-status/<UTC 시각>.json`에 있습니다.
동일 마감에는 주간 전역 기록과 주간 브라우저별 기록 중 하나만 존재합니다.
2026년 11월 29일 10:00 한국시간부터 `collected_feature_count`는 중복을 제거한 채택 기능 수입니다.
그 이전 마감의 전역 기록은 과거 채택 수를 알 수 없어 `null`로 표시합니다.
[주간 마감과 이전 형식 처리](pipeline/OPERATIONS.md#주간-마감과-이전-형식-처리)

## 기존 자료

이전에 저장한 [기능 문서](features/README.md), [릴리스](releases/README.md), [기능 사건](data/events/README.md), [Chrome 실험](experiments/chrome/README.md), [일일 리포트](reports/generated/README.md)와 [공개 대시보드](https://sangria-kim.github.io/browser-benchmark/)를 열람할 수 있습니다. 이전 수집분에는 일반 수정과 제외 항목도 들어 있습니다. [폴더 구조](docs/data-layout.md)

변경 사항은 `work/browser-benchmark`에서 검증하고 `main` 대상 PR로 제출합니다. 저장소 소유자가 검토하고 병합합니다. [작업 규칙](AGENTS.md)
