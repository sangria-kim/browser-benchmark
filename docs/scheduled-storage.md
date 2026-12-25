# 정기 수집의 저장 공간 관리와 재개

기존 외부 스케줄러가 예약 시각과 마감을 정합니다. `pipeline.scheduled`는 호출을 받을 때만 실행하며 Git push나 PR 병합을 하지 않습니다. 별도 cron, 정리 작업, 병렬 수집 일정을 추가하지 않습니다.

| 모드 | 마감(KST) | 범위 |
| --- | --- | --- |
| `daily` | 매일 07:00 | 최근 30일, Chrome·Edge·Firefox·Safari·Whale |
| `weekly_reconcile` | 일요일 10:00 | 직전 7일, 위 5종과 Brave·Vivaldi·Opera |

각 마감의 [출처 설정](../config/sources.yml)과 [수집 기준](collection-policy.md)을 따릅니다. 수동 조사와 backfill, 기존 실행의 재개는 [기존 절차](../pipeline/OPERATIONS.md)를 유지합니다.

## 도입 전 확인

1. 소유자가 구현 PR을 `main`에 병합한 뒤 해당 코드를 포함한 checkout에서 실행합니다. [실행 환경](../pipeline/OPERATIONS.md)을 준비합니다. 외부 스케줄러에는 이 checkout과 Python 환경을 지정합니다.
2. 기존 실행이 끝난 시점에 ChromeStatus 비교 기준과 근거 보강 이력을 확인합니다. 여러 checkout의 이력이 다르면 자동으로 합치지 않고 기준을 확정할 때까지 전환을 보류합니다.
3. 아래 초기화 후 기록된 응답으로 후보, revision, 공식 근거, 브라우저별 상태와 건수를 대조합니다. 저장·복원과 재개도 확인합니다. 같은 응답을 다시 처리할 때 기존 본문의 신규 저장량은 0이어야 합니다.
4. 결과가 일치하고 소유자가 승인하면 기존 외부 일정의 실행 지시만 일일, 주간 순으로 교체합니다. 한 마감에는 실행기 하나만 사용합니다. 실제 출처의 이중 호출과 중복 PR을 피합니다. 첫 14일간 일일 14회와 주간 2회의 누락, 복구 실패, 저장량 증가를 점검합니다.

## 비공개 저장소 초기화

저장소 밖에 현재 사용자가 소유한 새 전용 경로를 정합니다. 아래 환경 변수는 링크를 거치지 않는 절대 경로입니다. `LEGACY_PRIVATE`는 기존 `--private-dir`의 값이며 `LEGACY_REPOSITORY`는 그 기준을 생성한 기존 checkout입니다. 경로, 로그, 입력, 진단 결과는 공개 저장소와 PR에 넣지 않습니다.

```sh
umask 077
ROOT="$HOME/browser-benchmark-managed"
scheduled() {
  python3 -B -m pipeline.scheduled --root "$ROOT" "$@"
}
scheduled init --legacy-private "${LEGACY_PRIVATE:?}" --legacy-repository "${LEGACY_REPOSITORY:?}"
mkdir -p "$ROOT/inputs"
scheduled report
```

처음에는 `ROOT`가 없거나 비어 있어야 하며 권한은 `0700`으로 유지합니다. 기존 이력은 읽기 전용으로 가져옵니다. 이력이 있는 환경에서 초기화 오류를 `--fresh`로 우회하지 않습니다. `init --fresh`는 기존 기준이 없는 신규 데이터셋에만 사용합니다. 다음 호출부터는 같은 `ROOT`와 위 함수를 사용합니다.

## 예약 호출과 재개

다음은 서로 다른 두 예약 호출의 예입니다. 실제 실행에서는 지연되거나 재시도해도 예정된 마감 시각을 그대로 넘깁니다.

```sh
scheduled collect --mode daily --cutoff 2027-01-03T07:00:00+09:00
scheduled collect --mode weekly_reconcile --cutoff 2027-01-03T10:00:00+09:00
```

응답의 `run.run_id`를 보관합니다. 동일 요청을 다시 보내면 기존 실행을 확인합니다. `already_published` 또는 종료된 중복 실행이면 추가 발행하지 않습니다. 종료 코드 0만으로 판정과 발행까지 완료됐다고 간주하지 않습니다.

| 종료 코드 | 대응 |
| --- | --- |
| 0 | `progress`의 출처, 판정, 발행 상태를 각각 확인합니다. |
| 2 | `collection_complete=false`이면 [복구 이력](collection-recovery/README.md)을 확인하고 기존 실행을 재개합니다. 명령 구문 오류라면 인자를 점검합니다. |
| 75 | 실행 잠금이나 슬롯, 공간 부족으로 대기합니다. 원인을 해소한 뒤 같은 요청을 다시 보냅니다. |
| 1 | 입력, 무결성, Git 상태 등 오류를 조사합니다. 기존 자료를 보존합니다. |

```sh
RUN=daily-20270103-0700
scheduled inspect "$RUN"
scheduled progress "$RUN"
scheduled resume "$RUN"
```

`inspect`는 checkout을 복원하지 않습니다. `resume`은 수집 재개가 필요할 때만 호출합니다. 출처 수집이 끝나도 근거 보강에 실패한 URL이 있으면 명시적 `resume`으로 해당 요청만 재시도합니다. 단순 중복 호출은 HTTP 요청을 보내지 않습니다. `collect`, `resume`, `progress`, `record`는 안전하게 중단된 실행의 깨끗한 checkout을 자동 반환할 수 있습니다. 직접 확인할 때는 `scheduled progress "$RUN" --keep`으로 복원한 checkout을 유지합니다. 작업 후 `scheduled park "$RUN"`으로 반환합니다. 복원 시 같은 경로와 commit, 비공개 입력, 본문, 진행 상태를 검증합니다.

## 판정과 공개 파일 저장

수집 도중 다른 출처가 응답을 기다리는 경우에도 검증된 항목은 `save-item`으로 저장할 수 있습니다. 이때 `collecting=true`가 반환됩니다. 수집이 끝난 후 `progress`로 전체 상황을 확인합니다. 수집 중에는 중복 실행, checkout 반환과 브라우저 전체 저장을 보류합니다.

판정·기능 입력은 `$ROOT/inputs` 아래 실행별로 구분합니다. `$ROOT/runs`의 checkpoint와 참조, 원장은 직접 수정하지 않습니다. 아래 명령은 [입력 형식과 단계별 기준](../pipeline/OPERATIONS.md)에 따라 필요한 단계만 선택합니다.

```sh
INPUT="$ROOT/inputs/$RUN"
mkdir -p "$INPUT"
scheduled record "$RUN" --browser firefox --file "$INPUT/partial.json"
scheduled incomplete "$RUN"
scheduled save-item "$RUN" --file "$INPUT/item.json"
scheduled save-browser "$RUN" --browser firefox --file "$INPUT/firefox.json"
```

`record`는 부분 판정을 비공개로 기록합니다. `incomplete`는 일일 조사가 남았을 때 사용합니다. 확인된 기능은 건별로 저장하고 각 브라우저의 검증을 마치면 바로 확정합니다. 공개 파일 변경은 `run.repository`에 유지됩니다. [조사 완료표](../reports/collection-status.md)와 결과 한 줄을 갱신하고 [브랜치·검증·PR 규칙](../AGENTS.md)을 따릅니다. 비공개 detached worktree의 결과를 검토하여 `work/browser-benchmark`에 반영합니다. 소유자가 병합하고 해당 worktree의 정확한 HEAD가 원격 `main` 이력에 포함된 뒤에만 `scheduled retire "$RUN"`으로 반환합니다. 미병합·미커밋 변경이나 이력 불일치는 보존합니다.

### 입력이나 원격 main이 바뀌었을 때

기존 실행을 보존하고 같은 mode와 cutoff로 후속 실행을 생성합니다. 변경된 입력도 명시합니다. 필요한 경우에만 `--only-browser firefox`처럼 조사 범위를 제한합니다.

```sh
scheduled collect --mode daily --cutoff 2027-01-03T07:00:00+09:00 \
  --parent "$RUN" --reason "main advanced"
```

후속 실행의 `run.run_id`를 새 작업 ID로 사용합니다. SHA가 다시 바뀌면 **가장 최근 자식의 ID**를 다음 `--parent`에 넣습니다. 같은 부모와 입력에 사유만 바꾸면 동일 요청입니다. 부모와 자식이 같은 기간·출처 목록·정책으로 조사했다면 자식의 실제 수집과 검증 후 아래 명령으로 직전 부모의 판정을 가져옵니다. 부모 checkout이 반환된 경우에도 보존된 Git ref와 원장, 실행 식별자를 검증합니다. 다른 출처 목록으로 범위를 좁힌 실행에는 원장을 이관하지 않습니다. 바뀐 revision은 다시 판정합니다.

```sh
scheduled record "${CHILD:?}" --browser firefox --file "$ROOT/runs/$RUN/work/classification-progress.json"
```

## 용량 확인과 복구

- 첫 요청 전에 실행 상태 저장이 중단되면 같은 `collect` 명령을 재시도합니다. 미수집 상태로 확인된 초기 파일은 비공개로 보존합니다. 기존 수집 기록이 유실됐거나 알 수 없는 파일이 있으면 작업을 중단합니다.
- 이미 발행된 마감의 checkout 반환 직후 중단되면 같은 `collect` 요청으로 종료 기록을 마무리합니다.
- `--keep`으로 작업 사본을 유지했더라도 공개 자료를 저장하기 직전에 해당 출처의 체크포인트와 참조, 원문 크기와 SHA-256을 다시 확인합니다. 후보와 함께 고정한 응답 기록과 다르거나 자료가 누락되면 저장을 중단하고 원문을 복구합니다.
- 첫 비교 기준을 쓰다가 중단되면 같은 초기화 인자로 재시도합니다. 이전에 쓰던 기준이 손실된 경우에는 백업 복원이 먼저입니다.
- 작업 사본 할당 직후 중단되면 같은 실행을 재시도합니다. 할당 기록과 경로, 고정된 Git ref, 깨끗한 작업 상태가 확인돼야 소유권 기록을 복원합니다. 확인되지 않는 작업 폴더는 유지합니다.

전용 Git 객체 저장소 하나와 최대 3개의 detached worktree를 사용합니다. 본문은 `runs/.bodies-v1`에서 SHA-256별로 한 번 저장하고 실행별 참조와 관측 기록을 유지합니다. 다른 마감의 수집 검증을 생략하지 않습니다.

`inspect`의 예산은 기록에 기반한 추정치입니다. `scheduled report`는 실제 파일과 참조를 읽어 Git 저장소, worktree, 비공개 실행, 공유 본문, 격리 용량과 오류를 집계합니다. 수집이 중지된 시점에 비교합니다.

| 대상 | 경고와 조치 |
| --- | --- |
| worktree | 8 GiB 이상부터 확인하고 12 GiB 이상이면 선택적 검증 사본을 보류합니다. |
| 공유 본문 | 4 GiB 이상부터 확인하고 6 GiB 이상이면 미참조 항목을 검토합니다. |
| 가용 공간 | 20 GiB 미만부터 확인하고 10 GiB 미만이면 선택 작업을 보류합니다. 새 checkout 예상 크기와 복구 여유 1 GiB를 확보하지 못하면 대기합니다. |

모든 실행의 참조를 보호합니다. 유예 기준은 일일 7일, 주간 28일입니다. 미참조 본문의 마지막 사용 시각을 확정할 수 없어 수정 후 28일 이상 지난 항목만 `review_only`로 표시합니다. 오류가 있으면 이 목록도 비웁니다. 자동 삭제하지 않으며 후보 목록만으로 삭제를 결정하지 않습니다.

롤백할 때는 해당 일정의 신규 관리형 호출을 중지하고 기존 외부 실행 지시로 되돌립니다. 같은 마감을 중복 시작하지 않습니다. 진행 중인 관리형 실행은 지원 코드와 원래 경로를 보존합니다. 이전 형식의 본문이 필요하면 공간을 먼저 확인하고 `scheduled export "$RUN"`으로 해당 실행만 `$ROOT/runs/$RUN/work/browser/cache`에 검증 복사합니다. 비교 기준과 원래 HEAD, 진행 상태, 발행 기록까지 확인한 뒤 재개합니다.

## 수집 결과 인계

일일·주간·요청 조사에 같은 절차를 적용합니다. UI 작업은 별도 PR에서 마칩니다. 수집과 UI를 같은 브랜치에 함께 올리지 않습니다.

1. `scheduled inspect "$RUN"`으로 `run.run_id`, `mode`, `cutoff`, 기준 SHA `commit`, 작업 경로 `repository`를 확인합니다. 관리형 실행이 아니면 조사 시작 시 같은 정보를 따로 기록합니다. 마감과 범위가 동일한 결과가 이미 올라갔는지 확인합니다.
2. 공유 브랜치의 열린 PR과 미병합 commit, 사용 중인 worktree와 로컬 변경을 확인합니다. UI PR이나 다른 실행이 사용 중이면 원래 수집 결과를 보존하고 기다립니다. 충돌·중복·이력 분기는 자동으로 해결하지 않습니다. 작업 중인 브랜치를 초기화하거나 강제로 옮기지 않습니다.
3. 수집 worktree에서 공개 파일만 검토합니다. [조사별 기록 규칙](collection-policy.md#조사-완료표와-pr)에 따라 같은 날짜의 재시도 결과와 확인 기록 한 줄을 반영합니다. 원본 worktree에서 수집 결과를 commit합니다. `TREE`에 해당 절대 경로, `PIN`에 실행 기준 SHA를 넣습니다. 아래 명령은 깨끗한 `work/browser-benchmark` checkout에서 순서대로 실행합니다. **각 단계가 실패하면 즉시 중단합니다.**

```sh
git fetch origin
git worktree list
git status --short --branch
git log --oneline origin/main..origin/work/browser-benchmark
gh pr list --state open --head work/browser-benchmark
test "$(git branch --show-current)" = work/browser-benchmark
test -z "$(git status --porcelain)"
test -z "$(git -C "${TREE:?}" status --porcelain)"
BASE=$(git rev-parse origin/main)
WORK=$(git rev-parse origin/work/browser-benchmark)
test "${PIN:?}" = "$BASE"
git merge-base --is-ancestor HEAD "$WORK"
git merge-base --is-ancestor "$WORK" "$BASE"
git merge --ff-only "$WORK"
git merge --ff-only "$BASE"
git fetch --no-tags "$TREE" HEAD
RESULT=$(git rev-parse FETCH_HEAD)
test "$RESULT" = "$(git -C "$TREE" rev-parse HEAD)"
git diff --stat "$BASE" "$RESULT"
python -B scripts/check_collection_delivery.py pr --base "$BASE" --head "$RESULT"
```

기준이 바뀌었으면 합치지 않습니다. 원래 실행과 부분 결과를 보존하고 [후속 실행](#입력이나-원격-main이-바뀌었을-때)에서 최신 부모와 같은 mode·cutoff로 다시 수집·검증합니다. 결과 diff에 의도한 수집 파일만 있는지 확인합니다. 수집 판정은 일일·주간·브라우저 영수증, 기능 카탈로그, 출처 항목, 조사 완료표 변경으로 시작합니다. 해당 PR에는 이 파일들과 필요한 복구 기록만 허용합니다. UI만 바꾼 PR은 수집 검사 대상에서 제외합니다.

기준과 후보의 전체 Git 이력으로 각각 `python -B scripts/build_dashboard.py`를 실행합니다. 기준 `dist/index.html`을 저장소 밖에 복사하고 그 절대 경로를 `BASE_HTML`에 넣습니다. 후보는 원래 수집 commit을 그대로 fast-forward로 반영합니다. 아래 날짜는 실제 KST 조사일로 바꿉니다.

```sh
git merge --ff-only "$RESULT"
test "$(git rev-parse HEAD)" = "$RESULT"
python -B -c "from pipeline.normalize import validate_graph; validate_graph('.')"
python -B -m pipeline.daily_status --base-commit "$BASE"
python -B scripts/build_dashboard.py
python -B scripts/check_collection_delivery.py pages --base "$BASE" --baseline "${BASE_HTML:?}" \
  --sha "$RESULT" --date 2026-12-23 --html dist/index.html
git fetch origin
test "$(git rev-parse origin/main)" = "$BASE"
test "$(git rev-parse origin/work/browser-benchmark)" = "$WORK"
test -z "$(git status --porcelain)"
gh pr list --state open --head work/browser-benchmark
python -B scripts/check_collection_delivery.py pr --base "$BASE" --head "$RESULT"
git push origin "$RESULT:refs/heads/work/browser-benchmark"
```

push 직전 다른 PR이 열렸거나 원격 SHA가 바뀌었으면 중단합니다. [인계 규칙](../AGENTS.md)에 따라 PR에 조사 날짜·범위·결과와 [조사 완료표](../reports/collection-status.md)를 연결합니다. CI는 실제 PR base와 head를 비교합니다. 병합 직전 다시 fetch하고 최신 두 SHA로 PR 검사를 반복합니다. 기준이 바뀌면 병합을 보류합니다. 소유자 병합 후 `git fetch origin`과 `git merge-base --is-ancestor "$RESULT" origin/main`이 성공한 실행만 반환합니다. Squash 등으로 원래 HEAD가 빠졌다면 `retire`하지 않습니다.

## Pages 배포 확인

소유자가 병합한 뒤 GitHub Actions의 Browser dashboard에서 해당 main SHA의 build와 deploy 성공을 확인합니다. 새 배포가 앞서면 그 SHA에 병합 commit이 포함되는지 `git merge-base --is-ancestor "$MERGED" "$DEPLOYED"`로 확인합니다. 실제 성공한 SHA를 `DEPLOYED`에 넣습니다. 해당 SHA의 깨끗한 전체 이력 checkout에서 다시 빌드하고 [실제 Pages](https://sangria-kim.github.io/browser-benchmark/)를 대조합니다.

```sh
test "$(git rev-parse HEAD)" = "${DEPLOYED:?}"
python -B scripts/build_dashboard.py
python -B scripts/check_collection_delivery.py pages --base "$BASE" --baseline "$BASE_HTML" \
  --sha "$DEPLOYED" --date 2026-12-23 --date 2026-12-25
```

- `--html`은 로컬 파일 비교에만 씁니다. 실제 배포 확인 때는 생략합니다. `--date`는 일일 마감의 KST 날짜입니다. 주간 결과는 `--weekly-date 2026-12-20`처럼 지정합니다. 주간 및 별도 수동 조사 결과는 일일 카드에 더하지 않습니다. 수동 조사만 있으면 카탈로그와 근거를 직접 대조하고 기존 일일 날짜로 화면 보존을 확인합니다.
- 출력 순서는 날짜, 구분, 대상, 상태, 수집 기능 수, 변경 수입니다. 일일 카드는 ID와 기능 변경·근거 보강 건수도 대조합니다. `None`은 미확정입니다. 미완료라도 저장된 카드가 있을 수 있습니다. 확인된 0건과 상세 영수증이 없는 미확인을 구분합니다. 주간 전체 영수증만 있는 경우 전체 수집 수만 표시합니다.
- 브라우저에서 같은 날짜를 열고 전체와 각 브라우저를 차례로 선택합니다. 추가 필터를 해제하고 상태와 카드 수를 대조합니다. 뉴스레터와 상세 전용 카드는 제외합니다. 확인 시각(KST), 배포 SHA, 날짜·브라우저별 기대값과 실제값을 남깁니다. 네트워크 오류, 이전 SHA, 누락, 불일치는 확인 보류입니다. 전파 후 다시 검사하고 원인과 이전 결과를 보존합니다.
