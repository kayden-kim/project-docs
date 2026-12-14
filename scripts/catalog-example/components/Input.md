# 입력 상세 정의

[가온 운영 콘솔 디자인 시스템](../DESIGN.md#components)의 `Input` 컴포넌트를 분리해 정의한다. 색과 크기는 DESIGN.md의 토큰을 따른다. 이 문서에는 컴포넌트 표 하나만 둔다.

| 항목 | 기준 |
| --- | --- |
| 용도 | 운영자가 한 줄 값과 짧은 메모를 입력한다. 레이블은 항상 입력 위에 보인다. |
| 시각 예시 | [입력](../Input.html) |
| 사용 토큰 | `components.input.height`, `components.input.padding`, `colors.danger`, `colors.focus` |
| 사용 화면 | [목록 검색에서 보기](../PAT-001.html), [주문 목록에서 보기](../LAY-001.html) |
| 지원 변형 | 한 줄 입력(표식 `text`), 단위 칸이 붙은 입력(`affix`), 여러 줄 입력(`textarea`), 선택 상자(`select`) |
| 크기와 구성 | 높이는 `input.height`, 좌우 안쪽 여백은 `input.padding`. 레이블, 입력, 도움말·오류 문구 순서로 쌓는다. |
| 시각 상태 | 기본(`default`), hover(`hover`), focus-visible(`focus-visible`), 입력됨(`filled`), 읽기 전용(`readonly`), disabled(`disabled`), 오류(`error`), 확인됨(`valid`). 단위 칸·여러 줄·선택 상자는 시각 예시에 보인 상태만 자동 검사하며, 나머지는 한 줄 입력과 같은 스타일 규칙을 따른다. |
| 필수 조합 | `text:default`, `text:hover`, `text:focus-visible`, `text:filled`, `text:readonly`, `text:disabled`, `text:error`, `text:valid`, `affix:filled`, `affix:error`, `textarea:default`, `select:default` |
| 상태별 스타일 | 오류는 `colors.danger` 경계와 `colors.danger-surface` 배경에 오류 문구를 붙인다. 확인됨은 `colors.success` 경계와 확인 문구를 붙인다. |
| 콘텐츠와 반응형 | 레이블과 문구는 줄바꿈하고 입력은 칸 폭을 채운다. 필수 입력은 레이블 옆에 ‘필수’ 글자를 둔다. |
| 접근성 표시 | 오류 입력에는 `aria-invalid`와 오류 문구 연결을 둔다. 오류 문구 앞에는 모양 표시를 둔다. 여러 오류는 입력 위의 요약에서도 알린다. |
| 관련 동작 | 없음. 시연용이다. |
| 구현과 API | 미구현 |
| 실행 예시 | 미구현 |
