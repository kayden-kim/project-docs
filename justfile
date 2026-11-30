set windows-shell := ["cmd.exe", "/D", "/C"]

# 공개 타깃 목록
default:
    @just --list

# 로컬 Markdown 링크와 문서 목록 검사
docs-check:
    @uv run --script scripts/docs_check.py
