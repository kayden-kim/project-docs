---
name: frontend-workflow
description: >-
  프로젝트의 화면 스펙과 디자인 기준에 따라 프런트엔드를 설계·구현·검토한다.
  제품별 시안 도구와 대조 방식 선택, 참고 디자인 탐색, 시각 카탈로그와 대표 화면 검토, DESIGN.md 채택,
  코드·HTML, Figma(figma-use), Penpot, OpenPencil 시안과 구현·병합 대조에 쓴다.
  아이콘 전환·배치·컴포넌트·상호작용 변경도 포함한다. 문구 표현만 다루면 anti-ai-slop을 쓴다.
---

# Frontend Workflow

검토만 요청받으면 위반 위치·영향 범위·개선안까지 보고하고 파일을 바꾸지 않는다. 기능 요청은 공통 디자인 변경 승인이 아니다. **채택된 화면·상태·영역만 구현한다.**

대상 스펙의 경로로 `DESIGN.md`의 「제품별 시안 설정」을 찾는다. 해당 행이 없으면 루트 `AGENTS.md`의 `시안 방식`과 `DESIGN.md` 헤더의 `원본 대조`·`시각 카탈로그`를 쓴다. 첫 설정 때 `docs/design/AGENTS.md` 「시안 원본 선택」에 따라 정하고 이후에는 다시 묻지 않는다.

- **직접**: [선택한 도구](references/frontend-workflow.md#디자인-도구별-원본-작업)의 라이브러리와 채택한 프레임·보드를 쓴다. 필요한 경우에만 임시로 렌더링한다. 별도 HTML이나 기준 PNG를 관리하지 않는다.
- **HTML** 또는 대조 방식 미기재: 디자인 원본 링크가 있어도 채택된 HTML이 비교 기준이다. 가능하면 제품과 표현 코드를 공유한다. 원본 링크나 기존 승인 기록을 지우지 않는다.

두 방식 모두 [채택 당시 버전과 실제 화면](references/frontend-workflow.md#구현과-대조-f5)을 대조한다. 접근 실패를 이유로 대조 방식을 바꾸지 않는다.

루트 `AGENTS.md`의 프로젝트별 지침과 `docs/AGENTS.md`에서 변경 관리 방식과 채택 근거를 확인한다. 1인은 역할을 겸한다. 팀은 동작과 시안의 결정 담당자가 다를 수 있다. 직접 반영은 작업 결과에서, 병합하는 변경은 합친 결과에서 검증한다. 검증은 디자인 채택이나 제품 수용을 대신하지 않는다.

## 시작점

**표현만 바꾸고 의미·디자인·구조·동작을 유지하면** `anti-ai-slop`과 프로젝트의 문구 변경 검사만 적용한다. F1~F5를 시작하지 않는다. 텍스트를 아이콘으로 대체하거나 배치·컴포넌트·상호작용을 바꾸면 화면 작업이다.

화면 작업은 `docs/README.md`의 「프로젝트 작업 안내」에서 스펙·컨벤션·검증 방법을 찾고 `docs/design/AGENTS.md`의 「기존 디자인 선택」부터 확인한다. 이 스킬은 진행 순서·채택 범위·검증을 맡는다. `anti-ai-slop`의 품질 기준을 읽고 F3·F4·F5 중 해당 단계의 검토에 함께 적용한다.

| 요청 | [상세 절차](references/frontend-workflow.md)에서 읽을 부분 |
| --- | --- |
| 웹·네이티브 등 환경에 맞는 시안 제작 방식 결정 | `docs/design/AGENTS.md` 「시안 원본 선택」 |
| 기준이 없거나 적용 범위가 불명확함 | [문서와 산출물의 역할](references/frontend-workflow.md#1-문서와-산출물의-역할), [작업 기준 연결](references/frontend-workflow.md#3-작업-기준-연결) |
| 첫 디자인 또는 공통 기준 변경 | [동작 문서부터 공통 기준 채택까지 F1~F3](references/frontend-workflow.md#4-디자인-탐색과-대표-화면) |
| 공통 컴포넌트의 모양 확인 | 구현 전 [시각 카탈로그](references/frontend-workflow.md#시각-카탈로그-확인-f3), 구현 후 [실제 미리보기](references/frontend-workflow.md#컴포넌트-미리보기-준비) |
| 기존 기준으로 화면·상태·영역 추가 또는 변경 | [시안 F4와 구현 F5](references/frontend-workflow.md#5-공통-기준과-구현) |
| 시안과 구현의 불일치 수정 | [수정과 재검사 범위](references/frontend-workflow.md#수정과-재검사-범위) |
| UI·접근성·병합 결과 검토 | [구현과 대조 F5](references/frontend-workflow.md#구현과-대조-f5), [통과 기준](references/frontend-workflow.md#6-검증-환경과-통과-기준)과 [검증 증거](references/frontend-workflow.md#7-검증-증거와-완료-보고) |

프로젝트의 채택된 기준과 실제 명령이 공유 스킬보다 우선한다. 예전 프로젝트에 선택 ID나 범위별 목록이 없으면 기존 기준·시안·결정 기록으로 범위를 찾는다. ID와 승인을 추정하거나 일괄 전환하지 않는다. 근거가 없는 부분만 [보류](references/frontend-workflow.md#8-중단과-복구)한다.
