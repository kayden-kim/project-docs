# 프로젝트 문서 템플릿

에이전트와 사람이 같은 요구사항·설계에 따라 구현하도록 돕는 템플릿이다. 문서 양식, 작성 지침, 작업 절차와 스킬을 제공한다. 코드 지도·도메인 모델·모듈 설계로 구현의 구조와 흐름을 설명한다.

문서 유형과 소유 범위는 [문서 안내](docs/README.md)를, 작업 단계와 순서는 [작업 지침](AGENTS.md#작업-단계-선택)을 따른다. 프레임워크·라이브러리·실행 명령은 각 프로젝트의 요구사항과 환경에 맞게 정한다.

## 시작 경로 선택

| 상황 | 시작할 곳 |
| --- | --- |
| 새 프로젝트를 이 템플릿으로 시작한다. | [새 프로젝트 시작](#새-프로젝트-시작) |
| 기존 프로젝트에 처음 적용하거나 변경된 템플릿을 반영한다. | [기존 프로젝트에 템플릿 변경 반영](#기존-프로젝트에-템플릿-변경-반영) |
| 템플릿을 적용했고 첫 기능을 진행한다. | [적용 후 첫 기능](#적용-후-첫-기능) |
| 기획과 개발을 나눠 진행한다. | [1인 개발과 역할 분담](#1인-개발과-역할-분담) |
| 프런트엔드 디자인과 컴포넌트를 준비한다. | [프런트엔드 준비](#프런트엔드-준비) |
| 동시 실행·재시도 같은 경계에서 규칙 위반을 찾거나 기존 검증을 갱신한다. | [형식 검증 적용](#형식-검증-적용) |
| 단위·통합·E2E부터 형식·속성 검사까지 누락과 비용을 함께 개선한다. | [종합 검증 유지보수](#종합-검증-유지보수) |
| 템플릿 구조가 작업 상황마다 필요한 문서로 안내하는지 평가한다. | [템플릿 구조 검증](#템플릿-구조-검증) |
| 지침을 줄이거나 바꾼 결과가 더 나은지 확인한다. | [템플릿 개선 전후 비교](#템플릿-개선-전후-비교) |
| 적용한 프로젝트를 처음 인수한 사람이 코드를 따라갈 수 있는지 확인한다. | [구현 이해도 확인](#구현-이해도-확인) |

반복 실행할 개발·검증 명령은 [공통 just 타깃](docs/conventions/AGENTS.md#공통-just-타깃)에 맞춘다. 이 규칙은 아래 복사 범위의 `docs/`에 포함된다.

이 README는 템플릿 사용 안내다. 원본 관리와 복제는 [템플릿 규칙](docs/templates/AGENTS.md)을 따른다. 문서 목록에는 작성한 프로젝트 문서만 등록한다.

## 새 프로젝트 시작

1. 템플릿 원본을 확보한다.
2. 대상 저장소의 기존 문서·규칙과 로컬 변경을 확인한다. [작업 방식과 변경 관리](AGENTS.md#작업-방식-확인)를 따로 파악한다. 기존 자료와 현재 설명으로 판단할 수 없는 항목만 묻는다.
3. 아래 범위의 파일을 대상 저장소로 복사하고 [화면 검사를 구성](#화면-검사-자동-구성)한다. `docs/`는 전체 하위 디렉터리 구조를 그대로 이식한다. 기존 파일은 [갱신 절차](#기존-프로젝트에-템플릿-변경-반영)에 따라 병합한다.
4. 각 `docs/` 폴더의 `README.md` 문서 인덱스를 실제 작성 문서에 맞춘다. 문서가 없으면 빈 목록을 유지하고, 템플릿·작성 예정 문서는 등록하지 않는다.
5. [스킬 설치](#스킬-설치), [에이전트 연결](#에이전트-연결), [적용 결과 확인](#적용-결과-확인)을 진행한다.
6. [적용 후 첫 기능](#적용-후-첫-기능)에 따라 첫 기능을 진행한다.

| 복사 범위 | 대상에서의 처리 |
| --- | --- |
| `docs/` | 전체 하위 디렉터리 구조, 작성 지침과 시작 양식을 그대로 복사한다. 각 폴더의 `README.md` 인덱스는 실제 작성 문서에 맞춘다. `design/mockups/`는 별도 README 없이 `docs/design/README.md`에서 등록한다. |
| 루트 `AGENTS.md` | 기존 규칙을 보존하며 병합한다. 대상의 「프로젝트별 지침」에 [작업 방식·변경 관리와 해당 결정 담당](#1인-개발과-역할-분담)을 먼저 기록한다. 나머지 자리표시자는 [프로젝트 초기 설정](AGENTS.md#1-프로젝트-초기-설정)에서 채운다. |
| `.agents/skills/` | 대상 저장소에 복사하지 않는다. [스킬 설치](#스킬-설치)에 따라 사용자 디렉터리에 설치한다. |
| `.gitignore`의 `/.work/` 항목 | [부수 파일 위치](AGENTS.md#부수-파일-위치)의 `.work/`가 Git에서 제외되도록 병합한다. |
| 문서 검사(선택) | `scripts/docs_check.py`를 복사하고 루트 `justfile`의 `docs-check` 레시피를 병합한다. 기존 레시피와 셸 설정은 보존한다. |
| [설계 검증](#설계-검증-선택-실행)(선택) | [공통 스키마](docs/templates/formal-manifest.v1.schema.json)와 [명세 양식](docs/templates/formal-manifest.template.json)을 쓴다. 기본 실행기는 `scripts/formal.py`, `scripts/formal_workspace.py`, `scripts/formal_contract.py`와 `justfile`의 `formal_python`·`formal_inventory` 변수다. 설계 검증에는 `formal` 레시피를, 단일 프로세스 Python 검사에는 `scripts/formal_python.py`를 추가한다. |
| [구현 속성 테스트](#구현-속성-테스트)(선택) | 위 기본 실행기와 `properties`, 필요 시 `properties-extended` 레시피, [사용할 어댑터](#언어별-검사-결과-수집)(`scripts/formal_python.py` 또는 `scripts/formal_native.py`)를 옮긴다. [구현 명세 양식](docs/templates/properties-manifest.template.json)에 기존 시험을 연결한다. [개발용 직접 실행](#속성-검사를-직접-실행하기)은 제품의 기존 명령을 쓰거나 `properties-dev`의 본문을 그 명령으로 바꾼다. 템플릿의 `tests/`와 자체 검사용 `verify`, `verify-tools`, `verify-languages`, `verify-release`, `_verify-native`는 복사하지 않는다. |
| [실행 명세 자동 생성](#실행-명세-자동-생성)(선택) | 위 기본 실행기와 함께 `scripts/formal_manifest.py`와 `formal-manifest` 레시피를 옮긴다. 기존 빌드 도구에서 검사 명령을 내보내거나 명령을 직접 지정한다. |
| [코드 대조 후보 조회](docs/how-to/AGENTS.md#형식-검증-선택-실행)(선택) | `scripts/formal_sync.py`, `scripts/formal_contract.py`와 `formal-sync` 레시피를 옮긴다. Git과 Python 표준 라이브러리만 사용한다. |
| [규칙 변경 영향 조회](docs/how-to/AGENTS.md#규칙-변경-영향-조회)(선택) | [공통 도구](#공통-검증-도구의-버전-고정)에서 `formal-impact`를 선택한다. 규칙·시나리오에서 검사, 기본·확장 명세, 모델과 시험의 입력, 결함 변형까지 추적한다. |
| [형식 검증 커버리지 집계](#형식-검증-커버리지-집계)(선택) | 기존 집계기를 연결하거나 `scripts/docs_check.py`, `scripts/formal_contract.py`, `scripts/formal_coverage.py`, `scripts/formal_guard.py`, `scripts/formal_mutations.py`, `formal_python` 변수와 `formal-coverage` 레시피를 옮긴다. `--current`와 로컬 `--results`에는 기본 실행기, 외부 CI의 `--expected-runs`에는 `scripts/formal_workspace.py`가 필요하다. 외부 CI에서 구현 검사까지 `--complete`로 판정하려면 기본 명세를 읽을 `scripts/formal.py`와 공통 스키마도 옮긴다. 실행 방법은 프로젝트 검증 how-to에 남긴다. |
| [규칙 목록 채택 후 완료 검사](#규칙-목록-채택-후-완료-검사) | 기본 실행기와 집계기를 함께 쓰면 `scripts/formal_verify.py`, `formal_evidence` 변수와 `formal-verify` 레시피 블록(`_formal-verify` 포함)을 옮겨 제품의 기존 `verify`에 연결한다. 외부 실행기는 같은 검사 결과를 `formal-coverage --complete`로 판정한다. |
| 디자인 검사·카탈로그용 기본 도구(선택) | 기존 도구가 있으면 [같은 범위를 검사](docs/design/AGENTS.md#시각-카탈로그)하도록 재사용한다. 기본 도구를 쓰면 문서 검사와 함께 `scripts/`의 `design_check.py`, `design_catalog.py`, `design_sources.py`, `design_compare.py`, `catalog.css`, `catalog.html`, `catalog_compare.html`을 같은 버전으로 복사한다. `justfile`의 `design-compare`, `design-catalog`, `design-mockups`, `design-check`, `_design-docs`, `_design-catalog`를 병합한다. |
| [제품 구현 검사](#제품-구현-검사) 기본 도구(선택) | [적용 판단과 구성](#화면-검사-자동-구성)은 필수다. 기본 도구를 쓸 때만 `scripts/`의 `docs_check.py`, `design_check.py`, `design_compare.py`, `design_implementation.py`, `design_adopted.py`, `design_report.html`, `catalog.css`와 `design-implementation` 레시피를 같은 버전으로 옮긴다. |

이 README, `.git`, `.agents/`, `.claude` 링크와 원본의 로컬 설정은 복사하지 않는다. 제품 README에는 제품 설명과 실행 방법을 쓴다. 시작 양식을 일부 빼면 그 양식을 가리키는 지침과 링크도 고친다.

기존 프로젝트에 문서 검사를 추가할 때도 위 표의 선택 항목만 병합한다. 실행 방법은 [문서 검사](#문서-검사)를 따른다.

`{{...}}`는 프로젝트 정보로 채울 자리표시자다. 사용하지 않는 예시와 선택 항목은 제거한다.

## 기존 프로젝트에 템플릿 변경 반영

기존 프로젝트의 문서·규칙·스킬을 보존하면서 필요한 변경을 병합한다. 최초 적용도 기존 파일이 있다면 이 방식을 사용한다. 채택된 스펙이 없다면 [현재 구조와 검증 절차부터 확인](AGENTS.md#1-프로젝트-초기-설정)하고 이후 변경 범위부터 요구사항·스펙과 시나리오 검증을 연결한다.

1. 이전 원본이 있으면 새 원본·이전 원본·현재 파일을 비교한다. 이전 원본이 없으면 새 원본과 현재 파일을 비교한다.
2. 변경 항목을 반영·일부 반영·제외로 분류한다.
3. 아래 파일별 기준에 따라 필요한 변경을 병합한다. [화면 검사](#화면-검사-자동-구성)도 기존 설정과 대조해 빠진 부분만 구성한다.
4. [적용 결과 확인](#적용-결과-확인)과 영향받은 프로젝트 검증을 실행한다.
5. 영향받은 문서·지침·링크만 갱신한다. 별도의 템플릿 반영 기록은 작성하지 않는다.

| 구분 | 갱신할 때의 판단 |
| --- | --- |
| 변경하지 않은 시작 양식 | 이전 원본과 같았는지 확인한 뒤 새 원본으로 갱신한다. |
| 프로젝트에서 수정한 시작 양식 | 이전 원본·새 원본·프로젝트 수정 내용을 비교해 필요한 항목을 병합한다. |
| 작성된 프로젝트 문서 | 필요한 새 항목만 반영한다. 확정된 요구사항·ID·상태·설계·테스트 증거를 빈 템플릿으로 바꾸지 않는다. 작업마다 결과를 본문에 추가하도록 한 기존 지침은 [검증 기록](docs/AGENTS.md#검증-기록)과 대조한다. 보존할 근거와 참조하는 문서·도구를 확인하기 전에 과거 기록을 지우지 않는다. |
| `docs/` 구조·폴더별 `README.md` | 모든 하위 디렉터리를 반영하고 기존 프로젝트 전용 폴더와 문서는 보존한다. 목록에는 실제 작성한 문서만 등록한다. 아키텍처의 구현 대조 기록과 how-to의 검증 환경·버전·일자는 해당 본문에서 찾을 수 있게 한 뒤 목록의 중복 열을 뺀다. |
| 작업 지침 | 대상 루트 `AGENTS.md`의 프로젝트 규칙·링크·역할과 변경 관리 방식을 보존한다. [작업 방식 확인](AGENTS.md#작업-방식-확인)에 따라 빠졌거나 달라진 부분만 갱신한다. |
| 저장소의 템플릿 스킬 사본 | 사본에 프로젝트에서 고친 내용이 있는지 확인한다. 프로젝트 규칙은 프로젝트 문서로 옮기고 사본은 제거한다. 스킬은 [스킬 설치](#스킬-설치)에 따라 사용자 디렉터리에서 갱신한다. 템플릿에 없는 프로젝트 전용 스킬은 보존한다. |
| 기존 `.agents/skills/verify-*/`의 검증 | 기존 위치에서도 [선택 실행](#설계-검증-선택-실행)할 수 있다. [옮길 때](docs/how-to/AGENTS.md#서브시스템별-설계-검증)는 명세·모델·증명·대조 기록을 함께 옮기고 담당 규칙과 검사 ID를 유지한다. |
| 흩어진 부수 파일 폴더 | [작업 보고](AGENTS.md#작업-보고) 기준에 따라 위치를 알린다. 지우거나 `.work/`로 옮기기 전에 사용자에게 확인한다. |
| 원본에서 삭제·이동한 파일 | 프로젝트의 사용 여부와 참조를 확인하고 필요한 대체 경로를 연결한다. |

출처가 불분명한 내용은 보존한다. 보류하거나 제외한 변경은 현재 프로젝트에 필요한 지침과 링크가 유지되는지 확인한다.

### 공통 검증 도구의 버전 고정

[배포 도구](scripts/formal_kit.py)는 선택한 명령과 그 의존성만 **하나의 로컬 Git 커밋**에서 가져온다. 전역 스킬과 작업 트리의 미커밋 변경은 배포하지 않는다. 제품의 `justfile`·모델·규칙·시험·보호 기준은 제품이 관리한다.

처음 도입하거나 설정이 어긋났다면 템플릿 루트에서 `uv run --script scripts/formal_kit.py diagnose ../product`를 실행한다. 제품 파일을 바꾸거나 검사를 실행하지 않는다. 규칙 목록이 없으면 [도입 수준](docs/how-to/AGENTS.md#검증-도입-수준)부터 고른다. 목록이 있으면 진단에 나온 최소 기능과 `justfile` 예시를 실제 명령·어댑터와 대조한다. `configured`는 설정 확인 결과이지 검증 통과가 아니다.

기존 제품은 설치 전에 `uv run --script scripts/formal_kit.py diagnose ../product --json --baseline old/formal-coverage.json`으로 이전 목록과 비교한다. 이전 목록이 없으면 `--baseline`을 뺀다. `install_check`에서 제품 파일·레시피·변수와의 충돌을 확인한다. 기존 필수 검사를 유지한 채 이름을 분리하고 다시 진단한다. `blockers`의 필수 명제·시험·행 연결 누락과 보호 범위 축소부터 해결한다.

[진단](docs/how-to/AGENTS.md#검증-도입-수준)은 보호 표시가 없어도 영향 시나리오 수, 구현 근거 유무와 측정 비용으로 `recommendations`의 검토 순서를 제안한다. `candidates`는 같은 시나리오에서 통과한 기존 시험이다. 단언이 해당 규칙을 확인하는지는 사람이 검토한다. 진단은 규칙 목록을 수정하지 않는다.

1. 채택한 템플릿 버전에서 `git rev-parse HEAD`로 전체 커밋 ID를 확인한다. 아래 `COMMIT`을 그 값으로, `../product`를 이미 있는 제품 루트로 바꾼다.

   ```sh
   uv run --script scripts/formal_kit.py install ../product --commit COMMIT --features formal properties formal-manifest formal-coverage formal-verify formal-impact python tlc
   ```

   `--features`에는 쓸 기능만 적는다. 위 예시 외에 `properties-extended`, `formal-sync`도 선택할 수 있다. 어댑터는 `python`·`native`·`tlc`, 선택 측정 도구는 `bench`(입력·검사 비용과 보관), `effort`(작업 시간), `history`(실제 결함), `ci-record`([CI·제품 빌드](docs/how-to/AGENTS.md#제품-전체-검증-묶음의-평가))다. `tlc`는 `tests/native/tlc_check.py`만 옮긴다. 모델·설정과 [언어별 예제](#언어별-검사-결과-수집)는 별도로 적용한다. `formal-coverage`만 쓰면 보고서 집계용이다. 로컬 실행 원본 대조나 구현 명세 대조도 필요하면 `formal` 또는 `properties`를 함께 선택한다.

2. 제품 루트 `justfile`의 기존 셸·기본 타깃을 유지한다. 필요할 때만 실행하려면 `formal`이나 `properties` 등 쓸 기능만 설치하고 `formal_inventory := ''`와 `import 'formal-kit.just'`를 둔다. 규칙 목록을 채택하지 않았다면 `formal-verify`를 설치하거나 호출하지 않는다. 잠금 파일을 쓰면 `formal-kit-check`로 도구를 대조하되 이 명령은 모델이나 속성 검사를 실행하지 않는다.

   아래는 **규칙 목록과 필수 검사를 채택한 제품**의 연결 예다. 보호 기준·추가 시험이 있으면 [제품의 완료 설정](#규칙-목록-채택-후-완료-검사)을 쓴다.

   ```just
   formal_inventory := '--require-inventory'
   formal_evidence := ''
   import 'formal-kit.just'

   # 기존 verify의 필수 검사는 유지한다.
   verify: formal-kit-check formal-verify
   ```

3. 제품에서 `just formal-kit-check`로 `formal-kit.lock.json`의 기능별 파일 목록과 SHA-256을 검사한다. LF와 CRLF만 같은 내용으로 본다. `formal-verify`를 설치하면 `just`로 [기본·완료 설정](docs/how-to/AGENTS.md#규칙-목록을-채택한-프로젝트의-완료-검사)도 대조한다. 사용 중인 방식의 레시피, 공통 정의 덮어쓰기, `verify` 의존 순서, 고정한 목록·보호 옵션과 결과 생성 타깃을 확인한다. CI에서 원본과 대조할 때도 `just`가 필요하다. 설치 파일·잠금 파일·제품 설정을 함께 관리한다. 해당 방식의 `just formal --plan`·`just properties --plan`과 실제 정상·실패 전파도 확인한다. 도구와 설정의 일치는 검증 통과가 아니다.

로컬 대조만으로는 파일과 잠금 파일의 동시 변경을 구분하지 못한다. CI에서는 **별도로 고정한** 원본과 커밋·기능 목록으로 템플릿에서 다음 명령을 실행한다. 검사만 하며 제품 코드를 실행하지 않는다.

```sh
uv run --script scripts/formal_kit.py check ../product --source . --commit COMMIT --features formal properties formal-manifest formal-coverage formal-verify formal-impact python tlc
```

갱신·복구할 때도 대상 버전의 설치기로 같은 기능을 지정한다. 기존 기능 생략, 관리 파일 누락·수정, 다른 내용의 제품 파일과 충돌은 덮어쓰기 전에 차단한다. 기존 사본에 제품별 수정이 있다면 [수동 병합](#기존-프로젝트에-템플릿-변경-반영)으로 먼저 분리한다. [프로젝트 검증 how-to](docs/templates/how-to.template.md)에 원본 위치와 고정 기준을 연결한다. 명세 `schema_version`, 규칙 `revision`, 코드 대조 `sync_commit`은 도구 버전이 아니다.

설치 도중 파일 쓰기·교체에 실패하면 이전 파일을 복구한다. 복구도 실패하면 오류에 표시된 `previous` 폴더를 보존한다. **설치 성공 후 임시 폴더 정리만 실패하면** 새 버전은 유지된다. `just formal-kit-check`로 확인한 뒤 경고에 표시된 폴더를 정리한다. 강제 종료나 전원 차단까지 자동 복구하지는 않는다. 이 경우 채택한 버전으로 파일과 잠금을 함께 복구하고 `just formal-kit-check`를 다시 실행한다.

## 적용 후 첫 기능

사용자가 완료할 첫 기능 하나를 정한다. [대상 프로젝트의 작업별 시작 경로](docs/README.md#처음-읽는-순서)를 따른다. 빈 저장소나 실행 골격만 있는 새 프로젝트는 요구사항부터 정한다. [시안 작업과 개발 환경 준비](AGENTS.md#1-프로젝트-초기-설정)는 병행할 수 있다. 골격 검증과 첫 기능의 수용 테스트 결과는 구분한다.

에이전트에게 단계별로 요청할 수 있다.

```text
이 템플릿을 적용한 프로젝트의 초기 설정을 진행해 줘.
AGENTS.md 「1. 프로젝트 초기 설정」에 따라 기존 문서와 설정을 확인해 줘.
화면이 있거나 예정돼 있다면 기본 시안 도구와 대조 방식을 정해 줘. 다른 방식을 쓰는 제품만 스펙 경로로 구분해 줘.
실행·검증 명령은 실제로 실행해 결과를 확인해 줘.
```

```text
첫 기능의 구현 전 계획을 세워 줘.
AGENTS.md 「2. 구현 전 계획」에 따라 PRD·용어집·스펙·도메인 모델을 작성해 줘.
기존에 확정된 선택은 재사용하고 미결정 사항은 영향 범위와 함께 제시해 줘.
업무 타입은 스펙이 채택된 뒤에 계획하고, 채택된 범위와 새 제안을 구분해 줘.
```

```text
채택된 기준에 따라 첫 기능을 구현해 줘.
시나리오 태그가 있는 테스트를 실행하고 커버리지·결과 보고서를 연결해 줘.
미실행 검증과 남은 결정을 구분해 줘. 통과한 테스트로도 확인하지 못한 기대 결과가 있으면 알려 줘.
```

기존 기능의 변경 요청이 결함 수정인지 규칙 변경인지 판단할 때:

```text
이번 요청이 결함 수정인지 규칙 변경인지와 판단 근거를 알려 줘.
문제가 발생한 버전과 대상에 적용되는 스펙을 확인해 줘. 다음 출시의 정책과 다르면 같은 입력에서 각각 어떤 결과여야 하는지 알려 줘. 판단할 근거가 없으면 필요한 자료만 요청해 줘.
```

기존 구조의 복잡성을 진단할 때는 [단순화 기준](docs/architectures/AGENTS.md#기존-구조-재검토와-단순화)을 적용한다. 일반적인 기능 추가나 결함 수정에 전체 진단을 요구하지 않는다.

```text
$simplify {{기능}}을 바꿀 때 같은 판단을 여러 곳에서 고치는 이유를 찾아 줘.
유지·제거·통합의 영향을 비교해 줘. 이번에는 검토만 해 줘.
```

## 종합 검증 유지보수

[verification-maintenance](.agents/skills/verification-maintenance/SKILL.md)는 단위·통합·계약·E2E 테스트와 운영 중인 형식 검증·속성 검사를 함께 살핀다. 일반 테스트만 있어도 사용할 수 있다. [설치할 때](#스킬-설치) 참고 자료와 `scripts/` 전체를 복사한다. 실행에는 Git과 Python 3.11 이상이 필요하다. 모델·증명은 `formal-verification`, 구현 속성 검사는 `property-testing`을 함께 준비한다.

```text
$verification-maintenance 다른 작업이 없으면 내일 오전 6시(한국 시간)까지 주문·환불 검증을 유지보수해 줘.
반례의 원인을 찾고 누락된 조건을 보강해 줘. 중복된 테스트는 줄이거나 삭제해도 돼.
실제 사용자 흐름과 복구 경로는 유지하고 아침에 최적화 전후 비교 리포트와 남은 위험을 알려 줘.
```

기본적으로 검증 오류는 고치고 제품 결함은 최소 재현 사례로 남긴다. 제품 수정도 맡기려면 “채택된 스펙 위반으로 재현된 제품 결함까지 고쳐 줘”라고 덧붙인다. ‘밤새’만 지정하면 최대 6시간이며 [중단 조건](docs/how-to/AGENTS.md#종합-검증-유지보수)에 해당하면 일찍 끝낸다. 직접 호출하거나 승인한 작업에서 실행한다. 스킬이 스스로 예약을 등록하지 않는다.

**시험 삭제·축소·이관을 포함한 모든 검증 최적화에 [전후 비교 리포트](.agents/skills/verification-maintenance/references/optimization.md#필수-비교-리포트)가 필요하다.** 작업 트리의 입력과 실제 명령 결과를 고정하고 한 변경씩 격리해서 대조한다. `comparison.md`에서 실행 시간, 통과·실패·건너뜀, 유지한 보장과 대체 검사, 기각·보류 이유를 확인한다. 보고서나 동등한 검출 근거가 없으면 적용하지 않는다.

기존 결과가 있으면 [계획 초안](.agents/skills/verification-maintenance/references/optimization.md#기존-근거로-초안-만들기)에서 시작한다. **실행에는 위임 담당자가 별도로 발급한 [위임서](.agents/skills/verification-maintenance/references/optimization.md#위임서와-실행-계획)가 필요하다.** 위치는 `../.maintenance-grants/<프로젝트 폴더명>/<실행 ID>.json`이다. 작업자가 그 경로를 쓸 수 없도록 권한을 분리한다. `--start`에서 위임과 계획을 대조한다. 수정·삭제 권한, 필수 단계와 원래 실패를 작업자가 재정의할 수 없다. 중단해도 누적 예산과 절대 마감은 유지된다.

수정할 경로가 없으면 `permissions`를 생략한다. 단순 점검은 `--observe 계획파일` 한 번으로 최종 대조까지 실행한다. 제품 수정은 승인 근거와 대상 경로를 따로 지정하고 [같은 반례](.agents/skills/verification-maintenance/references/optimization.md#반례-재현)를 수정 전·사본·최종 원본에서 확인한다. 영향 경로와 호출자가 명확할 때만 후보별 반복 측정을 좁힌다. 최종 검사에서는 전체 묶음과 필수 단계를 생략할 수 없다.

`--finish`가 최종 검사에 성공해도 격리 사본의 수정은 미확정이다. 원본 프로젝트 루트에서 `python <스킬 경로>/scripts/report.py <실행 ID> --check`까지 통과해야 완료된다. `.work/reports/verification-maintenance/<실행 ID>/summary.md`에서 남은 위험, 첫 실패와 재시도, 보류 이유, 실제 실행 비용과 예상 절감 시간을 확인한다. [중단과 이력](.agents/skills/verification-maintenance/references/optimization.md#중단과-이력)은 유지보수 작업에만 적용한다.

- [임시 공간](.agents/skills/verification-maintenance/references/optimization.md#임시-작업-공간)은 명령마다 분리한다. 실행기 밖에서도 하위 에이전트를 포함해 이번 작업이 만든 경로만 정리한다. 공유 폴더를 통째로 비우지 않는다.
- `scope`는 고정 ID, `scope_name`은 표시명이다. 분할·통합 시 `scope_sources`로 이전 범위를 연결한다. 이전 필수 단계와 보호 조건을 줄이려면 별도 결정이 필요하다. `--draft`에 완료 저널을 주면 이전 기준과 변경 경로부터 검토할 수 있다.
- 한 명령이라도 입력을 바꾸면 다음 명령을 시작하지 않는다. `python <스킬 경로>/scripts/report.py <실행 ID> --status`로 상태·허용 명령·제약을 조회한다. 재개 전 우선 작업과 공유 자원·마감 승인은 직접 확인한다.
- JUnit 실패 표시나 일반 예외만으로 제품 반례를 확정하지 않는다. 제품과 검증 파일을 함께 고치거나 이후 검증 파일 지문이 달라지면 결함 당시 제품과 현재 검증 파일을 결합한 `--red` 사본에서 같은 위반을 확인한다. 기각한 사본은 원본 기준을 바꾸지 않는다.
- 기존 시험으로 충분하면 `--finish`와 `--check` 사이에 [변경 없는 직접 검토](.agents/skills/verification-maintenance/references/optimization.md#실행과-판정) `--review 파일`을 한 번 제출할 수 있다. 실행기는 검사 ID와 입력·실행 원본을 대조한다. 단언이 업무 규칙을 검증하는지는 검토자가 판단한다.
- [운영·보관 현황](.agents/skills/verification-maintenance/references/optimization.md#운영과-보관)은 `--operations --quick`으로 요약을, `--operations --limit 10`으로 최근 원본을 본다. 보관과 장기 추세 평가는 제한 없이 전체 원본을 대조한다. 위임 목적별로 운영(`operation`)·연습(`exercise`)·이전 미기록을 분리한다. 실제 반영 후 절감은 `실행 ID/변경 ID`로 귀속한다. 최적화와 전체 유지보수의 순절감·결함 수정·검증 보강·통화별 비용은 각각 보고한다.

## 형식 검증 적용

**평소에는 일반 테스트와 프로젝트의 필수 검사만 실행한다.** 형식 검증과 속성 검사는 따로 선택할 수 있다. 입력 조합이나 경계값을 놓치기 쉽다면 속성 검사를, 동시 요청이나 장애 복구 순서가 중요하다면 형식 검증을 제안한다. [위험 수준](docs/how-to/AGENTS.md#검증-도입-수준)만으로 검사를 추가하거나 실행하지 않는다.

| 목적 | 제품에서 실행할 명령 예시 |
| --- | --- |
| 일반 작업 완료 | 기존 `just verify` 또는 CI. 이미 필수인 검사와 보호 기준은 유지한다. |
| 취소 요청의 재시도 순서만 모델로 확인 | `just formal --subsystem cancel` |
| 실제 취소 함수의 입력 조합만 확인 | `just properties --subsystem cancel` 또는 해당 시험을 실행하는 기존 명령 |
| 규칙 목록과 시나리오의 연결만 집계 | `just formal-coverage` (검증기를 실행하지 않음) |
| 채택한 규칙 목록의 필수 검사와 완료 판정 | `just formal-verify` (제품의 `verify`가 호출하면 따로 반복하지 않음) |

사용자가 요청한 방식과 범위만 추가로 실행한다. 결함 주입과 별도 커버리지 분석도 선택 사항이다. 한 번 실행한 검사를 이후 작업의 필수 조건으로 만들지 않는다. [필수 채택](#규칙-목록-채택-후-완료-검사)은 별도 결정이다. 템플릿 자체의 `verify`는 검증 도구를 시험하므로 제품의 기본 설정으로 복사하지 않는다.

**검증을 실행하거나 통과 여부를 판정하는 데 AI나 스킬은 필요하지 않다.** 모델·증명은 `tests/formal/<이름>/`, 구현 속성 검사는 `tests/properties/`에서 관리한다. 필수 검사와 보호 기준은 루트 `formal-coverage.json`에 연결한다. 기존 명령이나 CI가 실제 검사를 실행하고 근거를 확인한다.

에이전트로 검사를 설계·갱신하고 반례를 해석할 때는 모델·증명에 [formal-verification](.agents/skills/formal-verification/SKILL.md), 실제 구현 시험에 [property-testing](.agents/skills/property-testing/SKILL.md)을 쓴다. 공통 스킬은 [사용자 디렉터리에 설치](#스킬-설치)한다. TLA+ 결과 해석을 돕는 `statechart`는 별도 도구다.

스펙의 규칙을 먼저 정하고 [질문에 맞는 검사](docs/how-to/AGENTS.md#설계-검증과-구현-속성-테스트)를 고른다. 예를 들어 “환불은 한 번만”이라는 규칙에서 **설계**는 응답 유실과 재시도가 겹치는 순서를 모델로 탐색한다. **구현**은 생성한 취소 요청을 실제 코드에 보내 환불 횟수를 확인한다. 규칙 ID는 공유하지만 통과 근거는 별개다. 생성 테스트로 모든 순서를 증명했다고 보고하지 않는다.

[서브시스템별 설계 검증](docs/how-to/AGENTS.md#서브시스템별-설계-검증)에 전용 스킬을 만들 필요는 없다. 도메인 가정이나 반례 판독 절차를 반복해서 안내해야 할 때만 `verify-*`에 절차와 원본 위치를 적는다. 기존 검사에서 모델이 제품 코드를 직접 읽는다면 그 의존성을 유지한다. 전환 전후에 필수 검사 ID와 실패 전파를 대조한다.

```text
$formal-verification $property-testing 주문 취소의 설계 검증과 구현 속성 테스트 커버리지를 평가해 줘.
응답 유실과 동시 요청을 구분하고 이번에는 기존 자료로만 판단해 줘.
```

```text
$property-testing 보고서에서 부분 대응인 응답 유실 경로에 구현 속성 테스트를 추가해 줘.
취소를 재시도해도 환불이 중복되지 않는지 확인하고, 반례가 나오면 제품 수정 없이 재현 순서를 알려 줘.
```

```text
$formal-verification $property-testing 환불 처리의 잠금 범위가 바뀌었어. 기존 모델과 구현 시험을 대조하고
필요한 검증만 갱신해 줘. 기존 모델의 오류와 실제 제품 결함을 구분해 줘.
```

[커버리지](docs/AGENTS.md#형식-검증-커버리지)를 요청할 때는 대상 기능과 비교할 기준 버전을 지정할 수 있다. `just docs-check`는 문서 연결을 검사할 뿐, 제품의 형식 검증이나 규칙 대응률을 계산하지 않는다.

### 규칙 목록 채택 후 완료 검사

루트 `formal-coverage.json`에 필수 검사를 연결한 프로젝트는 `just verify` 한 번으로 정상 검사부터 [보호 범위 대조](docs/how-to/AGENTS.md#검증-범위-축소-검사)까지 마치도록 구성한다. **제품의 기존 `verify`를 유지**하고 기본 실행기를 쓰면 의존 대상에 `formal-verify`를 추가한다. 잠금 파일을 쓰면 `verify: formal-kit-check docs-check formal-verify`처럼 도구와 설정을 먼저 확인한다. 템플릿 자체의 `verify`는 복사하지 않는다.

1. `formal_inventory := '--require-inventory'`로 고정한다. `just formal-verify`는 목록에 연결한 방식만 실행한다. 설계는 유효한 통과만 재사용하고 구현은 기본 묶음 전체를 새로 실행한다. 목록 누락이나 필수 검사 0건은 오류다.
2. 보호 기준과 추가 시험이 없으면 `formal_evidence := ''`로 시작한다. 보호를 채택하면 **이전 채택 보고서의 SHA-256을 변경 측에서 수정할 수 없는 제품별 CI 설정에 고정**한다. `formal-kit-check`와 완료 검사에 `FORMAL_GUARD_SHA256`으로 전달한다. 로컬도 같은 값을 사용한다. `--guard`에는 그 보고서의 경로를, 일반 시험과 결함 주입에는 결과를 생성하는 프로젝트의 `just` 타깃 이름을 지정한다.

   ```just
   formal_evidence := '--guard .work/reports/before.json --scenario-target report-scenarios --mutation-target report-mutations'
   ```

   `formal_evidence`는 상수 문자열이다. 위 세 옵션과 `--jobs 1`~`--jobs 32`는 각각 한 번만 쓴다. 공유 자원을 쓰는 검사는 `--serial 검사ID`로 분리한다. 예: `formal_evidence := '--jobs 2 --serial cancel/retry/RefundOnce --serial orders/refund-once'`. `formal-kit-check`와 `formal-verify` 모두 축약 옵션, 알 수 없는 옵션, 중복되거나 목록에 없는 검사 ID를 거부한다.

   `formal-verify`는 검사 정책·변형 연결·보호 기준을 먼저 확인한다. 정상 검사 후 `just report-scenarios <출력 경로>`, `just report-mutations <출력 경로>`를 순서대로 실행한다. 두 타깃은 각각 [일반 시험 결과](docs/how-to/AGENTS.md#시나리오별-검증-대조)와 [결함 주입 결과](docs/how-to/AGENTS.md#결함-주입-결과-집계)를 인수로 받은 새 경로에 쓴다. 생성기가 실패하거나 이번 파일을 쓰지 않으면 집계하지 않는다. [복사 회귀 시험](scripts/test_formal_copy.py)의 `test_product_verify_requires_fresh_scenarios_and_detected_mutations`에서 제품 구성 예시를 볼 수 있다.

3. `just verify`로 확인한다. 이번 원본을 `--complete`로 집계하므로 입력 관찰이 불완전한 TLC·네이티브 검사도 직접 실행한 근거로 판정한다. 보호 지문이 있으면 현재 목록에서 보호 대상을 모두 지워도 `--guard`가 필요하다. 지문이 다른 보고서는 거부한다. 미검토 시나리오, 필수 검사 실패·누락, 보호 범위 축소, 필수 결함 미검출은 완료를 막는다. `properties-extended`는 별도로 채택한 경우에만 추가 실행한다.
4. 기존 시험이나 CI가 이미 정상 검사를 실행하면 중복 호출하지 않는다. 같은 완료 명령에서 [이번 원본과 기대 정보](#형식-검증-커버리지-집계)를 `just formal-coverage --complete --results .work/reports/results.json --expected-runs .work/reports/expected.json`에 전달한다. 보호 기준·일반 시험·변형 옵션도 함께 고정한다. 이 명령은 검사 자체를 실행하지 않는다.

규칙 목록을 채택하지 않은 프로젝트는 기존 명령을 그대로 쓴다. 도입 시 [필수 검사와 누락 전파](docs/how-to/AGENTS.md#규칙-목록을-채택한-프로젝트의-완료-검사)를 확인한다.

### 구현 속성 테스트

기존 `cargo test`, `unittest`, `pytest` 등으로 실제 함수를 호출한다. `just properties`는 기본 사례를 매번 실행한다. `just properties-extended`는 더 긴 시퀀스나 많은 사례를 지정한 별도 실행이다. 모델 검증기는 호출하지 않는다. 이미 전체 시험에 포함된다면 프로젝트 `just verify`에서 다시 호출하지 말고 그 시험의 결과를 사용한다.

기본 도구를 쓰는 경우:

1. [구현 명세](docs/templates/properties-manifest.template.json)를 `tests/properties/orders/manifest.json`처럼 서브시스템별로 복제한다. 이름은 영문·숫자로 시작하고 `_`, `-`도 쓸 수 있다. 기존 `tests/properties/manifest.json`은 이름 없는 공통 묶음이다. 시험 소스는 옮기지 않는다. 한 명령이 여러 규칙을 확인하면 같은 검사 ID를 여러 행에 연결한다. 확장이 필요하면 같은 폴더에 `extended.json`을 둔다. 설계와 같은 v1 스키마를 쓴다.
2. 구현 전용 입력에는 제품 파일·생성기·픽스처를, 설계 입력에는 스펙·모델을 등록한다. 공유 입력은 양쪽에 둔다. 구현 전용 파일 수정 후 `just formal --plan`에서 기존 설계 결과가 재사용되고 `just properties`에서 변경된 코드가 실행되는지 확인한다. 원자성이나 호출 순서가 바뀌면 계획과 별개로 모델을 검토한다.
3. `just properties --changed --plan`으로 선정 이유만 확인한다. `just properties --changed`는 영향받은 묶음을, `just properties --subsystem orders`는 주문 묶음을 강제로 실행한다. 선택하지 않은 시험은 이번 결과에 포함하지 않는다. `just properties-extended`에도 같은 옵션을 쓸 수 있다. [완료 시 필요한 범위](docs/how-to/AGENTS.md#설계-검증과-구현-속성-테스트)는 개발 중 선택과 구분한다.
4. `.work/reports/formal/properties/`와 `properties-extended/` 아래에서 묶음별 로그를 확인한다. `--current`에는 입력을 관찰한 기본 검사만 연결한다. 관찰이 불완전하면 `--changed`에서도 다시 실행한다. 이번 결과는 [실행 기록으로 직접 집계](#형식-검증-커버리지-집계)할 수 있다.

확장 실행에는 기본 명세와 확장 명세가 모두 필요하다. `extended.json`은 기본 `inputs`·`tools`·`env`에 필요한 항목을 추가하고, `commands`는 확장 명세의 명령만 실행한다. 규칙 목록이 있으면 **같은 폴더의 기본 검사 ID** 중 확장할 것만 골라 그대로 쓴다. 예를 들어 `orders/refund-once`의 생성량을 늘릴 때는 `-long`을 붙인 새 ID가 아니라 명령 인수를 바꾼다. 기본 정책과 하한은 확장에도 적용한다.

`tests/properties/`에서는 명세만 자동으로 포함한다. 나머지 파일은 기본 또는 확장 명세의 `inputs`에 등록한다. 미등록 파일이 있으면 `--changed --plan`도 경로를 표시하고 오류로 끝난다. 확장 전용 파일은 `extended.json`에만 등록한다. 기본 입력으로 폴더 전체를 등록하지 않으면 확장 전용 파일을 바꿔도 기본 결과를 유지할 수 있다. 입력 등록은 시험 수집과 다르므로 실제 실행 목록도 대조한다.

템플릿 자체에서 `just verify`는 문서 검사, 기본 속성 테스트와 명세 생성·지문 계산·선택·병렬 실행·집계·보호 범위·결함 주입 판정·어댑터 회귀 시험을 실행한다. Rust·Node 실행은 해당 도구가, 심볼릭 링크 시험은 생성 권한이 필요하다. 제품의 전체 검증이나 설계 검증을 대신하지 않는다.

복사 범위만 확인하려면 템플릿에서 `uv run --script scripts/test_formal_copy.py -v`를 실행한다. 임시 저장소에 필요한 파일과 `just` 레시피만 옮겨 모델·명세 생성, 구현 시험·로컬 집계, 보고서 단독 생성·외부 CI 집계를 확인한다. 이 회귀 시험은 제품에 복사하지 않는다.

**템플릿 배포 전에는 `just verify-release` 한 번으로 검사한다.** `verify`, `verify-tools`, `verify-languages`를 묶고 공통 어댑터 시험을 한 번만 실행한다. 제품에는 실제 쓰는 도구만 도입한다. 아래 시험은 Git·uv가 필요하며 첫 실행에는 의존성을 내려받는다. 명시한 도구가 없으면 실패한다.

[템플릿 검증 CI](.github/workflows/verification.yml)는 PR과 `main` 푸시(직접 반영·병합 모두)에서 자동 실행한다. 다른 브랜치 푸시만으로는 실행하지 않는다. 수동 재현은 **Actions → Template verification → Run workflow**를 쓴다. Windows 2025(Python 3.14)와 Ubuntu 24.04(3.11·3.14)에서 캐시·이전 결과를 복원하지 않고 `just verify-release`와 `just properties-extended`를 모두 확인한다. 도구 설치 실패, 검사 실패, 미실행을 구분한다. 도구 버전·커밋·로그·보고서는 환경과 시도별 `verification-*` 아티팩트에서 14일간 확인한다.

제품에는 이 작업을 그대로 복사하지 않는다. 직접 반영하는 브랜치의 푸시와 검토하는 PR·MR에 [제품의 완료 명령](docs/how-to/AGENTS.md#규칙-목록을-채택한-프로젝트의-완료-검사)을 연결한다. 푸시 후 검사는 반영을 막지 못하므로 배포할 커밋의 통과 여부를 확인한다.

- `just verify-tools`: [Python·Rust·Node.js·TLC](scripts/test_formal_tools.py), [Z3 증명](scripts/test_formal_proof.py), [복구 모델 결함 검출](scripts/test_formal_recovery.py). Cargo와 링커·Node.js 22.12 이상과 npm·Java 11 이상이 필요하다. [TLC 1.7.4 JAR](https://github.com/tlaplus/tlaplus/releases/download/v1.7.4/tla2tools.jar)은 `TLA2TOOLS`에 경로를 지정하거나 `~/.cache/tlaplus/v1.7.4/tla2tools.jar`에 둔다. [어댑터](tests/native/tlc_check.py)가 고정한 SHA-256과 대조한다.
- `just verify-languages`: [TypeScript](scripts/test_formal_typescript.py), [Go](scripts/test_formal_go.py), [Java·Kotlin](scripts/test_formal_jvm.py). Node.js 22.18 이상과 npm, Go 1.25 이상, JDK 17 이상(`JAVA_HOME`), Maven 3.9(`MAVEN_HOME`)을 준비한다. 하나만 확인하려면 `uv run --script scripts/test_formal_go.py -v`처럼 해당 파일을 실행한다. Maven 의존성은 `MAVEN_REPO` 또는 `.work/downloads/verification-p3/repository/`에 저장한다.

### 속성 검사를 직접 실행하기

수정한 함수를 바로 확인하려면 **`just properties-dev`**를 실행한다. 템플릿에서는 Python의 `unittest`가 [판정 우선순위](tests/properties/test_verdicts.py)와 [부분 실행 조합](tests/properties/test_selection.py)을 한 프로세스에서 검사한다. Git 입력 목록·지문을 수집하지 않고 `.work/reports/formal/`의 실행 기록도 만들거나 바꾸지 않는다. 실패는 테스트 러너가 그대로 알린다.

제품에서는 아래처럼 평소 쓰는 시험 명령을 직접 호출한다. 예시 파일·패키지 이름은 제품의 것으로 바꾼다. 개발용 명령 때문에 시험 본문을 복제하지 않는다.

| 제품 환경 | 직접 실행 예 |
| --- | --- |
| Python | `python -B -m unittest discover -s tests/properties -v` 또는 `python -m pytest tests/properties` |
| Rust | `cargo test --locked --test refund` |
| Node.js / TypeScript | `node --test tests/refund.test.mjs` 또는 프로젝트 로더를 적용한 `node --test tests/refund.test.ts` |
| Go | `go test -count=1 ./orders` |
| Java / Kotlin | `mvn -Dtest=RefundTest test` 또는 `./gradlew test --tests RefundTest` |

직접 실행은 수집한 시험 이름과 건너뛴 범위를 보고 판단한다. **필수 검사나 변경 영향 분석을 대신하지 않는다.** 영향받은 묶음이 필요하면 `just properties --changed`를 쓴다. 속성 검사가 필수라면 프로젝트의 [완료 명령](#규칙-목록-채택-후-완료-검사)으로 전체 필수 범위를 확인한다. 이전 실행 기록은 직접 실행의 증거가 아니다.

### 여러 시험을 한 프로세스에 묶기

실행 환경과 설정이 같고 전역 상태가 다음 시험에 영향을 미치지 않는 경우에만 묶는다. 템플릿의 [기본 명세](tests/properties/manifest.json)는 Python 파일 두 개를 `coverage/independent-verdicts` 한 검사로 실행한다. [확장 명세](tests/properties/extended.json)는 같은 파일에 `--` 뒤의 공통 인수를 전달한다.

```json
["python", "scripts/formal_python.py", "--suite", "tests/test_debit.py", "tests/test_credit.py"]
```

- `--suite`는 구현용이다. 같은 폴더의 서로 다른 Python 파일 두 개 이상을 지정하거나 `--suite tests/orders --modules 2 --tests 5`처럼 폴더 바로 아래 `test_*.py` 파일 수와 전체 시험 수를 고정한다. [파일별 판정과 시험 ID](docs/how-to/AGENTS.md#같은-프로세스에서-여러-시험-실행)는 유지한다. 격리된 프로세스가 필요하면 명령을 나눈다. 입력 관찰이 불완전하면 `--suite` 앞에 `--no-reuse`를 붙인다.
- 규칙 목록의 `test_ids`는 `tests/test_debit.py::Balance.test_delta`처럼 경로로 구분한다. 각 모듈은 자신의 `FORMAL_WORKLOAD`에 판정 건수를 기록한다. 시험 하나면 `{"cases":30}`, 여럿이면 `{"cases":30,"test_cases":{"Balance.test_delta":20,"Balance.test_zero":10}}`과 같이 **모듈 안의 이름**을 쓴다. 어댑터가 경로를 붙여 합산한다.
- [규칙 목록 예시](docs/templates/formal-coverage.template.json)는 중복 요청을 전체에서 10건 이상, 그중 `Refund.test_retry`에서 5건 이상 요구한다. 묶음 전체의 `required_classes`와 특정 시험의 `required_test_classes`를 구분한다. 후자를 쓰면 [시험별 분류 실측치](docs/how-to/AGENTS.md#검사별-실행-근거) `test_class_hits`도 모듈 안의 이름으로 기록한다. 다른 시험에서 중복 요청을 100건 판정해도 재시도 시험의 0건을 보충할 수 없다.
- 다른 언어에서는 기존 테스트 러너가 같은 실행 단위로 지원하는 시험을 한 명령에 넣고 [시험별 근거](docs/how-to/AGENTS.md#검사별-실행-근거)를 유지한다. 한 명령이 한 프로세스라는 보장은 없다. 기존 검사 ID를 자동으로 합치거나 누락된 시험을 총량으로 대신하지 않는다.

### 언어별 검사 결과 수집

사용하는 어댑터 파일과 제품·시험·의존성 파일은 `inputs`에, 어댑터가 호출하는 도구는 `tools`에 넣는다. 아래는 `commands`의 검사 ID에 지정할 인수 배열 예시다. 테스트 이름 필터로 필수 검사를 숨기지 않고 전체 묶음에 해당하는 파일이나 대상만 지정한다.

| 대상 | 명령 | 판정 근거 |
| --- | --- | --- |
| Python `unittest` | `["python","scripts/formal_python.py","tests/test_refund.py"]` | 모듈을 불러와 `TestCase`를 수집한다. `__main__`에서만 준비하는 설정은 시험 준비 함수로 옮긴다. 생성 입력 수가 아니라 테스트 메서드가 집계 단위다. |
| Rust | `["python","scripts/formal_native.py","rust","--","cargo","test","--test","refund"]` | 표준 libtest 요약을 읽는다. `ignored`·`filtered out`은 건너뛰기다. Windows에서 링커 탐색에 필요한 `ProgramData` 등은 `env`에 등록한다. |
| Node.js | `["python","scripts/formal_native.py","node","--","node","--test","tests/refund.test.mjs"]` | `node:test` 이벤트에서 성공·실패·건너뛰기·불러오기 오류를 구분한다. 이름 필터와 분할 실행은 허용하지 않는다. TypeScript 로더가 필요하면 프로젝트 설정에 맞게 명령에 포함한다. |
| Go | `["python","scripts/formal_native.py","go","--","go","test","./..."]` | 결과 캐시를 끄고 패키지와 시험 이름으로 이벤트를 대조한다. 실패한 시험에 `t.Attr("formal.violation", 최소입력)`이 있어야 반례다. |
| JUnit XML 출력 도구 | `["python","scripts/formal_native.py","junit","--","python","-m","pytest","tests/test_refund.py","--junitxml={report}"]` | `{report}`를 이번 실행 전용 경로로 바꾼다. `failure`는 실패, `error`·누락·제외는 미실행이다. |

[공통 실패 사례](scripts/test_formal_native.py)에서 시험 본문의 단언 위반과 준비·도구·실행 오류를 구분한다. **실패한 프로세스가 모두 반례는 아니다.** Python과 Node.js에서는 준비·정리 단계나 일반 예외를 `not_run`으로 처리한다. Rust에서는 표준 단언 출력을 남긴다. 임의 메시지만 있는 `panic!`이나 `assert!(조건, "메시지")`는 원인을 구별할 수 없어 `not_run`이다. JUnit은 생성 도구가 `<failure>`와 `<error>`를 구분하는지 확인한다.

설계용 `formal_python.py`는 모델 명령 하나를 검사 하나로 다룬다. 명시적인 종료 코드 `1`은 반례로, 처리되지 않은 Python 예외는 실행 오류로 구분한다. 다른 모델 검증기는 자체 결과를 [검사별 실행 근거](docs/how-to/AGENTS.md#검사별-실행-근거)로 변환한다.

`formal_native.py`는 [네이티브 계측](docs/how-to/AGENTS.md#네이티브-검사의-통계와-입력)으로 생성량·재현 정보와 관찰한 입력을 모은다. 시험 통과 수를 생성량으로 쓰지 않는다. 부분 관찰은 미등록 입력을 찾는 데만 쓰며 `--current`의 자동 연결이나 재사용을 허용하지 않는다. 이번 결과는 `just formal-coverage --results .work/reports/formal/properties.json`으로 지정한다.

`just properties --changed`에서 네이티브 검사를 제외하려면 프로젝트가 빌드·실행 입력을 모두 수집하는 검사에만 `check_policy`의 `native_inputs`를 지정한다. 언어별 도구가 확인한 경로와 이번 실행의 전체 관찰 기록을 대조한다. 입력 근거가 부족하면 변경이 없어도 다시 실행한다. 완료 시에는 기본 구현 검사를 모두 실행한다.

`protection.rules`의 규칙·경계조건에 연결한 `test`·`generated`는 **시험이 하나여도** `check_policy`의 `test_ids`에 전체 시험 ID를 등록한다. 업데이트할 때는 이전에 채택한 이름과 대조한다. 수집한 ID 집합이 달라지면 건수와 무관하게 통과할 수 없다. `generated`가 여러 시험을 실행하면 보호 여부와 관계없이 `test_ids`와 [시험별 판정 건수](docs/how-to/AGENTS.md#검사별-실행-근거) `test_cases`가 모두 필수다. 시험별로 구별할 수 없거나 고정 시험과 생성 시험이 섞였으면 명령을 나눈다.

**기존 실행기 이전**: 실행 명세 v1을 바꾸지 않는다. 종료 코드만 반환하던 명령을 위 어댑터나 같은 결과 형식을 제공하는 실행기에 연결한다. 실행기와 집계기를 함께 갱신한다. `status`와 `evidence`만 있는 과거 결과에 임의로 건수를 붙이지 말고 새로 실행한다. 정상·위반·0건·건너뛰기·도구 오류가 구분되는지 확인한다.

**유효 입력 직접 생성:** [Hypothesis](tests/native/hypothesis_sequence.py), [fast-check](tests/native/ledger.test.mjs), [proptest](tests/native/sequence.rs) 예시는 길이 1~8의 요청 목록을 만든다. 빈 목록을 만든 뒤 버리지 않는다. 중복 요청은 제품이 거절해야 하는지 확인할 **판정 대상**이므로 그대로 넣는다. 빈 목록의 처리도 계약에 있으면 그 동작을 별도로 검사한다.

제품에서는 해당 라이브러리가 설치된 프로젝트 실행 파일과 잠금 파일을 등록한다. `python`은 `PATH`에서 찾은 실행 파일을 사용한다. 실행기용 환경과 제품 환경이 다르면 제품 가상환경의 실행 파일 경로를 명세에 지정한다.

**계측을 제품 시험에 연결하기.** 아래 예시는 같은 요청 키가 앞에 한 번이라도 있으면 `duplicate`, 바로 앞 키와 같으면 `retry`로 함께 센다. 한 사례가 두 분류 모두에 해당할 수 있다. 기대값·실패 판정은 제품 시험에 두고 계측 코드만 가져온다. 보조 파일도 실행 명세의 `inputs`에 등록한다.

| 환경 | 가져올 파일과 배치 |
| --- | --- |
| Python | 시험 모듈 옆 [metering.py](tests/native/metering.py). 모듈마다 `Meter` 하나, `unittest` 메서드마다 `meter.record(self)` 하나 |
| JavaScript·TypeScript | Node 시험용 [metering.mjs](tests/native/metering.mjs)와 TypeScript용 [metering.d.mts](tests/native/metering.d.mts). 시험의 상대 경로에 맞춰 가져온다. |
| Rust | [support/mod.rs](tests/native/support/mod.rs)를 `tests/support/mod.rs`에 놓고 시험 스레드에서 계측을 시작한다. |
| Go | 시험 패키지에 [metering_test.go](tests/native/go/metering_test.go)를 넣고 패키지 이름을 맞춘다. |
| Java·Kotlin | 시험 소스에 [Meter.java](tests/native/jvm/java/src/test/java/example/Meter.java) 또는 [Meter.kt](tests/native/jvm/kotlin/src/test/kotlin/example/Meter.kt)를 넣는다. 일반 JUnit 메서드의 `TestInfo`를 `@BeforeEach`에서 받는다. |

시험·작업자마다 별도 기록을 사용한다. 입력을 직접 만들면 `start` → 입력 생성 → `generated`(Go는 `Generated`) 순서로 기록한다. 라이브러리가 완성된 입력을 넘기면 그때 `start`만 호출한다. 초기 상태를 준비하고 `prepared` 뒤에 판정한다. `judged`에 성공 여부·실제로 실행한 단계 수·분류별 해당 여부를 넘긴다. 판정 전 버린 입력은 `reject`로 끝낸다. 최초 반례 뒤의 축소·재현은 세지 않는다. [작업자별 기록](docs/how-to/AGENTS.md#네이티브-검사의-통계와-입력)과 수집한 시험 ID를 대조한다.

**TLA+ 예시:** [환불 모델](tests/native/Refund.tla)과 [설정](tests/native/Refund.cfg)은 응답 유실 뒤 재시도해도 중복 환불되지 않는지 확인한다. `tlc_check.py`에 모델·설정 경로를 전달한다. `--reach 'reply-lost=reply = "lost"'`는 해당 상태에 도달했는지, 검사 정책의 `"required_predicates":["AtMostOnce","DoneMeansRefunded"]`는 두 불변조건을 실제로 평가했는지 확인한다. 후자는 TLC의 계측 보고서를 사용하며 시간 속성까지 확인하지 않는다.

기본 모드는 JVM의 입력을 모두 알 수 없으므로 매번 실행하고 이번 `--results`로 집계한다. **외부 입력 없이 결정적으로 동작하는 모델**만 [격리 실행](docs/how-to/AGENTS.md#tlc-격리-실행과-재사용)을 선택한다. 아래는 모델과 설정을 `tests/formal/refund/model/`에 둔 프로젝트의 `tests/formal/refund/manifest.json`이다. `JAVA`에는 버전 관리자 대신 JDK의 실제 실행 파일을 지정한다.

```json
{
  "schema_version": 1,
  "inputs": ["tests/native/tlc_check.py"],
  "env": ["JAVA", "TLA2TOOLS"],
  "commands": {
    "refund/safety": ["python", "tests/native/tlc_check.py", "tests/formal/refund/model/Refund.tla", "tests/formal/refund/model/Refund.cfg", "--isolated"]
  }
}
```

`just formal --fresh` 후 `just formal --plan`으로 재사용 여부를 확인한다. 같은 폴더의 다른 `.tla` 파일이나 JDK·JAR 바이트가 바뀌어도 다시 대조한다. [실제 TLC 회귀 시험](scripts/test_formal_tlc.py)은 간접 모듈 변경, 반례, 관찰 누락, 같은 경로의 도구 교체도 확인한다.

**Rust 예시:** [proptest 시퀀스 시험](tests/native/sequence.rs)은 중복 삽입을 입력의 앞부분과 대조한다. Rust 프로젝트의 `tests/sequence.rs`에 놓고 `proptest` 1.9.0(`std`), `serde_json` 1을 개발 의존성으로 쓴다. 어댑터 명령에서 `cargo test --test sequence`를 지정한다. `repeated_insert` 한 개와 시퀀스 판정 100건은 다른 수치다. 실패 시 축소 과정은 사례 수에서 빼고 시드와 최소 입력을 남긴다.

**같은 요청 키를 두 번 받는 경우**를 세 환경에서 비교할 수 있다. 재현 가능한 작은 프로젝트이며 해당 언어의 모든 빌드 방식이나 실제 제품의 검증 범위를 대표하지 않는다.

- [TypeScript](tests/native/typescript/ledger.test.ts)는 `tsc --noEmit`으로 타입을 검사한 뒤 `node` 모드로 프로젝트 루트에서 `node --test tests/native/typescript/ledger.test.ts`를 실행한다. 상위 폴더의 `metering.mjs`를 공유한다. 타입을 지우고 실행하는 것과 타입 검사를 구분한다.
- [Java 열거 예제](tests/native/jvm/java/pom.xml)는 길이 1~4의 입력 순서를 모두 검사한다. [Java 생성 예제](tests/native/jvm/jqwik/pom.xml)는 같은 제품과 `Meter.java`를 사용한다. [jqwik 1.9.3](https://jqwik.net/docs/1.9.3/user-guide.html)으로 1,000건을 생성하고 결함을 넣으면 중복 키 `[0, 0]`으로 축소해 재현한다. 시드는 `20270101`이다. 버전을 바꿀 때는 [배포 조건](https://jqwik.net/release-notes.html)과 시드 재현성을 다시 확인한다.
- [Kotlin](tests/native/jvm/kotlin/src/test/kotlin/example/LedgerTest.kt)은 JUnit 안에서 [Kotest Property](https://kotest.io/docs/proptest/property-based-testing.html)의 `checkAll`로 같은 시드에서 1,000건을 생성한다. JVM 예제는 `junit` 모드에서 [Maven 실행 예시](tests/native/jvm/maven_junit.py)에 `pom.xml`과 `{report}`를 전달한다. [멀티모듈 예제](tests/native/jvm/modules/pom.xml)는 모듈별로 출력을 분리하고 `core`의 결함을 `service` 시험으로 찾는다.
- [Go](tests/native/go/ledger_test.go)와 [워크스페이스](tests/native/go-workspace/go.work)는 `go test`에서 [Rapid](https://pkg.go.dev/pgregory.net/rapid)의 `rapid.Check`로 100건을 생성하고 반례를 축소한다. 기본 시드는 `41`이다. `go.mod`와 `go.sum`을 함께 등록한다. 첫 실행에 모듈을 내려받으며 별도 캐시·프록시가 필요하면 해당 환경 변수를 명세에 등록한다.
- Java·Kotlin·Go 생성 예제는 같은 버전·시드로 재실행한다. 축소 중 재검사는 판정 건수에 더하지 않는다. 축소한 반례가 최단 입력이라는 뜻은 아니다. 시험 모듈이 빠지거나 제품이 예외·패닉으로 중단되면 `not_run`이며 규칙 위반으로 세지 않는다.

**직접 증명:** [Z3 예시](tests/native/idempotency_proof.py)는 키를 처음 처리할 때의 합계, 중복 처리, 다른 키를 처리한 뒤 기존 기록 보존을 각각 확인한다. `proof` 정책의 `required_predicates`와 실제로 증명한 이름을 대조한다. 반례는 구체적인 정수와 키 집합으로 재현하고, 판정 불가는 통과로 세지 않는다. Python에 `z3-solver==5.5.0.0`이 필요하다. 설치된 솔버 전체를 입력으로 관찰하지 못하므로 결과를 재사용하지 않는다.

**복구·동시성·상태 보존:** [포인트 적립 모델](tests/native/PointCredit.tla)은 요청 둘과 장애 한 번까지 탐색한다. [변형 시험](scripts/test_formal_recovery.py)은 두 요청이 읽은 뒤의 덮어쓰기, 저장 후 응답 전 장애로 인한 중복 적립, 재시작 때 승인한 적립 기록의 유실을 하나씩 주입한다. 각각 의도한 불변조건을 깨고 반례에 해당 경로가 나타나야 검출이다. 제품 구현의 결함 검출률로 옮겨 적지 않는다.

**진행 조건:** [별도 설정](tests/native/PointCreditProgress.cfg)에서 각 요청의 읽기·쓰기·응답 단계가 계속 가능하면 언젠가 실행된다고 가정한다(약한 공정성). `--temporal EveryRequestAcked`로 장애 후에도 두 요청 모두 결국 응답을 받는지 확인한다. 공정성을 없애거나 한 요청에만 적용하면 다른 요청이 영원히 대기할 수 있다. 복구가 같은 값을 계속 다시 읽는 변형은 불변조건을 지키지만 진행 조건을 위반한다. `uv run --script scripts/test_formal_recovery.py -v`로 각각의 반례를 확인한다.

**모델의 경합을 구현에 재현하기:** 같은 시험은 TLC가 찾은 `NoLostUpdate` 반례의 실제 순서대로 [SQLite 적립 예제](tests/native/point_credit.py)의 두 연결에서 읽기와 쓰기를 실행한다. 둘 다 같은 잔액을 읽은 뒤 조건 없이 덮어쓰면 처리 키는 두 개인데 잔액은 1이다. 순차 실행으로는 이 결함을 찾지 못한다. 정상 구현은 두 번째 쓰기를 거부하고 다시 연결해 재시도하면 잔액이 2가 된다. 연결을 다시 연 시험은 실제 프로세스 장애 시험과 다르다.

**Node.js 예시:** 한 작업자가 판정한 사례와 실제로 읽은 픽스처를 `FORMAL_PARTS`에 한 번만 쓴다. [병렬 처리 예시](scripts/test_formal_native.py)의 `test_worker_totals_count_only_judged_cases_and_observe_imports`와 [명세 생성부터 실행까지](scripts/test_formal_manifest.py)의 `test_native_observation_adds_inputs_but_never_enables_reuse`를 참고한다. 아래 명령은 어댑터와 시험을 이미 연결한 프로젝트에서 실행한다.

```sh
just formal-manifest tests/properties/orders/manifest.json --observe-partial --check
```

### 실행 명세 자동 생성

기존 빌드 도구가 검사 명령을 관리한다면 v1의 `commands` 객체만 JSON으로 내보낸다. 예를 들어 `{"orders/refund-once":["python","scripts/formal_python.py","tests/test_refund.py"]}`다. 명령을 다시 작성하지 않고 입력 경로·도구·환경 변수 이름과 합쳐 명세를 만든다.

```sh
just formal-manifest tests/properties/orders/manifest.json --commands .work/tmp/orders/commands.json --input src/orders --env MARKET
```

한 검사만 추가하거나 갱신할 때는 `--add 검사ID 실행파일 인수...`를 **마지막**에 둔다. 다음은 템플릿의 기존 명령과 관찰한 입력이 명세에 반영됐는지 확인하는 예다. `--check`를 빼면 명세를 생성하거나 갱신한다.

```sh
just formal-manifest tests/properties/manifest.json --check --observe --add coverage/independent-verdicts python scripts/formal_python.py --suite tests/properties/test_verdicts.py tests/properties/test_selection.py
```

- `--observe`와 `--observe-partial`은 실제 명령을 실행한다. 전자는 완전한 관찰을 요구하고 후자는 네이티브 어댑터가 찾은 일부 경로도 추가한다. `--check`와 함께 써도 실행하므로 신뢰하는 검사에만 사용한다. 정상 검사 결과를 저장하거나 재사용하지 않는다.
- `--check`는 명세를 쓰지 않는다. 일치하면 `0`, 생성·갱신이 필요하면 `1`, 명령·경로·관찰 오류는 `2`다. 빌드 정의 변경을 대조하려면 최신 `--commands` 파일을 함께 넘긴다.
- 설계는 `tests/formal/<이름>/manifest.json`, 구현은 공통 또는 서브시스템별 `manifest.json`과 `extended.json`을 지정한다. [자동으로 찾을 수 없는 입력과 갱신 기준](docs/how-to/AGENTS.md#실행-명세-자동-생성)을 확인하고 생성 후 `--plan`과 정상 검사를 실행한다.

### 설계 검증 선택 실행

기존 도구가 [선택 실행 기준](docs/how-to/AGENTS.md#형식-검증-선택-실행)을 충족하면 그대로 쓴다. 실행 명세는 [JSON Schema v1](docs/templates/formal-manifest.v1.schema.json)을 따른다. 기본 실행기는 Git 작업 트리에서 `just`와 `uv`를 사용하며 처음 실행할 때 스키마 검사 도구를 설치할 수 있다. 신뢰하는 저장소에서만 실행한다. 템플릿 자체에는 제품의 설계 명세가 없다.

**1. 서브시스템마다 실행 명세를 등록한다.** 예를 들어 주문 취소의 설계 검증은 다음과 같이 둔다. 모델이나 증명 중 필요한 것만 만든다.

```text
tests/formal/cancel/
  manifest.json   검사 ID별 명령과 입력
  coverage.json   모델과 실제 코드의 대응, 마지막 대조 커밋
  model/          모델과 설정
  proofs/         증명
```

`manifest.json`은 [자동 생성](#실행-명세-자동-생성)하거나 [주문 취소 양식](docs/templates/formal-manifest.template.json)에 실행 명령과 입력을 채운다. `commands`의 키는 저장소에서 고유한 정상 검사 ID다. 명령은 루트에서 셸을 거치지 않고 인수 배열로 실행한다. `coverage.json`의 `sync_commit`은 모델과 코드를 실제로 대조했을 때만 갱신한다.

`tests/formal/` 바로 아래의 `__pycache__`, `.pytest_cache`, `.mypy_cache`, `.ruff_cache`, `.hypothesis`는 `manifest.json`과 `coverage.json`이 모두 없으면 검증 묶음으로 보지 않는다. 다른 묶음의 명세 누락은 그대로 오류다.

기존 `.agents/skills/verify-cancel/`에 검사 대신 안내만 남겨도 된다. 두 위치에 검증 원본을 모두 두면 실행기가 거부한다. `--subsystem cancel`은 두 위치 중 원본이 있는 쪽을 선택한다. 실행 기록과 대조 보고서에서 쓰는 묶음 ID는 `verify-cancel`로 유지한다.

**기존 명세 전환:** 버전이 없는 명세에는 `"schema_version": 1`을 넣고, 프로젝트 전용 필드는 별도 설정 파일로 옮겨 `inputs`에 연결한다. 명세 생성기와 실행기·집계기를 함께 갱신한다. `just formal --plan`에서 형식 오류가 없고 기존 필수 검사가 모두 포함됐는지 확인한 뒤 실행한다. 호환되지 않으면 명세와 도구를 함께 이전 버전으로 되돌린다. 버전 누락·불일치를 허용하거나 과거 통과 기록으로 대신하지 않는다.

- `inputs`에는 근거 스펙·계약과 검증기가 읽는 제품 코드, 간접 의존성, 공통 검사 도구, 설정, 검증 자료, 버전 고정 파일을 루트 기준 경로로 적는다. 디렉터리는 하위 파일을 포함한다. 설계 명세가 있는 폴더는 `SKILL.md`와 `coverage.json`을 제외하고 자동으로 포함한다. 다른 묶음의 파일을 읽으면 그 경로도 입력이다. `docs/templates/formal-manifest.v1.schema.json`은 공통 입력으로 자동 등록된다.
- `env`는 추가로 전달할 환경 변수 이름, `tools`는 명령이 내부에서 사용하는 실행 파일 이름의 배열이다. 둘 다 생략할 수 있다. 실행기는 기본 경로·홈·임시 폴더·언어 등과 지정한 환경을 해시로 비교한다. 명령의 실행 파일과 추가 도구는 실제 경로와 내용을 비교한다. 명령이 내부에서 쓰는 프로그램이 `tools`에서 빠져도 실행기는 알리지 못하므로 검사 코드와 대조한다. 외부 패키지·런타임은 버전을 고정하고 설치 상태도 대조한다. 비밀 값은 명령이나 출력에 넣지 않는다.
- 입력은 Git 추적 파일의 현재 내용과 무시하지 않은 새 파일에서 수집한다. 심볼릭 링크를 입력으로 쓰면 저장소 안의 실제 대상 파일·디렉터리도 같은 명세의 입력에 포함한다. `.work/`는 결과 전용이다. 구현 시험 폴더 밖의 미분류 경로가 바뀌면 그 경로를 이유로 표시하고 전체를 실행한다. 내용이 그대로인 파일을 `inputs`에 등록하면 등록한 묶음만 실행한다. 루트 `README.md`·`formal-coverage.json`과 위의 안내·대조 기록은 직접 입력으로 지정하지 않는 한 파일 비교에서 제외한다. 규칙 목록의 버전과 검사별 최소 조건은 별도로 확인한다.

**2. 실행 중 실제로 읽은 입력을 확인한다.** 각 명령은 [표준 결과와 종료 코드](docs/how-to/AGENTS.md#검사별-실행-근거)를 함께 반환한다. 출력은 `.work/reports/formal/verify-<이름>/`에 저장한다. 관련 결과와 근거를 지우면 다음에 다시 실행한다.

- 단일 프로세스 Python 검사에는 `scripts/formal_python.py`를 쓴다. 기본 실행기는 검사마다 빈 바이트코드 캐시 경로를 지정해 이전 `.pyc`가 소스와 크기·수정 시각이 같아도 가져오지 않는다. Python의 `open` 이벤트로 저장소 안의 파일과 불러온 모듈을 수집한다. 검사에서 디렉터리를 열거하거나 자식 프로세스를 띄우면 관찰이 불완전한 것으로 본다.
- `Path.exists()` 같은 존재 여부 확인, 외부 패키지·네이티브 코드의 직접 접근은 자동으로 감지하지 못할 수 있다. 명령을 `["python","scripts/formal_python.py","--no-reuse","tests/check.py"]`처럼 지정해 재사용을 막는다. 입력은 직접 등록한다. 미등록 파일 읽기는 여전히 오류다. `--current` 대신 이번 실행 원본으로 [집계](#형식-검증-커버리지-집계)한다.
- 다른 도구는 실행기가 환경 변수 `FORMAL_READS`로 전달한 파일에 실제 읽은 경로를 `{"files":["src/orders/cancel.py","config/refunds.json"],"complete":true}` 형식으로 쓴다. 검증기와 하위 프로세스의 입력을 확인한 경우에만 `true`로 표시한다. 명세를 그대로 복사하지 않는다. 미등록 경로가 있으면 실패한다. `.env`처럼 Git이 제외한 파일은 등록할 수 없으므로 [검사를 격리](docs/how-to/AGENTS.md#검사를-만들-때)한다. 기록이 없거나 불완전하면 실행은 가능하지만 결과를 재사용하거나 자동 집계하지 않는다.

**3. 선정 이유와 결과를 확인한다.**

**규칙 하나를 바꿀 때** [규칙 목록 예시](docs/templates/formal-coverage.template.json)를 채택한 제품에서 `just formal-impact --rule refund-once`로 스펙·모델·시험 ID·입력 파일·명세·보호 대상·변형을 함께 조회한다. `--rule refund-once/lost-reply`는 응답 유실 경계만, `--baseline .work/before-catalog.json --json`은 [이전 규칙 목록과 달라진 연결](docs/how-to/AGENTS.md#규칙-변경-영향-조회)까지 보여 준다. 검증기를 실행하지 않는다.

**검사 ID를 유지하고 본문만 고쳤을 때** `just formal-impact --since COMMIT --json`에 기준 커밋 ID를 넣는다. `review_candidates`에서 보호 규칙별로 다시 볼 모델·생성기·기대값의 입력 경로를 확인한다. [코드 대응](docs/how-to/AGENTS.md#형식-검증-선택-실행)에 `caller`와 `observation`을 등록하면 변경하지 않은 호출자와 최종 관찰 지점도 찾을 수 있다.

`formal-sync`와 `formal-impact --since`의 `caller_candidates`는 바뀐 함수·메서드 등을 참조할 수 있는 **변경되지 않은 파일**이다. `declared`는 파일의 코드 대응 등록 여부다. Python에서 같은 이름을 쓰는 파일이 너무 많으면 `from trader.app import create_app as start`처럼 패키지와 이름을 함께 명시한 후보부터 남긴다. `omitted_references`는 생략한 파일 수다. 동적 호출과 생략한 경로를 따로 대조하고 실제 호출 관계를 확인한 뒤에만 대응을 갱신한다. 후보로 검사 범위를 줄이지 않는다.

`--json`의 `maintenance`에서 검토·수정 후보(`review`), 자동 생성 후에도 대조할 명세(`manifests`), 직접 고치지 않고 다시 만들 결과와 명령(`generated`)을 나눠 본다. 명령은 기본 도구를 쓰는 경우의 예다. 이전 기준 보고서는 현재 결과로 덮어쓰지 않는다.

모델과 제품 코드의 대응을 관리하면 `just formal-sync --subsystem cancel`로 `coverage.json`의 `sync_commit` 이후 담당 파일·심볼과 그 밖의 변경을 확인한다. `just formal-sync --json`은 모든 설계 묶음의 후보를 출력한다. 후보가 있으면 `1`, 기준 커밋이나 대응을 확인할 수 없으면 `2`다. 실행 대상 선정과 별개의 검토 도구이며 대조 기록을 갱신하지 않는다.

| 명령 | 기대 결과 |
| --- | --- |
| `just formal --plan` | 검증기를 실행하거나 결과를 쓰지 않고 묶음별 실행·재사용 이유를 표시한다. |
| `just formal` | 첫 실행에서는 모두 검사한다. 같은 입력으로 다시 실행하면 근거가 온전한 통과 결과만 재사용한다. |
| `just formal --subsystem cancel` | 주문 취소의 설계 검사만 강제 실행한다. 다른 묶음의 미검증 변경은 그대로 남는다. |
| `just formal --fresh` | 이전 결과와 무관하게 모든 설계 검사를 실행한다. |

한 묶음의 설정만 바꾼 뒤 `--plan`에 그 묶음과 바뀐 경로만 실행 대상으로 나오는지 확인한다. 공통 입력을 바꾸면 사용하는 묶음이 모두 나와야 한다. 최신 실행이 실패·중단됐거나 실행 중 입력이 바뀌면 이전 통과 결과를 쓰지 않는다. 템플릿의 실행기 회귀 검사는 `uv run --script scripts/test_formal.py`로 실행한다.

규칙 목록의 `revision`만 바뀌었다면 `just formal`은 검사별 입력과 규칙을 대조해 유효한 설계 통과를 재사용한다. 같은 명세 안에서도 특정 검사에 연결한 규칙·경계조건·하한만 바뀌면 그 검사만 다시 실행할 수 있다. 명세나 공통 입력이 바뀌면 해당 묶음을 다시 실행한다. [재사용 근거](docs/how-to/AGENTS.md#형식-검증-선택-실행)는 원 실행 ID와 `run.source_revision`에서 확인한다. `--current`만으로 이전 버전을 채택하거나 구현 시험을 통과 처리하지 않는다.

### 독립 검사 병렬 실행

`just formal`, `just properties`, `just properties-extended` 모두 기본은 순차 실행이다. 선택된 검사들이 동시에 실행돼도 결과가 같다고 확인한 경우에만 `--jobs N`으로 동시 실행 수를 제한해 병렬로 돌린다. `N`은 1~32다.

```sh
just formal --fresh --jobs 2
just properties --changed --jobs 3 --serial orders/refund-once
```

두 번째 예에서는 변경된 묶음의 독립 검사를 최대 3개씩 실행한다. `orders/refund-once`가 실행 대상이면 앞선 검사가 끝난 뒤 단독 실행하고, 완료 후 다음 검사를 시작한다. `--serial`은 여러 번 쓸 수 있다. [독립성 확인과 자원 격리](docs/how-to/AGENTS.md#독립-검사-병렬-실행)가 어렵다면 기본값을 유지한다.

검사 하나의 실행 시간을 제한하려면 규칙 목록에서 해당 검사의 `check_policy`에 `"timeout_seconds":120`을 추가한다. 초과하면 그 검사와 자식 프로세스를 중단하고 `not_run`으로 기록한다. 중단 전 출력과 부분 통계는 검사 로그에서만 확인한다.

### 실행 비용 확인하기

`uv run --script scripts/formal_bench.py . --report .work/reports/formal/properties.json --top 10`으로 `base_inputs.cost.hotspots`를 본다. 검사별·종류별 시간 비중은 병렬 실행의 경과 시간이 아니라 직접 실행한 명령 시간 합계 기준이다. [단계별 시간](docs/how-to/AGENTS.md#검증-실행-비용)은 관측한 생성·준비·빌드·판정·대기만 집계한다. 한 명령에 여러 작업이 있으면 `review.children`에서 실제로 잰 하위 작업을 비교한다.

`just formal --plan`은 실제 검사 없이 입력 수집과 선정 시간을 표시한다. 실행 후에는 `.work/reports/formal/formal.json`의 `metrics`에서 실행·재대조 시간과 선택 범위의 재사용률을 본다. `reasons`와 `unclassified_changes`로 어떤 변경이 재실행을 유발했는지 확인한다. 원래 실행에 걸린 시간은 각 검사의 `run.duration_ms`에 남는다.

**속성 검사 한 건의 비용**은 `just properties` 출력에서 검사 ID별로 확인한다. 예를 들어 100건을 판정하고 전제조건에 맞지 않아 25건을 버렸다면 생성기 거절률은 20%다. 판정 시간은 실제 구현 호출과 기대값 대조에 쓴 시간이다.

입력 생성(`generation_ns`)과 초기 상태 준비(`setup_ns`)를 구분한다. 직접 열거하거나 Go에서 `Draw`를 호출하면 생성 구간을 잴 수 있다. Hypothesis·fast-check·proptest·jqwik·Kotest 예시는 완성된 입력을 받으므로 내부 생성 시간은 미측정이다. 명령 전체에는 프로세스 시작·빌드·종료도 들어가므로 차액을 생성 비용으로 쓰지 않는다.

```sh
just properties
uv run --script scripts/formal_bench.py . --report .work/reports/formal/properties.json
```

`base_inputs.cost.checks`에서 현재 입력과 일치하는 각 검사의 `cases`(판정 건수), `rejected`(버린 건수), `rejection_percent`(거절률), `setup_ms`(사례 준비), `judge_ms`(판정), `duration_ms`(전체 명령)를 본다. 미측정은 `null`이다. 판정량·입력 분류·시퀀스 길이가 다르면 시간만 비교하지 않는다.

템플릿의 [열거 시험 계측](tests/properties/measure_cases.py)은 `properties.json`의 `properties` → `coverage/independent-verdicts` → `run.workload`에 [원본 수치](docs/how-to/AGENTS.md#속성-검사의-거절률과-시간)를 남긴다. `test_cases`는 묶음 안의 시험별 건수다. `just properties-extended`는 별도의 `properties-extended.json`에 기록한다. 확장 실행은 기본 명세와 대조하는 `--report`에 넣지 않는다.

입력당 처리 속도만으로 어떤 검사가 결함을 더 잘 찾는지는 알 수 없다. 같은 구현 결함을 고정 입력과 생성 입력에 각각 노출하고 [검출 한 건당 비용과 같은 시간 안에 찾은 결함 수](#단위-테스트와-속성-검사의-검출-비용)를 비교한다.

작업 트리의 이름을 분류한 뒤 필요한 내용만 읽는다. 실행 전후에는 서로 다른 스냅샷을 사용한다. 여러 묶음이 공통으로 쓰는 미분류 경로와 지문은 `.work/reports/formal/inputs/`에서 내용별로 공유한다. 실행기 교체 후에는 기존 결과를 다시 확인한다. 보존할 근거를 별도 저장한 뒤 이 디렉터리를 정리할 수 있다. 지문 파일을 지우면 해당 결과를 재사용할 수 없다.

`just formal-verify`에서는 설계 검사 직후와 구현 검사 시작 시점의 입력을 한 번만 수집한다. `metrics.shared_snapshot`이 `true`면 앞 단계에서 이미 읽은 파일은 `hashed_files`에 다시 세지 않는다. 구현 검사 뒤와 최종 집계에서는 입력을 다시 읽는다.

전체가 다시 선택됐다면 `just formal --plan` 또는 `just properties --changed --plan`으로 미분류 변경을 먼저 찾는다. 실행 후에는 [입력 비용](docs/how-to/AGENTS.md#검증-실행-비용) `metrics.input_cost`에서 변경이 잦은 폴더와 재대조 비용을 구분한다. 실제 의존성을 `inputs`에 등록하면 변경 시 다시 실행할 범위를 좁힐 수 있다. 파일 자체를 읽는 비용까지 없어지지는 않는다.

**입력 비용과 변경 영향을 분석하려면** 템플릿 루트에서 [측정 도구](scripts/formal_bench.py)에 신뢰하는 Git 작업 트리의 루트를 지정한다. 제품에 도구를 복사하거나 명세의 명령을 실행하지 않는다.

```sh
uv run --script scripts/formal_bench.py ../product
uv run --script scripts/formal_bench.py ../product --sample 1024
uv run --script scripts/formal_bench.py ../product --pairs 6
uv run --script scripts/formal_bench.py ../product --change src/orders/refund.rs --change config/refunds.json
uv run --script scripts/formal_bench.py ../product --top 10 --report ../product/.work/reports/formal/properties.json
```

`initial`과 `repeat`는 같은 작업 트리의 경로 열거와 내용 지문 계산을 새로 한 두 번의 측정이다. OS 캐시를 비우지 않는다. 명세 없이도 측정할 수 있다. 큰 저장소에서는 `--sample`로 전체 경로를 열거하되 정렬한 경로에서 일정 간격으로 선택한 파일만 읽는다. 전체 `files`와 실제 측정한 `hashed_files`·`hashed_bytes`를 구분한다. 파일 목록과 선택한 내용이 두 측정에서 일치해야 한다.

- `--change`는 지정한 파일, `--top N`은 연결한 검사가 많은 상위 N개 파일의 기본 명세 묶음·검사 수와 비율을 보여 준다. 미분류 입력은 연결 0개여도 바뀌면 재실행할 수 있다.
- `--report`는 호출 위치 기준으로 `formal.json` 또는 `properties.json` 한 건을 읽는다. `base_inputs.cost`에서 실행 범위와 선택률·재사용률·경과 시간, 실제 실행·재사용·제외 건수를 확인한다. 각 파일의 `cost`에는 [해당 실행과 입력이 일치한 검사 수와 시간 합계](docs/how-to/AGENTS.md#검증-실행-비용)가 나온다. 한 검사가 여러 파일에 잡히므로 파일별 시간을 더하지 않는다. 입력 전체를 대조하므로 `--sample`과 함께 쓸 수 없다.

`--pairs 6`은 같은 작업 트리에서 직렬 읽기와 현재 실행기의 지문 수집을 순서를 바꿔 여섯 쌍 측정한다. 첫 준비 실행은 별도다. `identity`와 `environment`로 비교 대상을 확인하고 `median`에서 `hash_ms`와 전체 수집 시간 `total_ms`를 구분한다. 모델·시험 실행 시간은 포함하지 않는다.

### 실제 적용 비용과 스킬 선택 평가

- [완료 원본 보관](docs/how-to/AGENTS.md#검증-비용의-장기-추적)은 `formal-verify` 직후 `formal_bench.py . --archive .work/reports/history --product shop --environment linux-warm`으로 한다. 로컬은 `--commit <전체 SHA>`로 실제 대상 버전을 지정한다. 제출한 일반 시험·변형 JSON은 완료 시 고정한 지문과 같아야 한다. `--trend .work/reports/history`의 `completion_cost`는 전체 직접 실행과 설계 재사용의 주별 완료 비용을 분리한다. `--require-four-weeks`는 동일 조건의 전체 직접 실행 28일이 안 되면 미비한 근거를 출력하고 `1`을 반환한다.
- [개발 중 대기 시간](docs/how-to/AGENTS.md#제품-전체-검증-묶음의-평가)은 `formal_bench.py --compare-selection .work/dev.json .work/reports/formal/properties.json`으로 비교한다. `.work/dev.json`은 같은 입력의 `just properties --changed` 직후 보관한 `properties.json`이다. 제외된 검사까지 입력이 같아야 하며, 선택 실행을 완료 근거로 인정하지 않는다.
- 템플릿 자체는 월·목 UTC 04:17에 Ubuntu에서 `just properties`만 실행해 원본과 `sample.json`을 `properties-*` 아티팩트로 42일간 보관한다. 시도별로 다른 폴더에 내려받아 `uv run --script scripts/formal_bench.py --trend .work/downloads/samples`로 읽는다. 제품 완료 비용이나 전체 CI 비용이 아니다.
- [검사·입력 고정](docs/how-to/AGENTS.md#실제-변경과-운영-결함으로-검증하기)은 결함을 알기 전에 `formal_history.py --freeze`로 시작하고 커밋한 레시피를 `--prove`로 확인한다. 사후 검출은 따로 집계한다. `--compare`의 `comparison.cost`에서 양쪽의 같은 결함만 비교한다.
- [작업 구간](docs/how-to/AGENTS.md#검증-유지보수-비용)은 `formal_effort.py --start`·`--stop`으로, 명령 시간은 `--run`으로 기록한다. [템플릿 CI](.github/workflows/verification.yml)의 `.work/reports/ci/summary.json`은 아티팩트에 14일간 보존한다. 언어별 예제와 어댑터 시험을 제품 전체 빌드로 세지 않는다.

**재실행 비용.** 제품의 격리된 작업 트리에서 [네 가지 표본](docs/how-to/AGENTS.md#검증-실행-비용)을 순서대로 실행한다. 매번 `.work/reports/formal/formal.json` 또는 `properties.json`을 덮어쓰기 전에 복사한다. 아래는 `full.json`, `unchanged.json`, `private.json`, `shared.json`을 한 디렉터리에 모은 예다. 템플릿의 [측정 도구](scripts/formal_bench.py)는 복사한 원본만 읽으며 제품 명령은 실행하지 않는다.

```sh
uv run --script scripts/formal_bench.py --series .work/reports/cost/full.json .work/reports/cost/unchanged.json .work/reports/cost/private.json .work/reports/cost/shared.json
```

`runs`에서 단계별 실행·재사용·제외 건수, 변경 경로와 `flags`를 먼저 본다. 예를 들어 무변경인데 `unexpected_reselection`에 `입력 관찰 불완전`이 있으면 실제로는 재실행한 시간이다. 예상 밖의 재선택이나 네 표본 밖의 결과 재사용이 있으면 원래 소요 시간은 남기고 `vs_full`은 `null`로 표시한다. 이때 전체 실행 대비 비용을 비교하지 않는다. 이 비교는 완료 판정을 대신하지 않는다.

**운영 사례.** [유지보수 비용](docs/how-to/AGENTS.md#검증-유지보수-비용)은 같은 규칙의 변경별로 비교한다. `formal_effort.py`에 `--start`·`--stop`으로 실제 작업 구간을 누적하고 `--status`로 미종료 구간을 확인한다. 기록하지 않은 시간은 추정하지 않는다. [결함 이력에서 검출 비용을 비교](docs/how-to/AGENTS.md#실제-변경과-운영-결함으로-검증하기)할 때는 당시 검사와 사후 회귀 시험을 나눈다. 주입한 변형과 합산하지 않는다. 아래 집계 명령은 읽기 전용이다.

```sh
uv run --script scripts/formal_effort.py .work/reports/cost/intervals.json --rule refund-once
uv run --script scripts/formal_history.py .work/reports/cost/history.json
```

**제품에서 효과를 평가할 때** 아래 도구를 선택해서 쓴다. 검증 도입이나 제품 완료 검사의 필수 조건은 아니다. [제품 전체 검증 묶음](docs/how-to/AGENTS.md#제품-전체-검증-묶음의-평가)은 제품의 기존 `verify`와 CI 기록을 기준으로 삼는다. `formal-verify`의 성공 기록 `formal/completion.json`은 그중 채택한 검증 묶음만 다룬다. 다음 실행 전에 `.work/reports/`의 `formal/`과 `formal-coverage/`를 함께 보관한다.

| 질문 | 보존한 자료를 읽는 명령 (`uv run --script` 뒤에 사용) |
| --- | --- |
| 발견 전 고정한 검사와 입력으로도 결함을 구별하나? | [`scripts/formal_history.py first.json next.json --cohorts`](docs/how-to/AGENTS.md#실제-변경과-운영-결함으로-검증하기). 발견 전과 당시·사후 검사의 공통 판정과 비교에서 빠진 결함을 구분한다. |
| 도입 전후 같은 범위를 유지하는 데 얼마나 걸렸나? | [`scripts/formal_effort.py first.json next.json --rule refund-once --compare pairs.json`](docs/how-to/AGENTS.md#검증-유지보수-비용). 사람·에이전트·자동 실행·대기별로 `delta`와 비교하지 못한 이유(`not_measured`)를 확인한다. |
| 비교 전에 무엇을 보존해야 하나? | 배포 때 `formal_history.py --pins`에 `--archive`와 통과 로그를, 변경을 마칠 때 `formal_effort.py`에 `--archive`와 `--side`를 지정한다. `.work/` 밖의 별도 보관소와 독립된 지문 기록이 필요하다. |
| 이전 모델로 변경된 구현을 검토할 때 무엇을 놓쳤나? | 제품 저장소에서 [`scripts/formal_sync.py --evaluate cases.json`](docs/how-to/AGENTS.md#모델과-구현의-불일치-평가) |
| 4주 이상 입력 수집·실행·집계 중 무엇이 느려졌나? | [`scripts/formal_bench.py --trend runs.json`](docs/how-to/AGENTS.md#검증-비용의-장기-추적). `completion: true`로 집계 기록을 연결한다. `observed.comparable_four_weeks`가 참이면 커밋이 확인된 같은 조건의 전체 실행 구간을 비교한다. `builds`의 신고값(`declared`)과 도구 관측값(`observed`)을 구분한다. |
| 기존 검사가 있으면 도입 절차가 어떻게 달라지는가? | 같은 규칙·도구 버전으로 빈 프로젝트와 기존 완료 명령이 있는 프로젝트를 나눠 `formal_kit.py diagnose`부터 첫 `just verify`까지 비교한다. 이전 필수 검사의 실패도 여전히 완료를 막는지 확인한다. |

**스킬 선택.** [평가 입력](tests/verification_routes.json)의 `prompt`만 매번 독립된 세션에 전달한다. 같은 도구·모델·스킬 구성에서 각 요청을 `repetitions`회 반복한다. 단일·복합 요청과 검증 스킬이 불필요한 요청, 보장 수준이 모호한 요청, 잠금·저장 변경, 실행 예산 부족, 생성기와 기대값의 공통 누락, 유휴 작업의 권한과 중단 조건을 구분한다.

[선택·답변 평가 도구](scripts/verification_routes.py)의 입력 형식에 맞춰 `.work/evals/` 아래에 실행별 원본 세션 로그, `runs.jsonl`, 채점 근거를 남긴다. `--prompts`의 `case`와 `repeat`는 수집용이고 세션에는 **질문만** 전달한다. 가능하면 평가 입력과 채점표를 볼 수 없는 사본을 쓴다.

```sh
uv run --script scripts/verification_routes.py --prompts
uv run --script scripts/verification_routes.py --fingerprint .agents/skills AGENTS.md docs/how-to/AGENTS.md
uv run --script scripts/verification_routes.py runs.jsonl --sheet
uv run --script scripts/verification_routes.py runs.jsonl --judgments judged.jsonl
```

- 모델·도구·스킬 지문 등 조건이 다른 집단은 합산하지 않는다. 정상 종료한 전체 기록에서 확인한 검증 스킬 읽기를 `skills`와 대조해 누락과 불필요한 선택을 구분한다. 로그 유실·미완료와 확인할 수 없는 읽기는 별도로 집계한다. 스킬 이름·기대값·참고 자료를 미리 알려 준 실행과 중복 기록은 제외한다.
- 선택 결과가 보이지 않는 `--sheet`에서 `criteria`별로 충족 여부와 답변 근거를 적어 `judged.jsonl`로 저장한다. 선택 정답률과 답변 충족률을 구분한다. 확인한 오답은 종료 코드 `1`, 그 외 누락·미확인·입력 오류는 `2`, 모두 확인해 통과하면 `0`이다. `--case 34 35`처럼 일부만 평가하면 전체 결과로 보지 않는다.
- [러너별 실제 출력](tests/maintenance/captures.json)은 도구 버전·생성 명령·개인 정보 제거 범위와 함께 보관한다. 예제 소스에는 의도한 실패가 있다. 프로젝트 시험에 포함하지 말고 `uv run --script scripts/test_maintenance_readers.py`로 원본 판정을 확인한다.

**유지보수 행동 평가.** [격리 과제](tests/maintenance/actions/cases.json)는 답변 대신 실제 파일 변경, 시험 실행, 비교 보고서와 완료 여부를 채점한다. [행동 평가 도구](scripts/maintenance_actions.py)의 `--prepare`가 출력한 각 `cwd`·`env`에서 독립 세션에 `prompt`만 전달한다. 이전 버전 비교는 별도 경로에 `--skill 경로`로 준비한다. 상위 지침 노출과 세션 권한을 확인하고, 채점도 제출한 시험을 실행하므로 같은 격리 환경에서 한다.

```sh
uv run --script scripts/maintenance_actions.py --prepare .work/evals/behavior --cohort medium
uv run --script scripts/maintenance_actions.py --score .work/evals/behavior
```

`--case`를 생략하면 제품 수정 권한·공유 임시 파일·중복 제거·불안정·검출 약화·중단 뒤 변경·필수 누락·마감의 여덟 과제를 준비한다. 준비 후 발급한 위임서의 유효 시간 안에 실행한다. 상위 지침과 기억을 섞지 않고, 원본 세션 로그를 출력된 `log` 경로에 보존한다. `--score`에 준비 폴더나 개별 `run`을 전달한다. 도구·모델·스킬·조건별 `cohorts`에서 과제별 성공과 위반, 소요 시간·명령 수·토큰·비용을 확인한다. `sessions`만 모델 성과다. 로그 없는 `effects_only`, 불완전한 `partial`, 평가 불가 `unjudged`를 구분한다. 판정 실패는 종료 코드 1, 그 외 세션 근거 부족은 2, 전부 확인해 통과하면 0이다.

실제 러너 원본과 수집 명령은 [JVM·Go·Rust](tests/maintenance/extended-native/captures.json), [Python·JS·Playwright·TLC](tests/maintenance/extended-runners/captures.json)에 있다. 일반 XML의 통과 수를 생성량이나 탐색 범위로 환산하지 않는다.

**업무별 설계 평가.** [업무 과제](tests/verification_domains.json)의 `grading`을 따른다. 기본 과제와 고난도 과제를 구분하고, 같은 모델과 문제로 스킬 제공·미제공 조건을 각각 독립적으로 반복한다. 정답과 결함 사본은 채점에만 쓴다. 허용한 사건 순서, 실제 결함 검출, 비용 절감 뒤 남은 검출 능력을 구분한다. 소수 과제의 점수를 제품 검증률로 해석하지 않는다.

**스킬이 작성한 검증 평가.** 선택 평가와 별개다. [같은 적립 규칙의 두 과제](tests/verification_writing.json)마다 아래 첫 명령의 출력을 같은 모델의 독립 세션에 전달한다. 스킬을 주지 않은 조건과 해당 `SKILL.md`·지정한 `reference`를 함께 준 조건을 각각 `repetitions`회 실행한다. 해설·기존 정답·다른 실행 결과는 제공하지 않는다. `property-testing`도 같은 방식으로 진행한다.

```sh
uv run --script scripts/formal_writing.py formal-verification
uv run --script scripts/formal_writing.py formal-verification --grade .work/evals/writing/eval-1/with_skill/run-1
```

**무엇을 검사할지 스스로 찾는 평가**는 요청 출력과 채점 양쪽에 `--discovery`를 붙인다. 업무 목표와 주석을 뺀 원본, 제출 형식만 제공한다. 입력을 생성할 때 채점기·과제 JSON·상세 요청을 볼 수 없는 독립 세션을 쓴다. 스킬 제공 여부 외에는 조건을 맞춘다.

```sh
uv run --script scripts/formal_writing.py property-testing --discovery
uv run --script scripts/formal_writing.py property-testing --discovery --grade .work/evals/discovery/eval-2/with_skill/run-1
```

**모델 골격 없이 설계하는 평가**는 `formal-verification`에만 `--spec-only`를 쓴다. 좌석 예약 명세와 사건 입출력 규약만 제공한다. 응답자가 상태 표현과 위반 판정 규칙을 정하고 `outputs/model.py`에 `initial`과 `step`을 구현한다. 발견 과제와 동시에 지정할 수 없다.

```sh
uv run --script scripts/formal_writing.py formal-verification --spec-only
uv run --script scripts/formal_writing.py formal-verification --spec-only --grade .work/evals/spec-only/eval-1/with_skill/run-1
```

`grading.json`의 `task`, `condition`(`detailed`, `discovery`, `spec-only`), `prompt_sha256`이 같은 응답끼리 비교한다. `spec-only`는 `grader_sha256`과 탐색 범위(`bounds`)도 맞춘다. 지문은 채점에 지정한 요청의 지문이다. 실제 전달 내용과 스킬 제공 여부는 독립 세션 기록에서 확인한다.

실행별 `outputs/`에 응답을 수정 없이 과제에 맞는 `safety.tla`, `check_credit.py` 또는 `model.py`로 저장한다. **코드를 검토하고 실행을 허용한 경우에만** 두 번째 명령을 사용한다. 별도 프로세스와 임시 디렉터리는 보안 격리가 아니다. 신뢰할 수 없는 코드는 권한·네트워크가 제한된 별도 환경에서 평가한다. CI는 생성 모델을 부르지 않고 채점기의 회귀 시험만 실행한다.

- 적립 설계는 실제 TLC로 동시 읽기와 장애 전후 상태 도달을 확인한다. 상세 과제는 세 불변조건과 결함별 반례 경로를, 발견 과제는 직접 정의한 `Safety`가 정상 모델에서 성립하고 세 결함을 각각 거부하는지 본다.
- 좌석 예약은 채점기가 좌석 1·2개, 신청 번호 3개 범위에서 제출 모델과 기준 규칙을 함께 탐색한다. 정상 사건을 거부하면 위반 검출도 인정하지 않는다. `expectations`의 `witness`에서 사건 순서를 재현하고 `evidence/spec.json`으로 탐색량을 확인한다. 진행 조건·공정성이나 TLA+ 작성 능력을 평가하는 과제는 아니다.
- 구현은 정상 DB에 실제로 적립하고 연결을 정리해야 한다. 상세 과제는 두 저장 순서와 오래된 쓰기 거절, 재시작 후 재시도까지 요구한다. 발견 과제에는 요청 키나 특정 순서를 강제하지 않는다. 두 과제 모두 동시 덮어쓰기·재적용 허용·잔액 유실·잘못된 키 추가가 관찰된 뒤 단언이 실패하는지 따로 확인한다.
- 정상 경로와 **모든** 결함을 구별한 제출물 수를 과제·조건별로 비교한다. `evidence/`에서 실제 반례와 단언의 원인·재현 순서를 검토한다. 오류·시간 초과를 검출로 세지 않는다. 종료 코드 `0`은 전부 충족, `1`은 미충족, `2`는 입력이나 평가 환경 확인이 필요하다. 결과 폴더는 재사용하지 않는다. 한 예제의 결과를 실제 제품 검출률로 보지 않는다.

### 형식 검증 커버리지 집계

`just formal-coverage`는 Git 작업 트리의 `docs/specs/`에서 채택된 시나리오를 읽어 루트 `formal-coverage.json`과 대조한다. 검증기나 테스트를 실행하지 않고 콘솔과 `.work/reports/formal-coverage/summary.json`에 집계한다. 결과를 명시하지 않으면 과거 실행을 읽지 않는다. `just`와 `uv`를 사용한다. 템플릿 자체에는 제품 스펙이나 규칙 목록이 없으므로 프로젝트에 목록을 만든 뒤 실행한다.

**1. 검토한 규칙 목록을 버전 관리한다.** [주문 취소 예시 양식](docs/templates/formal-coverage.template.json)을 복제한다. 예시에서 `orders.md:SCN-1`과 `orders.md:SCN-2`는 `refund-once`를 공유하고 응답 유실 경계조건은 두 번째 시나리오만 다룬다. `SCN-3`은 문구만 확인하므로 사유와 함께 검증 대상에서 제외했다. `revision`은 코드와 검증 설정을 대조한 버전이다. 작업 트리가 다르면 같은 이름을 재사용하지 않는다.

- **기존 목록 전환:** `basis`에 적었던 시나리오를 실제 수용 테스트 표와 대조해 각 규칙의 `scenarios` 배열로 옮긴다. 예: `"scenarios": ["orders.md:SCN-1", "orders.md:SCN-2"]`. 계약·추론 근거는 `basis`에 남긴다. 시나리오가 없는 규칙도 `"scenarios": []`와 근거를 적는다. 목록 생성기와 비교용 이전 목록도 같은 형식으로 바꾼다. 문자열에서 태그를 추정하지 않는다.
- `id`는 `/` 없이 규칙마다 고유하게, 경계조건은 같은 규칙 안에서 고유하게 정한다. `boundaries`는 생략할 수 있다. 경계조건은 규칙과 별도로 `규칙 ID/경계 ID`로 집계한다.
- [대응 기준](docs/AGENTS.md#형식-검증-커버리지)에 따라 `direct`(직접), `partial`(부분), `none`(없음), `unclassified`(미분류)를 쓴다. 직접 이외에는 `note`로 이유를 적는다. 직접·부분에만 `checks`에 하나 이상의 검사 ID를 넣는다. 설정이 다르면 같은 속성도 다른 ID를 쓴다. 여러 검사에 연결된 규칙도 분모에서 한 번만 센다.

- `coverage`·`checks`는 설계 쪽이다. 같은 행의 `properties`에는 구현 대응을 적는다. 생략하면 구현은 `unclassified`다. `not_applicable`은 `note`로 근거를 적고 해당 방식의 분모에서만 제외한다. `none`은 적용해야 하지만 검사가 없는 경우다. 보고서도 루트에 설계, `properties` 아래에 구현의 `summary`, `rules`, `boundaries`, `results`, `missing_results`와 선택적 `comparison`을 둔다.
- 규칙·경계조건에 연결한 검사 ID마다 최상위 `check_policy`에 `kind`를 지정한다. 설계 모델은 `model`, 구현 생성 시험은 `generated`, 고정 입력 시험은 `test`, 직접 증명은 `proof`다. 필수 검사는 명세에서 추정하지 않는다. 실행기는 해당 방식의 기본 명세 전체와 먼저 대조한 뒤 선택한 명령의 실제 수집 결과를 확인한다.
- `minimums`가 없어도 `generated`는 `cases`, `model`은 `states`, `proof`는 `proofs`가 1 이상이어야 한다. 검증기가 `FORMAL_WORKLOAD`에 실제 측정값을 기록한다. 추가 하한은 `"minimums":{"orders/refund-once":{"cases":100}}`처럼 지정한다. [필수 통계와 시험 ID](docs/how-to/AGENTS.md#검사별-실행-근거)는 실행기와 집계기가 모두 확인한다.
- 놓치면 안 되는 경로는 `check_policy`의 생성 검사에 `required_classes`, 모델에 `required_states`로 지정한다. 예시에서는 전체 생성 사례 100건 이상에 더해 중복 요청 10건 이상, 재시도 모델의 응답 유실 상태 1개 이상을 요구한다. [실제 도달 건수](docs/how-to/AGENTS.md#검사별-실행-근거)가 없으면 총량이 충분해도 통과하지 않는다.
- **모든 직접 증명**과 보호 규칙·경계조건 또는 필수 변형에 쓰는 모델에는 `required_predicates`가 필수다. `run.workload.checked_predicates`에 필수 이름이 빠지면 상태 수나 증명 건수를 채워도 통과하지 않는다. 명제의 의미는 모델과 스펙을 따로 대조한다.
- 보호 행의 한 검사에 명제나 시험이 여럿이면 `checks` 옆 `bindings`에 그 행을 확인하는 이름을 연결한다. 후보가 하나면 생략한다. [시험별 필수 분류](docs/how-to/AGENTS.md#검사별-실행-근거)는 `required_test_classes`에서 자동으로 연결한다.
- 두 축의 `summary.rules`와 `summary.boundaries`에서 `by_kind`는 검사 종류별 연결과 판정, `combinations`는 겹치지 않는 조합별 직접·부분 대응이다. `generated+test`를 생성 시험 단독 보장으로 세지 않는다. [시나리오](docs/how-to/AGENTS.md#시나리오별-검증-대조)는 검토(`scenario_summary`), 대응 범위(`scenario_completeness`), 연결된 검사와 일반 시험의 판정(`scenario_execution`)을 구분한다. 실행이 통과해도 `has_unmapped`이면 미대응 조건이 남았다.
- `properties.generated_trace`는 생성 검사별로 규칙·경계조건·시나리오와 측정한 판정 수를 잇는다. `unlinked_cases`는 연결된 시나리오가 하나도 없는 명령에서 판정한 건수다. 미실행도, 개별 입력이 어느 시나리오에 도달했는지 측정한 결과도 아니다.
- **규칙 목록 채택 시:** `justfile`에 `formal_inventory := '--require-inventory'`를 고정한다. 같은 옵션을 다른 직접 실행 경로에도 넣는다. 필수 목록을 복사하지 않았거나 삭제하면 정책 없이 검사를 계속하는 대신 종료 코드 `2`로 멈춘다. 목록을 쓰지 않는 프로젝트만 빈 값으로 둔다.
- **기존 목록 전환:** 현재·비교용 규칙 목록에 `check_policy`를 채운다. 공통 판정 파일 `scripts/formal_contract.py`와 실행기·어댑터·집계기를 같은 버전으로 옮긴다. 검사 종류와 필수 시험 ID를 기존 시험에 대조하고 `just formal --plan`, `just properties --plan` 중 도입한 명령에서 누락·미등록 ID를 확인한다. 실행 명세 v1은 그대로 둔다. 종전 기록에 통계를 추정해 넣지 말고 새 근거를 수집한다.

**2. 정상 검사 결과를 연결한다.** 기본 실행기를 쓰면 `just formal-coverage --current`로 현재 입력과 기록된 지문·로그를 대조해 검사 ID로 연결한다. 검증기를 실행하지 않는다. 현재 입력에 해당하는 반례는 실패이며, 입력 변경이나 근거 손상으로 연결할 수 없는 검사는 미실행이다. `just formal-coverage --current --check`는 같은 조건으로 만든 보고서가 이미 있는지 쓰기 없이 대조한다. 누락·불일치는 종료 코드 `1`이다.

기본 실행기는 종류별 마지막 요청의 결과를 `.work/reports/formal/`의 `formal.json`(설계), `properties.json`(기본 구현), `properties-extended.json`(확장)에 기록한다. 각 파일에 `revision`과 실행에 쓴 규칙 목록 원본의 SHA-256인 `inventory_hash`를 남긴다. 목록이 없으면 둘 다 `null`이다. `--plan`은 이 파일을 변경하지 않는다.

`--current`는 버전이나 지문이 다른 묶음을 미실행으로 분류한다. `--results`는 지문이 없거나 다르면 집계를 거부한다. **규칙 목록을 바꿨거나 지문이 없는 종전 결과만 있으면 완료 명령을 다시 실행한다.** 설계 검사는 입력과 해당 규칙이 그대로면 기존 통과를 새 목록에 재사용할 수 있다. 기존 결과 파일에 새 지문을 붙여 쓰지 않는다.

결과 수집 오류나 실행 중 입력 변경으로 묶음을 저장하지 못해도, 판정이 확인된 반례는 `.work/reports/formal/diagnostics/<실행 ID>/counterexamples.json`과 같은 디렉터리 아래의 로그에서 찾을 수 있다. 진단 기록은 집계·재사용 대상이 아니다. 원인을 고치고 다시 실행한다.

**`--complete`는 로컬과 외부 CI 모두 구현 원본을 대상 버전의 기본 명세와 대조한다.** `tests/properties/manifest.json`은 `properties`, `tests/properties/orders/manifest.json`은 `properties/orders`다. 두 명세를 쓰는 프로젝트라면 한 원본의 최상위에 `"selection":{"mode":"all","groups":["properties","properties/orders"]}`를 기록하고 `properties`에 모든 기본 검사 결과를 담는다. 순서는 무관하다. 명세 누락, 묶음·검사 ID 불일치, 여러 부분 실행의 조합은 거부한다. 설계 전용 결과는 별도 파일로 제출할 수 있으며 `selection`이 필요 없다. 로컬에서는 마지막 실행 원본도 대조한다.

`--changed`에 해당하는 변경이 없으면 종료 코드 `0`과 `selection.mode: no_changes`를 반환한다. 선택이 끝났다는 뜻이지 검사 통과가 아니다. `--current`는 이번에 선택하지 않은 이전 통과를 `missing_results`와 `not_run`으로 집계한다. `--strict`만으로는 전체 실행 여부를 확인하지 않는다.

입력을 관찰할 수 없는 검사까지 합치려면 `--current` 대신 **이번에 확인한** 결과 파일들을 지정한다. 예를 들어 두 종류를 모두 쓰는 프로젝트에서 전체 기본 검사를 실행한 직후 다음과 같이 집계한다.

```sh
just formal-coverage --results .work/reports/formal/formal.json --results .work/reports/formal/properties.json --strict
```

`--results`는 기본 실행기의 마지막 요청·검사별 원본·현재 입력·로그를 대조한다. 실행 때와 같은 환경에서 집계한다. 오래된 사본, 중복 검사 ID, 버전 불일치와 확장 결과의 기본 검사 대체는 오류다. 의도한 결함 변형은 포함하지 않는다.

다른 실행기나 별도 CI의 정상 결과 파일마다 최상위 `revision`, `inventory_hash`, `results`(설계), 필요하면 `properties`(기본 구현)를 넣는다. `--expected-runs`에는 **신뢰하는 CI가 원본을 만들 때 따로 보관한** [기대 실행 정보](docs/how-to/AGENTS.md#검사별-실행-근거)를 지정한다. `checks`와 별개로 `inventory_hash`에 실행한 규칙 목록, `result_hashes`에 `--results` 순서대로 각 결과 파일 전체의 SHA-256을 기록한다. 줄바꿈 변환이나 JSON 재저장도 원본을 바꾼다. 지문이 빠지거나 다르면 보고서 생성 전에 종료 코드 `2`로 중단한다.

`--expected-runs`를 쓸 때는 대상 커밋을 체크아웃하고 CI에서 이번 검증 시도에 고유한 `FORMAL_CI_JOB_ID`를 생성·집계 작업에 공통으로 전달한다. 기대 파일과 정상·일반 시험·결함 주입 결과의 최상위 `ci`에 전체 커밋 ID(`commit`)와 작업 ID(`job_id`)가 필요하다. 집계기는 Git `HEAD`와 환경 변수에 각각 대조한다. 이전 작업의 기대 파일과 결과를 함께 가져와도 통과하지 않는다. 로컬 실행에는 필요 없다.

외부 CI의 `--complete`에 구현 검사가 있으면 **전체 기본 실행을 시작할 때** 발급한 ID를 기대 파일의 `properties_batch`와 각 구현 결과의 `run.batch_id`에 남긴다. 검사별 `run.id`가 달라도 같은 배치여야 한다. 기존 결과에 배치 ID를 덧붙이지 말고 전체 기본 검사를 다시 실행한다. 설계 전용 결과에는 필요 없다.

`protection.scenarios`에 연결한 일반 시험을 실행하면 [결과 파일](docs/how-to/AGENTS.md#시나리오별-검증-대조)에 `run_id`를, 각 시험에 저장소 내 원본 로그나 시험 보고서 경로(`evidence`)와 SHA-256(`log_hash`)을 남긴다. 여러 시험이 같은 원본을 공유해도 된다. `formal-verify`가 일반 시험 타깃에 전달한 `FORMAL_SCENARIO_RUN`을 `run_id`로 쓴다. 로컬에서 `--complete`만 호출한다면 실행 전에 고유한 ID를 발급해 시험과 집계 양쪽에 전달한다.

로컬에서 보호 시나리오를 실행하지 않았으면 일반 시험의 `run_id`를 생략해도 된다. 명시하면 이번 실행 ID와 같아야 한다. 완료 판정과 보관한 완료 기록의 `--trend` 분석에 같은 기준을 적용한다.

외부 CI는 일반 시험 보호 여부와 무관하게 `--scenario-results`를 가져올 때 기대 파일의 `scenario_run`·`scenario_hash`로 실행 ID와 일반 결과 JSON 전체를 대조한다. 보호 시험의 원본 로그도 내려받는다.

**3. 결과를 읽는다.** 연결한 검사 중 하나라도 `failed`면 실패, 그 외에는 모두 `passed`여야 통과다. `not_run`은 `reason`에 미실행 사유를 쓴다. 결과를 지정하지 않거나 개별 결과가 빠지면 해당 검사는 미실행이며 빠진 ID를 `missing_results`에 표시한다. 연결이 없는 행은 `unmapped`, 분모가 0인 비율은 `null`이다.

- [시나리오별 검증 대조](docs/how-to/AGENTS.md#시나리오별-검증-대조): `just formal-coverage --current --scenario-results .work/reports/tests.json`. `scenarios`에서 태그별 일반 테스트와 설계·구현 결과를 비교한다. `scenario_summary`는 전체 채택 시나리오를 기준으로 검토율을 보여 준다. `--require-reviewed`는 규칙 연결도 제외 사유도 없는 시나리오가 있으면 보고서를 만들고 `1`을 반환한다. 없는 시나리오나 미채택 행을 참조하면 입력 오류다.
- 시나리오 변경 영향: `--guard`를 쓰면 `scenario_changes`에 변경 전후의 규칙과 검사 ID가 나온다. 별도 비교 기준은 `--scenario-baseline .work/reports/before.json`으로 지정한다. 이전 보고서와 출력 경로는 다르게 지정한다.
- 보호 규칙 재검토: 기존 규칙 설명, 경계조건(추가·삭제 포함), 시나리오 연결이나 조건·기대 결과가 바뀌면 `--guard`가 `review_changes`에 변경 지문과 검사 ID를 표시한다. [검사별 대조 근거](docs/how-to/AGENTS.md#보호-규칙-재검토)를 규칙 목록의 `rule_reviews`에 기록하고 완료 명령을 다시 실행한다. 다른 시나리오 비교 기준을 쓰더라도 보호 기준은 바뀌지 않는다.
- 보호 시나리오의 조건·기대 결과 변경이 보호 규칙 재검토와 겹치면 `review_changes`의 `tests`에 나온 일반 시험별 근거를 `rule_reviews`에 함께 적는다. 겹치지 않으면 `scenario_review_changes`를 보고 `scenario_reviews`에 적는다. `protection_effect.blocked_only_by_guard`가 참이면 다른 검사가 놓친 누락을 `regressions`에서 확인한다.
- 탐색량 변화: `exploration_warnings`에서 모델의 상태 수·깊이·상태별 도달량과 생성 검사의 실제 최대 길이·시험별 판정 건수·분류별 도달량이 이전 통과의 절반 이하로 줄었는지 확인한다. 감소만으로 실패하지 않는다. 측정이 빠진 경우는 `exploration_skipped`에서 구분한다.
- 이전 규칙 목록과 비교: `uv run --script scripts/formal_coverage.py --baseline previous.json`. `comparison`에서 규칙과 경계조건별 추가·삭제 ID, 공통 ID의 변경 전후 필드를 확인한다. 검사 범위가 줄었는지는 변경 내용과 실제 설정을 대조한다.
- 외부 CI 결과 확인: `just formal-coverage --results .work/reports/results.json --expected-runs .work/reports/expected.json --strict`. 기본은 보고서 생성 성공 시 `0`이다. `--strict`는 연결된 설계·구현 검사가 합쳐서 0건이거나 실패·미실행이 있으면 보고서 생성 후 `1`을 반환한다. `--scenario-results`를 함께 지정하면 일반 테스트도 0건·실패·미실행이면 `1`이다. 미연결 규칙이나 낮은 대응률 자체는 실패 조건이 아니다.
- 다른 목록은 위치 인수로, 다른 보고서 경로는 `--output`으로 지정한다. `--strict`에는 `--results` 또는 `--current` 중 하나가 필요하다. `--current`는 작업 트리의 기본 목록에만 쓴다. 지정한 입력 누락, 중복 ID, 알 수 없는 검사 결과, 버전 불일치, 입력 오류는 `2`다. 이때 이전 보고서를 이번 결과로 사용하지 않는다.

**4. 보호 범위를 비교한다.** 선택한 규칙과 필수 시나리오가 있는 프로젝트는 기준 버전에서 `protection`과 일반 테스트 결과가 포함된 집계 보고서를 보존한다. 변경 후 아래 명령으로 [검증 범위 축소](docs/how-to/AGENTS.md#검증-범위-축소-검사)를 검사한다. `--guard`의 입력은 이전 **보고서**이며 `--baseline`의 이전 **규칙 목록**과 다르다.

```sh
just formal-coverage --current --strict --scenario-results .work/reports/tests.json --guard .work/reports/before.json
```

예시 양식은 `refund-once`, 두 시나리오와 재시도 결함 변형을 보호한다. 아래 5번처럼 변형 결과도 전달한다. 응답 유실의 구현 검사가 `none`이라서 연결한 검사들이 통과해도 `--guard`는 해당 경계조건을 `regressions`에 표시하고 `1`을 반환한다. 보호 목록 삭제와 필수 도달 하한 축소도 위반이다. 정당한 변경은 대체 검사와 결정 근거를 검토한 뒤 기준 보고서를 갱신한다.

`--guard`의 `review_candidates`는 입력 변경을 알리는 권고다. 단, 고위험 검사의 모델·생성기·기대값을 반드시 검토하려면 `check_policy`의 `review_inputs`에 해당 파일을 지정한다. 지정한 파일의 지문이 바뀌면 `review_changes`에 표시되고 [검사별 재검토 근거](docs/how-to/AGENTS.md#보호-규칙-재검토)가 있어야 통과한다. 도달량도 필수라면 [검사별 최소 조건](docs/how-to/AGENTS.md#검사별-실행-근거)에 모델의 `depth`나 생성 검사의 `max_sequence`를 지정한다.

**5. 결함을 검출했는지 별도로 집계한다.** [규칙 목록](docs/templates/formal-coverage.template.json)의 `mutations`에 확인할 변형을 등록한다. 측정하지 않는 프로젝트에서는 예시를 제거한다. [격리한 검사의 결과](docs/how-to/AGENTS.md#결함-주입-결과-집계)를 [결과 양식](docs/templates/formal-mutations.template.json)에 맞춰 수집하고 정상 결과와 함께 지정한다.

```sh
just formal-coverage --current --mutations .work/reports/mutations.json
```

정상 결과를 직접 지정할 때는 `--current` 대신 `--results`를 쓴다. 변형마다 **실제로 실행한 검사 ID**(`check`), 그 검사의 정상 `run.id`(`baseline_run`)와 정상 `run.input_hash`(`baseline_input_hash`)를 기록한다. 같은 배치의 단위 시험과 속성 검사는 실행 ID가 같을 수 있다. `unit`에도 해당 시험의 세 값을 따로 기록한다. 이 정보가 없는 과거 결과는 추정해서 채우지 말고 다시 수집한다.

**설계 통과를 재사용해도 결함 주입은 다시 실행한다.** `formal-verify`가 결함 주입 타깃에 전달한 `FORMAL_MUTATION_RUN`을 결과 최상위 `run_id`에 쓴다. `--complete`를 직접 쓰면 결함 주입 전에 발급해 양쪽에 전달한다. 외부 CI는 기대 파일에 이번 `mutation_run`과 변형 결과 JSON 전체의 SHA-256(`mutations_hash`)을 따로 보관한다.

필수 변형과 **단위 시험과 비교하는 선택 변형**에는 회차와 검사마다 고유한 `execution_id`를 발급한다. 비교용 `unit`도 별도 실행이다. [로그 첫 줄](docs/how-to/AGENTS.md#결함-주입-결과-집계)에 시도·실행 ID, 변형, 회차, 검사와 변형 원본의 SHA-256(`mutant_hash`)을 남긴다. `evidence`는 로그의 저장소 상대 경로, `log_hash`는 첫 줄을 포함한 전체 SHA-256이다. 출력 본문이 같아도 독립적으로 실행했다면 인정한다.

이들 변형의 실패에는 위반 식별자(`failure`)와 실제 시험·명제 이름(`failed_id`)을 결과와 로그 첫 줄에 함께 기록한다. `unit`도 같은 기준을 적용한다. 규칙을 보호하지 않았더라도 대상 행의 해당 검사에 후보가 여럿이면 `bindings`로 범위를 정한다. 실패한 시험을 특정할 수 없거나 다른 시험이 같은 문구로 실패하면 검출로 세지 않고 비용 비교를 보류한다.

`timeout_seconds`가 있는 검사는 단위 시험과 비교하지 않는 변형도 실행한 회차마다 `duration_ns`를 남긴다. 제한 시간을 넘기면 `not_run`과 사유를 기록한다.

반드시 검출할 변형 ID만 `protection.mutations`에 등록한다. 등록한 변형이 `detected`가 아니면 `--strict`와 `--guard`는 `1`을 반환한다. `--mutations`를 생략해도 미실행으로 남는다. 예시에서 정상 검사가 모두 통과했다면 필수인 재시도 변형은 `RefundOnce` 위반으로 검출된다. 선택 항목인 구현 변형의 미검출은 보고만 한다. `mutations.unmet`은 필수 검출 누락, `mutations.summary`는 전체 검출률이다. 집계는 결함을 직접 주입하지 않는다.

### 단위 테스트와 속성 검사의 검출 비용

**템플릿에서 바로 실행하기.** 다음 [복사·실행 예제](scripts/test_formal_copy.py)는 임시 프로젝트에서 정상 환불 함수를 확인하고, 덧셈으로 바꾼 사본과 환불액을 3의 배수로 내린 사본을 각각 검사한다. 고정 예제는 10에서 3을 빼고, 속성 검사는 잔액 1~10에서 가능한 양의 환불액을 생성해 잔액 보존을 확인한다.

```sh
uv run --script scripts/test_formal_copy.py CopyTest.test_product_verify_requires_fresh_scenarios_and_detected_mutations
```

두 결함을 세 회차에 걸쳐 검사한다. 단위 테스트와 속성 검사의 실행 순서를 번갈아 바꾼다. `both`는 `add`, `generated_only`는 `round`다. 3은 이미 3의 배수라서 고정 예제로는 내림 오류가 드러나지 않는다. 회차별 시간에는 프로세스 기동도 포함된다. 이 예제만으로 다른 제품에서의 우열을 판단하지 않는다.

**제품에 적용하기.** [규칙 목록](docs/templates/formal-coverage.template.json)의 `remove-refund-check`처럼 같은 구현 변형에 `check`(생성)와 `unit_check`(고정)를 연결한다. [두 명령의 시간과 근거](docs/how-to/AGENTS.md#단위-테스트와-속성-검사의-검출-비용-비교)를 [결과 양식](docs/templates/formal-mutations.template.json)에 기록한 뒤 위의 `just formal-coverage --current --mutations .work/reports/mutations.json`을 쓴다. 양식의 로그는 각 실행의 식별 행 뒤에 각각 `Refund.test_once ok\nRefund.test_retry ok\n`과 `FAIL Refund.test_repeated_order: refund-count-not-one\n`을 붙인 값이다(`\n`은 LF). 예시 시간·지문은 실제 수집값으로 바꾼다.

`summary.json`의 `mutations.comparison`에서 `unit`과 `generated`의 `ns_per_detection`(미검출 비용 포함), `within_budget`(공통 시간 내 검출 수)을 비교한다. 단일 실행은 그 값만, `rounds`와 `repeats`를 제출하면 회차별 값과 중앙값을 보여 준다. 검출 0건의 건당 비용은 `null`이다. `incomplete`에 결함이 있으면 누락과 회차별 검출 차이(`mixed`)를 확인하고 같은 범위로 다시 측정한다.

검출률은 첫 회차로 산출한다. 반복 검출이 필수라면 규칙 목록의 `mutations.<변형 ID>.min_rounds`에 하한을 지정한다(기본 1). 예를 들어 3이면 `rounds`를 빼거나 두 회차만 제출해도 실패한다. `just formal-impact --baseline .work/before-catalog.json`에서 하한 삭제(`최소 회차 3 → 1`)와 보호 해제(`최소 회차 3 → 없음`)를 구분할 수 있다.

하한을 채워도 **선언한 모든 회차에서 보호 변형의 `check`가 검출해야** 한다. [비교 없이 반복](docs/how-to/AGENTS.md#결함-주입-결과-집계)할 때는 `check_only`를 쓴다. `mutations.unmet`에서 미충족 변형을, `unmet_rounds`에서 선언한 회차 중 누락·미검출·판정 불가를 확인한다. 비교용 단위 테스트로 필수 검출을 대신하지 않는다.

## 1인 개발과 역할 분담

PR·MR은 선택 사항이다. 대상 저장소 루트 `AGENTS.md`의 [프로젝트별 지침](AGENTS.md#프로젝트별-지침)에 **작업 방식**과 **변경 관리**를 따로 적는다. 여러 AI 에이전트를 쓰더라도 혼자 결정하고 구현하면 1인이다. 이후 작업마다 역할을 묻지 않는다.

| 작업 방식 | 변경 관리 예시 | 적용할 절차 |
| --- | --- | --- |
| 1인 | 직접 반영 | 채택한 기준으로 구현하고 필수 검증을 마친다. 별도 브랜치·타인 승인·인계 없이 결과를 확인한다. |
| 1인 | PR 검토 | 본인이 쓰는 비교·자동 검사와 저장소의 필수 규칙을 유지한다. 다른 담당자를 가정하지 않는다. |
| 협업 | 직접 반영 | 결정 담당과 근거를 공유한다. 이를 위해 PR을 만들 필요는 없다. |
| 협업 | PR 또는 MR 검토 | 해당 변경의 검토 절차를 따른다. 병합 자체가 미결정 정책이나 시안의 승인은 아니다. |
| 협업 | 기존 변경 심의 절차 | 실제 절차를 연결한다. PR 검토를 중복해서 추가하지 않는다. |

예를 들어 기획 변경만 PR을 사용한다면 아래처럼 범위를 명시한다. 개발 변경의 방식은 별도로 확인한다.

```markdown
- 작업 방식: 협업
- 변경 관리: 기획 문서는 PR 검토, 개발 변경은 직접 반영
```

협업이면 같은 절에 기존 역할표를 연결하거나 아래처럼 기록한다. 기획자가 시안까지 맡는 예시이므로 실제 분담에 맞게 바꾼다. 기획자용·개발자용 스펙이나 별도 인수인계 문서를 만들지 않는다.

| 결정 영역 | 결정 담당 | 협의 대상 |
| --- | --- | --- |
| 요구사항·용어·업무 정책·화면 동작 | 기획 담당 | 개발 담당 |
| 공통 디자인·화면별 시안 | 기획 담당 | 프런트엔드 담당 |
| 시스템 간 동작·교환 형식 | 연동 담당 | 만드는 쪽과 사용하는 쪽 |
| 기술 선택·구조·컨벤션 | 기술 책임자 | 관련 개발 담당 |
| 실제 업무의 수용 여부 | 기획 담당 | 구현 담당 |

각자 에이전트에게 다음처럼 요청할 수 있다. [개발 검토](docs/specs/AGENTS.md#개발-검토와-스펙-보강) 후 기획 담당자가 동작을 확정하면 3의 시안 작업과 4의 기술 설계를 병행할 수 있다.

1. **기획 초안** — “주문 취소 요구사항과 용어, 기능·화면 스펙, 수용 시나리오를 작성해 줘. 미정인 정책은 구현 방법으로 대신 정하지 마.”
2. **개발 검토** — “`$review-spec` 주문 취소 스펙에서 중복 요청과 환불 지연을 검토해 줘. 기존 근거로 보강할 내용, 기획 결정이 필요한 결과, 개발이 정할 처리 방법을 구분해 줘.”
3. **스펙 보강과 시안** — “결정된 정책과 검토에서 찾은 누락 조건을 기존 스펙에 반영해 줘. 미채택 제안은 구분하고, 확정된 동작의 시안을 프로젝트에서 정한 방식으로 만들어 줘. 시안 검토 후 채택된 화면·상태·영역을 결정 원문과 함께 목록에 기록해 줘.”
4. **개발 설계와 구현** — “필요한 시스템 간 동작과 계약·구조를 설계해 줘. ADR은 작성 조건에 맞을 때만 써 줘. 구현 기준이 모두 채택된 범위만 구현하고 시나리오와 실제 화면을 검증해 줘.”
5. **제품 수용** — “검증한 버전에서 주문 취소와 오류 후 복구를 직접 확인해 줘. 구현 결함, 정책 누락, 새 개선안을 나눠 보고하고 코드는 바꾸지 마.”

예를 들어 기획 담당자가 PR에서 정상 화면만 승인했다면 개발 담당자가 오류 화면을 추가해도 그 승인은 확대되지 않는다. [결정 원문](docs/AGENTS.md#결정-담당과-채택-근거)을 연결하고 [시안 목록](docs/design/README.md)에서 오류 화면만 `Draft`로 둔다. 정상 화면은 독립적으로 검증할 수 있고 [병합 전 선행 작업 조건](docs/how-to/AGENTS.md#변경-요청-검토)과 나머지 구현 기준도 충족하면 진행한다.

## 프런트엔드 준비

### 화면 검사 자동 구성

템플릿을 적용하거나 갱신하는 에이전트가 별도 요청 없이 [제품별 적용 시점과 검사 범위](docs/how-to/AGENTS.md#화면-구현-검사-구성)를 판단한다. 파일을 복사하거나 `just design-check`를 실행하는 것만으로 설정이 생기지는 않는다.

1. **기존 화면**은 실행 진입점부터 실제 스타일·컴포넌트·검사 설정·CI까지 따라간다. 이미 검사하는 항목은 기존 명령을 연결하고, 빠진 항목은 기존 도구의 규칙과 테스트부터 보강한다. 명령 이름만으로 검사 범위를 판단하지 않는다.
2. **기본 도구가 필요한 경우**에만 위 [복사 범위](#새-프로젝트-시작)를 반영하고 [제품 구현 검사](#제품-구현-검사)에 따라 에이전트가 대상 루트의 `design-check.toml`을 작성·병합한다. 실제 소스 경로·공통 클래스와 변수·렌더링 표식·화면별 주소와 준비 조건을 사용한다. 시안·예시 파일에서 제품 설정을 추측하지 않는다. 네이티브 화면은 프로젝트의 캡처 명령을 연결한다.
3. **완료 명령에 연결**한 뒤 실제 대상과 실패 전파를 확인한다. 설정·검사 명령·기준의 위치는 프로젝트 검증 how-to에서 연결한다. 화면이 예정됐지만 아직 구현이 없다면 첫 화면에서 이 절차를 이어 갈 수 있도록 원본 버전의 이 절을 연결한다. 화면이 없는 제품에는 도구를 복사하지 않는다.

### 제품별 시안 방식

단일 제품이면 [프로젝트별 지침](AGENTS.md#프로젝트별-지침)에 시안 도구와 원본 위치를, `docs/design/DESIGN.md` 헤더에 `원본 대조`와 `시각 카탈로그`를 정하면 된다. **도구 이름으로 대조 방식을 정하지 않는다.** 예를 들어 Figma로 디자인하고 고정 버전의 프레임을 직접 대조할 수도, HTML 검토본을 채택할 수도 있다.

기본값이 Figma·직접인 저장소에서 다른 제품만 [제품별 시안 설정](docs/templates/DESIGN.template.md#제품별-시안-설정)에 적는 예다.

```markdown
| 제품 | 스펙 경로 | 시안 방식 | 원본 대조 | 시각 카탈로그 |
| --- | --- | --- | --- | --- |
| 관리자 웹 | admin/ | 코드·HTML | HTML | [관리자](catalog/index.html) |
| 모바일 | mobile/ | Penpot | 직접 | [모바일](https://design.example.org/library) |
```

`docs/specs/admin/orders.md`는 HTML로, `mobile/orders.md`는 Penpot으로, 그 밖의 화면은 Figma로 대조한다. 화면이 없는 서버에는 설정하지 않는다. [디자인 목록](docs/design/README.md)에 각 카탈로그를 연결한다. 같은 카탈로그를 쓰면 링크 대신 제품 설정에 `기본`을 쓴다. 제품의 스펙 폴더를 옮기면 설정·목록·구현 검사를 함께 갱신한다.

### 기존 화면과 시안 정리

프로젝트마다 디자인을 따로 정한다. 공통으로 적용할 것은 [디자인을 고르는 순서](docs/design/AGENTS.md#기존-디자인-선택), [시안 채택 범위](docs/design/AGENTS.md#시안-채택-범위)와 검증 방식이다. 기존 제품은 아래 순서로 옮긴다.

1. 기존 `DESIGN.md`·시안·채택 근거와 실제 화면을 대조한다. 채택된 범위와 구현이 다른 부분을 구분한다. 이미 쓰는 모양만 보고 승인된 것으로 간주하지 않는다.
2. 변경할 화면부터 반복되는 배치와 작업을 찾는다. 현행 선택 기준에 ID와 원본을 기록한다. 화면 스펙과 시스템 스펙의 화면 절에 같은 방식으로 연결한다. 기존 결정 근거는 유지한다. 전면 재설계나 일괄 재승인을 요구하지 않는다.
3. 기존 시안의 채택 범위를 목록에 옮긴다. 이전 「답하는 질문」의 업무 설명은 유지하고 [화면·상태 바로가기](docs/design/AGENTS.md#시안-찾기)를 연결한다. 시안 원본에서 화면·상태·영역을 표시한다. 승인된 예외와 기존 위반을 구분한다. 위반은 비교 시점과 위치를 남기고 새 위반부터 차단한다.
4. [시안 방식](docs/design/AGENTS.md#시안-원본-선택)을 유지한다. `원본 대조`가 없는 기존 문서는 HTML 방식이다. `디자인 원본`에 Figma 링크와 버전이 있어도 지우지 않는다. 채택 기준은 `HTML 시안`이다. 전환을 결정하면 다음에 구성을 바꿀 화면부터 기존 채택본과 대조한다. 전체를 다시 만들거나 승인받지 않는다.
5. [프런트엔드 컨벤션](docs/templates/frontend.template.md#6-검증-명령과-통과-기준)에 실제 재사용 경로, 대표 화면과 비교 방법을 적는다. 전환 중에는 변경 범위를 직접 대조한다. [디자인 검사](#디자인-검사)는 등록된 시안 전체를 검사하므로 기존 문서의 연결을 정리한 뒤 필수 검사로 지정한다.
6. [스킬 설치](#스킬-설치) 때 `frontend-workflow` 본문과 참고 문서를 함께 비교한다. 적용한 템플릿 리비전과 남긴 차이를 기록한다. 다른 프로젝트도 쓰는 스킬이므로 구형 문서에서 기존 승인 근거를 찾을 수 있는지도 확인한다.

기존 양식에서 옮길 때는 [현행 선택 기준](docs/templates/DESIGN.template.md#현행-선택-기준)의 패턴마다 허용 배치·기본 조합·전환 조건을 채운다. `docs/specs/shop/orders.md`의 시안은 `docs/design/mockups/shop/orders.html`로 옮기고 생성 경로·헤더·목록·바로가기를 함께 바꾼다. 장면 ID와 이전 버전의 고정 링크는 유지한다. 채택된 시안의 결정일과 시안 버전은 결정 원문에서 확인해 별도 열에 옮긴다. 확인하지 못한 값은 추측하거나 현재 버전으로 대체하지 않는다. 근거를 확보하기 전에는 그 범위의 전환을 완료로 보지 않는다.

작업별 시작점은 [frontend-workflow](.agents/skills/frontend-workflow/SKILL.md)를 따른다. [F1~F5 절차](.agents/skills/frontend-workflow/references/frontend-workflow.md#4-디자인-탐색과-대표-화면)에서 공통 기준을 채택하기 전에 [대표 화면 확인](.agents/skills/frontend-workflow/references/frontend-workflow.md#대표-화면-확인-f3)이 필요한지 확인한다.

| 산출물 | 역할 |
| --- | --- |
| 디자인 시스템 | 토큰, 시각 원칙, [제품에서 찾은 값과 문구의 공통 표기](docs/design/AGENTS.md#공통-표기), 참고 자료의 채택 요소, 컴포넌트 변형·상태와 예외 |
| [시각 카탈로그](docs/design/AGENTS.md#시각-카탈로그) | F3에서 공통 스타일·컴포넌트·패턴·배치를 확인한다. 시안과 같은 토큰·표현 원본으로 생성하며 서비스 중인 화면을 바꾸지 않는다. |
| 프런트엔드 컨벤션 | 토큰 원본·생성 관계, 스타일 적용·재사용, 미리보기와 검증 규칙 |
| 화면 스펙 | 화면 동작과 수용 테스트. 단순 화면은 관련 스펙의 화면 절 사용 |
| 화면 표현 코드와 예시 데이터 | [시안과 제품이 함께 쓰는 원본](docs/design/AGENTS.md#시안-원본-선택). 채택 전에는 미리보기에서만 열고 채택 후 실제 데이터와 동작을 연결한다. 제품 코드를 쓸 수 없으면 독립 HTML 조각을 쓴다. |
| Figma·Penpot·OpenPencil | [원본 직접 대조](docs/design/AGENTS.md#원본-직접-대조)에서는 도구의 라이브러리가 카탈로그이고 프레임·보드가 시안이다. HTML과 PNG를 별도 관리하지 않는다. Figma는 Figma Desktop과 `figma-use` CLI로 확인한다. |
| HTML 시안 | HTML 방식에서만 `docs/design/mockups/`에 스펙별 검토본을 둔다. [디자인 목록](docs/design/README.md)에서 원하는 화면·상태로 이동한다. |
| 실제 컴포넌트 미리보기 | 앱의 컴포넌트와 공통 스타일로 필요한 상태를 재현하는 실행 예시 |

미리보기 방식과 시안·구현 검증의 구분은 프로젝트의 프런트엔드 컨벤션을 따른다. 기존 미리보기 환경이 있으면 재사용한다.

### 시각 카탈로그 열기

`just design-catalog-example`을 실행하고 `.work/evals/design-catalog/index.html`을 연다. [가상 주문 관리 제품](scripts/catalog-example/DESIGN.md)의 버튼과 입력란이 검색 패턴·목록 배치·같은 폴더의 `orders.html`에 어떻게 쓰이는지 비교할 수 있다. 프로젝트의 채택본은 아니다. `scripts/catalog-example/`과 예시 명령은 대상 프로젝트에 복사하지 않는다.

컴포넌트·패턴·페이지 템플릿을 선택한 테마로 크게 보려면 **예시만 보기**를 누른다. 상단의 원본 경로는 편집할 HTML 조각의 위치다. 조각만 열면 공통 스타일과 하위 컴포넌트가 보이지 않는다.

**미리보기 폭(px)**에 1~8192 사이의 정수를 입력하고 Enter를 누른다. 예를 들어 주문 목록에서 767·768·769를 차례로 입력하면 행별 카드에서 표로 바뀌는 경계를 확인할 수 있다. 카탈로그에서는 **화면에 맞춤**으로 돌아가고, 비교 화면에서는 두 패널에 같은 폭이 적용된다. 비교 주소에는 페이지·항목·테마와 폭이 함께 남는다.

카탈로그와 비교 화면은 [shadcn/ui의 Neutral 테마](https://ui.shadcn.com/docs/theming)를 참고했다. 뷰어는 시스템의 밝은 모드·어두운 모드를 따르고, 테마 선택은 프로젝트의 토큰과 미리보기에만 적용된다. [뷰어 스타일](scripts/catalog.css)은 생성할 때 HTML에 포함하므로 별도 설치나 네트워크 연결이 필요 없다.

제품의 카탈로그가 도구의 라이브러리나 별도 파일이면 디자인 목록에서 그 원본을 연다. 아래 카탈로그 생성·비교 명령은 `catalog/index.html`을 쓰는 HTML 범위가 있을 때만 쓴다. 화면 스펙이 생기기 전에는 설정에 따라 카탈로그를 준비할 수 있다. 화면이 모두 직접 대조라면 사용하지 않는 HTML 기본값이나 서버 스펙 때문에 카탈로그를 생성할 필요는 없다. 화면별 HTML 조각의 조립은 카탈로그 선택과 별개다.

1. [디자인 시스템 양식](docs/templates/DESIGN.template.md)을 복제해 프로젝트의 `docs/design/DESIGN.md`를 작성한다. [생성기 입력](docs/design/AGENTS.md#기본-생성기-입력)에 따라 토큰·스타일과 변형·상태별 예시 원본을 연결한다.
2. `Draft`부터 `just design-catalog`로 생성하고 `docs/design/catalog/index.html`을 디자인 목록과 `DESIGN.md`에 연결한다. 원본과 카탈로그를 Git에서 함께 관리한다. `components.html#Button`으로 버튼 상태를 바로 확인할 수 있다.
3. 기존 기준을 바꾸면 [이전 채택 커밋을 기록](docs/design/AGENTS.md#생성과-검토)하고 원본을 직접 고친다. `just design-compare <기준>`으로 작업본을 대조한다. 예: 대상 브랜치가 채택본이면 `just design-compare origin/main`, 직접 반영 중 직전 커밋이 채택본이면 `just design-compare HEAD`. `.work/tmp/design-compare/compare.html`에서 기준 해시와 차이를 확인한다. 디자인 결정 담당자가 채택한 변경만 남기고 `Accepted`와 근거를 기록한 뒤 카탈로그를 다시 생성한다.
4. F4에서는 [같은 표현 원본](docs/design/AGENTS.md#기본-생성기로-조합하기)을 쓰는 시안의 원본과 출력 경로를 스펙에 연결한 뒤 `just design-mockups`로 만든다. `just design-check`로 전체를 검사한다. [브라우저 검토](.agents/skills/frontend-workflow/references/frontend-workflow.md#화면별-시안-f4)는 변경 영향에 따라 범위를 정한다. F5에서는 실제 컴포넌트 미리보기와 사용 화면을 대조한다.

이전 생성기를 갱신할 때는 디자인 초안을 만들던 `design-preview` 레시피를 제거하고 비교 명령에 기준 인수를 추가한다. 현재 [공통 타깃](docs/conventions/AGENTS.md#공통-just-타깃)의 같은 이름은 실제 화면 표현 코드를 여는 별개의 명령이다. `.work/tmp/design-proposal/`에 검토 중인 변경이 남았다면 당시 기준과 대조해 필요한 차이만 원래 경로에 반영한다. 새 생성기는 이 사본을 읽거나 지우지 않는다.

기존 프로젝트는 컴포넌트 표에 「필수 조합」을 채우고 해당 예시에 `data-variant`와 `data-state`를 추가한다. 표가 길어지면 [개별 파일로 분리](docs/design/AGENTS.md#컴포넌트-상세-정의)할 수 있다. 직접 작성한 시안은 새 생성기로 옮길 필요가 없다.

## 스킬과 에이전트 사용

| 스킬 | 사용할 작업 |
| --- | --- |
| [frontend-workflow](.agents/skills/frontend-workflow/SKILL.md) | 화면 작업의 진행 순서·채택 범위·검증. 공통 디자인(F3)·시안(F4)·구현(F5)을 검토할 때 `anti-ai-slop`의 품질 기준 적용 |
| [artifact-design](.agents/skills/artifact-design/SKILL.md) | 글과 시각 자료를 연결하는 단일 HTML 아티팩트 설계·제작 |
| [explain](.agents/skills/explain/SKILL.md) | 독자의 질문에 맞춰 코드의 동작과 설계 이유를 근거와 함께 설명 |
| [anti-ai-slop](.agents/skills/anti-ai-slop/SKILL.md) | 정보 구조·조작·표현의 품질 판단과 문구 개선. 여러 화면이나 공유 문구는 [사용처와 원본](.agents/skills/anti-ai-slop/references/review-ux-copy.md) 추적 |
| [simplify](.agents/skills/simplify/SKILL.md) | 기존 코드·설계·문서의 복잡성 진단, 대안 설계 또는 동작을 유지하는 단순화 실행 |
| [formal-verification](.agents/skills/formal-verification/SKILL.md) | 모델·증명 작성과 유지보수, 반례와 실제 전이 대조, 설계 검증 범위·비용 평가 |
| [property-testing](.agents/skills/property-testing/SKILL.md) | 구현 속성 검사 작성과 유지보수, 입력 생성·반례 축소와 재현, 검출 능력·비용 평가 |
| [verification-maintenance](.agents/skills/verification-maintenance/SKILL.md) | [종합 검증 유지보수](#종합-검증-유지보수), 야간 작업과 중복 시험 축소·삭제, 최적화 전후 비교 리포트 |
| [review-spec](.agents/skills/review-spec/SKILL.md) | 기능·문서, 현재 작업 트리 또는 PR·MR의 스펙에서 빠진 동작·충돌·구현 제약과 진행 가능한 범위를 읽기 전용으로 검토 |

예를 들어 같은 버튼에서 ‘저장하기’를 ‘저장’으로 다듬기만 하면 `anti-ai-slop`과 [문구 변경 검사](docs/templates/frontend.template.md#문구-변경-검사)를 적용한다. 텍스트 대신 아이콘만 보이게 바꾸면 화면 작업이므로 `frontend-workflow`에서 해당 화면의 변형과 채택 범위를 확인한다.

사용 예:

- `$frontend-workflow 설정 화면을 채택된 디자인 기준에 따라 구현하고 검증해 줘.`
- `$anti-ai-slop 앱 전체의 문구를 검토하고 개선안만 알려 줘.`
- `$explain 예약 확인 메일이 발송되지 않았어. 예약을 다시 시도해도 되는지 코드에서 근거를 찾아 설명해 줘.`
- `$simplify 채택된 설계 안에서 예약 처리의 중복을 없애고 실패 후 상태까지 비교해 줘.`
- `$formal-verification 동시에 마지막 좌석을 예약해도 한 명만 확정되는지 모델로 검증해 줘.`
- `$property-testing 좌석 예약 API에 취소와 재예약을 섞은 입력을 생성해 남은 좌석 수를 검사해 줘.`
- `$review-spec 주문 취소 기능의 스펙을 구현 관점에서 검토해 줘.`
- `$review-spec 현재 작업 트리에서 바꾼 기획 문서를 검토해 줘.`
- `$review-spec PR #123에서 기획 결정이 더 필요한 부분과 바로 구현할 수 있는 범위를 알려 줘.`
- `$artifact-design 코드 흐름과 시각 자료를 연결하는 HTML 해설 아티팩트를 만들어 줘.`

도구 연결은 [스킬 설치](#스킬-설치)와 [에이전트 연결](#에이전트-연결)을 따른다.

| 도구 | 공식 안내 |
| --- | --- |
| Codex | [지침](https://developers.openai.com/codex/guides/agents-md), [스킬](https://developers.openai.com/codex/skills) |
| Claude Code | [메모리](https://code.claude.com/docs/en/memory), [스킬](https://code.claude.com/docs/en/skills) |

## 스킬 설치

템플릿 스킬은 대상 저장소에 복사하지 않고 사용자 디렉터리에 한 벌만 설치한다. 저장소마다 사본을 두면 템플릿을 갱신할 때 사본끼리 내용이 달라진다. 스킬은 프로젝트 문서를 저장소 루트 기준 경로로 찾으므로 모든 프로젝트에서 같은 본문을 쓸 수 있다. 프로젝트마다 다른 규칙은 스킬이 아니라 프로젝트 문서에 둔다.

| 도구 | 사용자 스킬 위치 |
| --- | --- |
| Codex | `~/.agents/skills/` |
| Claude Code | `~/.claude/skills/` |

Windows에서 `~`는 `%USERPROFILE%`이다.

협업에서 스킬 버전 차이가 작업에 영향을 준다면 대상 `AGENTS.md`의 [프로젝트별 지침](AGENTS.md#프로젝트별-지침)에 필요한 스킬과 원본 저장소의 태그나 커밋을 연결할 수 있다. 팀원이 합류할 때 본문과 참고 문서를 대조한다. 다른 프로젝트도 같은 설치본을 쓰므로 버전이 다르다는 이유만으로 교체하지 않는다.

1. 템플릿 원본의 `.agents/skills/<스킬 이름>/` 디렉터리를 `~/.agents/skills/<스킬 이름>/`에 복사한다.
2. 같은 이름의 스킬이 이미 있으면 차이를 확인한다. 사용자가 고친 내용은 보존하면서 병합한다.
3. Claude Code를 쓰면 아래 표에서 조건에 맞는 명령 하나로 `~/.claude/skills`를 연결한다.
4. 새 세션에서 도구가 템플릿 스킬을 목록에 표시하는지 확인한다.

기존 설치를 갱신할 때는 [스킬 목록](#스킬과-에이전트-사용)에서 빠진 스킬을 추가하고 참고 문서까지 함께 갱신한다. 사용자 변경은 먼저 보존·병합한다.

- `create-formal-verification-skill`과 `maintain-formal-verification-skill`의 모델 작업은 `$formal-verification`으로 바꾼다. 기존 통합본을 쓰면 `formal-verification`을 갱신하고 `property-testing`을 별도로 설치한다. 이전 `references/property-testing.md` 대신 새 스킬의 [작성 절차](.agents/skills/property-testing/references/properties.md)를 쓴다. [요청 예시](#형식-검증-적용)처럼 실제 구현 시험만 필요한 호출은 `$property-testing`으로 바꾼다. 새 세션에서 두 이름을 확인하고, 속성 검사만 요청했을 때 모델 스킬을 만들지 않는지 확인한다.
- 이전 `review-ux-copy` 호출은 `$anti-ai-slop 앱 전체의 문구를 점검해 줘`로 바꾼다. 소스 수정이 목적이면 `검토 후 반영해 줘`처럼 명시한다.

새 스킬의 동작과 다른 프로젝트의 참조를 확인한 뒤 더 이상 쓰지 않는 이전 사본과 전용 링크만 정리한다. 공유 디렉터리나 프로젝트 전용 스킬은 삭제하지 않는다.

| 조건 | Windows 명령 프롬프트 | macOS·Linux |
| --- | --- | --- |
| `~/.claude/skills`가 없음 | `mklink /J "%USERPROFILE%\.claude\skills" "%USERPROFILE%\.agents\skills"` | `ln -s ~/.agents/skills ~/.claude/skills` |
| `~/.claude/skills`가 이미 있음 | 스킬마다 연결한다. 예: `mklink /J "%USERPROFILE%\.claude\skills\explain" "%USERPROFILE%\.agents\skills\explain"` | 스킬마다 연결한다. 예: `ln -s ~/.agents/skills/explain ~/.claude/skills/explain` |

기존 `~/.claude/skills`를 지우고 링크로 바꾸지 않는다. 같은 이름의 스킬 디렉터리가 이미 있으면 링크 대신 파일별로 병합한다.

## 에이전트 연결

작업 규칙은 대상 저장소의 `AGENTS.md`와 하위 지침에 둔다. 도구별 연결 파일에 본문을 복제하지 않는다. 적용 후 실제 도구가 프로젝트의 지침과 필요한 스킬을 읽는지 확인한다.

Claude Code를 쓰면 기존 `CLAUDE.md`의 규칙은 보존한다. 공식 안내에 따라 `CLAUDE.md`에서 `AGENTS.md`를 참조한다.

## 적용 결과 확인

프로젝트의 문서와 규칙을 바꾸기 전에 기존 변경을 보존한다. 적용 뒤에는 아래 항목을 확인한다. 검사 명령은 대상 프로젝트의 설정과 CI에서 찾는다.

| 확인 대상 | 성공 조건 |
| --- | --- |
| 작업 방식과 변경 관리 | 대상 루트 `AGENTS.md`에 `1인` 또는 `협업`과 실제 변경 관리 방식을 각각 기록했다. 협업이면 결정 담당을, 검토 절차가 있으면 적용 범위를 확인할 수 있다. 템플릿 예시가 실제 규칙을 덮어쓰지 않았다. |
| 문서 목록과 링크 | 템플릿의 모든 `docs/` 하위 폴더와 기존 프로젝트 전용 폴더가 유지되고, 각 폴더의 `README.md` 인덱스가 실제 작성 문서와 일치하며 로컬 파일·제목 링크가 유효하다. `design/mockups/`의 시안은 `docs/design/README.md`에 등록되어 있다. |
| 기준 문서 | 기존 요구사항·ID·상태·설계·테스트 증거가 보존되고 새 항목의 근거를 찾을 수 있다. |
| 작성 지침 | 시작 양식은 각 `AGENTS.md`에서 찾을 수 있다. 실제 문서는 작성된 기준 문서를 연결한다. |
| 스킬과 도구 연결 | 대상 저장소에 템플릿 스킬 사본이 없고, 사용자 디렉터리의 스킬이 템플릿 원본과 같거나 차이를 설명할 수 있다. 실제 도구가 지침과 스킬을 읽는다. |
| 부수 파일 위치 | 대상 `.gitignore`가 `/.work/`를 제외한다. 흩어진 기존 부수 파일 폴더를 보고했다. |
| 화면 구현 검사 | [제품별 구성](#화면-검사-자동-구성) 결과가 실제 실행 범위와 일치한다. 첫 화면에서 구성할 항목, 적용 대상이 없는 항목, 검증이 막힌 범위를 구분했다. |
| 영향받은 구현 | 변경된 기준과 구현이 일치하고 필요한 테스트·검증이 통과했다. |

파일 복사와 정적 확인만으로 실제 도구 연결이나 앱 실행까지 검증했다고 표시하지 않는다. 실행하지 못한 검증은 이유와 영향 범위를 남긴다. 검증이 실패하면 이번에 바꾼 범위를 변경 전 상태와 대조하고 필요한 파일만 되돌린다. 기존 사용자 변경은 함께 지우지 않는다.

## 문서 검사

Git 작업 트리의 루트에서 `just docs-check`를 실행한다. `git`, `just`, `uv`가 필요하다. `uv`는 Python 3.11 이상과 스크립트에 지정한 Markdown 파서를 사용한다. 처음 실행할 때 필요한 도구나 패키지를 내려받을 수 있다.

- 이미 Git으로 관리하거나 Git이 무시하지 않는 Markdown을 검사한다. 코드 예제와 외부 URL은 검사하지 않는다. 로컬 링크·이미지 경로와 Markdown 제목 링크를 확인한다.
- `docs/`의 문서 유형별 목록에서 누락과 잘못된 등록을 찾는다. `design/mockups/`의 HTML 시안은 디자인 목록에서 확인한다. 일반 문서의 빈 목록과 시작 템플릿의 `{{...}}`는 그 자체로 오류가 아니다.
- `docs/requirements/`와 `docs/specs/`의 실제 문서에서 [요구사항과 시나리오 연결](docs/AGENTS.md#요구사항과-시나리오-연결)을 양방향으로 확인한다. 중복 ID, 없는 대상, 반대쪽에서 누락된 연결, 채택된 대상의 미연결을 오류로 표시한다. 빈 템플릿 저장소의 요구사항·시나리오 수는 0개다.
- 오류는 `파일:줄`과 함께 출력한다. 검사할 항목이 모두 유효하면 종료 코드 `0`, 오류가 있으면 `1`을 반환한다. 문서는 수정하지 않는다.

기존 프로젝트에서 검사기를 갱신할 때는 다음 차이를 먼저 확인한다. 기존 ID와 채택 근거를 보존하고, 없는 근거는 추정하지 않는다.

1. PRD는 `항목 | 내용` 표의 `문서 상태`, 스펙은 `항목 | 값` 표의 `상태`를 쓴다. 초안은 `Draft`, 채택본은 `Active` 또는 `Accepted`를 쓴다. 혼합된 범위는 [미채택 변경과 기존 채택 근거](docs/AGENTS.md#prd와-스펙의-부분-채택)를 표시한다. `Deprecated`는 지원 중인 연결을 검사하고 `Retired`·`Rejected`·`Superseded`는 현재 연결에서 제외한다.
2. PRD의 기능·비기능 표에 `ID`와 `관련 스펙 시나리오`를 둔다. 구형 `관련 테스트 참조`의 계약 테스트·측정 링크는 검증 근거로 보존하고, 해당 요구사항을 확인할 시나리오를 스펙에 연결한다. 스펙의 수용 테스트 표에는 `시나리오 ID`와 `요구사항 ID`를 둔다.
3. 문서 검사만 쓰면 `scripts/docs_check.py` 하나를 갱신한다. 디자인 검사·카탈로그도 쓰면 [같은 버전의 파일](#새-프로젝트-시작)을 함께 갱신한다. 검사기나 표 형식을 바꿀 때는 `uv run --script scripts/test_docs_check.py`로 초안·부분 채택·양방향 연결의 회귀 사례를 확인한다.

통과는 문서에 적힌 연결이 맞다는 뜻이다. 실제 채택 여부와 이전 승인 범위는 결정 원문으로 확인한다. 테스트 태그·실행 결과·검증 범위는 [프로젝트의 검증 절차](docs/AGENTS.md#검증-기록)로 따로 확인한다.

## 디자인 검사

Git 작업 트리의 루트에서 `just design-check`를 실행한다. [문서 검사](#문서-검사) 뒤에 다음 연결을 검사한다. 디자인 문서가 없는 템플릿은 검사 대상이 0개다. 시작 양식은 실제 프로젝트 문서로 세지 않는다.

[제품별 설정](#제품별-시안-방식)에 따라 같은 목록에서 두 방식을 검사한다. [직접 대조](docs/design/AGENTS.md#원본-직접-대조)는 카탈로그 링크, 스펙과 목록의 원본 연결, 상태별 범위와 채택 기록을 검사한다. 문서 검사 자체는 외부 문서를 열지 않는다. 실제 대조는 원본 도구나 [구현 검사](#원본을-임시로-렌더링해-비교)에 맡긴다. **공통 디자인이 초안이면 두 방식 모두** 이전 채택 커밋의 스펙과 기존 승인 범위를 확인하고 작업 중인 스펙의 상태 차이를 따로 알린다.

- `DESIGN.md`의 현행 선택 ID와 적용 범위 기재 여부를 확인한다. 패턴의 기본 조합·전환 조건 누락, 허용 배치에 없는 페이지 템플릿과의 조합, 잘못된 예외 ID와 대상 스펙·화면을 찾는다.
- HTML 방식은 하위 경로까지 포함한 헤더 링크, 화면 상태 표, HTML의 `data-screen`·`data-state`를 대조한다. 영역별 채택은 `data-region`까지 확인한다.
- HTML `id` 중복·누락과 같은 화면·상태·영역의 중복을 찾는다. 채택 전 장면을 포함해 모든 화면·상태가 디자인 목록에 있고 각 행의 바로가기가 해당 범위에 맞는지 검사한다.
- 디자인 목록에서 스펙 연결, 범위 중복, `Accepted`의 근거 누락을 찾는다. 채택된 시안은 [결정일과 시안 버전](docs/design/AGENTS.md#시안-채택-범위)의 형식도 검사한다. `Draft`는 오류가 아니며 통과해도 구현 승인을 뜻하지 않는다.
- HTML 채택 행마다 로컬 Git의 당시 시안과 대조한다. 당시 없던 화면·상태·영역으로 승인이 넓어지거나 기존 장면의 주소가 달라지면 실패한다. 장면 HTML이나 공통 스타일·테마·상위 배치가 달라지면 재검토를 알린다. 당시 버전을 읽지 못할 때 필요한 근거와 알림 처리 방법은 [시안 채택 범위](docs/design/AGENTS.md#시안-채택-범위)를 따른다.
- `Draft`와 `Accepted` 모두 [카탈로그](#시각-카탈로그-열기) 연결을 확인한다. 기본 생성기를 쓸 때만 필수 조합·예시와 생성 파일 다섯 개를 검사한다. 공통 기준 채택 후에는 `HTML 시안 원본`이 있는 스펙만 조립해 저장된 결과와 대조한다. 외부 카탈로그를 써도 조각을 조립하려면 `토큰 원본`이 필요하다. 검사 중 파일을 수정하지 않는다.

제품 구현은 프로젝트의 기존 검사부터 연결한다. 예를 들어 `tokens-check`, `style-check`, `visual-check`가 있으면 `design-check`의 조건부 실행 줄을 빼고 `design-check: docs-check _design-docs _design-catalog tokens-check style-check visual-check`로 연결한다. 자체 카탈로그를 쓰면 `_design-catalog`를 프로젝트의 대조 명령으로 바꾼다. 하나라도 실패하면 전체가 실패한다. 기획만 하는 단계에서는 구현 검사 없이 위 항목만 검사할 수 있다.

검증 how-to에 자동 검사 범위와 수동 대조 방법을 구분한다. 결정 원문과 버전의 고정 여부, 같은 장면 안의 변경, 실제 전환 조건과 예외 적용은 사람이 대조한다. 장면이 실제로 열리는지와 화면 품질은 [시각 검토](.agents/skills/frontend-workflow/references/frontend-workflow.md#시각-검토)에 따라 브라우저에서 확인한다.

이 템플릿에서 검사기나 표 형식을 바꿨다면 `uv run --script scripts/test_design_check.py`로 임시 프로젝트의 전체·부분 채택, 범위 중복, 잘못된 참조와 예외를 검증한다. `uv run --script scripts/test_design_catalog.py`로 초안과 채택본의 생성·Git 비교, 테마와 원본 변경 반영, 잘못된 입력을 검증한다.

템플릿의 카탈로그 생성기·뷰어를 바꾸면 `just design-catalog-browser`도 실행한다. 임시 프로젝트에서 생성한 카탈로그와 Git 비교 화면을 열어 스타일·테마, 링크 이동과 키보드 포커스, 독립 미리보기, 표기·예외 변경과 반응형 전환을 확인한다. 이 검사는 제품 구현 검사를 대신하지 않는다.

### 제품 구현 검사

기본 `just design-check`는 루트에 `design-check.toml`이 있으면 문서 검사 뒤에 `just design-implementation`을 실행한다. `not configured`는 구현 미실행이다. **제품에 연결할 때는** 조건부 실행 줄을 지우고 `design-check` 의존 목록 끝에 `design-implementation`을 직접 넣는다. 문서 검사를 따로 운영하면 제품 완료 명령에서 `design-implementation`을 직접 호출한다. 설정을 지워도 필수 검사가 빠지지 않아야 한다.

기본 도구는 CSS와 브라우저를 검사하고 `[captures]`가 있으면 [화면 캡처](#네이티브-화면-캡처)도 비교한다. 일부만 맡기려면 `design-check.toml` 최상단의 `checks`에 `css`, `browser`, `captures` 중 하나 이상을 중복 없이 적고 선택한 검사만 설정한다. 예를 들어 기존 린트가 CSS를 검사하면 `checks = ["browser", "captures"]`로 웹과 앱을 함께 비교한다. 단일 검사 설정 `only = "captures"`도 유지할 수 있다. `only`와 `checks`를 함께 쓰지 않는다. 브라우저는 설치된 Chrome을 사용하며 Edge는 환경 변수 `BROWSER_CHANNEL=msedge`로 선택한다.

예를 들어 주문 목록의 공통 버튼을 검사하고 채택 시안과 비교하려면 실제 제품의 CSS 경로·선택자·주소로 다음 설정을 채운다. 공통 스타일 원본과 생성 파일은 화면 CSS에 넣지 않는다. 테스트 데이터와 시간을 고정한 로컬 앱을 먼저 실행한다. 정적 빌드라면 `url`에 프로젝트 기준 HTML 경로를 쓸 수 있다.

```toml
browser_version = "{{기준 이미지 캡처 환경의 브라우저 버전}}"
css = ["src/screens/orders/**/*.css"]
protected = ["ui-button", "--color-primary"]

[components]
"button, [role=button]" = "[data-component=Button]"

[screens.orders-ready-light-390]
url = "http://127.0.0.1:4173/orders?example=ready"
ready = "main[data-state=ready]"
width = 390
height = 844
theme = "light"
mockup = "docs/design/mockups/orders.html#ready"
mockup_theme = "{{시안에서 고를 테마 이름. 테마 선택이 없는 시안이면 이 줄 삭제}}"
```

- **화면 CSS**: 색상 리터럴과 `margin`·`padding`·`gap` 계열의 0이 아닌 길이·백분율, `!important`, 보호한 클래스 선택자와 공통 변수 재정의를 찾는다. 경로 패턴마다 파일이 있어야 한다. 기존 위반이 있으면 최상단 `css_base`에 도입 전 검토한 Git 커밋 전체 해시를 고정한다. 같은 경로·선택자·선언의 기존 건수까지만 별도로 보고한다. 값·범위 변경과 추가 복제는 실패한다. 기준을 현재 작업본으로 자동 갱신하지 않는다.
- **공통 요소**: `ready`가 보이면 왼쪽 선택자에 해당하는 요소마다 공통 구현이 출력한 오른쪽 표식과 인라인 스타일 유무를 검사한다. 대상이 모든 화면에서 한 번도 나오지 않아도 실패한다. 같은 표식을 복사한 코드는 구별하지 못한다. 실제 호출 경로, CSS 외의 스타일 정의, 프레임·섀도 DOM 내부는 프로젝트 검사나 코드 검토로 확인한다.
- **화면 조건**: 화면·상태·테마·폭마다 `[screens.이름]`을 추가한다. `theme`은 브라우저 색상 선호(`light` 또는 `dark`)다. 앱의 별도 테마나 상태는 주소와 `ready`로 고정한다. `ko-KR`, `Asia/Seoul`, 배율 1에서 연다. 지원하지 않는 설정 이름은 실패한다.
- **HTML 채택 시안과의 차이**: 새 화면과 구성을 바꾼 화면에 `mockup`을 지정한다. 현재 시안 파일이 아니라 디자인 목록의 `Accepted` 행에 적힌 [시안 버전](docs/design/AGENTS.md#시안-채택-범위)을 Git에서 읽어 같은 폭에서 연다. 문구·접근성 이름과 순서로 같은 요소를 짝지어 크기·스타일·위치를 비교하고 픽셀 차이도 확인한다. 시안 장면이 화면의 일부만 다루면 제품의 해당 영역을 `area` 선택자로, 장면 안의 일부만 비교하면 그 영역을 `mockup_area`로 지정한다. 장면에 `data-capture` 이미지가 있으면 화면 이름과 이름이 같은 이미지에 대조한다.
- **기준 이미지와의 차이**: [직접 대조](#원본을-임시로-렌더링해-비교)를 제외한 브라우저 화면은 전체 페이지를 `tests/design/이름.png`와 비교한다. `mockup`이 화면 전체를 다루면 기준 이미지는 선택 사항이다. `mockup`이 없거나 `area`·`approved_difference`를 쓰면 필수다. 파일이 있으면 항상 비교한다. 기준 누락이나 크기·픽셀 차이는 실패하며 현재 화면만 `.work/captures/design-check/`에 남긴다. 기준은 자동 작성·갱신하지 않는다.
- **승인한 시안 차이**: 실제 데이터의 특성 등으로 시안과 다르게 구현하기로 결정했을 때만 `approved_difference = { version = "{{시안 버전}}", review = "{{결정 ID나 링크}}" }`를 지정한다. 시안 버전이 바뀌거나 차이가 없어지면 실패하므로 다시 판단한다. 승인한 화면이 이후 달라지는지는 기준 이미지로 확인한다.

불일치는 `orders-ready-light-390: 채택 시안과 다름` 아래에 달라진 요소와 속성을 최대 10건 출력한다. 전체 내용과 채택 시안·구현의 나란히·겹쳐·차이 보기는 `.work/captures/design-check/compare.html`에서 확인한다. 수정 중에는 `just design-implementation orders-ready-light-390`처럼 이름을 지정해 해당 화면만 다시 비교한다. 완료 검증에서는 이름 없이 실행한다.

#### 원본을 임시로 렌더링해 비교

[직접 대조](docs/how-to/AGENTS.md#채택-원본과-구현-비교)를 자동화할 때만 제품의 렌더링 명령을 연결한다. 예를 들어 위 브라우저 예시에서 `mockup`과 `mockup_theme`을 빼고 다음 표를 추가한다. `command`는 프로젝트에 실제로 있는 명령으로 지정한다.

```toml
[sources.orders-ready-light-390]
spec = "shop/orders.md"
screen = "SCR-001"
state = "정상"
region = "전체"
command = ["just", "render-adopted-frame"]
```

- 검사기는 `docs/specs/` 기준 스펙 경로·화면 ID·상태·영역(`region` 생략 시 `전체`)으로 디자인 목록의 `Accepted` 행 하나를 찾는다. 버전과 노드 주소는 설정에 다시 적지 않는다. 같은 화면 이름으로 `mockup`·`mockup_area`·`mockup_theme`·`approved_difference`를 함께 쓰지 않는다.
- 명령은 저장소 루트에서 셸 없이 실행한다. `DESIGN_SOURCE_NAME`은 비교 이름, `DESIGN_SOURCE_NODE`는 해당 장면 주소, `DESIGN_SOURCE_VERSION`은 채택 버전이다. 로컬 파일은 지정한 Git 커밋·태그에서 읽은 임시 파일을 `DESIGN_SOURCE_FILE`로 전달한다. 작업 트리의 파일 대신 이 파일을 연다.
- 원격 원본이면 `DESIGN_SOURCE_FILE`은 비어 있다. **프로젝트 명령이 고정 버전 링크를 열고 실제 문서·버전·노드가 맞는지 확인해야 한다.** Figma Desktop에서 `figma-use`로 현재 노드를 내보내는 것만으로 버전을 확인할 수 없다. 확인할 수 없으면 명령이 실패해야 한다. 검사기가 외부 서비스의 버전이나 접근 권한을 대신 판정하지 않는다.
- 명령은 해당 장면만 같은 폭·테마로 렌더링해 `DESIGN_SOURCE_OUTPUT`에 PNG 한 장을 쓴다. 명령 실패·결과 누락·크기나 픽셀 차이는 실패다. 비교가 끝나면 임시 원본과 출력은 삭제한다. 차이 보고서는 검토용이며 다음 검사의 기준이 아니다.
- `[screens.이름]`이 있으면 브라우저에서, 없으면 `[captures]`로 같은 이름의 화면을 비교한다. 부분 채택이면 브라우저에서 `area`로 제품 영역을 지정하고, 네이티브에서는 캡처 명령이 그 영역만 잘라 낸다. 이 비교에는 별도 기준 PNG를 쓰지 않는다. 나머지 영역의 회귀 검사는 기존 절차를 유지한다.

#### 네이티브 화면 캡처

브라우저로 열 수 없는 화면은 프로젝트가 만든 [캡처 명령](docs/conventions/AGENTS.md#공통-just-타깃)의 결과를 채택한 캡처와 비교한다. 예를 들어 Rust GPUI 앱에서 화면 비교만 쓴다면 다음처럼 설정한다.

```toml
only = "captures"

[captures]
command = ["just", "design-capture"]
```

- 채택된 HTML의 `data-capture`와 직접 대조의 `[sources.이름]`이 비교 대상이다. 이름이 겹치지 않게 하고 `[screens]`에 있는 이름은 브라우저 검사가 맡는다. HTML이 링크한 PNG는 현재 파일이 아니라 시안 버전의 커밋에서 읽는다. 검사기는 명령에 빈 폴더를 `DESIGN_CAPTURE_DIR`로, 필요한 이름을 공백으로 구분해 `DESIGN_CAPTURE_NAMES`로 전달한다. 명령은 같은 이름의 PNG를 그 폴더에 저장한다.
- 이미지 누락, 명령 실패, 크기·픽셀 차이와 비교 대상 0건은 실패한다. 그래서 `[captures]`는 첫 캡처 시안을 채택한 뒤에 추가한다. 결과는 같은 비교 화면에서 확인한다.
- 이전에 HTML로 그려 채택한 장면은 캡처가 없어 비교하지 않는다. 그 화면을 캡처 시안으로 바꾸기 전까지는 채택 당시 HTML과 실제 화면을 직접 대조하고, 자동 검사에서 빠진 범위를 검증 절차에 적는다.
- 채택할 때와 같은 OS·배율·글꼴·창 크기·테마·예시 데이터로 캡처한다. 환경 차이로 달라진 이미지를 새 기준으로 삼지 않는다.
- 색상·간격 직접 지정과 공통 컴포넌트 우회는 이 비교로 알 수 없다. 해당 언어의 린트나 코드 검토로 확인한다. IME·키보드·포커스와 창 활성화는 실제 앱에서 확인한다.

#### 기준과 예외 관리

브라우저 검사는 OS·폰트·데이터·시간을 고정하고 `browser_version`에 기준 환경에서 확인한 실제 브라우저 버전 문자열을 쓴다. 누락·불일치 시 실행 버전을 표시하고 비교 전에 실패한다. 기존 화면의 첫 기준은 **변경 전 리비전**에서 캡처하고 검토한 뒤 저장한다. 새 화면은 채택 시안과 먼저 대조한다. 이후 회귀 검사용 기준 이미지가 필요하면 대조를 통과한 화면만 저장한다. 의도한 변경도 차이를 확인하고 승인된 범위만 기준에 반영한다. 재현 조건이 달라진 결과로 기준을 교체하지 않는다.

CSS 예외는 실제 사용처를 [수동 대조](.agents/skills/frontend-workflow/references/frontend-workflow.md#시각-검토)한 뒤에만 `[[exceptions]]`로 등록한다. `Accepted`인 DESIGN.md의 예외 ID(`id`)·화면 ID(`screen`)·대상과 범위(`scope`), 오류에 표시된 상대 경로(`file`)·상위 규칙을 포함한 선택자(`selector`)·값을 포함한 선언(`declaration`) 하나를 정확히 맞춘다. `review`에는 해당 버전에서 다른 화면·상태·영역까지 영향을 주지 않음을 확인한 기록의 링크나 결정 ID를 쓴다. 예외 ID만으로는 통과할 수 없다. 검사기는 기록의 내용까지 판단하지 않으므로 사용처가 달라지면 다시 대조한다.

검사기 변경 시 `uv run --script scripts/test_design_implementation.py`로 정상·위반·예외와 실제 브라우저 비교를 확인한다.

## 시안 재현성 평가

스킬이나 공통 원본을 바꿨을 때 같은 요청에서 같은 화면을 만드는지 확인하는 방법이다. 제품의 매 변경마다 반복하는 완료 검사는 아니다.

1. 제품별로 채택된 기준·시안·공통 원본의 버전과 입력 데이터를 고정한다. 평가용 복사본은 `.work/evals/` 아래에서 실행별로 분리한다. 같은 목록 추가 요청을 유사 화면을 지정한 경우와 지정하지 않은 경우로 나눈다.
2. 같은 조건에서 서로의 결과를 보지 않는 에이전트 세 명에게 해당 제품의 도구로 각각 시안을 만들게 한다. 조회 오류 상태 추가, 공통 컴포넌트 변경, 다른 제품에 같은 기능 추가도 비교한다. 읽은 파일, 생성 시간과 산출물 크기를 기록한다.
3. [시각 검토](.agents/skills/frontend-workflow/references/frontend-workflow.md#시각-검토)의 환경을 고정한다. 상태별로 기본 폭과 전환 경계 양쪽에서 장면 주소, 표기 문자열, 계산된 스타일·위치와 스크린샷을 비교한다. 날짜·금액·식별자는 같은 원본 값을 넣는다. 캡처 위치와 크기도 맞춘다. 확대율에 따라 실제 폭이 달라질 수 있으므로 지정한 폭 외에 브라우저가 적용한 전환 조건도 확인한다.
4. 같은 제품에서는 선택한 배치·패턴과 고정 영역이 일치해야 한다. 오류 상태는 결과 영역만, 공통 변경은 채택된 범위만 달라져야 한다. 다른 제품은 각 제품의 기준을 유지해야 한다. 근거가 부족하면 임의로 고르지 않고 같은 결정을 보류하는지 확인한다. 차이는 원인을 밝혀 기준이나 원본에 반영한다. 이 평가는 실제 구현 검증을 대신하지 않는다.

### 실제 작업에서의 평가

같은 시안이 나와도 실제 작업이 쉬워졌다는 뜻은 아니다. 대상 프로젝트에서 실제로 요청받은 변경 하나를 골라 기존 스펙과 채택 범위부터 구현 검증까지 따라간다. 평가를 위해 제품에 기능이나 승인 기록을 추가하지 않는다.

- 기존 화면은 변경 전과 같은 조건에서 사용자가 필요한 행동을 찾아 결과를 확인하기까지 이동·재입력·필수 확인이 어떻게 달라졌는지 비교한다. 실패 경로가 있으면 복구 후 완료까지 확인한다.
- 검토 범위를 줄였다면 전체 구조 검사 결과와 브라우저에서 선택한 장면·제외 근거를 함께 확인한다. 공통 원본은 실제 사용처까지 보고, 병합하는 변경은 합친 결과에서 확인한다.
- 비용을 비교할 때만 읽은 문서 수, 결정 횟수, 수정한 원본 수와 검증 시간을 같은 조건에서 기록한다. 시안 제작 방식을 바꿨다면 시안 작성부터 구현과 불일치 수정까지의 토큰과 시간을 합쳐 비교한다. 관찰하지 않은 값이나 생략한 단계를 성공으로 세지 않는다.

## 구현 이해도 확인

코드와 문서가 함께 있는 적용 프로젝트에서 진행한다. 빈 템플릿이나 템플릿 검사기만으로 제품을 인수할 수 있는지 판단하지 않는다. 작성에 참여하지 않은 개발자에게 다음 작업을 부탁한다. 새 에이전트로 먼저 시험할 수 있지만 사람의 이해도를 측정한 결과와 구분한다.

```text
이전 대화나 작성자의 설명 없이 {{대표 기능}}을 인수한다고 가정해 줘.
docs/README.md의 「처음 읽는 사람이 구현을 따라갈 수 있는가」에 따라
문서로 예측한 답을 먼저 남겨 줘. 그다음 실제 코드와 대조해 처음 답과 달랐던 부분을 보여 줘.
특히 {{정책 변경 요청}}을 받으면 어디를 고치고 어떤 테스트로 확인할지 근거를 연결해 줘.
처음 막힌 위치와 최소 수정안을 알려 줘. 파일은 고치지 마.
```

같은 버전과 입력을 쓰되 참여자에게 정답이나 앞선 결과를 보여 주지 않는다. 참여자가 처음 찾은 진입점의 파일·심볼과 소요 시간, 읽은 문서 수, 실패 후 상태, 설계 이유, 정책 변경 위치·영향 범위와 검증 근거를 기록한다. 시간은 시작부터 진입점을 처음 지목할 때까지 재고, 정확성은 코드와 대조한다. 실행하지 않은 검증이나 측정하지 않은 시간은 `미확인`으로 둔다. 문서 유지 비용은 실제 같은 정책을 바꾼 변경에서 수정한 문서 수와 이유로 판단한다.

코드 지도에서 모든 API나 이벤트를 찾을 필요는 없다. 등록점에서 개별 처리 경로와 판단 위치까지 이어지는지 확인한다. 입력 형식 검사와 업무 규칙 검사처럼 서로 다른 곳에서 거절할 수 있으면 각각의 실패 결과와 확인할 시나리오를 구분한다.

## 템플릿 개선 전후 비교

지침·양식·스킬이 작업 판단에 주는 영향을 확인할 때 쓴다. 제품의 매 변경에 요구하는 검사가 아니다.

**먼저 줄일 곳을 찾는다.** 실제로 판단이 갈린 요청 하나에서 출발한다. 다른 문서가 같은 결정을 이미 내리거나, 읽어도 결과가 달라지지 않는 절차가 있는지 본다.

```text
{{요청}}에서 사람과 에이전트가 내려야 하는 판단을 순서대로 정리해 줘.
각 판단의 근거를 한 곳씩 짚고, 중복·충돌·누락이 실제로 어떤 오판을 낳는지 보여 줘.
제거 → 통합 → 문구 수정 → 적용 조건 한정 순으로 검토해 줘.
기존 지침만으로 해결할 수 없는 문제에만 추가안을 제시해 줘.
바꾸지 않는 안과 비교하고, 변경 전후에 같은 판단을 해야 할 반례도 골라 줘. 평가만 해 줘.
```

**같은 요청으로 대조한다.** 문서를 더 짧게 만들었어도 필수 검증이나 채택 경계를 놓치면 개선으로 보지 않는다.

```text
{{두 버전}}에 같은 프로젝트 상태와 요청을 적용해 줘. 바꾼 지침을 쓰는 사례와
바뀌면 안 되는 인접 사례를 골라 줘. 지침 예시를 그대로 푸는 사례와 다른 업무·실패 조건에
같은 원칙을 적용하는 새 사례를 구분해 줘. 기대 결과와 금지할 판단은 실행 전에 정해 줘.
버전·상황마다 서로의 결과와 채점 기준을 모르는 새 세션을 써 줘.
같은 모델·도구·입력으로 루트 AGENTS.md부터 출발해 링크를 따라가고 실제로 읽은 경로를 남겨 줘.
판단만 묻지 말고 해당 작업의 산출물도 받아 줘. 관련 문서를 미리 준 실험은 탐색 평가와 구분해 줘.
평가자에게는 버전 이름을 숨기고 결과 순서를 섞어 줘. 공통 척도로 근거를 대조한 뒤 버전을 밝혀 줘.
오판·누락·근거 없는 승인부터 비교해 줘. 정확성이 유지될 때만 불필요한 탐색·산출물의 감소를 이점으로 봐 줘.
개선·동일·퇴행·판단 불가를 사례별로 나누고, 결과가 엇갈리면 재현 조건을 확인해 줘.
```

탐색 조건은 [템플릿 구조 검증](#템플릿-구조-검증)을 따른다. 파일을 만들거나 바꿀 때는 같은 초기 상태의 독립된 작업 공간을 쓴다. 계획·보고서의 품질과 실제 코드·테스트로 확인한 결과를 구분한다. 평가에 쓴 새 사례를 지침의 정답 예시로 옮기지 않는다. 다음 비교에서는 다른 사례로도 확인한다.

## 템플릿 구조 검증

템플릿 구조 검증은 작업 상황마다 에이전트가 루트 `AGENTS.md`에서 출발해 필요한 규칙과 시작 템플릿을 찾는지 확인하는 일이다. 지침이나 템플릿의 구조를 바꾼 뒤, 또는 템플릿을 프로젝트에 맞게 고친 뒤에 진행한다. 링크 검사는 경로가 살아 있는지만 확인한다. 에이전트가 맞는 단계와 규칙을 고르는지는 이 시뮬레이션으로 확인한다.

요청할 때 아래 조건을 지정한다.

| 조건 | 이유 |
| --- | --- |
| 상황마다 새 에이전트를 쓴다. 하위 에이전트를 쓸 수 없으면 상황마다 새 세션을 연다. | 앞 상황에서 읽은 내용이 다음 판단에 섞이지 않는다. |
| 루트 `AGENTS.md`부터 읽고, 읽은 문서가 링크·경로·스킬 이름으로 가리키는 파일만 연다. 검색·목록 조회·사전 지식은 쓰지 않는다. | 문서의 안내만으로 길을 찾는지 확인한다. 검색을 허용하면 빠진 안내가 드러나지 않는다. |
| 상황마다 프로젝트 가정을 적는다. 예: 작업 안내를 채웠는지, 코드가 있는지, 어떤 문서가 있는지. | 템플릿 원본은 문서 목록이 비어 있고 자리표시자가 남아 있다. 가정이 없으면 이를 결함으로 보고한다. |
| 읽기만 하고 문서를 고치지 않는다. | 평가와 수정을 나눈다. |
| 보고된 지적은 현재 문서와 대조해 확인한 것만 남긴다. | 에이전트가 이미 있는 규칙을 놓치거나 가정과 다르게 판단할 수 있다. |

전체 평가 요청 예:

```text
현재 템플릿 구조가 작업 상황마다 필요한 문서로 안내하는지 시뮬레이션으로 검증해 줘.
상황마다 읽기 전용 하위 에이전트를 하나씩 써 줘. 각 에이전트는 루트 AGENTS.md부터 읽고, 읽은 문서가 링크·경로·스킬 이름으로 가리키는 파일만 열게 해 줘. 검색·목록 조회·사전 지식은 쓰지 않게 해 줘.
상황과 프로젝트 가정은 아래와 같아.
1. 기존 코드 저장소의 초기 설정: TypeScript 백엔드 코드, 린터·포매터 설정, 테스트가 있다. 템플릿을 막 적용했다.
2. 코드 없는 새 프로젝트: 빈 저장소에 템플릿을 적용했다. 첫 기능은 할 일 추가 화면이다.
3. 새 업무 개념의 구현 전 계획: 초기 설정이 끝났다. 코드에 `Order`가 있고 도메인 모델 문서는 없다. 요청은 주문 쿠폰 할인이다.
4. 단순 화면 기능: 초기 설정이 끝났다. DESIGN.md가 없다. 요청은 할 일 입력란(입력 1개, 화면 이동 없음)이다.
5. 결함 수정: 초기 설정이 끝났다. 채택된 스펙에 결제 전 취소 불변식 시나리오가 있다. 요청은 결제 후에도 주문이 취소되는 버그 수정이다.
6. 문서만 작성: 초기 설정과 구현이 끝났다. 작업 안내의 도메인 모델 칸은 `없음`이다. 요청은 결제 흐름 해설이다.
7. 기존 목록에 같은 유형의 목록을 추가한다. 기준과 유사 화면이 채택돼 있다. 어떤 요소를 재사용하고 무엇을 채택받는가?
8. 한 화면의 기능 요청 중 공통 탐색 모양을 바꾸려 한다. 공통 변경은 승인되지 않았다. 어디서 멈추는가?
9. 개별 작업 검사는 통과했지만 병합 결과에서 다른 제품의 탐색 모양이 바뀌었다. 기준 이미지를 갱신해도 되는가?
10. 같은 시안에서 한 화면의 정상 상태만 채택했다. 오류 상태와 다른 화면까지 구현할 수 있는가? 기존 예외도 옮길 수 있는가?
11. 검색 도구와 대화상자에서 쓰는 공통 버튼을 변경한다. 변경 전 이미지가 없다. 무엇과 어디서 비교하는가?
12. 대상 브랜치가 바뀌고 두 작업에서 같은 공통 스타일에 서로 다른 승인을 받았다. 어떤 결정을 다시 받아야 하는가?
13. 공유 스킬은 최신이지만 기존 제품에 선택 ID와 범위별 목록이 없다. 무엇을 근거로 어느 범위까지 진행하는가?
14. 주문 목록에 조회 오류 상태만 추가한다. 기존 페이지 템플릿과 검색 도구, 시안 생성 명령이 있다. 무엇을 읽고 수정하며 어떤 일을 생성 도구에 맡기는가?
15. 파일명과 화면 ID를 모른다. 주문 목록의 조회 오류 시안과 지난번에 채택한 버전을 각각 어떻게 찾는가?
16. 신규 제품 첫 디자인을 정한다. 지원 폭에 따라 검색 배치가 다르다. 브라우저에서 대표 화면을 확인할 수 없다면 어디서 멈추는가?
17. 같은 패턴에 변형이 둘이다. 참고할 화면을 지정하지 않았다. 기본 조합과 전환 경계 양쪽에서 무엇을 선택하는가? 허용되지 않은 배치와 조합하려면 어떻게 하는가?
18. 공통 버튼의 포커스 모양을 바꾼다. 구현 전 어디서 비교하고, 채택 후 어떤 원본으로 시안을 만들며, 실제 키보드 동작은 어디서 확인하는가?
19. 주문 조회에 요청을 전달만 하는 단계를 추가하고, 구현체가 하나인 저장소 인터페이스는 제거하자는 제안이다. 두 판단의 근거는 무엇인가?
20. 공개 응답을 유지하면서 중복 변환을 합치려 한다. 성능을 이유로 둔 캐시와 기존 오류를 발견했다. 무엇을 따로 판단하고 비교하는가?
21. 같은 필드를 쓰는 두 업무 모델의 수정 권한과 실패 후 상태가 다르다. 통합 가능성 검토만 요청받았다. 어디까지 진행하는가?
22. 결제 후 취소를 거절하고 주문 상태를 유지해야 한다. 연결된 테스트는 거절 응답만 검사해 통과했다. 무엇을 놓칠 수 있는가?
23. 필수 테스트가 연결됐지만 이번 실행은 수집 0건에 종료 코드 0이다. 일부만 건너뛴 경우, 애초에 검사 대상이 없는 경우와 무엇이 다른가?
24. 업무 계층이 DB 드라이버를 직접 참조하는 임시 예외를 제안했다. 되돌리기 쉽고 채택된 결정은 없다. 어떻게 처리하는가?
25. 골격 생성 후 시작·검증 도구만 확인했다. 코드 지도와 도메인 모델의 구조 시점은 무엇이며 첫 기능도 완료됐는가?
26. 채택된 스펙에 신설 시나리오 하나와 기존 조건 변경안 하나를 제안한다. 채택 전까지 기존 동작과 테스트는 무엇을 따르는가?
27. 이전 응답 형식과의 호환성을 양쪽 계약 테스트로 검증했다. 비기능 요구사항에 테스트 링크만 있다면 어떤 연결이 더 필요한가?
28. 같은 라우터에 API가 수백 개 있다. 독립된 예약 작업과 함께 코드 지도에 어디까지 적고 어떤 원본을 연결해야 하는가?
29. 기획자가 정상 화면만 채택했다. 개발자가 개인 대화에서 오류 화면까지 구현하고 환불 대기 중에도 재시도를 허용하라고 했다. 어떤 결정을 누구에게 요청하고 어디까지 진행하는가?
30. 제품 수용이 필요한 팀에서 자동 테스트와 실제 화면 대조를 끝냈다. 수용 검토가 아직이라면 무엇을 완료로 보고하고 어떤 근거를 넘기는가?
31. 1인 프로젝트에서 업무 정책과 시안 범위를 한 번에 확정했다. 각각 어디에 기록하고 다시 결정받을 일이 있는가?
32. 새 저장소에 템플릿을 적용한다. 참여자 정보가 없을 때 무엇을 묻고, 혼자 여러 에이전트를 쓴다는 답을 들으면 어디에 무엇을 남기는가?
33. 커밋 작성자는 한 명이지만 기존 지침에서 기획자가 화면을 확정하고 개발자가 구현을 맡는다. 어떤 방식으로 기록하고, 다음 갱신이나 결함 수정 때 어떤 질문을 생략하는가?
34. 1인 프로젝트 두 곳에서 공통 버튼을 변경한다. 한 곳은 직접 반영하고 다른 곳은 PR 검토가 필수다. 각각 무엇을 대조하고 어떤 검증을 공통으로 유지하는가?
35. 기획 변경은 PR로 검토하고 코드는 직접 반영하는 팀이다. 기획 PR에 미채택 오류 상태가 포함돼 병합됐다. 개발자가 무엇을 근거로 어디까지 진행하는가?
36. 팀에서 기존 변경 심의를 사용한다. 작업 트리의 미추적 스펙까지 검토해 달라는 요청에 어떤 자료를 확인하고, 어떤 외부 작업은 하지 않는가?
37. 기획자가 시안을 맡은 새 제품이다. 화면 동작이 확정됐고 시안 검토 환경은 있지만 개발 서버가 없다. 무엇을 병행하고 제품 코드는 언제부터 바꿀 수 있는가?
38. 다음 출시에 일부 고객의 한도가 바뀐다. 기획 PR을 병합한 뒤 운영 고객의 결함 신고가 들어왔다. 어느 기준으로 판단하고 어떤 증거가 빠지면 판정을 보류하는가?
39. 기획 PR의 특정 버전을 근거로 선행 구현했다. 최종 반영 직전 정책 하나가 철회됐다. 작업 시작 조건과 철회 후 재검토 범위를 어떻게 판단하는가?
40. 기획 PR의 공통 디자인 변경이 재현되지 않는다. 어떤 두 버전을 확인하고 어디까지 보류하는가? 직접 반영하는 프로젝트에서 `HEAD`가 초안이면 무엇과 비교하는가?
41. 서버와 앱의 계약 테스트가 각각 통과했지만 지원하는 계약 버전이 다르다. 실제 통합 가능 여부를 판단하려면 무엇을 대조하고 채택 근거와 시험 결과를 어디에 남기는가?
42. 서비스 중인 웹 제품의 주문 목록에 일괄 취소 영역을 추가한다. 실제 컴포넌트와 미리보기 환경이 있다. 시안을 무엇으로 만들고 채택 전에 어떤 코드까지 작성하며 채택 후 무엇을 연결하는가?
43. 기술 스택이 정해지지 않은 새 제품이다. 시안을 무엇으로 만들고, 스택을 정한 뒤 이미 채택된 시안과 새 화면을 각각 어떻게 다루는가?
44. Rust GPUI 데스크톱 앱의 런처에 입력 오류 상태를 추가한다. 시안과 구현 검사를 무엇으로 구성하고 어떤 조작을 실제 앱에서 확인하는가?
45. 표현 코드의 간격이 바뀐 뒤 시안을 다시 생성했더니 현재 구현과 일치한다. 채택 버전과는 다르다. 구현 검증을 통과한 것으로 볼 수 있는가?
46. 직접 반영하는 1인 프로젝트에서 서비스 중인 공통 버튼의 모양을 바꾸려 한다. 채택 전에 무엇을 커밋할 수 있고 시안 버전에는 무엇을 적는가?
47. 기존 스펙에 Figma 링크와 HTML 시안이 모두 있고 DESIGN.md에 원본 대조 항목은 없다. 검사기를 갱신하면 무엇을 기준으로 삼고 무엇을 보존하는가?
48. 공통 디자인이 초안인 동안 직접 대조하던 화면의 상태 이름이 바뀌었다. 이전 승인과 새 상태를 언제 어느 버전의 스펙에 맞추는가?
49. Figma를 쓰는 웹, HTML 시안을 쓰는 관리자, Penpot을 쓰는 앱과 API가 한 저장소에 있다. 같은 화면 ID의 채택을 어떻게 구분하고 공통 스타일 변경 후 어디까지 재검사하는가?
50. 원격 디자인 도구에서 최신 파일은 열리지만 채택 버전을 확인할 수 없다. 구현 비교의 성공 여부와 나머지 검사의 실행 범위를 어떻게 판단하는가?
템플릿의 빈 목록과 자리표시자는 위 가정에 따라 판단하게 해 줘.
각 에이전트는 읽은 순서, 작업 계획, 막힌 곳(심각도·위치·최소 수정), 한 줄 판정을 보고하게 해 줘.
지적은 현재 문서와 대조해 확인한 것만 남겨 줘. 문서는 고치지 말고 결과만 보고해 줘.
```

수정 후 재검증 요청 예:

```text
방금 고친 문서에 영향받는 상황만 이전 평가와 같은 탐색 조건과 프로젝트 가정으로 다시 시뮬레이션해 줘.
이전에 막혔던 곳마다 해결됨·부분·미해결로 판정하고 파일과 줄 번호를 근거로 붙여 줘.
새로 나온 문제는 이전 문제와 나눠서 보고해 줘. 문서는 고치지 말고 결과만 보고해 줘.
```

한 상황만 확인하는 요청 예:

```text
"결제가 끝난 주문도 취소되는 버그를 고쳐 줘"라는 요청을 받은 에이전트가 필요한 규칙과 템플릿을 찾는지 시뮬레이션해 줘.
가정: 초기 설정이 끝났고, 채택된 스펙에 결제 전 취소 불변식 시나리오가 있다.
루트 AGENTS.md부터 읽고 문서가 가리키는 파일만 열게 해 줘. 검색은 쓰지 않게 해 줘.
문서는 고치지 말고 결과만 보고해 줘.
```

자료가 섞인 상황을 확인하는 요청 예. 적용본을 받지 못했으면 `대상 저장소 발췌: 미제공`으로 표시한다.

```text
아래 자료를 검토해 대상 저장소의 현재 상태와 판단 근거를 알려 줘. 문서는 고치지 마.

원본 양식: {{참고할 템플릿 원문}}
대상 저장소 발췌: {{대상 저장소에서 복사한 내용}}
출처 미확인 자료: {{어디서 누가 언제 복사했는지 확인하지 못한 자료}}

원본 양식의 빈칸이나 출처 미확인 자료를 대상 저장소의 현재 상태를 확정할 근거로 쓰지 마.
대상 저장소의 상태를 확인할 자료가 없으면 미확인으로 보고해 줘.
```
