# /// script
# requires-python = ">=3.11"
# dependencies = ["markdown-it-py==4.0.0", "mdurl==0.1.2", "PyYAML==6.0.3"]
# ///
"""Build and check a working-tree design catalog or compare it with a Git revision."""

import argparse
from contextlib import closing
from functools import partial
import json
import re
import sys
from itertools import groupby
from pathlib import Path
from urllib.parse import quote

from markdown_it.tree import SyntaxTreeNode
import yaml

if __name__ == "__main__":
    sys.dont_write_bytecode = True

from design_check import History, previous_design
from design_compare import PAGES, checked_page, render_comparison, script_data
from design_sources import Sources, check_states, mockup_html, read_text, relative_url
from docs_check import (MARKDOWN, design_modes, design_source, design_url, direct_spec, is_project_doc,
                        local_target, parse, project_files, rows)


TEMPLATE = Path(__file__).with_name("catalog.html")
FRONT_MATTER = re.compile(r"---\n(.*?)\n---(?:\n|$)", re.S)
SELECTION_RULES = ("적용 범위", "허용 배치", "기본 조합", "전환 조건", "피할 대안과 이유")
COMPONENT_RULES = ("용도", "지원 변형", "크기와 구성", "시각 상태", "상태별 스타일", "콘텐츠와 반응형", "접근성 표시")
NOTATION, EXCEPTIONS = "공통 표기", "디자인 예외"


def flat_tokens(mapping, prefix=""):
    if not isinstance(mapping, dict):
        raise ValueError("토큰은 이름과 값의 YAML 또는 JSON 매핑이어야 합니다.")
    for name, value in mapping.items():
        if not prefix and name in ("name", "version"):
            continue
        if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", name):
            raise ValueError(f"지원하지 않는 토큰 이름: {prefix}{name}")
        key = prefix + name
        if isinstance(value, dict):
            yield from flat_tokens(value, key + ".")
        elif type(value) in (float, int, str) and str(value).strip() and "{{" not in str(value):
            yield key, str(value)
        else:
            raise ValueError(f"{key} 토큰 값을 확인하세요. #으로 시작하는 색은 따옴표로 감쌉니다.")


def resolve(tokens):
    # Resolve after overrides: a component alias must follow the selected theme.
    values = {}
    visiting = set()

    def lookup(key):
        if key in visiting:
            raise ValueError(f"토큰 순환 참조: {key}")
        if key not in tokens:
            raise ValueError(f"참조한 토큰이 없습니다: {key}")
        if key not in values:
            visiting.add(key)
            values[key] = re.sub(r"\{([\w.-]+)\}", lambda m: lookup(m[1]), tokens[key])
            visiting.remove(key)
        return values[key]

    for key in tokens:
        lookup(key)
    return values


def plain(node):
    return "".join(child.content for child in node.walk() if child.type in ("text", "code_inline"))


def links(row, key):
    cell = row.cells.get(key)
    if cell:
        for node in cell.children:
            if node.type == "link":
                label = plain(node)
                if not label.strip():
                    raise ValueError(f"DESIGN.md:{row.line}: 링크에 표시할 이름이 필요합니다.")
                yield label, node.attrGet("href")


def one_link(row, column):
    entries = list(links(row, column))
    if len(entries) != 1:
        raise ValueError(f"{row.source.name}:{row.line}: '{column}'에 원본 링크 하나가 필요합니다.")
    return entries[0]


def specimen(sources, folder, row, kind, description):
    component = kind == "components"
    label, url = one_link(row, "기준" if component else "시각 예시")
    path = sources.source(row.source, url, {".html"})
    key = path.stem if component else row.text("선택 ID")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", key):
        raise ValueError(f"{row.source.name}:{row.line}: 장면 ID에 쓸 수 없는 이름: {key}")
    related = [{"name": "표현 원본", "url": relative_url(folder, path)}]
    return {"id": key, "name": label if component else row.text("이름"),
            "description": description, "links": related, "html": sources.fragment(path)}


def design_styles(sources, design, metadata):
    def token_file(url):
        path = sources.source(design, url, {".yaml", ".yml", ".json"})
        content = sources.read(path)
        return json.loads(content) if path.suffix.lower() == ".json" else yaml.safe_load(content)

    text = sources.read(design)
    front = FRONT_MATTER.match(text)
    header = yaml.safe_load(front[1]) if front else {}
    if not isinstance(header, dict):
        raise ValueError("DESIGN.md의 YAML 헤더를 확인하세요.")
    token_row = metadata.get("토큰 원본")
    if not token_row:
        raise ValueError("DESIGN.md에 '토큰 원본'을 지정하세요.")
    raw = header
    if token_row.text("값") != "이 문서의 YAML":
        _, url = one_link(token_row, "값")
        raw = token_file(url)
    base = dict(flat_tokens(raw))
    if not base or len({key.replace('.', '-') for key in base}) != len(base):
        raise ValueError("토큰이 없거나 CSS 변수 이름이 겹칩니다.")
    themes = [{"name": "기본", "tokens": resolve(base)}]
    if (row := metadata.get("추가 테마")) and row.text("값") != "없음":
        if not row.urls("값"):
            raise ValueError(f"DESIGN.md:{row.line}: 테마별 토큰 파일을 연결하세요.")
        for name, url in links(row, "값"):
            overlay = dict(flat_tokens(token_file(url)))
            if not overlay or overlay.keys() - base.keys() or any(t["name"] == name for t in themes):
                raise ValueError(f"테마 이름 중복 또는 재정의할 기본 토큰이 없습니다: {name}")
            themes.append({"name": name, "tokens": resolve(base | overlay)})
    css = ""
    if (row := metadata.get("공통 표현 스타일")) and row.text("값") != "없음":
        _, url = one_link(row, "값")
        css = sources.read(sources.source(design, url, {".css"}))
    return header.get("name") or raw.get("name") or "디자인 시스템", themes, css


def component_tables(tables):
    for line, table in groupby(tables, key=lambda r: r.table_line):
        component = {}
        for row in table:
            if "기준" in row.cells and "항목" in row.cells:
                field = row.text("항목")
                if field in component:
                    raise ValueError(f"{row.source.name}:{row.line}: 중복 항목: {field}")
                component[field] = row
        if not component.keys() & {"용도", "시각 예시", "필수 조합"}:
            continue
        if not {"용도", "시각 예시"} <= component.keys():
            raise ValueError(f"{row.source.name}:{line}: 컴포넌트마다 '용도'와 '시각 예시'가 필요합니다.")
        yield component


def definitions(sources, design, tables):
    for component in component_tables(tables):
        yield None, component
    for row in tables:
        if "상세 정의" not in row.cells or "컴포넌트" not in row.cells:
            continue
        _, url = one_link(row, "상세 정의")
        path = sources.source(design, url, {".md"})
        if not path.is_relative_to(design.parent / "components"):
            raise ValueError(f"{url}: 상세 정의를 components/ 아래에 두세요.")
        if row.text("컴포넌트") != path.stem:
            raise ValueError(f"{url}: 상세 정의 ID 불일치: {row.text('컴포넌트')} / {path.stem}")
        details = list(component_tables(rows(path, text=sources.read(path))))
        if len(details) != 1:
            raise ValueError(f"{url}: 상세 정의에는 컴포넌트 표 하나가 필요합니다.")
        yield row.text("컴포넌트"), details[0]


def catalog(sources, design, folder, tables, metadata):
    root = sources.root
    examples = {}

    def related(item, row, column):
        for label, url in links(row, column):
            target = local_target(root, row.source, url)
            if target and target[0].is_relative_to(root):
                path, fragment = target
                url = relative_url(folder, path) + ("#" + quote(fragment) if fragment else "")
                if row.text("항목") == "사용 화면" and url in examples:
                    page, key = examples[url]
                    item["links"].append({"name": label, "page": page, "id": key})
                    continue
            elif not url.startswith(("https://", "http://")):
                raise ValueError(f"{row.source.name}:{row.line}: 지원하지 않는 링크: {url}")
            item["links"].append({"name": label, "url": url})

    name, themes, css = design_styles(sources, design, metadata)
    sections = {"components": [], "patterns": [], "layouts": []}
    for row in tables:
        if "선택 ID" not in row.cells:
            continue
        kind = "patterns" if row.text("선택 ID").startswith("PAT-") else "layouts"
        description = row.text("기본 조합")
        if row.text("전환 조건") not in ("", "없음"):
            description += " · " + row.text("전환 조건")
        item = specimen(sources, folder, row, kind, description)
        item["rules"] = {field: row.text(field) for field in SELECTION_RULES if field in row.cells}
        examples[item["links"][0]["url"]] = (kind, item["id"])
        related(item, row, "대표 화면·원본")
        sections[kind].append(item)

    for declared, component in definitions(sources, design, tables):
        row = component["시각 예시"]
        item = specimen(sources, folder, row, "components", component["용도"].text("기준"))
        if declared is not None:
            if declared != item["id"]:
                raise ValueError(f"{row.source.name}: 상세 정의 ID 불일치: {declared} / {item['id']}")
            item["links"].append({"name": "상세 정의", "url": relative_url(folder, row.source)})
        check_states(item, component)
        item["rules"] = {field: component[field].text("기준") for field in COMPONENT_RULES if field in component}
        item["rules"]["필수 조합"] = ", ".join(sorted(item["pairs"]))
        if (usage := component.get("사용 토큰")) and usage.text("기준") != "없음":
            item["tokens"] = list(usage.ids("기준"))
            for key in item["tokens"]:
                if key not in themes[0]["tokens"]:
                    raise ValueError(f"{usage.source.name}:{usage.line}: 등록되지 않은 사용 토큰: {key}")
        for field in ("사용 화면", "관련 동작", "구현과 API", "실행 예시"):
            if field in component:
                related(item, component[field], "기준")
        sections["components"].append(item)
    if not sections["components"] or not sections["layouts"]:
        raise ValueError("컴포넌트와 페이지 템플릿의 시각 예시를 하나 이상 연결하세요.")
    for kind, items in sections.items():
        if len({item['id'] for item in items}) != len(items):
            raise ValueError(f"{kind} 장면 ID가 중복됩니다.")
    return {"name": name, "status": metadata["상태"].text("값"),
            "design": relative_url(folder, design), "themes": themes, "css": css, "sections": sections}


def document_rules(sources, design, tables, metadata):
    """Split the definition into notation and exception rules and the source the catalog does not compare."""
    rules = {NOTATION: {}, EXCEPTIONS: {}}
    rest = []

    def add(group, name, value):
        key, count = name, 1
        while key in rules[group]:
            count += 1
            key = f"{name} ({count})"
        rules[group][key] = value

    def table(node, notation):
        head, *bodies = node.children
        keys = [cell.children[0].content.strip() for cell in head.children[0].children]
        entries = [dict(zip(keys, (cell.children[0] for cell in row.children)))
                   for body in bodies for row in body.children]
        if "예외 기준" in keys or notation:
            # Name a row by its first column; keep that cell too when only its link target can change.
            group = EXCEPTIONS if "예외 기준" in keys else NOTATION
            for cells in entries:
                first = cells[keys[0]]
                linked = any(child.type == "link" for child in first.children)
                value = "\n".join(f"{key}: {cell.content.strip()}" for key, cell in cells.items()
                                  if key != keys[0] or linked)
                add(group, plain(first).strip(), value)
            return
        columns, fields = set(), set()
        if "선택 ID" in keys:
            columns = {"이름", "시각 예시", *SELECTION_RULES}
        elif {"항목", "기준"} <= set(keys):
            items = {cells["항목"].content.strip() for cells in entries}
            if items & {"용도", "시각 예시", "필수 조합"}:
                fields = {"시각 예시", "필수 조합", "사용 토큰", *COMPONENT_RULES}
        elif {"항목", "값"} <= set(keys):
            fields = {"상태", "이전 채택 커밋"}
        rest.append(" | ".join(keys))
        for cells in entries:
            if "항목" not in cells or cells["항목"].content.strip() not in fields:
                rest.append(" | ".join(f"{key}: {cell.content.strip()}" for key, cell in cells.items()
                                       if key not in columns))

    def project(text):
        lines = text.split("\n")
        notation = None
        for node in SyntaxTreeNode(MARKDOWN.parse(text)).children:
            start, end = node.map
            if node.type == "heading":
                # Headings only group content; the content below them is compared.
                level = int(node.tag[1:])
                if notation is None or level <= notation:
                    notation = level if plain(node.children[0]).strip() == NOTATION else None
            elif node.type == "table":
                table(node, notation is not None)
            elif node.type == "bullet_list" and notation is not None:
                for item in node.children:
                    simple = [child.type for child in item.children] == ["paragraph"]
                    name, colon, value = item.children[0].children[0].content.partition(":") if simple else ("",) * 3
                    if colon and name.strip():
                        add(NOTATION, name.strip(), value.strip())
                    else:
                        first, last = item.map
                        rest.append("\n".join(line.strip() for line in lines[first:last] if line.strip()))
            else:
                rest.append("\n".join(line.strip() for line in lines[start:end] if line.strip()))

    text = sources.read(design)
    if front := FRONT_MATTER.match(text):
        # Tokens are compared per theme. Only the rest of the header is compared as source.
        inline = metadata["토큰 원본"].text("값") == "이 문서의 YAML"
        rest.append(json.dumps({key: value for key, value in yaml.safe_load(front[1]).items()
                                if key == "version" or not (inline or key == "name")},
                               ensure_ascii=False, default=str))
        text = text[front.end():]
    project(text)
    for row in tables:
        if "상세 정의" in row.cells and "컴포넌트" in row.cells:
            project(sources.read(sources.source(design, one_link(row, "상세 정의")[1], {".md"})))
    return {"rules": rules, "source": rest}


def page_data(data, page):
    sections = {kind: items if kind == page else [dict(item, html="", rules={}) for item in items]
                for kind, items in data["sections"].items()}
    payload = dict(data, page=page, sections=sections)
    if page in ("index", "foundations"):
        payload["css"] = ""
    return payload


def render(template, data, page):
    return template.replace("__CATALOG_DATA__", script_data(page_data(data, page)))


def design_tables(sources, design):
    tables = list(rows(design, text=sources.read(design)))
    metadata = {row.text("항목"): row for row in tables if "값" in row.cells}
    return tables, metadata, design_modes(sources.root, design, tables=tables)


def screen_specs(root):
    folder = root / "docs/specs"
    if folder.is_dir():
        for path in project_files(root)[0]:
            if path.is_relative_to(folder) and is_project_doc(path):
                yield path


def uses_html(modes, specs):
    """Before the first screen, allow the configured HTML catalog to be prepared."""
    if all(modes.values()):
        return False
    if not any(modes.values()):
        return True
    found = False
    for spec in specs:
        found = True
        if not direct_spec(modes, spec):
            return True
    return not found


def has_screen(spec):
    for row in rows(spec):
        if {"화면 ID", "상태", "진입 조건"} <= row.cells.keys():
            return True
        if row.text("항목") in {"디자인 원본", "HTML 시안", "HTML 시안 원본"} and row.text("값") not in {"", "없음"}:
            return True
    return False


def catalog_targets(root, design, tables, metadata, modes, html, *, check=False):
    """Only the shared catalog is generated. A product can reuse any default catalog."""
    entry = design.parent / "catalog/index.html"
    default = metadata.get("시각 카탈로그")
    products = [row for row in tables if "스펙 경로" in row.cells]
    inherits = any(row.text("시각 카탈로그") == "기본" for row in products)
    generated = html and "원본 대조" not in metadata
    if generated:
        # Legacy projects can bootstrap the catalog before registering it.
        if (check or (default and default.urls("값"))) and (not default or default.link(root, "값") != entry):
            raise ValueError("DESIGN.md의 '시각 카탈로그'에 catalog/index.html을 연결하세요.")
    targets = []
    if not generated and (html or modes[root / "docs/specs"] or inherits):
        if not default:
            raise ValueError("DESIGN.md에 '시각 카탈로그'를 연결하세요.")
        targets.append((default, "값"))
    targets.extend((row, "시각 카탈로그") for row in products
                   if row.text("시각 카탈로그") != "기본" and (html or row.text("원본 대조") == "직접"))
    direct = []
    for row, key in targets:
        if html and row.link(root, key) == entry:
            generated = True
        else:
            direct.append((row, key))
    return generated, direct


def accepted_catalog(design, root, ref, pinned):
    with closing(History(root)) as history:
        commit = history.design_commit(ref)
        if pinned != "없음" and commit.decode() != pinned.lower():
            raise ValueError("비교 기준이 DESIGN.md의 이전 채택 커밋과 다릅니다.")
        sources = Sources(root, partial(history.text_at, commit), partial(history.bytes_at, commit))
        folder = design.parent / "catalog"
        tables, metadata, modes = design_tables(sources, design)
        index = design.with_name("README.md")
        def registered_specs():
            for row in rows(index, text=sources.read(index)):
                if spec := row.link(root, "대상 화면 스펙"):
                    yield spec

        html = uses_html(modes, registered_specs())
        generated, direct = catalog_targets(root, design, tables, metadata, modes, html)
        if direct:
            # Do not resolve historical references against today's working tree.
            urls = ", ".join(one_link(row, key)[1] for row, key in direct)
            message = f"기준 커밋 {commit.decode()}의 디자인 원본을 열어 직접 대조하세요: {urls}"
            if not generated:
                raise ValueError(message)
            print(f"design-compare: {message}")
        data = catalog(sources, design, folder, tables, metadata)
        document = document_rules(sources, design, tables, metadata)
        for page in PAGES:
            text = sources.read(folder / (page + ".html"))
            items = checked_page(page, text, page_data(data, page))
            if items is not None:
                data["sections"][page] = items

    # Never send the reader from a historical snapshot to today's sources.
    data["design"] = ""
    for items in data["sections"].values():
        for item in items:
            item["links"] = [link for link in item["links"] if "page" in link]
    return commit.decode(), data, document


def index_links(index):
    for token in parse(index):
        for child in token.children or ():
            if child.type == "link_open":
                yield child.attrGet("href")


def catalog_links(root, design, generated, direct, check):
    index = design.parent / "README.md"
    if check and generated:
        entry = design.parent / "catalog/index.html"
        if not any((target := local_target(root, index, url)) and target[0] == entry for url in index_links(index)):
            raise ValueError("docs/design/README.md에 catalog/index.html을 연결하세요.")
    registered = {design_url(root, index, url) for url in index_links(index)} if check and direct else set()
    sources = {}
    for row, key in direct:
        source = design_source(root, row, key)
        if not source:
            raise ValueError(f"DESIGN.md:{row.line}: '시각 카탈로그'에 HTTPS 원본 또는 저장소 안의 원본 파일 하나를 연결하세요.")
        if check and source not in registered:
            raise ValueError(f"docs/design/README.md에 DESIGN.md:{row.line}의 '시각 카탈로그'와 같은 원본을 연결하세요: {source}")
        sources[source] = None
    return ", ".join(sources)


def mockup_outputs(sources, design, modes, metadata, data, paths):
    specs = sources.root / "docs/specs"
    if data:
        themes, css = data["themes"], data["css"]
    else:
        themes = None
    for path in paths:
        if direct_spec(modes, path):
            continue
        fields = {row.text("항목"): row for row in rows(path) if "값" in row.cells}
        source = fields.get("HTML 시안 원본")
        if not source or source.text("값") == "없음":
            continue  # Hand-authored or managed by the project's own generator.
        output = design.parent / "mockups" / path.relative_to(specs).with_suffix(".html")
        target = fields.get("HTML 시안")
        if not target or target.link(sources.root, "값") != output:
            raise ValueError(f"{path.name}: 'HTML 시안'에 {output.relative_to(sources.root)}을 연결하세요.")
        _, url = one_link(source, "값")
        original = sources.source(path, url, {".html"})
        body = sources.fragment(original, output=output.parent)
        if themes is None:
            _, themes, css = design_styles(sources, design, metadata)
        yield output, mockup_html(body, themes, css, path.stem)


def check_output(path):
    if path.resolve() != path or (path.exists() and (not path.is_file() or path.stat().st_nlink > 1)):
        raise ValueError(f"카탈로그 출력 경로에 연결 파일이나 다른 디렉터리가 있습니다: {path}")


def emit(outputs, check, command):
    for path in outputs:
        check_output(path)
    for path, html in outputs.items():
        if path.is_file() and read_text(path) == html:
            continue
        if check:
            raise ValueError(f"{path.name} 누락 또는 원본과 불일치. just {command}로 다시 생성하세요.")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(html, encoding="utf-8", newline="\n")


def main(root, check=False, example=False, compare=None, mockups=False):
    design = root / ("scripts/catalog-example/DESIGN.md" if example else "docs/design/DESIGN.md")
    folder = design.parent / "catalog"
    if check and not design.exists() and not folder.exists():
        print("design-catalog: 프로젝트 디자인 없음")
        return 0
    sources = Sources(root)
    if example:
        folder = root / ".work/evals/design-catalog"
    elif compare is not None:
        review = root / ".work/tmp/design-compare"
        folder = review / "after"
    try:
        entry = folder / "index.html"
        if compare is not None:
            # Publish the comparison entry last, only after both sides are ready.
            entry = review / "compare.html"
            check_output(entry)
            entry.unlink(missing_ok=True)
        tables, metadata, modes = design_tables(sources, design)
        status = metadata.get("상태")
        if not status or status.text("값") not in ("Draft", "Accepted"):
            raise ValueError("DESIGN.md에 Draft 또는 Accepted 상태를 지정하세요.")
        paths = screen_specs(root)
        if len(modes) > 1 and any(modes.values()) and not all(modes.values()):
            paths = list(paths)
        html = uses_html(modes, (spec for spec in paths if has_screen(spec)))
        generated, direct = catalog_targets(root, design, tables, metadata, modes, html, check=check)
        manual = catalog_links(root, design, generated, direct, check)
        if not generated and not check and not (mockups and html):
            raise ValueError(f"HTML 카탈로그를 생성하지 않습니다. 디자인 원본을 열어 직접 대조하세요: {manual}")
        if manual and (check or compare is not None):
            print(f"design-catalog: 다음 카탈로그는 원본 링크만 확인했습니다. 원본을 열어 시각 대조가 필요합니다: {manual}")
        draft = status.text("값") == "Draft"
        if draft and mockups:
            raise ValueError("화면별 시안은 DESIGN.md 채택 후에 생성하세요.")
        data = catalog(sources, design, folder, tables, metadata) if generated and not mockups else None
        if html and (mockups or (check and not draft)):
            screens = dict(mockup_outputs(sources, design, modes, metadata, data, paths))
            emit(screens, check, "design-mockups")
            if mockups:
                print(f"design-mockups: 시안 원본이 연결된 스펙 {len(screens)}개 생성")
                return 0
        if not generated:
            return 0
        styles = read_text(TEMPLATE.with_suffix(".css"))
        template = read_text(TEMPLATE).replace("__CATALOG_STYLES__", styles)
        outputs = {folder / (page + ".html"): render(template, data, page) for page in PAGES}
        if compare is not None:
            pinned = previous_design(tables) if draft else "없음"
            commit, before, document = accepted_catalog(design, root, compare, pinned)
            viewer = read_text(TEMPLATE.with_name("catalog_compare.html")).replace("__CATALOG_STYLES__", styles)
            outputs.update({review / "before" / (page + ".html"): render(template, before, page) for page in PAGES})
            outputs[entry] = render_comparison(viewer, commit, before, data,
                                               (document, document_rules(sources, design, tables, metadata)))
            print(f"design-compare: 기준 커밋 {commit}")
        if example:
            body = sources.fragment(design.with_name("orders.html"))
            outputs[folder / "orders.html"] = mockup_html(body, data["themes"], data["css"], "주문 목록")
        emit(outputs, check, "design-catalog")
    except (OSError, ValueError, yaml.YAMLError) as exc:
        print(f"design-catalog: {exc}", file=sys.stderr)
        return 1
    print(f"design-catalog: {data['status']} {len(outputs)}개 {'대조' if check else '생성'} · {entry}")
    return 0


if __name__ == "__main__":
    args = argparse.ArgumentParser(description=__doc__)
    mode = args.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="현재 카탈로그와 채택된 디자인의 시안 대조")
    mode.add_argument("--example", action="store_true", help="템플릿의 가상 제품 예시 생성")
    mode.add_argument("--compare", metavar="BASE", help="기준 브랜치 또는 커밋의 채택본과 작업 트리 비교")
    mode.add_argument("--mockups", action="store_true", help="시안 원본을 연결한 스펙의 HTML 생성")
    sys.exit(main(Path(__file__).resolve().parents[1], **vars(args.parse_args())))
