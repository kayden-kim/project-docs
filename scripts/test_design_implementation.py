# /// script
# requires-python = ">=3.11"
# dependencies = ["markdown-it-py==4.0.0", "mdurl==0.1.2", "tinycss2==1.5.1", "playwright==1.66.0", "pillow==13.0.0"]
# ///
"""Exercise product checks in small, isolated working trees with real browser renders."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest

from PIL import Image
from playwright.sync_api import sync_playwright

if __name__ == "__main__":
    sys.dont_write_bytecode = True

import design_implementation as checks
import docs_check


ROOT = Path(__file__).resolve().parents[1]
SETTINGS = '''css = ["views/**/*.css"]
protected = ["ui-button", "--ink"]
[components]
"button, [role=button]" = "[data-component=Button]"
[screens.orders]
url = "orders.html"
ready = "main[data-state=ready]"
width = 320
height = 240
theme = "light"
'''


class Project(unittest.TestCase):
    def setUp(self):
        parent = ROOT / ".work/tmp"
        parent.mkdir(parents=True, exist_ok=True)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=parent)))
        self.config = tomllib.loads(SETTINGS)
        self.css = self.root / "views/orders.css"
        self.css.parent.mkdir()

    def check_config(self, settings, expected, message):
        (self.root / "design-check.toml").write_text(settings, encoding="utf-8")
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            result = checks.main(self.root)
        self.assertEqual(result, expected, output.getvalue())
        self.assertIn(message, output.getvalue())


class StyleTests(Project):
    def violations(self, text):
        self.css.write_text(text, encoding="utf-8")
        return checks.check_styles(self.root, self.config)

    def test_tokens_zeroes_and_unrelated_content_are_not_violations(self):
        self.assertEqual(self.violations('''/* .ui-button { color: red } */
            .ui-button-group { margin: 0 auto; padding: 0px var(--gap); gap: calc(var(--gap) * 2);
                border: 1px solid currentColor; color: var(--ink); background: url("#abc") transparent;
                content: "color: red !important"; box-shadow: 0 1px 2px rgb(var(--ink-rgb) / 40%); }
        '''), [])

    def test_nested_rules_fallbacks_and_shorthands(self):
        errors = self.violations('''@media (max-width: 520px) {
            .orders { padding-inline: 0 calc(var(--gap) + 2px); background: linear-gradient(red, var(--ink));
                gap: var(--gap, 2%); color: var(--ink, #456); border: 1px solid rgb(2 3 4); }
        }''')
        self.assertEqual(len(errors), 5, errors)
        self.assertEqual(sum("간격 직접 지정" in e for e in errors), 2)
        self.assertEqual(sum("색상 직접 지정" in e for e in errors), 3)
        self.assertIn("views/orders.css:2", errors[0])
        self.assertIn("@media (max-width: 520px) → .orders", errors[0])

    def test_protected_class_token_and_priority(self):
        errors = self.violations('''.orders :is(.ui-button, .other) { display: none; }
            .orders { --ink: var(--accent); opacity: 0 !important; }
            .ui-button { &:focus { outline: none } }''')
        self.assertEqual(len(errors), 4, errors)
        self.assertIn("!important", errors[2])
        self.assertIn(".ui-button → &:focus", errors[3])

    def test_exception_does_not_cover_new_values_duplicates_or_another_scope(self):
        design = self.root / "docs/design/DESIGN.md"
        design.parent.mkdir(parents=True)
        definition = '''| 항목 | 값 |
| --- | --- |
| 상태 | Accepted |

| ID | 화면 ID | 대상과 범위 | 예외 기준 |
| --- | --- | --- | --- |
| DESIGN-EX-001 | SCR-001 | 정상 상태 요약 표 | 주문 목록 여백 |
'''
        design.write_text(definition, encoding="utf-8")
        entry = {"id": "DESIGN-EX-001", "file": "views/orders.css", "selector": ".orders", "declaration": "gap:2px",
                 "screen": "SCR-001", "scope": "정상 상태 요약 표"}
        self.config["exceptions"] = [entry]
        css = ".orders { gap:2px; }"
        for invalid in ("", "DESIGN-EX-001", "없음"):
            entry["review"] = invalid
            with self.assertRaisesRegex(ValueError, "수동 대조한 근거"):
                self.violations(css)
        entry["review"] = "DEC-7"
        for changed in ({"screen": "SCR-002"}, {"scope": "오류 상태 요약 표"}):
            self.config["exceptions"] = [entry | changed]
            with self.assertRaisesRegex(ValueError, "대상 범위가 다릅니다"):
                self.violations(css)
        self.config["exceptions"] = [entry]
        self.assertEqual(self.violations(css), [])
        entry["review"] = "https://reviews.example.org/orders/7"
        self.assertEqual(self.violations(css), [])
        self.assertEqual(len(self.violations(css * 2)), 1)
        for other in (css.replace("2px", "3px"), "@media print {" + css + "}", css.replace("orders", "returns")):
            errors = self.violations(other)
            self.assertIn("간격 직접 지정", errors[0])
            self.assertIn("일치하는 선언이 없는 예외", errors[1])
        entry["id"] = "DESIGN-EX-999"
        with self.assertRaisesRegex(ValueError, "DESIGN.md에 없는 예외"):
            self.violations(css)
        entry["id"] = "DESIGN-EX-001"
        design.write_text(definition.replace("Accepted", "Draft"), encoding="utf-8")
        docs_check.parse.cache_clear()
        with self.assertRaisesRegex(ValueError, "채택된 DESIGN"):
            self.violations(css)

    def test_adoption_keeps_only_the_original_count_in_each_file_and_scope(self):
        def git(*args):
            return subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=test@example.org",
                                            *args], cwd=self.root, text=True).strip()

        css = ".old { gap:2px; }"
        self.css.write_text(css, encoding="utf-8")
        git("init", "-q")
        git("update-index", "--add", "--", "views/orders.css")
        base = git("commit-tree", git("write-tree"), "-m", "before")
        self.config["css_base"] = base
        log = StringIO()
        with redirect_stdout(log):
            self.assertEqual(self.violations("\n" + css), [])
        self.assertIn("기존 위반: views/orders.css:2", log.getvalue())
        for extra in (css, css.replace("2px", "3px"), css.replace(".old", ".new")):
            errors = self.violations(css + "\n" + extra)
            self.assertEqual(len(errors), 1, errors)
            self.assertIn("views/orders.css:2", errors[0])
        self.css.with_name("new.css").write_text(css, encoding="utf-8")
        self.assertIn("views/new.css:1", self.violations(css)[0])
        for invalid in ("HEAD", "0" * 40):
            self.config["css_base"] = invalid
            with self.assertRaisesRegex(ValueError, "커밋"):
                self.violations(css)

    def test_css_supplement_needs_no_product_server_but_does_not_skip_violations(self):
        settings = 'only = "css"\n' + SETTINGS.split("[components]")[0]
        self.css.write_text(".item { color: var(--ink) }", encoding="utf-8")
        self.check_config(settings, 0, "CSS 1개, 오류 0개")
        self.css.write_text(".item { color: red }", encoding="utf-8")
        self.check_config(settings, 1, "색상 직접 지정")
        self.check_config('only = "none"', 1, "only")

    def test_missing_css_target_even_if_another_glob_matches(self):
        self.config["css"].append("elsewhere/*.css")
        with self.assertRaisesRegex(ValueError, "CSS 검사 대상 없음"):
            self.violations(".orders { gap: var(--gap); }")


class BrowserTests(Project):
    @classmethod
    def setUpClass(cls):
        playwright = cls.enterClassContext(sync_playwright())
        cls.browser = playwright.chromium.launch(channel=os.environ.get("BROWSER_CHANNEL", "chrome"))
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        super().setUp()
        self.config["browser_version"] = self.browser.version
        self.baseline = self.root / "tests/design/orders.png"
        self.baseline.parent.mkdir(parents=True)
        Image.new("RGB", (320, 240), "white").save(self.baseline)
        self.css.write_text("main { color: var(--ink) }", encoding="utf-8")
        self.page = self.root / "orders.html"
        self.html = '''<!doctype html><link rel="stylesheet" href="views/orders.css">
            <style>body { margin: 0; background:white } button { all: unset; display:block; width:8px; height:8px }
            @media (prefers-color-scheme:dark) { body { background:black } }</style>
            <main data-state="ready"><button id="buy" data-component="Button" aria-label="주문"></button></main>'''

    def render(self, html):
        self.page.write_text(html, encoding="utf-8")
        return checks.check_screens(self.browser, self.root, self.config)

    def test_identical_pixels_do_not_hide_duplicate_controls_and_overrides(self):
        self.assertEqual(self.render(self.html), [])
        errors = self.render(self.html.replace('data-component="Button"', 'style="color:inherit"'))
        self.assertEqual(len(errors), 2, errors)
        self.assertIn("미사용", errors[0])
        self.assertIn("button#buy", errors[0])
        self.assertIn("인라인 스타일", errors[1])

    def test_absent_control_cannot_pass_with_an_identical_image(self):
        self.config["components"]["input"] = ".ui-input"
        self.assertEqual(self.render(self.html), ["검사한 화면에 대상 요소 없음: input"])

    def test_theme_and_viewport_select_independent_baselines(self):
        self.config["screens"]["wide"] = dict(self.config["screens"]["orders"], width=800, theme="dark")
        Image.new("RGB", (800, 240), "black").save(self.baseline.with_name("wide.png"))
        self.assertEqual(self.render(self.html), [])
        self.config["screens"]["wide"]["height"] = 300
        errors = self.render(self.html)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("wide: 크기 변경", errors[0])

    def test_missing_baseline_version_cannot_pass_with_an_identical_image(self):
        del self.config["browser_version"]
        with self.assertRaisesRegex(ValueError, "browser_version"):
            self.render(self.html)

    def test_state_specific_data_and_ready_condition(self):
        self.config["screens"]["empty"] = dict(self.config["screens"]["orders"], url="empty.html",
                                                 ready="main[data-state=empty]")
        empty = self.html.replace('data-state="ready"', 'data-state="loading"') + '''<script>
            requestAnimationFrame(() => {
                const main = document.querySelector('main');
                main.replaceChildren();
                document.body.style.background = 'gray';
                main.style.height = '8px';
                main.dataset.state = 'empty';
            });
        </script>'''
        (self.root / "empty.html").write_text(empty, encoding="utf-8")
        Image.new("RGB", (320, 240), "gray").save(self.baseline.with_name("empty.png"))
        self.assertEqual(self.render(self.html), [])
        self.config["browser_version"] = "0.0.0.0"
        with self.assertRaisesRegex(ValueError, "브라우저 버전 불일치"):
            self.render(self.html)

    def test_pixel_change_reports_region_without_updating_reference(self):
        before = self.baseline.read_bytes()
        errors = self.render(self.html.replace("all: unset;", "all: unset; background: #feffff;"))
        self.assertIn("픽셀 변경 영역: (0, 0, 8, 8)", errors[0])
        self.assertEqual(self.baseline.read_bytes(), before)
        actual, = (self.root / ".work/captures/design-check").glob("orders-*.png")
        with Image.open(actual) as image:
            self.assertEqual(image.getpixel((0, 0))[:3], (254, 255, 255))

    def test_missing_reference_is_not_automatically_accepted(self):
        self.baseline.unlink()
        self.assertIn("기준 이미지 없음", self.render(self.html)[0])
        self.assertFalse(self.baseline.exists())

    def test_configured_design_check_rejects_css_and_screen_regressions(self):
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        shutil.copy(ROOT / "justfile", self.root)
        scripts = self.root / "scripts"
        scripts.mkdir()
        for filename in ("docs_check", "design_check", "design_catalog", "design_compare", "design_sources", "design_implementation"):
            shutil.copy(ROOT / f"scripts/{filename}.py", scripts)
        self.page.write_text(self.html, encoding="utf-8")
        settings = f'browser_version = "{self.browser.version}"\n' + SETTINGS
        (self.root / "design-check.toml").write_text(settings, encoding="utf-8")

        def run(success, expected):
            result = subprocess.run(["just", "design-check"], cwd=self.root, capture_output=True,
                                    env=dict(os.environ, PYTHONUTF8="1"))
            output = (result.stdout + result.stderr).decode("utf-8", errors="replace")
            self.assertEqual(result.returncode == 0, success, output)
            self.assertIn(expected, output)

        run(True, "orders 검사 통과")
        self.css.write_text("main { gap: 2px }", encoding="utf-8")
        run(False, "간격 직접 지정")
        self.css.write_text("main { background: var(--ink, currentColor) }", encoding="utf-8")
        run(False, "픽셀 변경 영역")
        browser_only = f'only = "browser"\nbrowser_version = "{self.browser.version}"\n' + SETTINGS[SETTINGS.index("[components]"):]
        (self.root / "design-check.toml").write_text(browser_only, encoding="utf-8")
        self.css.unlink()
        self.page.write_text(self.html.replace('<link rel="stylesheet" href="views/orders.css">', ''), encoding="utf-8")
        run(True, "orders 검사 통과")


if __name__ == "__main__":
    unittest.main(verbosity=2)
