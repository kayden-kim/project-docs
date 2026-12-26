"""Read adopted mockup scenes from Git and describe how a rendered screen differs from them."""

from base64 import b64decode, b64encode
from collections import defaultdict, deque
from dataclasses import dataclass
from functools import reduce
from io import BytesIO
from itertools import groupby
from pathlib import Path
import re

from PIL import Image, ImageChops

from design_check import (PNG, PNG_SIGNATURE, Scenes, approval, check_source_scope, previous_commit,
                          read_spec, scope_size)
from design_compare import script_data
from docs_check import design_modes, design_source, direct_spec, is_project_doc, local_target, rows


STYLES = Path(__file__).with_name("catalog.css")
REPORT = Path(__file__).with_name("design_report.html")
BOX = ("가로 위치", "세로 위치", "너비", "높이")
REGION_GAP = 8  # Merge changed rows closer than this, so one text line is one region.
SHOWN = 10


@dataclass(frozen=True)
class AdoptedScene:
    address: str
    anchor: str
    version: str
    html: str
    captures: dict[str, bytes]


@dataclass(frozen=True)
class AdoptedSource:
    address: str
    version: str
    file: Path | None
    commit: bytes | None


def adopted_sources(root, history, targets):
    """Resolve only requested scopes, never the latest version of a design file."""
    if not targets:
        return {}
    design = root / "docs/design/DESIGN.md"
    index = design.with_name("README.md")
    status = next((r.text("값") for r in rows(design) if r.text("항목") == "상태"), None)
    base = previous_commit(design, status, history)
    if status == "Draft" and not base:
        raise ValueError("공통 디자인 채택 전에는 원본을 대조할 수 없습니다.")
    modes = design_modes(root, design, text=history.text_at(base, design) if base else None)
    previous = {approval(r, True) for r in rows(index, text=history.text_at(base, index))
                if r.text("상태") == "Accepted"} if base else set()
    accepted = defaultdict(list)
    for row in rows(index):
        if row.text("상태") == "Accepted" and (spec := row.link(root, "대상 화면 스펙")):
            accepted[spec, row.text("화면 ID"), row.text("화면 상태"), row.text("영역")].append(row)

    def error(path, line, message):
        raise ValueError(f"{path.relative_to(root)}:{line}: {message}")

    def notice(path, line, message):
        print(f"design-implementation: {path.relative_to(root)}:{line}: {message}", flush=True)

    specs, result = {}, {}
    for name, target in targets.items():
        if not isinstance(target, dict) or target.keys() - {"spec", "screen", "state", "region", "command"}:
            raise ValueError(f"sources.{name}: spec, screen, state, region, command만 지정하세요.")
        scope = target.get("screen"), target.get("state"), target.get("region", "전체")
        if not all(isinstance(s, str) and s.strip() for s in (target.get("spec"), *scope)):
            raise ValueError(f"sources.{name}: 대상 스펙과 화면 ID, 화면 상태, 영역을 지정하세요.")
        path = Path(target["spec"])
        spec = root / "docs/specs" / path
        if (path.anchor or ".." in path.parts or path.suffix != ".md" or not is_project_doc(spec)
                or not spec.is_file() or spec.resolve() != spec):
            raise ValueError(f"sources.{name}: docs/specs 아래의 스펙 상대 경로가 필요합니다: {path}")
        if not direct_spec(modes, spec):
            raise ValueError(f"sources.{name}: 원본 대조가 '직접'인 스펙이 아닙니다: {path}")
        matches = accepted[spec, *scope]
        if len(matches) != 1 or (base and approval(matches[0], True) not in previous):
            raise ValueError(f"sources.{name}: 일치하는 Accepted 행 하나가 필요합니다: {path} / {' / '.join(scope)}")
        row = matches[0]
        if spec not in specs:
            source, scenes, _ = read_spec(root, spec, error, history.text_at(base, spec) if base else None, direct=True)
            if not source:
                raise ValueError(f"sources.{name}: {path}에 디자인 원본이 없습니다.")
            specs[spec] = source, scenes
        source, _ = specs[spec]
        row.require(error, "채택 근거")
        check_source_scope(root, row, scope, specs, {}, error, notice)
        node = design_source(root, row, "화면·상태 바로가기")
        file = row.link(root, "문서")
        if file:
            version = row.text("시안 버전")
            if row.urls("시안 버전"):
                error(index, row.line, "로컬 원본에는 채택 커밋 해시나 tag:태그가 필요합니다.")
            kind, commit = history.commit(version)
            if kind != "commit":
                error(index, row.line, f"채택 버전을 로컬 Git에서 읽을 수 없습니다: {version} ({commit})")
        else:
            version = design_source(root, row, "시안 버전")
            if not version or not version.startswith("https://") or version in (source, node):
                error(index, row.line, "원본·노드와 다른 HTTPS 고정 버전 링크가 필요합니다.")
            commit = None
        result[name] = AdoptedSource(node, version, file, commit)
    return result


class CapturedScenes(Scenes):
    """Also collect images that stand for a whole scene, such as native screen captures."""

    def __init__(self, path, error):
        super().__init__(path, error)
        self.images = {}
        self._frame = None

    def handle_starttag(self, tag, attrs):
        super().handle_starttag(tag, attrs)
        values = dict(attrs)
        if "data-screen" in values:
            self._frame = next(reversed(self.frames))
        name = values.get("data-capture")
        if tag != "img" or not name:
            return
        if self._frame is None or name in self.images:
            self.error(self.path, self.getpos()[0], f"장면 안의 고유한 캡처가 아닙니다: {name}")
        if not re.fullmatch(r"[A-Za-z0-9_-]+", name):  # Also a file name and a command argument.
            self.error(self.path, self.getpos()[0], f"캡처 이름은 영문·숫자·밑줄·붙임표로 지정하세요: {name}")
        self.images[name] = self._frame, values.get("src") or ""


def adopted_image(root, history, commit, mockup, source):
    """Return the PNG a mockup embeds, or the linked file as it was in the adopted commit."""
    if source.startswith(PNG):
        return b64decode(source.removeprefix(PNG))
    target = local_target(root, mockup, source)
    if not target or not target[0].is_relative_to(root):
        raise ValueError(f"저장소 안의 PNG 캡처가 아닙니다: {source[:80]}")
    data = history.bytes_at(commit, target[0])
    if not data.startswith(PNG_SIGNATURE):
        raise ValueError(f"커밋에 저장된 캡처가 PNG가 아닙니다(Git LFS 파일은 읽지 않습니다): {source[:80]}")
    return data


def adopted_scenes(root, history, only=None):
    """Yield the scenes each Accepted row covers, as they were in the recorded version."""
    index = root / "docs/design/README.md"
    parsed = {}
    for row in rows(index):
        path = row.link(root, "문서") if row.text("상태") == "Accepted" else None
        if (path is None or path.suffix.lower() != ".html" or not path.is_relative_to(index.parent / "mockups")
                or only not in (None, path)):
            continue
        name, version = path.relative_to(root).as_posix(), row.text("시안 버전")
        linked = bool(row.urls("시안 버전"))
        if linked and only is None and "data-capture" not in path.read_text(encoding="utf-8-sig"):
            # Only a person can open the linked version, so report it instead of guessing from the current file.
            print(f"design-implementation: {name}: 시안 버전이 외부 링크라 캡처를 비교하지 않음 · 수동 대조 필요", flush=True)
            continue
        status, commit = ("manual", "고정 링크") if linked else history.commit(version)
        if status != "commit":
            raise ValueError(f"{name}: 채택 버전을 로컬 Git에서 읽을 수 없습니다: {version} ({commit})")
        if (commit, path) not in parsed:
            problems = []
            text = history.text_at(commit, path)
            parser = CapturedScenes(path, lambda _, line, message: problems.append(f"{line}행 {message}"))
            parser.feed(text)
            parser.close()
            if problems:
                raise ValueError(f"{name} ({version}): {problems[0]}")
            images = {}
            for key, (owner, source) in parser.images.items():
                try:
                    images[key] = owner, adopted_image(root, history, commit, path, source)
                except ValueError as exc:
                    raise ValueError(f"{name} ({version}): {exc}") from exc
                if not source.startswith(PNG):
                    # A scene is rendered from a temporary folder, where its links do not resolve.
                    text = text.replace(source, PNG + b64encode(images[key][1]).decode())
            parsed[commit, path] = text, parser.anchors, images
        text, anchors, images = parsed[commit, path]
        scope = tuple(row.text(key) for key in ("화면 ID", "화면 상태", "영역"))
        size = scope_size(scope)
        for anchor, frame in anchors.items():
            if frame[:size] == scope[:size]:
                captures = {key: data for key, (owner, data) in images.items() if owner == frame}
                yield AdoptedScene(f"{name}#{anchor}", anchor, version, text, captures)


def adopted_scene(root, history, address):
    raw, _, anchor = address.partition("#")
    path = (root / raw).resolve()
    for scene in adopted_scenes(root, history, path):
        if scene.anchor == anchor:
            return scene
    raise ValueError(f"디자인 목록에서 채택된 장면이 아닙니다: {address}")


def image_difference(before, after):
    """Return (reason, changed regions) for two PNG images, or (None, []) when every pixel matches."""
    with Image.open(BytesIO(before), formats=["PNG"]) as old, Image.open(BytesIO(after), formats=["PNG"]) as new:
        if old.size != new.size:
            return f"크기 변경: {old.size} → {new.size}", []
        if old.mode != new.mode or old.mode not in ("RGB", "RGBA"):
            old, new = old.convert("RGBA"), new.convert("RGBA")
        mask = reduce(ImageChops.lighter, ImageChops.difference(old, new).split())
    changed = [y for y, hit in enumerate(mask.getprojection()[1]) if hit]
    bands = []
    for y in changed:
        if bands and y - bands[-1][1] < REGION_GAP:
            bands[-1][1] = y + 1
        else:
            bands.append([y, y + 1])
    regions = []
    for top, bottom in bands:
        left, _, right, _ = mask.crop((0, top, mask.width, bottom)).getbbox()
        regions.append((left, top, right, bottom))
    if not regions:
        return None, []
    rest = f" 외 {len(regions) - SHOWN}곳" if len(regions) > SHOWN else ""
    return f"픽셀 변경 영역: {', '.join(map(str, regions[:SHOWN]))}{rest}", regions


# Labels identify the same element in a mockup and a product whose markup differs.
ELEMENTS = """root => {
    const controls = 'a, button, input, select, textarea, summary, [role=button], [role=link], [role=tab], '
        + '[role=checkbox], [role=radio], [role=switch], [role=menuitem], [role=option]';
    const clean = text => (text ?? '').replace(/\\s+/g, ' ').trim();
    const round = n => Math.round(n * 10) / 10;
    const origin = root.getBoundingClientRect();
    const result = [];
    for (const el of root.querySelectorAll('*')) {
        const box = el.getBoundingClientRect();
        if (el.matches('option, optgroup') || (box.width <= 1 && box.height <= 1)
            || !el.checkVisibility({ visibilityProperty: true, opacityProperty: true })) continue;
        const control = el.matches(controls);
        const component = el.getAttribute('data-component');
        const own = control ? el.innerText
            : Array.from(el.childNodes, n => n.nodeType === Node.TEXT_NODE ? n.data : '').join(' ');
        const label = clean(el.getAttribute('aria-label') || el.getAttribute('placeholder') || own);
        if (!label && !component && !control) continue;
        // The text inside a button repeats the button itself.
        const owner = control ? null : el.parentElement.closest(controls);
        if (owner && root.contains(owner) && label === clean(owner.innerText)) continue;
        const css = getComputedStyle(el);
        const style = Object.fromEntries(['color', 'background-color', 'font-family', 'font-size', 'font-weight',
            'line-height', 'letter-spacing', 'text-align', 'padding', 'gap', 'border-radius', 'box-shadow', 'opacity']
            .map(name => [name, css.getPropertyValue(name)]));
        // A side without a border still reports the text color.
        const edges = ['top', 'right', 'bottom', 'left'].filter(side => css.getPropertyValue(`border-${side}-style`) !== 'none')
            .map(side => [side, ['width', 'style', 'color'].map(part => css.getPropertyValue(`border-${side}-${part}`)).join(' ')]);
        const uniform = edges.length === 4 && edges.every(([, value]) => value === edges[0][1]);
        style.border = uniform ? edges[0][1] : edges.map(edge => edge.join(' ')).join(', ') || 'none';
        result.push({
            key: `${control ? 'control' : label ? 'text' : component}|${label}`,
            name: (component || el.localName) + (label ? ` "${label.slice(0, 30)}"` : ''),
            box: [box.x - origin.x, box.y - origin.y, box.width, box.height].map(round), style,
        });
    }
    return result;
}"""


def element_changes(before, after):
    """Pair elements by label and order, then list changed sizes and styles. Group repeated changes and plain shifts."""
    waiting = defaultdict(deque)
    for item in after:
        waiting[item["key"]].append(item)
    changes, restyled, moves = [], defaultdict(list), []
    for old in before:
        if not waiting[old["key"]]:
            changes.append(f"{old['name']}: 구현에 없음")
            continue
        new = waiting[old["key"]].popleft()
        delta = [b - a for a, b in zip(old["box"], new["box"])]
        details = [f"{BOX[i]} {old['box'][i]:g} → {new['box'][i]:g}px" for i in (2, 3) if abs(delta[i]) >= 0.5]
        details += [f"{name} {value} → {new['style'][name]}" for name, value in old["style"].items()
                    if value != new["style"][name]]
        if details:
            restyled[", ".join(details)].append(new["name"])
        moves.append((new["name"], tuple(round(n) for n in delta[:2])))
    changes += [f"{names[0]}{f' 외 {len(names) - 1}개' if len(names) > 1 else ''}: {details}"
                for details, names in restyled.items()]
    changes += [f"{item['name']}: 시안에 없음" for items in waiting.values() for item in items]
    for (x, y), group in groupby(moves, key=lambda move: move[1]):
        names = [name for name, _ in group]
        if x or y:
            rest = f"부터 연속한 {len(names)}개" if len(names) > 1 else ""
            changes.append(f"위치 이동: {names[0]}{rest} (가로 {x:+d}px, 세로 {y:+d}px)")
    return changes


def summary(name, entry):
    """Keep the command output short; the report holds the images and the full list."""
    issues = entry["issues"]
    lines = [f"{name}: 채택 시안과 다름 · {entry['address']} ({entry['version']})"]
    lines += [f"  - {issue}" for issue in issues[:SHOWN]]
    if len(issues) > SHOWN:
        lines.append(f"  - 외 {len(issues) - SHOWN}건은 비교 화면에서 확인")
    return "\n".join(lines)


def comparison(name, scene, before, after, issues=()):
    """Describe one adopted scene against the current image; an empty issue list means a match."""
    reason, regions = image_difference(before, after)
    return {"name": name, "address": scene.address, "version": scene.version, "regions": regions,
            "issues": [*issues, *([reason] if reason else [])], "approved": "",
            **{side: PNG + b64encode(png).decode() for side, png in (("before", before), ("after", after))}}


def write_report(path, entries):
    template = REPORT.read_text(encoding="utf-8").replace("__CATALOG_STYLES__", STYLES.read_text(encoding="utf-8"))
    path.write_text(template.replace("__REPORT_DATA__", script_data(entries)), encoding="utf-8", newline="\n")
