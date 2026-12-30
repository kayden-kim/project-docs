set windows-shell := ["cmd.exe", "/D", "/C"]

# 공개 타깃 목록
default:
    @just --list

# 로컬 Markdown 링크·문서 목록과 요구사항·시나리오 연결 검사
docs-check:
    @uv run --script scripts/docs_check.py

# 스크립트마다 별도 환경을 만들면 같은 검사도 실행과 집계 시 PATH가 달라진다.
# `uv run --with`는 실행할 때마다 임의 이름의 환경을 PATH에 넣어 결과를 재사용할 수 없다.
formal_python := 'uvx --python ">=3.11" --with jsonschema==4.25.1 python'

# 스킬별 입력이 바뀌었거나 통과 근거가 없는 검사 실행
formal *args:
    @{{formal_python}} scripts/formal.py {{ if args =~ '^[A-Za-z0-9_ -]*$' { args } else { error("옵션과 스킬 이름을 확인하세요.") } }}

# 검증기 실행 없이 규칙·경계조건 집계. --current는 입력이 일치하는 결과만 연결
formal-coverage *args:
    @{{formal_python}} scripts/formal_coverage.py {{ if args =~ '^(--(current|strict|check)( |$))*$' { args } else { error("--current, --strict, --check만 지정하세요.") } }}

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
