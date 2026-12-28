# 03. PR #75 이후 남은 수집 문제

- **결론:** 병합 전 확인할 항목은 **Vivaldi 기사 누락 판정 1건**, 운영에서 재검증할 항목은 **Safari Technology Preview 전체 수집 1건**입니다.
- **확인 기준:** 2026-12-13 16:05 KST, [PR #75](https://github.com/sangria-kim/browser-benchmark/pull/75)의 `5dcfac6945a7` (열림·미병합). 기존 비교 구간은 12월 6일 10:00~13일 10:00 KST입니다.
- **검증 근거:** 정확한 PR 커밋의 회귀 테스트 104건과 [GitHub CI](https://github.com/sangria-kim/browser-benchmark/actions/runs/49078934492) 통과. 아래 Vivaldi 누락은 별도 합성 테스트로 재현. 실제 공식 사이트 수집 결과는 PR 작성자 보고와 구분했습니다.

## 1. Vivaldi Desktop | 기사 누락을 수집 완료로 판정

- **원인:** [`html.py:525–537`](https://github.com/sangria-kim/browser-benchmark/blob/5dcfac6945a7fdbeeb37feff367f591ed5bb4eee/pipeline/collectors/browser/html.py#L525-L537)에서 `post-categories` 아래의 링크를 모두 제외합니다. 출처가 Vivaldi인지, 인식된 카드 안의 공식 분류 링크인지를 확인하지 않습니다.
- **재현:** 같은 기간 안의 두 번째 공식 형식 기사 링크를 인식되지 않는 목록 블록에 둡니다. 그 블록에서 클래스만 바꿔 주간 수집 결과를 비교합니다.

| 합성 조건 | 해당 기사 본문 요청 | 수집기 결과 |
| --- | --- | --- |
| 일반 미인식 블록 | 없음 | `partial`, 오류 1건 |
| 같은 블록에 `post-categories` 추가 | 없음 | `complete`, 오류 0건 |

- **완료 기준:** 예외를 Vivaldi의 정상 카드 안에 있는 확인된 분류 링크로 제한합니다. 정상 분류 링크는 통과하고, 같은 클래스 아래의 실제 기사 제목이 누락되면 `partial`이어야 합니다.
- **한계:** [공식 Desktop 목록](https://vivaldi.com/blog/desktop/) 실수집은 작성자 기준 통과했습니다. 공식 사이트에서 실제 기사 누락을 확인한 것은 아닙니다.

## 2. Safari Technology Preview | 전체 수집은 아직 미완료

- **확인:** [WebKit 목록 22페이지](https://webkit.org/blog/category/safari-technology-preview/page/22/)의 빈 배치 칸 문제는 수정됐습니다. PR 작성자는 목록 22페이지와 릴리스 256건을 파싱했다고 보고했습니다.
- **남은 문제:** 빈 기준 저장소로 실행했을 때 릴리스 1·251의 대표 URL을 인벤토리에서 확정하지 못해 전체 상태가 `partial`입니다. [공식 릴리스 251 글](https://webkit.org/blog/18194/release-notes-for-safari-technology-preview-251/)은 별도로 확인됩니다. 링크가 열리는 것과 수집기가 기존 이력에 연결하는 것은 별도입니다.
- **완료 기준:** 기존 수집 이력이 있는 기준으로 같은 주간 마감을 재검증합니다. 1·251의 공식 URL 연결과 기존 ID·리비전 보존을 확인한 후 출처 상태가 `complete`인지 확인합니다. 확인할 수 없으면 사유를 새 순번 기록에 남깁니다.

## 운영에 남은 확인

- **Opera Mobile·News:** 주간 경로는 작성자 보고상 통과했습니다. 수동 백필의 페이지 탐색은 그대로라 [Mobile 31페이지](https://blogs.opera.com/mobile/page/31/)·[News 57페이지](https://blogs.opera.com/news/page/57/) 같은 빈 뒷페이지 실패 가능성이 남아 있습니다. 주간 장애와는 별개입니다. [운영 안내](https://github.com/sangria-kim/browser-benchmark/blob/5dcfac6945a7fdbeeb37feff367f591ed5bb4eee/pipeline/OPERATIONS.md#L115-L117)의 7일 목록 종료 적용 대상도 코드와 맞춰야 합니다.
- **Chrome·Brave:** 앞선 별도 진단에서 출처 검증을 통과했습니다. 이후 운영 실행에 Chrome의 정확한 문서별 서명 검토 기록과 Brave의 마감 일치 GraphQL 목록이 준비되는지는 별도 확인 사항입니다.

[이전 재검증 기록](https://github.com/sangria-kim/browser-benchmark/blob/main/docs/collection-recovery/2026-12-13-weekly/02-recheck.md) · [PR 검토 코멘트](https://github.com/sangria-kim/browser-benchmark/pull/75#issuecomment-7667790205)
