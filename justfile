set windows-shell := ["cmd.exe", "/D", "/C"]

# 공개 타깃 목록
default:
    @just --list

# 로컬 Markdown 링크·문서 목록과 요구사항·시나리오 연결 검사
docs-check:
    @uv run --script scripts/docs_check.py

# 채택 상태를 유지하며 변경안을 임시 폴더에만 생성
design-preview:
    @uv run --script scripts/design_catalog.py --preview

# 변경안을 다시 생성하고 채택본과 나란히 비교
design-compare:
    @uv run --script scripts/design_catalog.py --compare

# 스펙에 원본을 연결한 화면별 HTML 시안 생성
design-mockups:
    @uv run --script scripts/design_catalog.py --mockups

# DESIGN.md와 표현 원본에서 구현 전 시각 카탈로그 생성
design-catalog:
    @uv run --script scripts/design_catalog.py

# 템플릿에서만 사용하는 가상 제품 예시
design-catalog-example:
    @uv run --script scripts/design_catalog.py --example

# 디자인 선택, 시안 채택 범위와 시각 카탈로그 대조
design-check: docs-check _design-docs _design-catalog

_design-docs:
    @uv run --script scripts/design_check.py

_design-catalog:
    @uv run --script scripts/design_catalog.py --check
