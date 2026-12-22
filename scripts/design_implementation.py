# /// script
# requires-python = ">=3.11"
# dependencies = ["markdown-it-py==4.0.0", "mdurl==0.1.2", "tinycss2==1.5.1", "playwright==1.66.0", "pillow==13.0.0"]
# ///
"""Compare product styles, components and screens with adopted mockups and baselines without updating them."""

from collections import Counter
from contextlib import closing
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from urllib.parse import quote, urlsplit

from playwright.sync_api import Error as BrowserError, sync_playwright
import tinycss2
from tinycss2.color4 import parse_color

if __name__ == "__main__":
    sys.dont_write_bytecode = True

from design_adopted import (ELEMENTS, adopted_scene, adopted_scenes, comparison, element_changes,
                            image_difference, summary, write_report)
from design_check import EVIDENCE, History
from docs_check import rows


SPACING = re.compile(r"(?:(?:margin|padding)(?:-(?:top|bottom|left|right|(?:block|inline)(?:-start|-end)?))?|(?:row-|column-)?gap)")
COLORS = re.compile(r"(?:.*-color|color|background(?:-image)?|border(?:-\w+)*|outline|(?:box|text)-shadow|fill|stroke)")
CHECKS = ("css", "browser", "captures")
SCREEN_KEYS = {"url", "ready", "width", "height", "theme", "area",
               "mockup", "mockup_area", "mockup_theme", "approved_difference"}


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


def is_evidence(text):
    return EVIDENCE.fullmatch(text) or re.fullmatch(r"https?://[^/\s]+/\S+", text)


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
        if review == decision or not is_evidence(review):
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


def work_folder(root, name):
    folder = root / ".work" / name
    if folder.resolve() != folder:
        raise ValueError(f"작업 경로에 연결 파일이 있습니다: {folder}")
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def compare_image(root, name, png):
    reference = root / "tests/design" / f"{name}.png"
    reason = f"기준 이미지 없음: tests/design/{name}.png"
    if reference.is_file():
        reason, _ = image_difference(reference.read_bytes(), png)
        if not reason:
            return None
    with tempfile.NamedTemporaryFile(prefix=name + "-", suffix=".png", dir=work_folder(root, "captures/design-check"),
                                     delete=False) as output:
        output.write(png)
    return f"{reason}, 현재 화면: {Path(output.name).relative_to(root)}"


def capture(page, target):
    page.evaluate("() => document.fonts.ready.then(() => true)")
    return target.screenshot(animations="disabled"), target.evaluate(ELEMENTS)


# Keep the scene's own shell and regions. Other scenes and the viewer tools only push it out of place.
ISOLATE = """scene => {
    const other = el => !el.contains(scene) && !scene.contains(el)
        && (el.dataset.screen !== scene.dataset.screen || el.dataset.state !== scene.dataset.state);
    for (const el of document.querySelectorAll('.mockup-tools, [data-screen]'))
        if (other(el)) el.style.setProperty('display', 'none', 'important');
}"""


def render_mockup(browser, options, root, scene, screen):
    with tempfile.TemporaryDirectory(prefix="mockup-", dir=work_folder(root, "tmp")) as folder:
        file = Path(folder) / "mockup.html"
        file.write_text(scene.html, encoding="utf-8")
        page = browser.new_page(**options)
        try:
            page.set_default_timeout(10000)
            page.goto(f"{file.as_uri()}#{quote(scene.anchor)}")
            themes = page.locator('[id="mockup.theme"]')
            if bool(themes.count()) != ("mockup_theme" in screen):
                raise ValueError(f"{scene.address}: 시안에 테마 선택이 있을 때만 mockup_theme에 비교할 테마 이름을 지정하세요.")
            if "mockup_theme" in screen:
                themes.select_option(label=screen["mockup_theme"])
            target = page.locator(f"[id={json.dumps(scene.anchor)}]")
            target.evaluate(ISOLATE)
            if "mockup_area" in screen:
                target = target.locator(screen["mockup_area"])
            return capture(page, target)
        finally:
            page.close()


def compare_mockup(browser, options, root, history, name, screen, page):
    scene = adopted_scene(root, history, screen["mockup"])
    after, elements = capture(page, page.locator(screen.get("area", "body")))
    if scene.captures:
        if name not in scene.captures:
            raise ValueError(f"{scene.address}: 채택 시안에 data-capture={name} 이미지가 없습니다.")
        before, changes = scene.captures[name], ()
    else:
        before, expected = render_mockup(browser, options, root, scene, screen)
        changes = element_changes(expected, elements)
    entry = comparison(name, scene, before, after, changes)
    if approval := screen.get("approved_difference"):
        review = approval["review"]
        if not is_evidence(review):
            raise ValueError(f"{name}: approved_difference.review에 결정 ID나 링크가 필요합니다: {review}")
        if not entry["issues"]:
            entry["issues"] = ["채택 시안과 차이가 없습니다. approved_difference를 제거하세요."]
        elif approval["version"] != scene.version:
            entry["issues"].insert(0, f"차이를 승인한 시안 버전이 다릅니다: {approval['version']} ≠ {scene.version}")
        else:
            entry["approved"] = review
    return entry


def check_screen(browser, root, history, name, screen, components, seen, report):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        raise ValueError(f"화면 이름은 영문·숫자·밑줄·붙임표로 지정하세요: {name}")
    if unknown := screen.keys() - SCREEN_KEYS:
        raise ValueError(f"{name}: 지원하지 않는 설정: {', '.join(sorted(unknown))}")
    if "mockup" not in screen and (extra := screen.keys() & {"area", "mockup_area", "mockup_theme", "approved_difference"}):
        raise ValueError(f"{name}: mockup과 함께 지정하세요: {', '.join(sorted(extra))}")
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
    options = dict(viewport=viewport, color_scheme=screen["theme"], device_scale_factor=1,
                   reduced_motion="reduce", locale="ko-KR", timezone_id="Asia/Seoul")
    page = browser.new_page(**options)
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
        full = page.screenshot(full_page=True, animations="disabled")
        # The adopted mockup already covers a whole screen; anything it leaves out still needs a baseline.
        partial = "mockup" not in screen or screen.keys() & {"area", "approved_difference"}
        if partial or (root / "tests/design" / f"{name}.png").is_file():
            if difference := compare_image(root, name, full):
                errors.append(difference)
        errors = [f"{name}: {message}" for message in errors]
        if "mockup" in screen:
            entry = compare_mockup(browser, options, root, history, name, screen, page)
            report.append(entry)
            if entry["approved"]:
                print(f"{name}: 승인된 시안 차이 {len(entry['issues'])}건 ({entry['approved']})")
            elif entry["issues"]:
                errors.insert(0, summary(name, entry))
    finally:
        page.close()
    return errors


def check_screens(browser, root, config, report, names=()):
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
    selected = {name: screen for name, screen in screens.items() if not names or name in names}
    with closing(History(root)) as history:
        for name, screen in selected.items():
            print(f"design-implementation: {name} 검사 시작", flush=True)
            issues = check_screen(browser, root, history, name, screen, components, seen, report)
            print(f"design-implementation: {name} 검사 {'실패' if issues else '통과'}", flush=True)
            errors.extend(issues)
    if not names:
        for selector in sorted(components.keys() - seen):
            errors.append(f"검사한 화면에 대상 요소 없음: {selector}")
    adopted = sum("mockup" in screen for screen in selected.values())
    print(f"design-implementation: 채택 시안 대조 {adopted}/{len(selected)}개 화면", flush=True)
    return errors


def check_captures(root, config, report, names=()):
    """Run the project's own renderer and compare its images with those in the adopted mockups."""
    command = config["captures"]["command"]
    if not isinstance(command, list) or not command or not all(isinstance(part, str) and part for part in command):
        raise ValueError('captures.command에 캡처 명령을 ["just", "design-capture"]처럼 목록으로 지정하세요.')
    program = shutil.which(command[0])
    if not program:
        raise ValueError(f"캡처 명령을 찾을 수 없습니다: {command[0]}")
    expected = {}
    with closing(History(root)) as history:
        for scene in adopted_scenes(root, history):
            for name, png in scene.captures.items():
                if name in expected:
                    raise ValueError(f"채택 시안의 캡처 이름이 겹칩니다: {name}")
                expected[name] = scene, png
    for name in config.get("screens", {}):
        expected.pop(name, None)  # The browser check compares this capture with the real page.
    if not expected:
        raise ValueError("채택된 시안에서 대조할 data-capture 이미지를 찾지 못했습니다.")
    if names:
        if missing := names - expected.keys():
            raise ValueError(f"검사 대상에 없는 화면 이름: {', '.join(sorted(missing))}")
        expected = {name: expected[name] for name in sorted(names)}
    errors = []
    # An empty folder per run: an image left from an earlier run cannot pass.
    with tempfile.TemporaryDirectory(prefix="captures-", dir=work_folder(root, "tmp")) as folder:
        print(f"design-implementation: 화면 캡처 시작 · 채택 {len(expected)}개", flush=True)
        done = subprocess.run([program, *command[1:]], cwd=root, env={
            **os.environ, "DESIGN_CAPTURE_DIR": folder, "DESIGN_CAPTURE_NAMES": " ".join(expected)})
        if done.returncode:
            raise ValueError(f"캡처 명령 실패: 종료 코드 {done.returncode}")
        for name, (scene, before) in expected.items():
            image = Path(folder) / f"{name}.png"
            if not image.is_file():
                errors.append(f"{name}: 캡처 명령이 이미지를 만들지 않았습니다 ({scene.address})")
                continue
            entry = comparison(name, scene, before, image.read_bytes())
            report.append(entry)
            if entry["issues"]:
                errors.append(summary(name, entry))
    print(f"design-implementation: 채택 캡처 대조 {len(expected)}개, 오류 {len(errors)}개", flush=True)
    return errors


def main(root, names=()):
    names = set(names)
    report = []
    try:
        with (root / "design-check.toml").open("rb") as settings:
            config = tomllib.load(settings)
        only = config.get("only")
        if only not in (None, *CHECKS):
            raise ValueError(f"only에는 {', '.join(CHECKS)} 중 하나만 지정할 수 있습니다.")
        if only:
            print(f"design-implementation: {only}만 검사", flush=True)
        use_browser = only in (None, "browser")
        use_captures = only == "captures" or (only is None and "captures" in config)
        screens = config.get("screens", {})
        # check_screens reports a malformed table.
        pages = {name for name in names if not isinstance(screens, dict) or name in screens} if use_browser else set()
        images = names - pages
        if names:
            if images and not use_captures:
                raise ValueError(f"검사 대상에 없는 화면 이름: {', '.join(sorted(images))}")
            print(f"design-implementation: 일부 화면만 검사 · 완료 검증에는 전체 검사 필요: {', '.join(sorted(names))}", flush=True)
        result = work_folder(root, "captures/design-check") / "compare.html"
        result.unlink(missing_ok=True)
        errors = check_styles(root, config) if only in (None, "css") else []
        if not errors and use_browser and (pages or not names):
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(channel=os.environ.get("BROWSER_CHANNEL", "chrome"))
                try:
                    errors = check_screens(browser, root, config, report, pages)
                finally:
                    browser.close()
        if use_captures and (images or not names):
            errors += check_captures(root, config, report, images)
        if report:
            write_report(result, report)
            print(f"design-implementation: 비교 화면 {result.relative_to(root).as_posix()}")
    except (OSError, ValueError, KeyError, TypeError, BrowserError) as exc:
        print(f"design-implementation: {exc}", file=sys.stderr)
        return 1
    for error in errors:
        print(error, file=sys.stderr)
    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main(Path(__file__).resolve().parents[1], sys.argv[1:]))
