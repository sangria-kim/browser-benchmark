# 01. 최초 실패 | 2026-12-13 주간 대조

- **범위:** 2026-12-06 10:00 ~ 2026-12-13 10:00 KST, 브라우저 8개, 공식 출처 30곳.
- **결과:** 일요일 오전 맥북에서 최초 수집 후 같은 입력으로 재개. 두 번 모두 종료 코드 2, 24곳 확인. 미검증 출처 6곳.
- **당시 상태:** [주간 결과](../../../data/browser-status/weekly_reconcile/2026-12-13T010000.000000Z.json), [PR #74](https://github.com/sangria-kim/browser-benchmark/pull/74). Whale은 검증 완료, 변경 0건. Edge와 Firefox는 출처를 확인했으나 후보 대조가 남았으며, 아래 6곳과 별개입니다.

| 출처 ID | 공식 URL | 최초 실패·재개 결과 |
| --- | --- | --- |
| `chrome-releases` | [Chrome Releases](https://chromereleases.googleblog.com/) | Android Dev 문서 응답은 재개 때 복구. ChromeOS 공식 글의 작성자 서명 때문에 미해석 단위 1개가 남음. |
| `safari-technology-preview` | [WebKit 목록](https://webkit.org/blog/category/safari-technology-preview/), [22페이지](https://webkit.org/blog/category/safari-technology-preview/page/22/) | 목록의 기사 카드 형식 검사 실패. |
| `brave-releases` | [Brave Releases](https://github.com/brave/brave-browser/releases) | 공개 릴리스 목록의 배포일 범위를 증명하지 못함. 재개 중 가변 목록이 달라져 중단. |
| `vivaldi-desktop` | [Vivaldi Desktop](https://vivaldi.com/blog/desktop/) | 최신 글 카드를 한 목록으로 확정하지 못함. |
| `opera-mobile` | [Mobile 31페이지](https://blogs.opera.com/mobile/page/31/) | 31~50페이지에 등록된 형식의 글 링크 없음. |
| `opera-news` | [News 57페이지](https://blogs.opera.com/news/page/57/) | 57~95페이지에 등록된 형식의 글 링크 없음. |
