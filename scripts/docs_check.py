# /// script
# requires-python = ">=3.11"
# dependencies = ["markdown-it-py==4.0.0", "mdurl==0.1.2"]
# ///
"""Check Markdown links, document indexes and PRD-to-scenario traceability."""

import os
import re
import subprocess
import sys
from dataclasses import dataclass
from functools import cache
from html.parser import HTMLParser
from pathlib import Path
from unicodedata import category
from urllib.parse import unquote, urlsplit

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


@dataclass
class Row:
    source: Path
    line: int
    cells: dict[str, SyntaxTreeNode]
    table_line: int

    def text(self, key):
        cell = self.cells.get(key)
        return cell.content.strip().strip("`") if cell else ""

    def ids(self, key):
        return (item.strip().strip("`") for item in self.text(key).split(","))

    def urls(self, key):
        cell = self.cells.get(key)
        if not cell:
            return []
        return [node.attrGet("href") for node in cell.children if node.type == "link"]

    def link(self, root, key):
        urls = self.urls(key)
        if len(urls) == 1 and (target := local_target(root, self.source, urls[0])):
            return target[0]
        return None

    def require(self, error, *keys):
        for key in keys:
            value = self.text(key)
            if not value or value in {"없음", "-"} or "{{" in value:
                error(self.source, self.line, f"'{key}' 항목을 채워야 합니다.")


def rows(path, *, text=None):
    tokens = parse(path) if text is None else MARKDOWN.parse(text)
    for table in SyntaxTreeNode(tokens).children:
        if table.type != "table":
            continue
        head, *bodies = table.children
        keys = [cell.children[0].content.strip() for cell in head.children[0].children]
        for body in bodies:
            for row in body.children:
                cells = (cell.children[0] for cell in row.children)
                yield Row(path, row.map[0] + 1, dict(zip(keys, cells)), table.map[0] + 1)


def design_modes(root, design, *, text=None, tables=None):
    """Resolve comparison by spec folder, independently of the tool that authored the design."""
    specs = root / "docs/specs"
    modes = {}
    products = set()
    if tables is None:
        tables = rows(design, text=text) if text is not None or design.is_file() else ()
    for row in tables:
        if row.text("항목") == "원본 대조":
            folder, mode = specs, row.text("값")
        elif "원본 대조" in row.cells or {"제품", "스펙 경로", "시안 방식"} <= row.cells.keys():
            product = row.text("제품")
            if any(row.text(key) in ("", "없음", "-") or "{{" in row.text(key)
                   for key in ("제품", "스펙 경로", "시안 방식")):
                raise ValueError(f"DESIGN.md:{row.line}: 제품·스펙 경로·시안 방식을 지정하세요.")
            if product in products:
                raise ValueError(f"DESIGN.md:{row.line}: 중복 제품: {product}")
            products.add(product)
            path = row.text("스펙 경로").removesuffix("/")
            if re.search(r'[\\:*?<>|"#]', path) or any(
                    part in ("", ".", "..") for part in path.split("/")) or path.endswith(".md"):
                raise ValueError(f"DESIGN.md:{row.line}: docs/specs 기준 하위 폴더가 필요합니다: {path}")
            folder, mode = specs / path, row.text("원본 대조")
            if any(other != specs and (folder.is_relative_to(other) or other.is_relative_to(folder))
                   for other in modes):
                raise ValueError(f"DESIGN.md:{row.line}: 제품별 스펙 경로가 겹칩니다: {path}")
            if row.text("시각 카탈로그") != "기본" and len(row.urls("시각 카탈로그")) != 1:
                raise ValueError(f"DESIGN.md:{row.line}: 시각 카탈로그에 기본 또는 링크 하나가 필요합니다.")
        else:
            continue
        if folder in modes or mode not in ("직접", "HTML"):
            raise ValueError("DESIGN.md의 '원본 대조'에 직접 또는 HTML 중 하나만 지정하세요.")
        modes[folder] = mode == "직접"
    modes.setdefault(specs, False)
    return modes


def direct_spec(modes, spec):
    return next((modes[folder] for folder in spec.parents if folder in modes), False)


def design_url(root, source, url):
    """Normalize design references without fetching private documents."""
    if EXTERNAL.match(url):
        try:
            link = urlsplit(url)
            if link.scheme == "https" and link.hostname and not link.username and not link.password:
                return url
        except ValueError:
            return None
        return None
    link = urlsplit(url)
    if not link.path:
        return None
    target = local_target(root, source, url)
    if target:
        path, fragment = target
        if path.is_relative_to(root) and path.is_file():
            query = "?" + link.query if link.query else ""
            return path.as_uri() + query + ("#" + fragment if fragment else "")
    return None


def design_source(root, row, key):
    urls = row.urls(key)
    return design_url(root, row.source, urls[0]) if len(urls) == 1 else None


def index_entries(root, index, error):
    modes = {}
    if index == root / "docs/design/README.md":
        design = index.with_name("DESIGN.md")
        try:
            modes = design_modes(root, design)
        except ValueError as exc:
            error(design, 1, str(exc))
            return
    for row in rows(index):
        key = next(iter(row.cells))
        if key not in INDEX_HEADERS:
            continue
        if not row.urls(key) and row.text(key).startswith("{{"):
            continue
        target = row.link(root, key)
        spec = row.link(root, "대상 화면 스펙") if modes and key == "문서" else None
        if spec and direct_spec(modes, spec) and target != index.with_name("DESIGN.md"):
            if not design_source(root, row, key):
                error(index, row.line, "직접 대조할 디자인 원본 링크 하나가 필요합니다.")
            continue  # The source is not a project document. design-check validates its scope.
        if target is None:
            error(index, row.line, "문서 목록의 첫 칸에 로컬 문서 링크 하나가 필요합니다.")
        else:
            yield row.line, target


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


@dataclass
class TraceEntry:
    row: Row
    adopted: bool
    targets: set[str] | set[tuple[Path, str]]


def scenario_links(root, row, error):
    """A link's label identifies a scenario only within its destination spec."""
    key = "관련 스펙 시나리오"
    if row.text(key) in {"", "미작성"}:
        return set()
    links = set()
    for node in row.cells[key].children:
        if node.type == "text" and not node.content.strip(" ,"):
            continue
        if node.type != "link":
            error(row.source, row.line, f"'{key}'에는 [시나리오 ID](스펙 경로) 링크를 씁니다.")
            continue
        target = local_target(root, row.source, node.attrGet("href"))
        if not target or not target[0].is_relative_to(root / "docs/specs"):
            error(row.source, row.line, f"스펙을 가리키지 않는 시나리오 링크: {node.attrGet('href')}")
            continue
        label = "".join(child.content for child in node.children).strip()
        links.add((target[0], label))
    return links


def collect_traces(root, path, prd, entries, error):
    status_key, value_key = ("문서 상태", "내용") if prd else ("상태", "값")
    id_key, ref_key = ("ID", "관련 스펙 시나리오") if prd else ("시나리오 ID", "요구사항 ID")
    header, records = {}, []
    for row in rows(path):
        field = row.text("항목")
        if field in {status_key, "미채택 변경", "기존 채택 근거"}:
            if field in header:
                error(path, row.line, f"헤더 중복: {field}")
            header[field] = row
        elif (prd and ("요구사항" in row.cells or ref_key in row.cells)) or (
                not prd and (id_key in row.cells or {"요구사항 ID", "기대 결과"} <= row.cells.keys())):
            records.append(row)

    status = header[status_key].text(value_key) if status_key in header else ""
    if status in {"Retired", "Rejected", "Superseded"}:
        return
    if status not in {"Active", "Accepted", "Deprecated", "Draft", "Proposed"}:
        error(path, header[status_key].line if status_key in header else 1,
              f"'{status_key}' 헤더가 없거나 알 수 없는 상태입니다: {status}")
        return
    adopted = status in {"Active", "Accepted", "Deprecated"}
    pending = set()
    if row := header.get("미채택 변경"):
        pending.update(row.ids(value_key))
        if not adopted:
            error(path, row.line, "초안 전체에는 '미채택 변경'을 쓰지 않습니다.")
        evidence = header.get("기존 채택 근거")
        proof = evidence.text(value_key) if evidence else ""
        if proof in {"", "없음", "-"} or "{{" in proof:
            error(path, row.line, "부분 채택에는 '기존 채택 근거'가 필요합니다.")

    declared = set()
    for row in records:
        if id_key not in row.cells or ref_key not in row.cells:
            error(path, row.table_line, f"'{id_key}'와 '{ref_key}' 열이 필요합니다.")
            continue
        ident = row.text(id_key)
        if not ident or ident in {"없음", "-", "미작성"} or "{{" in ident or "," in ident:
            error(path, row.line, f"유효한 '{id_key}' 하나가 필요합니다.")
            continue
        # Requirements are project-wide; two specs may use the same local ID.
        key = ident if prd else (path, ident)
        if key in entries:
            first = entries[key].row
            error(path, row.line, f"{'요구사항' if prd else '시나리오'} ID 중복: {ident} "
                  f"(첫 정의: {first.source.relative_to(root).as_posix()}:{first.line})")
            continue
        declared.add(ident)
        if prd:
            targets = scenario_links(root, row, error)
        else:
            targets = set(row.ids(ref_key)) if row.text(ref_key) not in {"", "미작성"} else set()
        entries[key] = TraceEntry(row, adopted and ident not in pending, targets)

    for ident in pending - declared:
        error(path, header["미채택 변경"].line, f"표에 없는 미채택 변경 ID: {ident}")
    if adopted and not declared - pending:
        error(path, 1, f"채택된 {'요구사항' if prd else '시나리오'} 행이 없습니다.")


def check_traces(root, markdown, error):
    requirements, scenarios = {}, {}
    specs = root / "docs/specs"
    for path in markdown:
        if not is_project_doc(path):
            continue
        if path.is_relative_to(root / "docs/requirements"):
            collect_traces(root, path, True, requirements, error)
        elif path.is_relative_to(specs):
            collect_traces(root, path, False, scenarios, error)

    def name(key):
        if isinstance(key, str):
            return key
        path, ident = key
        return f"{path.relative_to(specs).as_posix()}:{ident}"

    for source, target in ((requirements, scenarios), (scenarios, requirements)):
        for key, entry in source.items():
            linked = False
            row = entry.row
            for ref in entry.targets:
                other = target.get(ref)
                if other is None:
                    error(row.source, row.line, f"{name(key)}: 없는 참조 대상: {name(ref)}")
                elif key not in other.targets:
                    error(row.source, row.line, f"역방향 연결 누락: {name(ref)} → {name(key)}")
                elif other.adopted:
                    linked = True
            if entry.adopted and not linked:
                error(row.source, row.line, f"채택된 연결 없음: {name(key)}")
    return len(requirements), len(scenarios)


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
    # Index and trace checks reuse the parsed documents.
    trace_summary = "연결 검사 미실행"
    if not any(message.startswith("Markdown을 읽을 수 없습니다:") for _, _, message in errors):
        check_indexes(root, markdown, html, error)
        requirements, scenarios = check_traces(root, markdown, error)
        trace_summary = f"요구사항 {requirements}개, 시나리오 {scenarios}개"
    for path, line, message in sorted(errors):
        print(f"{path}:{line}: {message}", file=sys.stderr)
    print(f"docs-check: Markdown {len(markdown)}개, {trace_summary}, 오류 {len(errors)}개")
    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main(Path(__file__).resolve().parents[1]))
