set windows-shell := ["cmd.exe", "/D", "/C"]

# 공개 타깃 목록
default:
    @just --list

# 로컬 Markdown 링크와 문서 목록 검사
docs-check:
    @uv run --script scripts/docs_check.py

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
