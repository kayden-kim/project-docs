---
version: alpha
name: "가온 운영 콘솔"
colors:
  primary: "#171717"
  on-primary: "#FAFAFA"
  primary-hover: "#303030"
  primary-pressed: "#404040"
  primary-surface: "#F5F5F5"
  canvas: "#FFFFFF"
  surface: "#FFFFFF"
  surface-muted: "#FAFAFA"
  text: "#0A0A0A"
  muted: "#666666"
  border: "#E5E5E5"
  border-strong: "#D4D4D4"
  focus: "#858585"
  shadow: "#0000000D"
  danger: "#C62026"
  on-danger: "#FFFFFF"
  danger-hover: "#B81C22"
  danger-pressed: "#991B1B"
  danger-surface: "#FEF2F2"
  success: "#166534"
  success-surface: "#F0FDF4"
  warning: "#92400E"
  warning-surface: "#FFFBEB"
  disabled-bg: "#F5F5F5"
  disabled-text: "#737373"
typography:
  body:
    fontFamily: "system-ui, Apple SD Gothic Neo, Malgun Gothic, sans-serif"
    fontSize: "14px"
    fontWeight: "400"
    lineHeight: "1.6"
  heading:
    fontFamily: "system-ui, Apple SD Gothic Neo, Malgun Gothic, sans-serif"
    fontSize: "24px"
    fontWeight: "700"
    lineHeight: "1.35"
  subheading:
    fontFamily: "system-ui, Apple SD Gothic Neo, Malgun Gothic, sans-serif"
    fontSize: "16px"
    fontWeight: "600"
    lineHeight: "1.4"
  label:
    fontFamily: "system-ui, Apple SD Gothic Neo, Malgun Gothic, sans-serif"
    fontSize: "14px"
    fontWeight: "500"
    lineHeight: "1.4"
  caption:
    fontFamily: "system-ui, Apple SD Gothic Neo, Malgun Gothic, sans-serif"
    fontSize: "12px"
    fontWeight: "400"
    lineHeight: "1.5"
spacing:
  xs: "4px"
  sm: "8px"
  md: "16px"
  lg: "24px"
  xl: "32px"
  line: "1px"
  ring: "3px"
rounded:
  control: "8px"
  surface: "14px"
  pill: "999px"
components:
  button-primary:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.on-primary}"
    rounded: "{rounded.control}"
    padding: "{spacing.md}"
    height: "36px"
  button-secondary:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text}"
    rounded: "{rounded.control}"
    padding: "{spacing.md}"
    height: "36px"
  button-danger:
    backgroundColor: "{colors.danger}"
    textColor: "{colors.on-danger}"
    rounded: "{rounded.control}"
    padding: "{spacing.md}"
    height: "36px"
  button-quiet:
    backgroundColor: "transparent"
    textColor: "{colors.primary}"
    rounded: "{rounded.control}"
    padding: "{spacing.md}"
    height: "36px"
  button-compact:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text}"
    rounded: "{rounded.control}"
    padding: "{spacing.sm}"
    height: "32px"
  input:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text}"
    rounded: "{rounded.control}"
    padding: "{spacing.md}"
    height: "36px"
---

# 가온 운영 콘솔 디자인 시스템

## Overview

이 문서는 가상의 운영 제품 ‘가온 운영 콘솔’의 공통 시각 기준을 정하는 시연용 디자인 시스템이다. 실제로 채택한 프로젝트의 기준이 아니며, 시각 카탈로그가 토큰과 시각 예시를 읽는 방식을 확인하는 데 쓴다. 본문에는 수치 대신 토큰 이름과 사용 조건을 쓴다.

| 항목 | 값 |
| --- | --- |
| 상태 | Draft |
| 적용 대상 | 가상의 주문·출고 운영 콘솔 시연. 실제 제품과 무관하다. |
| 채택 근거 | 없음. 시연용 예시이며 채택하지 않았다. |
| 적용 시작일 | 없음 |
| 관련 PRD·스펙 | 없음 |
| 관련 아키텍처 문서·ADR | 없음 |
| 기준 시안 | 없음. 이 폴더의 시각 예시는 채택 전 확인용이다. |
| 토큰 원본 | 이 문서의 YAML |
| 공통 표현 스타일 | [공통 스타일](shared.css) |
| 추가 테마 | [다크](dark.yaml) |
| 시각 카탈로그 | 없음 |
| 컴포넌트 미리보기 | 미구현 |
| 명세·도구 버전 | DESIGN.md 명세 `alpha` |

### 현행 선택 기준

한 행에 한 조합을 정의한다. 페이지 템플릿은 배치를, 패턴은 그 안에서 반복하는 작업을 정한다.

| 선택 ID | 이름 | 적용 범위 | 허용 배치 | 기본 조합 | 전환 조건 | 피할 대안과 이유 | 대표 화면·원본 | 시각 예시 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| LAY-001 | 목록형 | 운영자가 주문·출고 목록을 찾고 훑는 화면. 모든 화면 폭 | 없음 | 상단 바와 주 메뉴를 공통 경계로 고정하고 본문에 제목, 검색, 표, 쪽 이동을 순서대로 둔다. | 본문이 좁아지면 주 메뉴가 본문 위로 올라가고, 표는 행별 카드로 바뀐다. | 목록 위에 카드형 요약을 여러 줄 쌓는 배치. 한 화면에 보이는 행 수가 줄어든다. | 미구현 | [예시](LAY-001.html) |
| PAT-001 | 목록 검색 | 운영자가 주문 목록을 조건으로 좁히는 작업. 모든 화면 폭 | LAY-001 | 검색어, 상태 필터, 검색(주요), 초기화(텍스트)를 한 줄에 두고 그 아래에 결과 수를 둔다. | 필터가 셋 이상이면 필터만 상세 조건으로 접어 두고(기본은 접힌 상태) 사용자가 펼친다. 적용한 조건은 칩으로 남긴다. 결과가 0건이면 안내와 초기화를 함께 보인다. | 필터를 검색 결과 아래나 별도 화면으로 옮기는 구성. 조건과 결과의 거리가 멀어진다. | 미구현 | [예시](PAT-001.html) |

목록 검색은 검색 위치와 결과 수를 유지한다. 같은 조건을 두 곳에 중복하지 않는다.

### 디자인 방향

- 대상 사용자와 주요 작업: 운영자가 주문과 출고 상태를 확인하고 예외 건을 먼저 처리한다.
- 정보 밀도와 강조 방식: 본문은 `typography.body`로 촘촘하게 두고, 상태와 행동만 색·모양·굵기로 구분한다. 한 영역에 주요 행동은 하나만 둔다.
- 시각적 특징: 밝은 표면에서는 검은색, 어두운 표면에서는 밝은 회색으로 주요 행동을 강조한다. 메뉴 선택은 옅은 배경으로, 오류와 업무 상태는 색과 모양으로 구분한다.
- 참고 자료: [shadcn/ui 기본 Neutral 테마](https://ui.shadcn.com/docs/theming)의 명도 대비, 모서리와 포커스 링을 참고한다. 컴포넌트 구현은 가져오지 않고 주문 상태의 의미와 표기는 유지한다.
- 대표 화면: LAY-001의 주문 목록을 기본·다크 테마에서 비교한다.

## Colors

| 토큰 | 역할 | 사용 조건 | 함께 사용할 토큰·표시 |
| --- | --- | --- | --- |
| `colors.primary` / `colors.on-primary` | 주요 행동의 배경과 텍스트 | 한 영역에서 가장 중요한 행동 | `colors.primary-hover`, `colors.primary-pressed`로 상태를 나타낸다. 텍스트 레이블을 반드시 둔다. |
| `colors.primary-surface` | 선택·적용된 항목의 배경 | 현재 메뉴, 현재 쪽, 적용한 조건 칩 | `colors.primary` 텍스트와 짝을 이룬다. 모양이나 굵기 변화도 함께 준다. |
| `colors.canvas` / `colors.surface` / `colors.surface-muted` | 화면 바탕, 기본 표면, 보조 표면 | 바탕 위에 표면을 올리고 머리글·호버·읽기 전용 입력에 보조 표면을 쓴다. | `colors.text`, `colors.border` |
| `colors.text` / `colors.muted` | 본문과 보조 텍스트 | 보조 텍스트는 설명, 캡션, 단위에만 쓴다. | `colors.surface`, `colors.surface-muted` 위에서 읽을 수 있어야 한다. |
| `colors.border` / `colors.border-strong` | 구분선과 컨트롤 경계 | 구분선은 `border`, 입력·버튼의 경계는 `border-strong`을 쓴다. | 대상 배경 토큰 |
| `colors.focus` | 포커스 링 | 키보드 포커스를 받는 모든 컨트롤 | `spacing.ring` 두께의 외곽선과 컨트롤 경계 |
| `colors.danger` 계열 | 오류와 위험한 행동 | 입력 오류, 지연 상태, 되돌리기 어려운 행동 | 오류 문구, 상태 이름, 모양 표시를 함께 둔다. |
| `colors.success` / `colors.warning` 계열 | 완료와 확인 필요 상태 | 상태 배지 | 상태 이름과 모양을 함께 둔다. 색만으로 구분하지 않는다. |
| `colors.disabled-bg` / `colors.disabled-text` | 비활성 입력 | 지금 입력할 수 없는 항목 | 배경과 텍스트를 함께 바꾼다. |

테마별 토큰의 기준 위치는 기본이 이 문서의 YAML, 다크가 [dark.yaml](dark.yaml)이다. 다크는 `colors`만 덮어쓰고 나머지는 기본 토큰을 따른다.

## Typography

| 역할 | 토큰 | 적용 대상 | 콘텐츠 처리 |
| --- | --- | --- | --- |
| 본문 | `typography.body` | 설명, 표 본문, 입력값 | 한글은 단어 단위로 줄바꿈하고, 긴 영문·숫자열은 칸 안에서 끊는다. |
| 제목 | `typography.heading` | 화면 제목 | 좁은 폭에서는 줄바꿈한다. |
| 소제목 | `typography.subheading` | 영역 제목, 제품 이름 | 한 줄을 넘으면 줄바꿈한다. |
| 레이블 | `typography.label` | 버튼, 입력 레이블, 표 머리글, 메뉴 | 버튼 문구가 길면 줄바꿈하고 높이를 늘린다. |
| 캡션 | `typography.caption` | 도움말, 오류 문구, 상태 배지, 단위 | 숫자는 같은 자릿수끼리 맞춰 정렬한다. |

- 글꼴: 설치된 시스템 글꼴만 쓰며 별도 글꼴 자산은 없다. 대체 순서는 `typography.body`의 `fontFamily`를 따른다.

### 공통 표기

- 적용 언어·지역: 한국어·대한민국(`ko-KR`)
- 표시 시간대: `Asia/Seoul`. 상단 바에 ‘한국 시간 기준’을 표시한다.

| 표기 대상·적용 범위 | 기본 표기와 전환 조건 | 입력 → 화면 표시 예시 |
| --- | --- | --- |
| 일시 (주문 목록) | 날짜와 24시간제 시·분 사이를 한 칸 띄운다. | `2026-03-04T15:05:07Z` → `2026-03-05 00:05` |
| 금액 (주문 목록) | 세 자리마다 `,`를 넣고 `원`을 붙인다. | `128400` → `128,400원` |
| 결과 수 (목록 검색) | 세 자리마다 `,`를 넣고 `건`을 붙인다. | `1234` → `1,234건` / `0` → `0건` |
| 주문번호 | 앞자리 0을 유지하고 구분자를 넣지 않는다. | `001234` → `001234` |

## Layout

- 공통 콘텐츠 폭과 그리드: 본문은 화면 폭을 따라 늘어난다. 주 메뉴와 본문은 한 줄에 놓이다가 본문이 좁아지면 줄바꿈한다.
- 바깥 여백과 요소 사이 간격: 영역 안쪽은 `spacing.md`, 영역 사이는 `spacing.lg`, 컨트롤 안의 요소 사이는 `spacing.sm`을 쓴다.
- 반응형 원칙: 좁은 폭에서도 검색 위치, 결과 수, 행의 주문번호·상태·금액을 먼저 보존한다. 문서 가로 스크롤은 허용하지 않는다.
- 표의 전환: 표는 좁은 폭에서 열 머리글을 숨기고 행별 카드로 바뀐다. 각 값에 항목 이름을 붙인다. 전환 폭은 [공통 스타일](shared.css)에서 한 곳만 정한다.
- 콘텐츠 경계 조건: 긴 거래처 이름과 문구는 줄바꿈한다. 숫자 열은 오른쪽 정렬한다.

## Elevation & Depth

| 대상 | 토큰·스타일 기준 | 사용 조건 |
| --- | --- | --- |
| 화면 바탕 | `colors.canvas` | 모든 화면의 가장 아래 층 |
| 기본 표면 | `colors.surface` + `colors.border` 1줄 | 패널, 표, 상단 바 |
| 보조 표면 | `colors.surface-muted` | 표 머리글, 호버 행, 읽기 전용 입력, 단위 칸 |

입력과 테두리가 있는 버튼에만 `colors.shadow`로 얕은 그림자를 준다. 표와 패널은 테두리로 구분한다.

## Shapes

| 대상 | 토큰 | 적용 조건 |
| --- | --- | --- |
| 입력과 버튼 | `rounded.control` | 모든 크기와 변형 |
| 패널·표·알림 | `rounded.surface` | 표면을 이루는 상자 |
| 상태 배지·칩 | `rounded.pill` | 짧은 상태 이름과 적용한 조건 |

## Components

컴포넌트 정의는 두 방식으로 쓴다. 버튼은 이 문서에 표를 직접 두고, 입력은 `components/` 아래 별도 문서로 분리해 아래 표에 ID와 링크만 남긴다. 분리한 문서도 같은 `항목 | 기준` 표 하나를 쓴다. 두 방식 모두 `필수 조합`에 쓴 변형:상태 짝을 시각 예시의 실제 요소에 `data-variant`와 `data-state`로 표시한다. 모든 변형과 상태의 곱이 아니라 지원하는 짝만 적는다.

### Button

| 항목 | 기준 |
| --- | --- |
| 용도 | 주요·보조·위험·텍스트 행동을 구분해 보인다. 한 영역에 주요 버튼은 하나만 둔다. |
| 시각 예시 | [버튼](Button.html) |
| 사용 토큰 | `components.button-primary.backgroundColor`, `components.button-primary.height`, `components.button-compact.height`, `colors.focus` |
| 사용 화면 | [목록 검색에서 보기](PAT-001.html), [주문 목록에서 보기](LAY-001.html) |
| 지원 변형 | 주요(표식 `primary`, 토큰 `button-primary`), 보조(`secondary`, `button-secondary`), 위험(`danger`, `button-danger`), 텍스트(`quiet`, `button-quiet`), 작은 크기(`compact`, `button-compact`). 위험 버튼은 되돌리기 어려운 행동에만 쓴다. |
| 크기와 구성 | 기본은 `button-primary.height`, 작은 크기는 `button-compact.height`. 좌우 안쪽 여백은 각 변형의 `padding` 토큰이다. 텍스트 레이블만 쓴다. |
| 시각 상태 | 기본(`default`), hover(`hover`), 눌림(`pressed`), focus-visible(`focus-visible`), disabled(`disabled`), 현재 선택(`current`). 현재 선택은 쪽 이동의 작은 크기에만 쓴다. |
| 필수 조합 | `primary:default`, `primary:hover`, `primary:pressed`, `primary:focus-visible`, `primary:disabled`, `secondary:default`, `secondary:hover`, `secondary:pressed`, `secondary:focus-visible`, `secondary:disabled`, `danger:default`, `danger:hover`, `danger:pressed`, `danger:focus-visible`, `danger:disabled`, `quiet:default`, `quiet:hover`, `quiet:pressed`, `quiet:focus-visible`, `quiet:disabled`, `compact:default`, `compact:hover`, `compact:pressed`, `compact:focus-visible`, `compact:disabled`, `compact:current` |
| 상태별 스타일 | 주요·위험 버튼은 hover에 `*-hover`, 눌림에 `*-pressed` 색을 쓴다. 비활성 버튼은 변형의 색을 유지하고 불투명도를 낮춘다. |
| 콘텐츠와 반응형 | 긴 문구는 줄바꿈하고 높이가 늘어난다. 좁은 폭에서는 전체 폭 버튼을 쓸 수 있다. |
| 접근성 표시 | 포커스는 `colors.focus` 외곽선으로 표시한다. 비활성 버튼은 `disabled`로 조작과 포커스를 막는다. |
| 관련 동작 | 없음. 시연용이다. |
| 구현과 API | 미구현 |
| 실행 예시 | 미구현 |

### 분리한 상세 정의

| 컴포넌트 | 상세 정의 |
| --- | --- |
| Input | [입력](components/Input.md) |

## Do's and Don'ts

### 허용·금지 조합

| 대상 | 허용 예시 | 금지 예시 | 판정 이유 |
| --- | --- | --- | --- |
| 주요 버튼 | 검색 영역에 `button-primary` 하나와 `button-quiet` 초기화를 둔다. | 같은 영역에 주요 버튼을 둘 이상 둔다. | 가장 중요한 행동을 찾을 수 없다. |
| 상태 표시 | 모양과 상태 이름을 함께 쓴다. | 색만 다른 점으로 상태를 나타낸다. | 색을 구분하지 못하면 상태를 알 수 없다. |
| 입력 오류 | 경계 색, 오류 문구와 모양 표시를 함께 둔다. | 경계 색만 바꾼다. | 오류 내용과 고칠 방법을 알 수 없다. |
| 목록 검색 | 검색과 결과 수를 표 바로 위에 둔다. | 필터를 결과 아래에 둔다. | 조건과 결과가 멀어진다. |
