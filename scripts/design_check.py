# /// script
# requires-python = ">=3.11"
# dependencies = ["markdown-it-py==4.0.0", "mdurl==0.1.2"]
# ///
"""Cross-check design decisions, per-screen selections and static HTML mockups."""

import re
import sys
from dataclasses import dataclass
from datetime import date
from html.parser import HTMLParser
from pathlib import Path

from markdown_it.tree import SyntaxTreeNode

if __name__ == "__main__":
    sys.dont_write_bytecode = True

from docs_check import is_project_doc, local_target, parse, project_files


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


def rows(path):
    for table in SyntaxTreeNode(parse(path)).children:
        if table.type != "table":
            continue
        head, *bodies = table.children
        keys = [cell.children[0].content.strip() for cell in head.children[0].children]
        for body in bodies:
            for row in body.children:
                cells = (cell.children[0] for cell in row.children)
                yield Row(path, row.map[0] + 1, dict(zip(keys, cells)), table.map[0] + 1)


def design_rules(root, path, error):
    choices, exceptions, retired = {}, {}, set()
    pattern_lines = {}
    status = None
    for row in rows(path):
        if row.text("항목") == "상태":
            status = row.text("값")
        elif "선택 ID" in row.cells:
            key = row.text("선택 ID")
            if not re.fullmatch(r"(?:LAY|PAT)-[0-9]{3,}", key) or key in choices:
                error(path, row.line, f"선택 ID 형식 오류 또는 중복: {key}")
            row.require(error, "이름", "적용 범위", "대표 화면·원본")
            if key.startswith("PAT-"):
                row.require(error, "허용 배치", "기본 조합")
                if row.text("전환 조건") != "없음":
                    row.require(error, "전환 조건")
                pattern_lines[key] = row.line
                choices[key] = set(row.ids("허용 배치"))
            else:
                choices[key] = None
        elif "이전 ID" in row.cells and "대체 ID" in row.cells:
            retired.add(row.text("이전 ID"))
        elif "예외 기준" in row.cells:
            key = row.text("ID")
            if not re.fullmatch(r"DESIGN-EX-[0-9]{3,}", key) or key in exceptions:
                error(path, row.line, f"예외 ID 형식 오류 또는 중복: {key}")
            row.require(error, "화면 ID", "대상과 범위", "예외 기준", "이유·채택 근거", "재검토 조건")
            exceptions[key] = (row.link(root, "대상 스펙"), row.text("화면 ID"), row.line)
    if status == "Accepted" and not any(key.startswith("LAY-") for key in choices):
        error(path, 1, "채택된 디자인에 현행 페이지 템플릿 ID가 없습니다.")
    for pattern, line in pattern_lines.items():
        for layout in choices[pattern]:
            if not layout.startswith("LAY-") or layout not in choices:
                error(path, line, f"{pattern}의 허용 배치가 현행 페이지 템플릿이 아닙니다: {layout}")
    for key in retired & choices.keys():
        error(path, 1, f"이전 ID를 현행 기준으로 재사용했습니다: {key}")
    return status, choices, exceptions


def check_spec(root, path, choices, exceptions, error):
    scenes, selected, used_exceptions = set(), {}, set()
    mockup = None
    for row in rows(path):
        if row.text("항목") == "HTML 시안" and row.text("값") != "없음":
            if mockup:
                error(path, row.line, "한 스펙에는 시안 하나만 연결합니다.")
            mockup = row.link(root, "값")
            relative = path.relative_to(root / "docs/specs").with_suffix(".html")
            if mockup != root / "docs/design/mockups" / relative:
                error(path, row.line, f"HTML 시안은 mockups/{relative.as_posix()} 파일을 링크해야 합니다.")
        if "화면 ID" not in row.cells:
            continue
        screen = row.text("화면 ID")
        if "상태" in row.cells and "진입 조건" in row.cells:
            scene = (screen, row.text("상태"))
            if scene in scenes:
                error(path, row.line, f"화면 상태 중복: {scene}")
            scenes.add(scene)
        if "페이지 템플릿" in row.cells:
            if screen in selected:
                error(path, row.line, f"디자인 선택 중복: {screen}")
            selected[screen] = row

    screens = {screen for screen, _ in scenes}
    if mockup:
        if not scenes:
            error(path, 1, "시안에 대응하는 화면 상태 표가 없습니다.")
        for screen in screens - selected.keys():
            error(path, 1, f"디자인 선택이 없습니다: {screen}")
    for screen, row in selected.items():
        layout = row.text("페이지 템플릿")
        if not mockup and (not layout or "{{" in layout):
            continue  # F1: the behavior spec can precede design selection.
        row.require(error, "선택 근거")
        if screen not in screens:
            error(path, row.line, f"화면 상태 표에 없는 화면 ID: {screen}")
        if not layout.startswith("LAY-") or layout not in choices:
            error(path, row.line, f"현행 페이지 템플릿이 아닙니다: {layout}")
        for key in ("패턴", "예외"):
            if row.text(key) == "없음":
                continue
            for ref in row.ids(key):
                if key == "패턴":
                    if not ref.startswith("PAT-") or ref not in choices:
                        error(path, row.line, f"현행 패턴이 아닙니다: {ref}")
                    elif layout not in choices[ref]:
                        error(path, row.line, f"{ref}에 허용되지 않은 배치: {layout}")
                elif ref not in exceptions or exceptions[ref][:2] != (path, screen):
                    error(path, row.line, f"이 스펙·화면에 허용되지 않은 예외: {ref}")
                else:
                    used_exceptions.add(ref)
    return mockup, scenes, used_exceptions


class Scenes(HTMLParser):
    def __init__(self, path, error):
        super().__init__()
        self.path = path
        self.error = error
        self.ids = set()
        self.anchors = {}
        self.frames = {}

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        line = self.getpos()[0]
        anchor = values.get("id")
        if anchor:
            if anchor in self.ids:
                self.error(self.path, line, f"HTML id 중복: {anchor}")
            self.ids.add(anchor)
        if "data-screen" not in values:
            return
        frame = tuple((values.get(f"data-{key}") or "").strip()
                      for key in ("screen", "state", "region"))
        self.frames[frame] = line
        if not anchor or any(char.isspace() for char in anchor):
            self.error(self.path, line, f"장면에 공백 없는 HTML id가 필요합니다: {frame}")
        else:
            self.anchors[anchor] = frame


def check_html(path, expected, error):
    parser = Scenes(path, error)
    try:
        parser.feed(path.read_text(encoding="utf-8-sig"))
        parser.close()
    except (OSError, UnicodeError) as exc:
        error(path, 1, f"시안을 읽을 수 없습니다: {exc}")
    for frame, line in parser.frames.items():
        if not all(frame[:2]) or "전체" in frame or frame[:2] not in expected:
            error(path, line, f"스펙과 다른 시안 화면·상태: {frame[:2]}")
    for scene in expected - {frame[:2] for frame in parser.frames}:
        error(path, 1, f"시안에 빠진 화면·상태: {scene}")
    return parser.frames.keys(), parser.anchors


def check_shortcuts(root, row, target, anchors, matched, error):
    missing = {frame[:2] for frame in matched}
    for url in row.urls("화면·상태 바로가기"):
        link = local_target(root, row.source, url)
        if not link or link[0] != target or link[1] not in anchors:
            error(row.source, row.line, f"시안 장면을 찾을 수 없는 바로가기: {url}")
            continue
        frame = anchors[link[1]]
        if frame not in matched:
            error(row.source, row.line, f"목록 행의 범위와 다른 장면 바로가기: {url}")
        else:
            missing.discard(frame[:2])
    for scene in missing:
        error(row.source, row.line, f"화면·상태 바로가기 누락: {scene}")


def check_mockup_decision(row, error):
    day = row.text("결정일")
    try:
        valid_day = date.fromisoformat(day).isoformat() == day
    except ValueError:
        valid_day = False
    if not valid_day:
        error(row.source, row.line, "결정일은 유효한 날짜(YYYY-MM-DD)여야 합니다.")

    version = row.text("시안 버전")
    urls = row.urls("시안 버전")
    revision = re.fullmatch(r"[0-9a-fA-F]{7,40}|[0-9a-fA-F]{64}|tag:[^\s{}]+", version)
    link = len(urls) == 1 and re.match(r"https?://[^/]+/.+", urls[0])
    if "{{" in version or not (revision or link):
        error(row.source, row.line, "시안 버전에 당시 커밋 해시, tag:태그 또는 고정 버전 링크가 필요합니다.")


def check_index(root, design, status, owners, mockups, error):
    index = design.parent / "README.md"
    registered = set()
    covered = {path: set() for path in mockups}
    for row in rows(index):
        if "문서" not in row.cells:
            continue
        target = row.link(root, "문서")
        if target != design and target not in mockups:
            continue
        decision = row.text("상태")
        if decision not in {"Accepted", "Draft"}:
            error(index, row.line, "시안과 디자인 상태는 Accepted 또는 Draft여야 합니다.")
        if decision == "Accepted":
            row.require(error, "채택 근거")
            if status != "Accepted":
                error(index, row.line, "DESIGN.md가 채택되지 않았습니다.")
        scope = tuple(row.text(key) for key in ("화면 ID", "화면 상태", "영역"))
        if target == design:
            if target in registered or decision != status:
                error(index, row.line, "DESIGN.md의 등록이 중복되거나 문서와 상태가 다릅니다.")
            if scope != ("없음",) * 3 or row.text("대상 화면 스펙") != "없음":
                error(index, row.line, "DESIGN.md의 대상 스펙과 범위에는 '없음'을 씁니다.")
        else:
            if decision == "Accepted":
                check_mockup_decision(row, error)
            if row.link(root, "대상 화면 스펙") != owners.get(target):
                error(index, row.line, "시안을 연결한 스펙과 대상 화면 스펙이 다릅니다.")
            size = scope.index("전체") if "전체" in scope else len(scope)
            frames, anchors = mockups[target]
            matched = {frame for frame in frames if frame[:size] == scope[:size]}
            if not all(scope) or any(x != "전체" for x in scope[size:]) or not matched:
                error(index, row.line, f"시안에 없는 범위 또는 잘못된 '전체' 범위: {scope}")
            elif covered[target] & matched:
                error(index, row.line, f"시안 채택 범위 중복: {scope}")
            else:
                check_shortcuts(root, row, target, anchors, matched, error)
            covered[target].update(matched)
        registered.add(target)
    for path, (frames, _) in mockups.items():
        missing = {frame[:2] for frame in frames}
        missing.difference_update(frame[:2] for frame in covered[path])
        for screen, state in missing:
            error(index, 1, f"목록에 없는 시안 장면: {path.relative_to(design.parent).as_posix()} {screen} / {state}")
    for path in (set(mockups) | {design}) - registered:
        error(index, 1, f"디자인 목록에 등록해야 합니다: {path.name}")


def main(root):
    markdown, html = project_files(root)
    design = root / "docs/design/DESIGN.md"
    mockups = {path for path in html if path.is_relative_to(design.parent / "mockups")}
    errors = set()

    def error(path, line, message):
        errors.add((path.relative_to(root).as_posix(), line, message))

    status, choices, exceptions = design_rules(root, design, error) if design in markdown else (None, {}, {})
    owners, scenes, used_exceptions = {}, {}, set()
    for path in markdown:
        if not path.is_relative_to(root / "docs/specs") or not is_project_doc(path):
            continue
        mockup, scenes[path], used = check_spec(root, path, choices, exceptions, error)
        used_exceptions.update(used)
        if mockup:
            if mockup not in mockups or mockup in owners:
                error(path, 1, "등록할 수 없는 시안이거나 다른 스펙과 시안이 중복됩니다.")
            owners[mockup] = path
    for key, (spec, screen, line) in exceptions.items():
        if spec not in scenes or not any(name == screen for name, _ in scenes[spec]):
            error(design, line, f"예외 대상 스펙·화면이 없습니다: {key}")
        elif spec in owners.values() and key not in used_exceptions:
            error(design, line, f"대상 화면의 디자인 선택에 예외가 없습니다: {key}")
    frames = {}
    for path in mockups:
        if path not in owners:
            error(path, 1, "시안을 연결한 스펙 헤더가 없습니다.")
        else:
            frames[path] = check_html(path, scenes[owners[path]], error)
    if design in markdown or mockups:
        check_index(root, design, status, owners, frames, error)
    for path, line, message in sorted(errors):
        print(f"{path}:{line}: {message}", file=sys.stderr)
    print(f"design-check: 현행 선택 {len(choices)}개, 시안 {len(mockups)}개, 오류 {len(errors)}개")
    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main(Path(__file__).resolve().parents[1]))
