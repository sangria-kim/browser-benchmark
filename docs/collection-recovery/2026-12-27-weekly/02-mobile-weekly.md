# 02. Vivaldi 모바일 7일 탐색 보완 | 2026-12-27

- 결과: 공식 출처 진단 3/3 완료. 기능 판정과 공개 저장 미수행.
- 적용: 7일 주간 모드에서만 Android 전체 목록을 시작점으로 사용. Android와 iOS에 Desktop과 같은 날짜 내림차순·순차 페이지·경계 및 전체 확인 페이지 검사 적용. 플랫폼별 기사와 공용 Mobile 기사만 대상. 공식 분류 링크 예외는 확인된 정확한 URL과 인식된 카드 안의 분류 영역으로 제한.
- 보존: 등록소, 출처 ID, 기존 기간·데이터·영수증, 수동·과거 전체 기간 모드 유지. Chrome HTML 파서와 검토 원장 해시 유지. 기존 실행의 체크포인트를 변경하지 않음.

| 출처 | 목록 페이지 | 기간 내 문서 | 후보 단위 | 오류 |
| --- | ---: | ---: | ---: | ---: |
| Desktop | 2 | 0 | 0 | 0 |
| Android | 2 | 2 | 38 | 0 |
| iOS | 2 | 2 | 34 | 0 |

- 실제 확인 페이지: [Android 1](https://vivaldi.com/blog/android/), [Android 2](https://vivaldi.com/blog/android/page/2/), [iOS 1](https://vivaldi.com/blog/ios/), [iOS 2](https://vivaldi.com/blog/ios/page/2/), [Desktop 1](https://vivaldi.com/blog/desktop/), [Desktop 2](https://vivaldi.com/blog/desktop/page/2/). 각 첫 페이지가 하한을 지났고 두 번째 전체 페이지가 하한 이전임을 확인. 이후 페이지는 요청하지 않음.
- 재발 방지: 정상 공용 글·두 채널·Android Snapshot 빌드, 불명확한 카드·분류 링크 위장·숨은 형제 컬럼·다른 플랫폼 글·비순차/반복/리다이렉트/날짜 역전/빈 꼬리 페이지를 시험. 증명 부족은 미완료 처리. 수동·기존 기간 수집의 등록 시작점 유지. 대상 수집기 테스트 81건 통과.
- 동일 마감 후속 실행: #114와 수정 PR 반영 후 새 실행 ID·새 응답 사용. #114의 고정 scope와 현재 등록소 해시 일치 확인. 일곱 완료 브라우저의 영수증 값 보존 후 Vivaldi만 판정·저장. 현재 72개는 원문 후보 단위이며 72개 기능 변경을 뜻하지 않음.
