set windows-shell := ["cmd.exe", "/D", "/C"]

# 공개 타깃 목록
default:
    @just --list

# 로컬 Markdown 링크·문서 목록과 요구사항·시나리오 연결 검사
docs-check:
    @uv run --script scripts/docs_check.py

# 스크립트마다 별도 환경을 만들면 같은 검사도 실행과 집계 시 PATH가 달라진다.
# `uv run --with`는 실행할 때마다 임의 이름의 환경을 PATH에 넣어 결과를 재사용할 수 없다.
formal_python := 'uvx --python ">=3.11" --with jsonschema==4.25.1 --with markdown-it-py==4.0.0 --with mdurl==0.1.2 python'
# 규칙 목록을 채택한 프로젝트는 '--require-inventory'로 고정한다.
formal_inventory := ''
# 이전 기준과 이번 결과를 생성할 프로젝트 타깃을 고정한다. 현재 목록에서 추론하지 않는다.
formal_evidence := ''

# 제품에 설치한 공통 도구와 잠금 파일 대조. --commit으로 별도 채택 버전을 지정할 수 있다.
formal-kit-check *args:
    @uv run --script scripts/formal_kit.py check {{ if args =~ '^[[:alnum:]_./ -]*$' { args } else { error("프로젝트 경로와 버전 옵션을 확인하세요.") } }}

# 규칙·시나리오·검사·입력 변경의 검토 범위 조회. 실행 근거를 만들지 않는다.
formal-impact *args:
    @{{formal_python}} scripts/formal_impact.py {{ if args =~ '^(--(json|(rule|scenario|check|path|baseline|since) [\p{L}\p{N}_./:-]+)( |$))*$' { args } else { error("조회 옵션과 식별자·경로를 확인하세요.") } }}

# 실행 명세 생성·대조. --observe 또는 --observe-partial을 지정할 때만 검사 명령을 실행한다.
formal-manifest *args:
    @{{formal_python}} scripts/formal_manifest.py {{formal_inventory}} {{ if args =~ '^[A-Za-z0-9_./= -]*$' { args } else { error("경로와 옵션을 확인하세요. 복잡한 인수는 --commands 파일을 쓰세요.") } }}

# 마지막 코드 대조 이후 검토 후보 조회. 변경 후보가 있으면 1, 확인 불가면 2.
formal-sync *args:
    @uv run --script scripts/formal_sync.py {{ if args =~ '^(--(json|subsystem [A-Za-z0-9][A-Za-z0-9_-]*|skill verify-[A-Za-z0-9_-]+)( |$))*$' { args } else { error("대조 옵션과 서브시스템 이름을 확인하세요.") } }}

# 설계: 변경된 모델과 증명 실행 (--plan, --fresh, --subsystem 이름)
formal *args:
    @{{formal_python}} scripts/formal.py {{formal_inventory}} {{ if args =~ '^[A-Za-z0-9_./ -]*$' { args } else { error("설계 검증 옵션과 서브시스템 이름을 확인하세요.") } }} --scope formal

# 개발 전용: 제품의 테스트 러너를 직접 호출한다. 완료 근거는 만들지 않는다.
properties-dev:
    @echo properties-dev: development only - no completion evidence
    @python -B -m unittest discover -s tests/properties -v

# 구현: 실제 제품 코드의 속성 테스트를 언어별 도구로 실행
properties *args:
    @{{formal_python}} scripts/formal.py {{formal_inventory}} {{ if args =~ '^(--(plan|changed|require-inventory|jobs [0-9]+|serial [A-Za-z0-9_./-]+|subsystem [A-Za-z0-9][A-Za-z0-9_-]*)( |$))*$' { args } else { error("속성 테스트 옵션과 서브시스템 이름을 확인하세요.") } }} --scope properties

# 구현: 더 많은 입력이나 긴 동작 시퀀스를 별도 명세로 실행
properties-extended *args:
    @{{formal_python}} scripts/formal.py {{formal_inventory}} {{ if args =~ '^(--(plan|changed|require-inventory|jobs [0-9]+|serial [A-Za-z0-9_./-]+|subsystem [A-Za-z0-9][A-Za-z0-9_-]*)( |$))*$' { args } else { error("속성 테스트 옵션과 서브시스템 이름을 확인하세요.") } }} --scope properties-extended

# 채택 시나리오·검증 규칙·경계조건 집계. 검증기를 실행하지 않는다.
formal-coverage *args:
    @{{formal_python}} scripts/formal_coverage.py {{ if args =~ '^(--(complete|current|strict|check|require-reviewed|(guard|guard-history|results|expected-runs|mutations|scenario-baseline|scenario-results) [[:alnum:]_./-]+)( |$))*$' { args } else { error("집계 옵션과 보고서 경로를 확인하세요.") } }}

# formal_evidence는 명령줄에 펼치지 않고 환경 변수로 넘기며 formal_guard.py만 해석한다.
# 제품 verify에 연결한다. 정상 검사 → 일반 시험·결함 주입 → 완료 판정
formal-verify: (_formal-verify formal_evidence)
_formal-verify $FORMAL_EVIDENCE:
    @{{formal_python}} scripts/formal_verify.py --evidence-env

# 템플릿 자체 검사. 제품 저장소에서는 기존 verify에 필요한 검사만 병합한다.
verify: docs-check properties _verify-native
    @uv run --script scripts/test_formal_workspace.py
    @uv run --script scripts/test_formal_kit.py
    @uv run --script scripts/test_formal_impact.py
    @uv run --script scripts/test_formal_sync.py
    @uv run --script scripts/test_formal_bench.py
    @uv run --script scripts/test_formal_effort.py
    @uv run --script scripts/test_formal_ci.py
    @uv run --script scripts/test_maintenance_readers.py
    @uv run --script scripts/test_maintenance_extended_runners.py
    @uv run --script scripts/test_maintenance_extended_native.py
    @uv run --script scripts/test_maintenance_gates.py
    @uv run --script scripts/test_maintenance_planning.py
    @uv run --script scripts/test_maintenance_runtime.py
    @uv run --script scripts/test_maintenance_ledger.py
    @uv run --script scripts/test_maintenance_conditions.py
    @uv run --script scripts/test_maintenance_policy.py
    @uv run --script scripts/test_maintenance_lifecycle.py
    @uv run --script scripts/test_maintenance_mandate.py
    @uv run --script scripts/test_maintenance_detection.py
    @uv run --script scripts/test_maintenance_first_failure.py
    @uv run --script scripts/test_maintenance_actions.py
    @uv run --script scripts/test_maintenance_operations.py
    @uv run --script scripts/test_maintenance_outcomes.py
    @uv run --script scripts/test_maintenance_scope.py
    @uv run --script scripts/test_maintenance_replay.py
    @uv run --script scripts/test_maintenance_contract.py
    @uv run --script scripts/test_maintenance_portfolio.py
    @uv run --script scripts/test_verification_maintenance.py
    @uv run --script scripts/test_verification_routes.py
    @uv run --script scripts/test_formal_history.py
    @uv run --script scripts/test_formal_manifest.py
    @uv run --script scripts/test_formal_copy.py
    @uv run --script scripts/test_formal_suite.py
    @uv run --script scripts/test_formal.py
    @uv run --script scripts/test_formal_coverage.py
    @uv run --script scripts/test_formal_guard.py
    @uv run --script scripts/test_formal_mutations.py

_verify-native:
    @uv run --script scripts/test_formal_native.py

# 실제 도구 통합 시험은 필수 도구가 없으면 실패한다.
verify-tools: _verify-native
    @uv run --script scripts/test_formal_tools.py
    @uv run --script scripts/test_formal_tlc.py
    @uv run --script scripts/test_formal_proof.py
    @uv run --script scripts/test_formal_recovery.py
    @uv run --script scripts/test_formal_writing.py

# 추가 도구 체인을 사용하는 프로젝트 예제. 기본 제품 검사와 분리한다.
verify-languages:
    @uv run --script scripts/test_formal_typescript.py
    @uv run --script scripts/test_formal_go.py
    @uv run --script scripts/test_formal_jvm.py

# 배포용 단일 실행. 공통 의존성인 어댑터 회귀 시험은 한 번만 실행한다.
verify-release: verify verify-tools verify-languages

# 이전 채택 커밋 또는 대상 브랜치와 현재 디자인 비교
design-compare base:
    @uv run --script scripts/design_catalog.py --compare "{{ if base =~ '^[[:alnum:]_./-]+$' { base } else { error('기준 브랜치 이름 또는 커밋 해시가 필요합니다.') } }}"

# 스펙에 원본을 연결한 화면별 HTML 시안 생성
design-mockups:
    @uv run --script scripts/design_catalog.py --mockups

# DESIGN.md 상태에 맞춰 docs/design/catalog/ 생성
design-catalog:
    @uv run --script scripts/design_catalog.py

# 템플릿에서만 사용하는 가상 제품 예시
design-catalog-example:
    @uv run --script scripts/design_catalog.py --example

# 템플릿의 예시와 Git 비교 화면을 실제 브라우저에서 검사
design-catalog-browser:
    @uv run --script scripts/test_catalog_browser.py

# 디자인 선택·시안·카탈로그 대조 후 설정된 제품 구현 검사
design-check: docs-check _design-docs _design-catalog
    @echo design-check: 디자인 문서 검사 통과
    @{{ if path_exists("design-check.toml") == "true" { "just design-implementation" } else { "echo design-implementation: 제품 구현 검사 미설정 - not configured" } }}

# 실제 화면 CSS, 공통 요소 사용, 채택 시안·기준 이미지 대조 (design-check.toml 필수, 수정 중에는 화면 이름 지정)
design-implementation *screens:
    @uv run --script scripts/design_implementation.py {{ if screens =~ '^[A-Za-z0-9_ -]*$' { screens } else { error('화면 이름은 영문·숫자·밑줄·붙임표로 지정하세요.') } }}

_design-docs:
    @uv run --script scripts/design_check.py

_design-catalog:
    @uv run --script scripts/design_catalog.py --check
