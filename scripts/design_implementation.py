# /// script
# requires-python = ">=3.11"
# dependencies = ["markdown-it-py==4.0.0", "mdurl==0.1.2", "tinycss2==1.5.1", "playwright==1.66.0", "pillow==13.0.0"]
# ///
"""Check screen CSS, rendered component markers and approved screenshots without updating baselines."""

from collections import Counter
from contextlib import closing
from io import BytesIO
import os
from pathlib import Path
import re
import sys
import tempfile
import tomllib
from urllib.parse import urlsplit

from PIL import Image, ImageChops
from playwright.sync_api import Error as BrowserError, sync_playwright
import tinycss2
from tinycss2.color4 import parse_color

if __name__ == "__main__":
    sys.dont_write_bytecode = True

from design_check import EVIDENCE, History
from docs_check import rows


SPACING = re.compile(r"(?:(?:margin|padding)(?:-(?:top|bottom|left|right|(?:block|inline)(?:-start|-end)?))?|(?:row-|column-)?gap)")
COLORS = re.compile(r"(?:.*-color|color|background(?:-image)?|border(?:-\w+)*|outline|(?:box|text)-shadow|fill|stroke)")


def literal(tokens, spacing):
    for token in tokens:
        if token.type == "error":
            raise ValueError(f"CSS {token.source_line}행: {token.message}")
        if spacing:
            if token.type in ("dimension", "percentage") and token.value:
                return True
        elif token.type == "hash" or (token.type == "ident" and token.lower_value not in ("currentcolor", "transparent")
                                     and parse_color(token) is not None):
            return True
        if token.type == "function":
            if token.lower_name == "url":
                continue
            if not spacing and token.lower_name in ("rgb", "rgba", "hsl", "hsla", "hwb", "lab", "lch", "oklab", "oklch", "color"):
                channels = [item for item in token.arguments if item.type != "whitespace"]
                if channels and channels[0].type == "function" and channels[0].lower_name == "var" and len(channels[0].arguments) == 1:
                    if len(channels) == 1 or channels[1] == "/":
                        continue
                return True
            if literal(token.arguments, spacing):
                return True
        elif token.type == "() block" and literal(token.content, spacing):
            return True
    return False


def uses_shared_class(tokens, protected):
    for i, token in enumerate(tokens):
        if token == "." and i + 1 < len(tokens) and tokens[i + 1].type == "ident" and tokens[i + 1].value in protected:
            return True
        if token.type == "function" and token.lower_name != "not" and uses_shared_class(token.arguments, protected):
            return True
    return False


def declarations(nodes, protected, parents=(), shared=False):
    for node in nodes:
        if node.type == "error":
            raise ValueError(f"CSS {node.source_line}행: {node.message}")
        if node.type == "declaration":
            reasons = []
            if shared or node.name in protected or node.important:
                reasons.append("공통 스타일 덮어쓰기" if not node.important else "!important")
            if SPACING.fullmatch(node.lower_name) and literal(node.value, True):
                reasons.append("간격 직접 지정")
            if (COLORS.fullmatch(node.lower_name) or node.name.startswith("--")) and literal(node.value, False):
                reasons.append("색상 직접 지정")
            if reasons:
                yield node.source_line, " → ".join(parents), node.serialize().strip(), ", ".join(reasons)
        elif node.content is not None:
            prefix = f"@{node.at_keyword}" if node.type == "at-rule" else ""
            selector = (prefix + tinycss2.serialize(node.prelude)).strip()
            nested = tinycss2.parse_blocks_contents(node.content, skip_whitespace=True, skip_comments=True)
            yield from declarations(nested, protected, (*parents, selector),
                                    shared or (not prefix and uses_shared_class(node.prelude, protected)))


def css_exceptions(root, exceptions):
    if not exceptions:
        return {}
    design = root / "docs/design/DESIGN.md"
    definitions = list(rows(design))
    if not any(row.text("항목") == "상태" and row.text("값") == "Accepted" for row in definitions):
        raise ValueError("CSS 예외에는 채택된 DESIGN.md가 필요합니다.")
    scopes = {row.text("ID"): (row.text("화면 ID"), row.text("대상과 범위"))
              for row in definitions if "예외 기준" in row.cells}
    allowed = {}
    for entry in exceptions:
        key = entry["file"], entry["selector"], entry["declaration"]
        decision = entry["id"]
        if not re.fullmatch(r"DESIGN-EX-\d{3,}", decision) or decision not in scopes:
            raise ValueError(f"DESIGN.md에 없는 예외: {decision}")
        screen, scope = scopes[decision]
        if not screen or not scope or (entry.get("screen"), entry.get("scope")) != (screen, scope):
            raise ValueError(f"{decision}: DESIGN.md와 화면 ID·대상 범위가 다릅니다: {screen} / {scope}")
        # A matching selector alone cannot prove the CSS only affects the approved region.
        review = entry.get("review", "")
        if review == decision or not (EVIDENCE.fullmatch(review) or re.fullmatch(r"https?://[^/\s]+/\S+", review)):
            raise ValueError(f"{decision}: 실제 사용처의 범위를 수동 대조한 근거가 필요합니다: {screen} / {scope}")
        if key in allowed:
            raise ValueError(f"중복 예외: {key}")
        allowed[key] = f"{decision} ({screen} / {scope}, 수동 대조: {review})"
    return allowed


def _violations(text, protected):
    rules = tinycss2.parse_stylesheet(text, skip_comments=True, skip_whitespace=True)
    return declarations(rules, protected)


def _existing(history, commit, name, protected):
    kind, _, content = history.object(commit + b":" + history.prefix + name.encode())
    if kind == "missing":  # New file: an identical selector elsewhere does not cover it.
        return Counter()
    if kind != "blob":
        raise ValueError(f"CSS 기준 파일을 읽을 수 없습니다: {name}")
    return Counter((selector, declaration) for _, selector, declaration, _ in
                   _violations(content.decode("utf-8-sig"), protected))


def check_styles(root, config):
    files = set()
    if not isinstance(config["css"], list):
        raise ValueError("css에는 파일 경로 패턴 목록이 필요합니다.")
    for pattern in config["css"]:
        if not isinstance(pattern, str) or Path(pattern).anchor or ".." in Path(pattern).parts or not pattern.endswith(".css"):
            raise ValueError(f"프로젝트 안의 CSS 경로가 필요합니다: {pattern}")
        matches = set(root.glob(pattern))
        for path in matches:
            if not path.is_file() or path.resolve() != path:
                raise ValueError(f"일반 CSS 파일이 아닙니다: {path}")
        if not matches:
            raise ValueError(f"CSS 검사 대상 없음: {pattern}")
        files.update(matches)
    protected = config["protected"]
    if not files or not isinstance(protected, list) or not protected or not all(
            isinstance(name, str) and re.fullmatch(r"[\w-]+", name) for name in protected):
        raise ValueError("css와 protected에 화면 CSS 경로와 보호할 클래스명·변수명을 지정하세요.")
    allowed = css_exceptions(root, config.get("exceptions", []))
    errors = []
    with closing(History(root)) as history:
        base = config.get("css_base")
        commit = None
        if base is not None:
            if not re.fullmatch(r"[0-9a-fA-F]{40}(?:[0-9a-fA-F]{24})?", base):
                raise ValueError("css_base에는 변경 전 커밋 전체 해시가 필요합니다.")
            kind, commit = history.commit(base)
            if kind != "commit" or commit.decode() != base.lower() or history.prefix is None:
                raise ValueError(f"CSS 기준 커밋을 확인할 수 없습니다: {base}")
            print(f"design-implementation: CSS 기준 {base}")
        for path in sorted(files):
            name = path.relative_to(root).as_posix()
            previous = None
            for line, selector, declaration, reason in _violations(path.read_text(encoding="utf-8-sig"), protected):
                if commit is not None and previous is None:
                    previous = _existing(history, commit, name, protected)
                key = selector, declaration
                existing = previous is not None and previous[key] > 0
                if existing:
                    previous[key] -= 1
                decision = allowed.pop((name, *key), None)
                message = f"{name}:{line}: {reason}: {selector} {{{declaration}}}"
                if decision:
                    print(f"예외 {decision}: {message}")
                elif existing:
                    print(f"기존 위반: {message}")
                else:
                    errors.append(message)
    for key, decision in allowed.items():
        errors.append(f"일치하는 선언이 없는 예외 {decision}: {key}")
    print(f"design-implementation: CSS {len(files)}개, 오류 {len(errors)}개", flush=True)
    return errors


# Selectors identify required controls; the marker is emitted by the shared implementation.
COMPONENTS = """rules => Object.entries(rules).map(([target, marker]) => {
    const elements = Array.from(document.querySelectorAll(target));
    const missing = elements.filter(el => !el.matches(marker));
    const inline = elements.filter(el => el.style?.length);
    const describe = el => el.localName + (el.id ? '#' + el.id : '');
    return [target, elements.length, missing.map(describe), inline.map(describe)];
})"""


def compare_image(root, name, png):
    reference = root / "tests/design" / f"{name}.png"
    reason = f"기준 이미지 없음: tests/design/{name}.png"
    if reference.is_file():
        with Image.open(reference, formats=["PNG"]) as before, Image.open(BytesIO(png)) as after:
            if before.size != after.size:
                reason = f"크기 변경: {before.size} → {after.size}"
            else:
                if before.mode != after.mode or before.mode not in ("RGB", "RGBA"):
                    before, after = before.convert("RGBA"), after.convert("RGBA")
                delta = ImageChops.difference(before, after)
                box = delta.getbbox(alpha_only=False)
                if not box:
                    return None
                reason = f"픽셀 변경 영역: {box}"
    captures = root / ".work/captures/design-check"
    if captures.resolve() != captures:
        raise ValueError(f"캡처 경로에 연결 파일이 있습니다: {captures}")
    captures.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(prefix=name + "-", suffix=".png", dir=captures, delete=False) as output:
        output.write(png)
    return f"{reason}, 현재 화면: {Path(output.name).relative_to(root)}"


def check_screen(browser, root, name, screen, components, seen):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        raise ValueError(f"화면 이름은 영문·숫자·밑줄·붙임표로 지정하세요: {name}")
    url = screen["url"]
    address = urlsplit(url)
    if not address.scheme:
        path = (root / url).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError(f"프로젝트 안의 구현 HTML을 찾을 수 없습니다: {url}")
        url = path.as_uri()
    elif address.scheme not in ("http", "https") or address.hostname not in ("localhost", "127.0.0.1", "::1"):
        raise ValueError(f"로컬 구현 주소가 필요합니다: {url}")
    viewport = {key: screen[key] for key in ("width", "height")}
    if not all(type(n) is int and n > 0 for n in viewport.values()) or screen["theme"] not in ("light", "dark"):
        raise ValueError(f"{name}: 양의 정수 폭·높이와 light 또는 dark 테마가 필요합니다.")
    page = browser.new_page(viewport=viewport, color_scheme=screen["theme"], device_scale_factor=1,
                            reduced_motion="reduce", locale="ko-KR", timezone_id="Asia/Seoul")
    errors = []
    try:
        page.set_default_timeout(10000)
        page.on("pageerror", lambda exc: errors.append(f"브라우저 오류: {exc}"))
        response = page.goto(url)
        if response and not response.ok:
            raise ValueError(f"HTTP {response.status}: {url}")
        page.locator(screen["ready"]).wait_for(state="visible")
        page.evaluate("() => document.fonts.ready.then(() => true)")
        for target, count, missing, inline in page.evaluate(COMPONENTS, components):
            if count:
                seen.add(target)
            if missing:
                errors.append(f"공통 요소 {components[target]} 미사용: {target} → {', '.join(missing)}")
            if inline:
                errors.append(f"공통 요소 인라인 스타일: {target} → {', '.join(inline)}")
        difference = compare_image(root, name, page.screenshot(full_page=True, animations="disabled"))
        if difference:
            errors.append(difference)
    finally:
        page.close()
    return [f"{name}: {message}" for message in errors]


def check_screens(browser, root, config):
    screens, components = config["screens"], config["components"]
    if not isinstance(screens, dict) or not screens or not isinstance(components, dict) or not components:
        raise ValueError("screens에 실제 화면, components에 검사할 요소와 공통 요소 선택자를 지정하세요.")
    if not all(isinstance(marker, str) and marker.strip() for marker in components.values()):
        raise ValueError("공통 요소마다 비어 있지 않은 CSS 선택자가 필요합니다.")
    print(f"design-implementation: 브라우저 {browser.version}", flush=True)
    if not config.get("browser_version"):
        raise ValueError("browser_version에 기준 이미지의 브라우저 버전을 지정하세요.")
    if config["browser_version"] != browser.version:
        raise ValueError(f"기준 브라우저 버전 불일치: {config['browser_version']} ≠ {browser.version}")
    errors, seen = [], set()
    for name, screen in screens.items():
        print(f"design-implementation: {name} 검사 시작", flush=True)
        issues = check_screen(browser, root, name, screen, components, seen)
        print(f"design-implementation: {name} 검사 {'실패' if issues else '통과'}", flush=True)
        errors.extend(issues)
    for selector in sorted(components.keys() - seen):
        errors.append(f"검사한 화면에 대상 요소 없음: {selector}")
    return errors


def main(root):
    try:
        with (root / "design-check.toml").open("rb") as settings:
            config = tomllib.load(settings)
        only = config.get("only")
        if only not in (None, "css", "browser"):
            raise ValueError('only에는 "css" 또는 "browser"만 지정할 수 있습니다.')
        if only:
            print(f"design-implementation: {only}만 검사", flush=True)
        errors = [] if only == "browser" else check_styles(root, config)
        if not errors and only != "css":
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(channel=os.environ.get("BROWSER_CHANNEL", "chrome"))
                try:
                    errors = check_screens(browser, root, config)
                finally:
                    browser.close()
    except (OSError, ValueError, KeyError, TypeError, BrowserError) as exc:
        print(f"design-implementation: {exc}", file=sys.stderr)
        return 1
    for error in errors:
        print(error, file=sys.stderr)
    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main(Path(__file__).resolve().parents[1]))
