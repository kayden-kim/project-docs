# /// script
# requires-python = ">=3.11"
# dependencies = ["markdown-it-py==4.0.0", "mdurl==0.1.2", "PyYAML==6.0.3"]
# ///
"""Build offline design specimens from DESIGN.md, or check the published projection."""

import argparse
import json
import os
import re
import sys
from itertools import groupby
from pathlib import Path
from urllib.parse import quote

import yaml

if __name__ == "__main__":
    sys.dont_write_bytecode = True

from design_check import rows
from docs_check import local_target, parse


PAGES = ("index", "foundations", "components", "patterns", "layouts")
TEMPLATE = Path(__file__).with_name("catalog.html")


def read_text(path):
    return path.read_text(encoding="utf-8-sig")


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


def source(root, design, url, extensions):
    target = local_target(root, design, url)
    if not target or not target[0].is_relative_to(root) or target[0].suffix.lower() not in extensions:
        raise ValueError(f"저장소 안의 원본 파일을 연결하세요: {url}")
    path = target[0]
    if any(path.is_relative_to(folder) for folder in
           (design.parent / "catalog", design.parent / "mockups", root / ".work")):
        raise ValueError(f"생성한 파일이나 임시 파일을 원본으로 쓸 수 없습니다: {url}")
    return path


def one_link(row, column):
    entries = list(links(row, column))
    if len(entries) != 1:
        raise ValueError(f"DESIGN.md:{row.line}: '{column}'에 원본 링크 하나가 필요합니다.")
    return entries[0]


def relative_url(folder, path):
    return quote(Path(os.path.relpath(path, folder)).as_posix())


def specimen(root, design, folder, row, kind, description):
    component = kind == "components"
    label, url = one_link(row, "기준" if component else "시각 예시")
    path = source(root, design, url, {".html"})
    key = path.stem if component else row.text("선택 ID")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", key):
        raise ValueError(f"DESIGN.md:{row.line}: 장면 ID에 쓸 수 없는 이름: {key}")
    body = read_text(path).strip()
    if not body or re.search(r"<(?:script|style|link|iframe|base|meta|html|body)\b", body, re.I):
        raise ValueError(f"{url}: 스크립트와 스타일을 제외한 본문 HTML 조각이 필요합니다.")
    related = [{"name": "표현 원본", "url": relative_url(folder, path)}]
    return {"id": key, "name": label if component else row.text("이름"),
            "description": description, "links": related, "html": body}


def design_styles(root, design, metadata):
    def token_file(url):
        path = source(root, design, url, {".yaml", ".yml", ".json"})
        content = read_text(path)
        return json.loads(content) if path.suffix.lower() == ".json" else yaml.safe_load(content)

    text = read_text(design)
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
        css = read_text(source(root, design, url, {".css"}))
    return header.get("name") or raw.get("name") or "디자인 시스템", themes, css


def catalog(root, design, folder, tables, metadata):
    examples = {}

    def related(item, row, column):
        for label, url in links(row, column):
            target = local_target(root, design, url)
            if target and target[0].is_relative_to(root):
                path, fragment = target
                url = relative_url(folder, path) + ("#" + quote(fragment) if fragment else "")
                if row.text("항목") == "사용 화면" and url in examples:
                    page, key = examples[url]
                    item["links"].append({"name": label, "page": page, "id": key})
                    continue
            elif not url.startswith(("https://", "http://")):
                raise ValueError(f"DESIGN.md:{row.line}: 지원하지 않는 링크: {url}")
            item["links"].append({"name": label, "url": url})

    name, themes, css = design_styles(root, design, metadata)
    sections = {kind: [] for kind in PAGES[2:]}
    for line, table in groupby(tables, key=lambda r: r.table_line):
        component = {}
        for row in table:
            if "선택 ID" in row.cells:
                kind = "patterns" if row.text("선택 ID").startswith("PAT-") else "layouts"
                description = row.text("기본 조합")
                if row.text("전환 조건") not in ("", "없음"):
                    description += " · " + row.text("전환 조건")
                item = specimen(root, design, folder, row, kind, description)
                examples[item["links"][0]["url"]] = (kind, item["id"])
                related(item, row, "대표 화면·원본")
                sections[kind].append(item)
            elif "기준" in row.cells and "항목" in row.cells:
                component[row.text("항목")] = row
        if not component.keys() & {"용도", "시각 예시"}:
            continue
        if not {"용도", "시각 예시"} <= component.keys():
            raise ValueError(f"DESIGN.md:{line}: 컴포넌트마다 '용도'와 '시각 예시'가 필요합니다.")
        item = specimen(root, design, folder, component["시각 예시"], "components", component["용도"].text("기준"))
        if (usage := component.get("사용 토큰")) and usage.text("기준") != "없음":
            item["tokens"] = list(usage.ids("기준"))
            for key in item["tokens"]:
                if key not in themes[0]["tokens"]:
                    raise ValueError(f"DESIGN.md:{usage.line}: 등록되지 않은 사용 토큰: {key}")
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


def render(template, data, page):
    sections = {kind: items if kind == page else [dict(item, html="") for item in items]
                for kind, items in data["sections"].items()}
    payload = dict(data, page=page, sections=sections)
    if page in ("index", "foundations"):
        payload["css"] = ""
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    return template.replace("__CATALOG_DATA__", encoded)


def registered(root, index, entry):
    for token in parse(index):
        for child in token.children or ():
            if child.type == "link_open":
                target = local_target(root, index, child.attrGet("href"))
                if target and target[0] == entry:
                    return True
    return False


def main(root, check=False, example=False):
    design = root / ("scripts/catalog-example/DESIGN.md" if example else "docs/design/DESIGN.md")
    published = design.parent / "catalog"
    if check and not design.exists() and not published.exists():
        print("design-catalog: 프로젝트 디자인 없음")
        return 0
    try:
        tables = list(rows(design))
        metadata = {row.text("항목"): row for row in tables if "값" in row.cells}
        status = metadata.get("상태")
        if not status or status.text("값") not in ("Draft", "Accepted"):
            raise ValueError("DESIGN.md에 Draft 또는 Accepted 상태를 지정하세요.")
        draft = status.text("값") == "Draft"
        if draft and check:
            print("design-catalog: Draft, 채택본 대조 대상 아님")
            return 0
        folder = root / ".work/tmp/design-catalog" if draft else published
        if example:
            folder = root / ".work/evals/design-catalog"
        data = catalog(root, design, folder, tables, metadata)
        template = read_text(TEMPLATE)
        if check:
            entry = folder / "index.html"
            if not registered(root, design.parent / "README.md", entry):
                raise ValueError("docs/design/README.md에 catalog/index.html을 연결하세요.")
            link = metadata.get("시각 카탈로그")
            if not link or link.link(root, "값") != entry:
                raise ValueError("DESIGN.md의 '시각 카탈로그'에 catalog/index.html을 연결하세요.")
        outputs = [folder / (page + ".html") for page in PAGES]
        # Validate the whole destination before writing even the first page.
        for output in outputs:
            if output.resolve() != output or (output.exists() and
                                               (not output.is_file() or output.stat().st_nlink > 1)):
                raise ValueError(f"카탈로그 출력 경로에 연결 파일이나 다른 디렉터리가 있습니다: {output}")
        if not check:
            folder.mkdir(parents=True, exist_ok=True)
        for output in outputs:
            html = render(template, data, output.stem)
            if output.is_file() and read_text(output) == html:
                continue
            if check:
                raise ValueError(f"{output.name} 누락 또는 원본과 불일치. just design-catalog로 다시 생성하세요.")
            output.write_text(html, encoding="utf-8", newline="\n")
    except (OSError, ValueError, yaml.YAMLError) as exc:
        print(f"design-catalog: {exc}", file=sys.stderr)
        return 1
    print(f"design-catalog: {status.text('값')} {len(PAGES)}개 {'대조' if check else '생성'} · {folder / 'index.html'}")
    return 0


if __name__ == "__main__":
    args = argparse.ArgumentParser(description=__doc__)
    mode = args.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="채택본의 누락과 차이만 검사")
    mode.add_argument("--example", action="store_true", help="템플릿의 가상 제품 예시 생성")
    sys.exit(main(Path(__file__).resolve().parents[1], **vars(args.parse_args())))
