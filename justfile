set windows-shell := ["cmd.exe", "/D", "/C"]

# 공개 타깃 목록
default:
    @just --list

# 로컬 Markdown 링크와 문서 목록 검사
docs-check:
    @uv run --script scripts/docs_check.py

# 디자인 선택과 시안·스펙·채택 범위 검사
design-check: docs-check _design-docs

_design-docs:
    @uv run --script scripts/design_check.py
