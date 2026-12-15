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

import yaml

if __name__ == "__main__":
    sys.dont_write_bytecode = True

from design_check import History, previous_design
from design_compare import PAGES, checked_page, render_comparison, script_data
from design_sources import Sources, check_states, mockup_html, read_text, relative_url
from docs_check import is_project_doc, local_target, parse, project_files, rows


TEMPLATE = Path(__file__).with_name("catalog.html")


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


def links(row, key):
    cell = row.cells.get(key)
    if cell:
        for node in cell.children:
            if node.type == "link":
                label = "".join(child.content for child in node.walk() if child.type in ("text", "code_inline"))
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
    front = re.match(r"---\n(.*?)\n---(?:\n|$)", text, re.S)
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
        item["rules"] = {field: row.text(field) for field in
                         ("적용 범위", "허용 배치", "기본 조합", "전환 조건", "피할 대안과 이유")
                         if field in row.cells}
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
        item["rules"] = {field: component[field].text("기준") for field in
                         ("용도", "지원 변형", "크기와 구성", "시각 상태", "상태별 스타일", "콘텐츠와 반응형", "접근성 표시")
                         if field in component}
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
    return tables, {row.text("항목"): row for row in tables if "값" in row.cells}


def accepted_catalog(design, root, ref, pinned):
    with closing(History(root)) as history:
        commit = history.design_commit(ref)
        if pinned != "없음" and commit.decode() != pinned.lower():
            raise ValueError("비교 기준이 DESIGN.md의 이전 채택 커밋과 다릅니다.")
        sources = Sources(root, partial(history.text_at, commit))
        folder = design.parent / "catalog"
        data = catalog(sources, design, folder, *design_tables(sources, design))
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
    return commit.decode(), data


def registered(root, index, entry):
    for token in parse(index):
        for child in token.children or ():
            if child.type == "link_open":
                target = local_target(root, index, child.attrGet("href"))
                if target and target[0] == entry:
                    return True
    return False


def mockup_outputs(sources, design, data):
    specs = sources.root / "docs/specs"
    if not specs.exists():
        return
    for path in project_files(sources.root)[0]:
        if not path.is_relative_to(specs) or not is_project_doc(path):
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
        body = sources.fragment(original)
        yield output, mockup_html(body, data["themes"], data["css"], path.stem)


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
        tables, metadata = design_tables(sources, design)
        status = metadata.get("상태")
        if not status or status.text("값") not in ("Draft", "Accepted"):
            raise ValueError("DESIGN.md에 Draft 또는 Accepted 상태를 지정하세요.")
        draft = status.text("값") == "Draft"
        if draft and mockups:
            raise ValueError("화면별 시안은 DESIGN.md 채택 후에 생성하세요.")
        data = catalog(sources, design, folder, tables, metadata)
        if mockups or (check and not draft):
            screens = dict(mockup_outputs(sources, design, data))
            emit(screens, check, "design-mockups")
            if mockups:
                print(f"design-mockups: 시안 원본이 연결된 스펙 {len(screens)}개 생성")
                return 0
        if check:
            if not registered(root, design.parent / "README.md", entry):
                raise ValueError("docs/design/README.md에 catalog/index.html을 연결하세요.")
            link = metadata.get("시각 카탈로그")
            if not link or link.link(root, "값") != entry:
                raise ValueError("DESIGN.md의 '시각 카탈로그'에 catalog/index.html을 연결하세요.")
        styles = read_text(TEMPLATE.with_suffix(".css"))
        template = read_text(TEMPLATE).replace("__CATALOG_STYLES__", styles)
        outputs = {folder / (page + ".html"): render(template, data, page) for page in PAGES}
        if compare is not None:
            pinned = previous_design(tables) if draft else "없음"
            commit, before = accepted_catalog(design, root, compare, pinned)
            viewer = read_text(TEMPLATE.with_name("catalog_compare.html")).replace("__CATALOG_STYLES__", styles)
            outputs.update({review / "before" / (page + ".html"): render(template, before, page) for page in PAGES})
            outputs[entry] = render_comparison(viewer, commit, before, data)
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
