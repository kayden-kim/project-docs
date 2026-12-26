set windows-shell := ["cmd.exe", "/D", "/C"]

# 공개 타깃 목록
default:
    @just --list

# 로컬 Markdown 링크·문서 목록과 요구사항·시나리오 연결 검사
docs-check:
    @uv run --script scripts/docs_check.py

# 검토한 형식 검증 규칙·경계조건 집계 (검증기 실행·이전 결과 자동 반영 안 함)
formal-coverage:
    @uv run --script scripts/formal_coverage.py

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
