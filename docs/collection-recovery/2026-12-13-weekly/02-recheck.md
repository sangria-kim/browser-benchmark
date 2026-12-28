# 02. 재시도 및 보완 검증 | 2026-12-13 오후

- **결과:** Chrome Releases·Brave Releases는 **출처 진단 통과**. Safari Technology Preview·Vivaldi Desktop·Opera Mobile·Opera News는 **미해결**.
- **방법:** [최초 실패](01-failure.md)와 같은 10:00 KST 마감으로 6곳을 새 실행에서 재수집. 공식 URL에 직접 접근해 응답과 목록 구조를 비교. 보완 입력을 적용해 Chrome·Brave만 별도 실행했으며 종료 코드 0. 기능 분류, 기존 결과 변경, 배포는 하지 않음.

| 출처 ID | 시도와 결과 | 재발 방지 확인 사항 |
| --- | --- | --- |
| `chrome-releases` | [ChromeOS Beta](https://chromereleases.googleblog.com/2026/12/beta-channel-update-for-chromeos_01000898261.html)와 [ChromeOS Dev](https://chromereleases.googleblog.com/2026/12/dev-channel-update-for-chromeos.html)의 실제 문서에서 서명 분리 전후 대조. 두 문서 모두 제품 단위 6개씩 보존. 정확한 형식에 연결한 검토 기록으로 별도 실행하여 42개 처리, 미해석 0개. Dev는 원래 기준 기간에서 제외. | 확인: 서명만 제외하고 나머지 본문 보존. 이후 재검증: URL 또는 본문 형식이 바뀌면 과거 검토 기록을 재사용하지 않음. |
| `brave-releases` | [REST 11페이지](https://api.github.com/repositories/110178895/releases?per_page=100&page=11)는 HTTP 422, 최초 1,000개만 조회 가능. 공개 GraphQL 목록 103페이지에서 10,251개 릴리스의 정보를 확보. 기준에 해당하는 릴리스 32개의 본문 대조, 미확보 0개. | 확인: 공식 게시·수정 시각 기준으로 비교. 이후 재검증: 목록 누락이나 타임스탬프 불일치가 있으면 미완료 유지. |
| `safari-technology-preview` | [WebKit 22페이지](https://webkit.org/blog/category/safari-technology-preview/page/22/)는 HTTP 200. 글 카드 4개와 빈 배치 칸 2개가 있음. 메모리에서 빈 칸만 제외하자 릴리스 2~5의 링크 파싱 성공. 코드 미수정. | 예정: 정말 빈 배치 칸만 무시. 링크가 빠진 실제 기사 카드는 계속 오류. |
| `vivaldi-desktop` | [목록](https://vivaldi.com/blog/desktop/)과 [12월 10일 8.3 Minor Update 8](https://vivaldi.com/blog/desktop/minor-update-eight-8-3/) 확인. 실제 글 카드가 여러 열에 있고, 수집기는 동일한 부모 요소를 요구해 중단. | 예정: 같은 최신 목록에 속한 여러 열은 처리. 사이드바로 섞인 목록이나 날짜 순서를 검증할 수 없는 목록은 거부. |
| `opera-mobile` | [30페이지](https://blogs.opera.com/mobile/page/30/)에는 등록 형식의 글 링크 2개. [31페이지](https://blogs.opera.com/mobile/page/31/) 이후 50페이지까지 등록 링크 없음. 첫 실패 페이지는 HTTP 200. | 예정: 확인된 기간 하한과 목록 끝을 근거로 안전하게 종료. 기간을 확인하기 전에 빈 페이지가 나오면 미완료 유지. |
| `opera-news` | [56페이지](https://blogs.opera.com/news/page/56/)에는 등록 형식의 글 링크 1개. [57페이지](https://blogs.opera.com/news/page/57/) 이후 95페이지까지 등록 링크 없음. 첫 실패 페이지는 HTTP 200. | 예정: Mobile과 별도 테스트. 최신 기간 기사와 정상 종료, 중간 응답 누락을 구분. |

Chrome·Brave의 결과는 출처 검증입니다. 운영 설정은 변경하지 않았으며 기능 건수를 산정하지 않았습니다. 나머지 4곳의 향후 수정·검증은 다음 순번 파일에 남깁니다.
