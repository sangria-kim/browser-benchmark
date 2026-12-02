# 브라우저 공식 출처

활성 출처 전체와 채널별 수집 범위는 [출처 설정](../config/sources.yml)에 있습니다.

일일 수집은 한국시간 07:00에 Chrome, Edge, Firefox, Safari, Whale의 활성 출처를 확인합니다. 최근 30일 범위는 그대로 유지합니다. Brave, Vivaldi, Opera를 포함한 8개 브라우저의 모든 활성 출처는 일요일 10:00 주간 조사에서 확인합니다. 새 주간 범위는 해당 마감 직전 7일입니다. 실행 일정은 바꾸지 않습니다.

주간 조사는 최근 공식 목록·피드에서 확인되는 신규 게시와 기간 내 수정, 필요한 연결 근거를 확인합니다. 이미 발견한 항목은 기존 ID·리비전과 대조합니다. 오래된 문서의 알려지지 않은 수정까지 전수 추적하지 않습니다. 전체 기간이나 누락된 주를 보충할 때는 `--mode manual --since YYYY-MM-DD`를 사용합니다. 특정 출처만 필요하면 `--source SOURCE_ID`를 추가합니다. [범위와 과거 기록 보존](collection-policy.md#주간-조사-범위)

기능의 공식 설명·릴리스·지원 조건을 확인하는 출처입니다. 공지 언어만으로 해당 지역에서 기능이 제공된다고 판단하지 않습니다.

- https://blog.google/intl/ko-kr/
- https://blogs.opera.com/desktop/
- https://blogs.opera.com/mobile/
- https://blogs.opera.com/news/
- https://brave.com/blog/
- https://brave.com/latest/
- https://forum.whale.naver.com/
- https://forum.whale.naver.com/forum/26/
- https://github.com/brave/brave-browser/blob/master/CHANGELOG_ANDROID.md
- https://github.com/brave/brave-browser/releases
- https://news.microsoft.com/source/asia/region/korea/?lang=ko
- https://notice.naver.com/notices/whalehomepage?sectionId=199&darkmode=n
- https://v1.whale.naver.com/ko/whats_new/notice/
- https://vivaldi.com/blog/android/releases/
- https://vivaldi.com/blog/desktop/
- https://whale.naver.com/

## Edge

PC와 모바일의 Stable·Beta 기능은 공식 릴리스 노트에서 찾습니다. 일일 수집과 주간 대조의 활성 출처에는 PC 릴리스 아카이브와 보안 노트도 포함됩니다. 선택한 기능의 조건을 확인할 때 쓰는 정책 상세의 범위는 [수집 기준](collection-policy.md#edge-정책-근거)을 따릅니다.

## Safari

- https://developer.apple.com/documentation/safari-release-notes
- https://developer.apple.com/news/releases/
- https://support.apple.com/en-us/100100
- https://webkit.org/blog/

Safari 정식, Safari 베타 및 Safari Technology Preview를 구분합니다. macOS·iOS·iPadOS의 제품 조건을 따로 읽습니다. OS 출시일을 개별 Safari 기능 적용일로 사용하지 않습니다. Apple 문서가 제공하는 Markdown 본문도 공식 근거로 사용할 수 있습니다.
