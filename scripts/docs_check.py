# /// script
# requires-python = ">=3.11"
# dependencies = ["markdown-it-py==4.0.0", "mdurl==0.1.2"]
# ///
"""Check repository-local Markdown links and the template's document indexes."""

import os
import re
import subprocess
import sys
from functools import cache
from html.parser import HTMLParser
from pathlib import Path
from unicodedata import category
from urllib.parse import unquote

from markdown_it import MarkdownIt
from markdown_it.tree import SyntaxTreeNode


MARKDOWN = MarkdownIt().enable(["table", "strikethrough"])
DOC_TYPES = ("architectures", "contracts", "conventions", "decisions", "design",
             "explainers", "how-to", "incidents", "requirements", "specs")
INDEX_HEADERS = {"문서", "ADR", "계약"}
SUPPORT_FILES = {"agents.md", "readme.md"}
EXTERNAL = re.compile(r"^(?:[a-z][a-z0-9+.-]*:|//)", re.I)


class CustomAnchors(HTMLParser):
    def __init__(self):
        super().__init__()
        self.names = set()

    def handle_starttag(self, tag, attrs):
        for key, value in attrs:
            if value and (key == "id" or (tag == "a" and key == "name")):
                self.names.add(value)


@cache
def parse(path):
    return MARKDOWN.parse(path.read_text(encoding="utf-8-sig"))


@cache
def anchors(path):
    headings, next_suffix = set(), {}
    custom = CustomAnchors()
    tokens = parse(path)
    for index, token in enumerate(tokens):
        if token.type == "heading_open":
            inline = tokens[index + 1]
            text = "".join(child.content for child in inline.children
                           if child.type in {"text", "code_inline"})
            base = "".join(c for c in text.strip().lower() if c in " -_"
                           or category(c)[0] in "LMN").replace(" ", "-")
            slug = base
            if slug in headings:
                suffix = next_suffix.get(base, 1)
                while f"{base}-{suffix}" in headings:
                    suffix += 1
                slug = f"{base}-{suffix}"
                next_suffix[base] = suffix + 1
            headings.add(slug)
        elif token.type == "html_block":
            custom.feed(token.content)
        elif token.children:
            for child in token.children:
                if child.type == "html_inline":
                    custom.feed(child.content)
    return headings | custom.names


def local_target(root, source, url):
    if EXTERNAL.match(url):
        return None
    raw_path, _, fragment = url.partition("#")
    path = unquote(raw_path.partition("?")[0])
    fragment = unquote(fragment)
    if "{{" in path or "{{" in fragment:
        return None
    base = root if path.startswith("/") else source.parent
    target = (base / path.lstrip("/")).resolve() if path else source
    return target, fragment


def check_links(root, source, error):
    line = 1
    for token in parse(source):
        if token.map:
            line = token.map[0] + 1
        for child in token.children or ():
            url = child.attrGet("href") if child.type == "link_open" else (
                child.attrGet("src") if child.type == "image" else None)
            if url is None or (link := local_target(root, source, url)) is None:
                continue
            target, fragment = link
            if not target.is_relative_to(root) or not target.exists():
                error(source, line, f"로컬 링크 대상을 찾을 수 없습니다: {unquote(url)}")
            elif fragment and target.suffix.lower() == ".md" and target.is_file():
                if fragment not in anchors(target):
                    error(source, line, f"Markdown 앵커를 찾을 수 없습니다: {unquote(url)}")


def is_project_doc(path):
    return path.name.lower() not in SUPPORT_FILES and not path.name.endswith(".template.md")


def index_entries(root, index, error):
    tree = SyntaxTreeNode(parse(index))
    for table in tree.children:
        if table.type != "table":
            continue
        header, *bodies = table.children
        first_heading = header.children[0].children[0].children[0].content.strip()
        if first_heading not in INDEX_HEADERS:
            continue
        for body in bodies:
            for row in body.children:
                first_cell = row.children[0].children[0]
                urls = [node.attrGet("href") for node in first_cell.children if node.type == "link"]
                line = row.map[0] + 1
                if not urls and first_cell.content.lstrip().startswith("{{"):
                    continue
                if len(urls) != 1 or (link := local_target(root, index, urls[0])) is None:
                    error(index, line, "문서 목록의 첫 칸에 로컬 문서 링크 하나가 필요합니다.")
                    continue
                yield line, link[0]


def check_indexes(root, markdown, html, error):
    for kind in DOC_TYPES:
        folder = root / "docs" / kind
        if not folder.is_dir():
            continue
        required = {path for path in markdown if path.is_relative_to(folder) and is_project_doc(path)}
        if kind == "design":
            required.update(path for path in html if path.is_relative_to(folder / "mockups"))
        index = folder / "README.md"
        if not index.is_file():
            error(index, 1, "문서 유형의 목록 파일이 없습니다.")
        registered = set()
        for page in markdown:
            if page.name != "README.md" or not page.is_relative_to(folder):
                continue
            for line, target in index_entries(root, page, error):
                if not target.is_relative_to(folder) or not is_project_doc(target) or target.suffix.lower() not in {".md", ".html"}:
                    error(page, line, f"이 유형의 프로젝트 문서가 아닌 파일을 등록했습니다: {target.name}")
                else:
                    registered.add(target)
        for missing in sorted(required - registered):
            error(index, 1, f"문서 목록에 등록되지 않았습니다: {missing.relative_to(folder).as_posix()}")


def project_files(root):
    names = subprocess.check_output(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"], cwd=root,
    )
    markdown, html = [], []
    for name in sorted(set(names.split(b"\0")) - {b""}):
        path = root / os.fsdecode(name)
        suffix = path.suffix.lower()
        if suffix in {".md", ".html"} and path.is_file():
            (markdown if suffix == ".md" else html).append(path)
    return markdown, html


def main(root):
    markdown, html = project_files(root)
    errors = set()

    def error(path, line, message):
        errors.add((path.relative_to(root).as_posix(), line, message))

    for path in markdown:
        try:
            check_links(root, path, error)
        except (OSError, UnicodeError) as exc:
            error(path, 1, f"Markdown을 읽을 수 없습니다: {exc}")
    # Indexes use the same parsed Markdown; an unreadable file is already diagnosed.
    if not any(message.startswith("Markdown을 읽을 수 없습니다:") for _, _, message in errors):
        check_indexes(root, markdown, html, error)
    for path, line, message in sorted(errors):
        print(f"{path}:{line}: {message}", file=sys.stderr)
    print(f"docs-check: Markdown {len(markdown)}개, 오류 {len(errors)}개")
    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main(Path(__file__).resolve().parents[1]))
