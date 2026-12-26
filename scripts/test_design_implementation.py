# /// script
# requires-python = ">=3.11"
# dependencies = ["markdown-it-py==4.0.0", "mdurl==0.1.2", "tinycss2==1.5.1", "playwright==1.66.0", "pillow==13.0.0"]
# ///
"""Exercise product checks in small, isolated working trees with real browser renders."""

from base64 import b64encode
from contextlib import redirect_stderr, redirect_stdout
from io import BytesIO, StringIO
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest

from PIL import Image
from playwright.sync_api import expect, sync_playwright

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
INDEX = '''| 문서 | 상태 | 화면 ID | 화면 상태 | 영역 | 시안 버전 |
| --- | --- | --- | --- | --- | --- |
'''


def png(color, dot=None, size=(40, 30)):
    image = Image.new("RGB", size, color)
    if dot:
        image.putpixel(dot, (1, 2, 3))
    output = BytesIO()
    image.save(output, "PNG")
    return output.getvalue()


def captured(name, image):
    source = b64encode(image).decode()
    return f'<img data-capture="{name}" alt="주문 목록" src="data:image/png;base64,{source}">'


class Project(unittest.TestCase):
    def setUp(self):
        parent = ROOT / ".work/tmp"
        parent.mkdir(parents=True, exist_ok=True)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=parent)))
        self.config = tomllib.loads(SETTINGS)
        self.css = self.root / "views/orders.css"
        self.css.parent.mkdir()

    def check_config(self, settings, expected, *messages, names=()):
        (self.root / "design-check.toml").write_text(settings, encoding="utf-8")
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            result = checks.main(self.root, names)
        self.assertEqual(result, expected, output.getvalue())
        for message in messages:
            self.assertIn(message, output.getvalue())

    def git(self, *args):
        return subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=test@example.org",
                                        *args], cwd=self.root, text=True).strip()

    def adopt(self, html, scope="SCR-001 | 정상 | 전체", status="Accepted"):
        """Record the mockup in Git and register that version for the given scope."""
        mockup = self.root / "docs/design/mockups/orders.html"
        mockup.parent.mkdir(parents=True, exist_ok=True)
        mockup.write_text(html, encoding="utf-8")
        if not (self.root / ".git").exists():
            self.git("init", "-q")
        files = (path.relative_to(self.root).as_posix() for path in (self.root / "docs/design").rglob("*")
                 if path.suffix in (".html", ".png"))
        self.git("update-index", "--add", "--", *files)
        commit = self.git("commit-tree", self.git("write-tree"), "-m", "mockup")
        (self.root / "docs/design/README.md").write_text(
            f"{INDEX}| [주문](mockups/orders.html) | {status} | {scope} | {commit} |\n", encoding="utf-8")
        docs_check.parse.cache_clear()
        return commit

    def source(self, image, *, region="전체", remote=False):
        design = self.root / "docs/design"
        design.mkdir(parents=True, exist_ok=True)
        (design / "DESIGN.md").write_text("""| 항목 | 값 |
| --- | --- |
| 상태 | Accepted |
| 원본 대조 | HTML |

| 제품 | 스펙 경로 | 시안 방식 | 원본 대조 | 시각 카탈로그 |
| --- | --- | --- | --- | --- |
| 모바일 | mobile/ | 설계 파일 | 직접 | 기본 |
""", encoding="utf-8")
        spec = self.root / "docs/specs/mobile/orders.md"
        spec.parent.mkdir(parents=True, exist_ok=True)
        original = design / "orders.design"
        if remote:
            document = reference = "https://design.example/orders"
            version = f"[버전]({document}?revision=42)"
            (self.root / "42.png").write_bytes(image)
        else:
            document, reference = original.name, "../../design/orders.design"
            original.write_bytes(b"ready:" + image)
            if not (self.root / ".git").exists():
                self.git("init", "-q")
            self.git("update-index", "--add", "--", "docs/design/orders.design")
            commit = self.git("commit-tree", self.git("write-tree"), "-m", "adopted")
            self.git("tag", "fixed", commit)
            version = "tag:fixed"
            original.write_bytes(b"ready:" + png("red"))
        spec.write_text(f"""| 항목 | 값 |
| --- | --- |
| 디자인 원본 | [주문]({reference}) |

| 화면 ID | 상태 | 진입 조건 |
| --- | --- | --- |
| SCR-001 | 정상 | 조회 성공 |
""", encoding="utf-8")
        self.index = design / "README.md"
        with self.index.open("a", encoding="utf-8") as index:
            index.write(f"""
| 문서 | 화면·상태 바로가기 | 상태 | 대상 화면 스펙 | 화면 ID | 화면 상태 | 영역 | 채택 근거 | 결정일 | 시안 버전 | 범위 대조 근거 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [주문]({document}) | [정상]({document}#ready) | Accepted | [주문](../specs/mobile/orders.md) | SCR-001 | 정상 | {region} | DEC-1 | 2026-01-01 | {version} | DEC-2 |
""")
        docs_check.parse.cache_clear()
        self.renderer = self.root / "source.py"
        self.renderer.write_text("""from pathlib import Path
from os import environ as env

assert env['DESIGN_SOURCE_NAME'] == 'orders'
node = env['DESIGN_SOURCE_NODE']
version = env['DESIGN_SOURCE_VERSION']
output = Path(env['DESIGN_SOURCE_OUTPUT'])
assert not output.exists()
if env['DESIGN_SOURCE_FILE']:
    assert node == Path('docs/design/orders.design').resolve().as_uri() + '#ready'
    assert version == 'tag:fixed'
    file = Path(env['DESIGN_SOURCE_FILE'])
    assert file.parent == output.parent
    key, data = file.read_bytes().split(b':', 1)
    assert key.decode() == node.split('#')[1]
else:
    assert node == 'https://design.example/orders#ready'
    assert version == 'https://design.example/orders?revision=42'
    data = Path('42.png').read_bytes()
output.write_bytes(data)
""", encoding="utf-8")
        return f"""[sources.orders]
spec = 'mobile/orders.md'
screen = 'SCR-001'
state = '정상'
command = ['{sys.executable}', 'source.py']
""" + (f"region = '{region}'\n" if region != "전체" else "")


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
        css = ".old { gap:2px; }"
        self.css.write_text(css, encoding="utf-8")
        self.git("init", "-q")
        self.git("update-index", "--add", "--", "views/orders.css")
        base = self.git("commit-tree", self.git("write-tree"), "-m", "before")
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

    def test_explicit_checks_reject_conflicts_and_unchecked_targets(self):
        for keys in ("[]", "['css', 'css']", "'css'", "['invalid']", "['css']\nonly = 'css'",
                     "['css']\n[screens.web]", "['css']\n[captures]", "['browser']\ncss = ['*.css']"):
            with self.subTest(keys=keys):
                self.check_config("checks = " + keys, 1, "checks")
        self.check_config("only = 'css'\n[sources.orders]", 1, "sources.orders")
        self.check_config("checks = ['browser']\n[sources.typo]", 1, "sources.typo")
        self.check_config("checks = ['captures']\n[sources.'../orders']", 1, "원본 이름")

    def test_missing_css_target_even_if_another_glob_matches(self):
        self.config["css"].append("elsewhere/*.css")
        with self.assertRaisesRegex(ValueError, "CSS 검사 대상 없음"):
            self.violations(".orders { gap: var(--gap); }")


class CaptureTests(Project):
    SETTINGS = "only = 'captures'\n[captures]\ncommand = ['{python}', 'render.py']\n"

    def setUp(self):
        super().setUp()
        self.settings = self.SETTINGS.format(python=sys.executable)
        self.output = self.root / "output"
        self.output.mkdir()
        # Stands in for a native renderer: it writes what the product currently looks like.
        (self.root / "render.py").write_text(
            "import os, shutil\nshutil.copytree('output', os.environ['DESIGN_CAPTURE_DIR'], dirs_exist_ok=True)\n",
            encoding="utf-8")
        self.ready = png("white")
        self.scene = f'<section id="ready" data-screen="SCR-001" data-state="정상">{captured("ready-dark", self.ready)}</section>'
        self.draft = f'<section id="error" data-screen="SCR-001" data-state="오류">{captured("error-dark", png("red"))}</section>'

    def test_adopted_capture_is_the_reference_even_after_the_mockup_is_regenerated(self):
        self.adopt(self.scene + self.draft)
        (self.output / "ready-dark.png").write_bytes(self.ready)
        self.check_config(self.settings, 0, "채택 캡처 대조 1개, 오류 0개")
        changed = png("white", dot=(3, 20))
        (self.output / "ready-dark.png").write_bytes(changed)
        (self.root / "docs/design/mockups/orders.html").write_text(
            self.scene.replace(b64encode(self.ready).decode(), b64encode(changed).decode()), encoding="utf-8")
        self.check_config(self.settings, 1, "ready-dark: 채택 시안과 다름 · docs/design/mockups/orders.html#ready",
                          "픽셀 변경 영역: (3, 20, 4, 21)", "비교 화면 .work/captures/design-check/compare.html")

    def test_missing_output_failed_command_and_empty_target_cannot_pass(self):
        self.adopt(self.scene)
        self.check_config(self.settings, 1, "ready-dark: 캡처 명령이 이미지를 만들지 않았습니다")
        (self.output / "ready-dark.png").write_bytes(self.ready)
        self.check_config(self.settings, 0, "오류 0개")
        self.check_config(self.settings.replace("render.py", "absent.py"), 1, "캡처 명령 실패")
        self.adopt(self.scene, status="Draft")
        self.check_config(self.settings, 1, "대조할 data-capture 이미지를 찾지 못했습니다")
        self.adopt(self.scene.replace("</section>", captured("ready-dark", self.ready) + "</section>"))
        self.check_config(self.settings, 1, "고유한 캡처가 아닙니다: ready-dark")

    def test_linked_capture_is_read_from_the_adopted_commit(self):
        linked = self.scene.replace(f"data:image/png;base64,{b64encode(self.ready).decode()}",
                                    "../captures/ready-dark.png?v=1")
        self.adopt(linked)
        self.check_config(self.settings, 1, "ready-dark.png 파일이 없습니다")
        image = self.root / "docs/design/captures/ready-dark.png"
        image.parent.mkdir()
        image.write_bytes(self.ready)
        self.adopt(linked)
        changed = png("white", dot=(3, 20))
        image.write_bytes(changed)
        (self.output / "ready-dark.png").write_bytes(self.ready)
        self.check_config(self.settings, 0, "채택 캡처 대조 1개, 오류 0개")
        (self.output / "ready-dark.png").write_bytes(changed)
        self.check_config(self.settings, 1, "ready-dark: 채택 시안과 다름", "픽셀 변경 영역: (3, 20, 4, 21)")
        image.write_text("version https://git-lfs.github.com/spec/v1\n", encoding="utf-8")
        self.adopt(linked)
        self.check_config(self.settings, 1, "Git LFS 파일은 읽지 않습니다")
        self.adopt(linked.replace("../captures/", "https://example.org/"))
        self.check_config(self.settings, 1, "저장소 안의 PNG 캡처가 아닙니다")

    def test_unreadable_adopted_version_is_not_judged_by_the_current_file(self):
        self.adopt(self.scene + self.draft)
        (self.output / "ready-dark.png").write_bytes(self.ready)
        (self.root / "docs/design/mockups/orders.html").write_text(self.scene.partition("<img")[0], encoding="utf-8")
        index = self.root / "docs/design/README.md"
        adopted = index.read_text(encoding="utf-8")
        for version, expected, message in (("0" * 40, 1, "채택 버전을 로컬 Git에서 읽을 수 없습니다"),
                                           ("[v1](https://example.org/v1)", 0, "수동 대조 필요")):
            index.write_text(f"{adopted}| [주문](mockups/orders.html) | Accepted | SCR-001 | 오류 | 전체 | {version} |\n",
                             encoding="utf-8")
            docs_check.parse.cache_clear()
            self.check_config(self.settings, expected, message)

    def test_malformed_screens_are_a_setting_error_even_with_a_screen_name(self):
        self.check_config('only = "browser"\nscreens = 1\n[components]\nbutton = ".ui-button"\n', 1,
                          "screens에 실제 화면", names=["orders"])

    def test_named_captures_limit_the_run_but_unknown_names_fail(self):
        (self.root / "render.py").write_text(
            "import os, shutil\nfor name in os.environ['DESIGN_CAPTURE_NAMES'].split():\n"
            "    shutil.copy(f'output/{name}.png', os.environ['DESIGN_CAPTURE_DIR'])\n", encoding="utf-8")
        light = png("gray")
        self.adopt(self.scene.replace("</section>", captured("ready-light", light) + "</section>"))
        (self.output / "ready-dark.png").write_bytes(self.ready)
        (self.output / "ready-light.png").write_bytes(png("red"))
        self.check_config(self.settings, 0, "일부 화면만 검사", "채택 캡처 대조 1개, 오류 0개", names=["ready-dark"])
        self.check_config(self.settings, 1, "검사 대상에 없는 화면 이름: ready", names=["ready-dark", "ready"])
        self.check_config(self.settings, 1, "ready-light: 채택 시안과 다름", "채택 캡처 대조 2개, 오류 1개")

    def test_native_source_uses_tag_and_combines_with_html_and_css(self):
        self.adopt(self.scene)
        source = self.source(self.ready)
        settings = self.settings.replace("only = 'captures'", "checks = ['css', 'captures']\n"
                                         "css = ['views/*.css']\nprotected = ['ui-button']") + source
        self.css.write_text("main { color: var(--ink) }", encoding="utf-8")
        (self.output / "orders.png").write_bytes(self.ready)
        (self.output / "ready-dark.png").write_bytes(self.ready)
        self.check_config(settings, 0, "CSS 1개", "채택 캡처 대조 2개, 오류 0개")
        (self.output / "orders.png").write_bytes(png("red"))
        self.check_config(settings, 1, "orders: 채택 시안과 다름", "orders.design#ready", "tag:fixed")
        self.renderer.write_text("raise SystemExit(5)", encoding="utf-8")
        self.check_config(settings, 0, "채택 캡처 대조 1개", names=["ready-dark"])
        self.check_config(settings.replace("sources.orders", "sources.ready-dark"), 1, "data-capture 이름이 겹칩니다")
        self.css.write_text("main { color: red }", encoding="utf-8")
        self.check_config(settings, 1, "색상 직접 지정", names=["ready-dark"])

    def test_source_only_named_capture_does_not_start_browser(self):
        settings = self.settings.replace("only = 'captures'", "checks = ['browser', 'captures']") + self.source(self.ready)
        settings += "[screens.web]\nurl = 'missing.html'\n[sources.web]\nstate = 'unavailable'\n"
        (self.output / "orders.png").write_bytes(self.ready)
        self.check_config(settings, 0, "채택 캡처 대조 1개", names=["orders"])
        self.check_config(settings, 1, "검사 대상에 없는 화면 이름", names=["unknown"])

    def test_missing_decisions_scope_and_source_mismatch_fail_closed(self):
        settings = self.settings + self.source(self.ready)
        (self.output / "orders.png").write_bytes(self.ready)
        index = self.index.read_text(encoding="utf-8")
        (self.index.parent / "other.design").write_bytes(b"other")
        for old, new, message in (
                ("Accepted", "Draft", "Accepted 행"), ("tag:fixed", "tag:absent", "채택 버전"),
                ("tag:fixed", "[고정](https://example.org/v1)", "커밋 해시"),
                ("DEC-2", "없음", "범위 대조 근거"), ("DEC-1", "없음", "채택 근거"),
                ("orders.design#ready", "other.design#ready", "노드 링크"),
                ("[주문](orders.design)", "[주문](other.design)", "디자인 원본과 다릅니다"),
                ("전체", "검색", "Accepted 행"), ("", "", "Accepted 행")):
            with self.subTest(new=new):
                self.index.write_text(index.replace(old, new) if old else index + index, encoding="utf-8")
                docs_check.parse.cache_clear()
                self.check_config(settings, 1, message)
        self.index.write_text(index, encoding="utf-8")
        docs_check.parse.cache_clear()
        self.check_config(settings + "region = '없는 영역'\n", 1, "Accepted 행")
        self.check_config(settings.replace("mobile/orders.md", "../orders.md"), 1, "상대 경로")
        design = self.index.parent / "DESIGN.md"
        design.write_text("| 항목 | 값 |\n| --- | --- |\n| 원본 대조 | HTML |\n", encoding="utf-8")
        docs_check.parse.cache_clear()
        self.check_config(settings, 1, "원본 대조가 '직접'")

    def test_missing_file_in_adopted_commit_does_not_fall_back_to_worktree(self):
        settings = self.settings + self.source(self.ready)
        self.git("update-index", "--force-remove", "--", "docs/design/orders.design")
        commit = self.git("commit-tree", self.git("write-tree"), "-m", "without design")
        self.index.write_text(self.index.read_text(encoding="utf-8").replace("tag:fixed", commit), encoding="utf-8")
        docs_check.parse.cache_clear()
        self.check_config(settings, 1, "orders.design 파일이 없습니다")

    def test_remote_version_is_verified_by_renderer_and_never_defaults_to_live_url(self):
        settings = self.settings + self.source(self.ready, remote=True)
        (self.output / "orders.png").write_bytes(self.ready)
        self.check_config(settings, 0, "원격 고정 버전은 프로젝트 렌더러가 확인")
        index = self.index.read_text(encoding="utf-8")
        for link in ("", "#ready"):
            self.index.write_text(index.replace("?revision=42", link), encoding="utf-8")
            docs_check.parse.cache_clear()
            self.check_config(settings, 1, "HTTPS 고정 버전 링크")

    def test_source_renderer_requires_fresh_valid_output_and_success(self):
        settings = self.settings + self.source(self.ready)
        (self.output / "orders.png").write_bytes(self.ready)
        self.check_config(settings, 0, "채택 캡처 대조 1개")
        self.check_config(settings.replace(f"'{sys.executable}', 'source.py'", "'missing-renderer-executable'"),
                          1, "sources.orders: 실행 명령을 찾을 수 없습니다")
        for code, message in (("raise SystemExit(5)", "원본 렌더링 명령 실패: 종료 코드 5"),
                              ("", "PNG 파일을 만들지 않았습니다"),
                              ("import os, pathlib\npathlib.Path(os.environ['DESIGN_SOURCE_OUTPUT']).write_bytes(b'bad')",
                               "PNG 파일이 올바르지 않습니다")):
            self.renderer.write_text(code, encoding="utf-8")
            self.check_config(settings, 1, message)

    def test_separate_changes_are_reported_as_separate_regions(self):
        before, after = Image.new("RGB", (40, 60), "white"), Image.new("RGB", (40, 60), "white")
        after.paste("black", (2, 3, 10, 9))
        after.paste("black", (20, 40, 30, 45))
        images = []
        for image in (before, after):
            output = BytesIO()
            image.save(output, "PNG")
            images.append(output.getvalue())
        self.assertEqual(checks.image_difference(*images)[1], [(2, 3, 10, 9), (20, 40, 30, 45)])


class BrowserProject(Project):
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
        self.report = []
        return checks.check_screens(self.browser, self.root, self.config, self.report)


class AdoptedMockupTests(BrowserProject):
    STYLE = '''<style>body { margin: 0; font: 16px/20px sans-serif }
        button { display: block; box-sizing: border-box; width: 80px; height: 30px; padding: 0; border: 0; font: inherit }
        p { margin: 0 } .mockup-tools { height: 13.5px }</style>'''
    BODY = '<button data-component="Button">검색</button><p>주문 12건</p><p>합계 30,000원</p>'

    def setUp(self):
        super().setUp()
        self.baseline.unlink()
        self.product = f'<!doctype html>{self.STYLE}<main data-state="ready">{self.BODY}</main>'
        self.mockup = (f'<!doctype html>{self.STYLE}<div class="mockup-tools">목차</div>'
                       f'<section id="error" data-screen="SCR-001" data-state="오류">조회 오류</section>'
                       f'<section id="ready" data-screen="SCR-001" data-state="정상">{self.BODY}</section>')
        self.screen = self.config["screens"]["orders"]
        self.screen["mockup"] = "docs/design/mockups/orders.html#ready"

    def test_difference_names_the_changed_element_and_groups_what_it_pushed_down(self):
        self.adopt(self.mockup)
        self.assertEqual(self.render(self.product), [])
        taller = self.product.replace("height: 30px", "height: 36px")
        # Regenerating the mockup from the changed product must not hide the difference.
        (self.root / "docs/design/mockups/orders.html").write_text(
            self.mockup.replace("height: 30px", "height: 36px"), encoding="utf-8")
        error, = self.render(taller)
        self.assertIn('Button "검색": 높이 30 → 36px\n', error)
        self.assertIn('위치 이동: p "주문 12건"부터 연속한 2개 (가로 +0px, 세로 +6px)', error)
        self.assertIn("크기 변경: (320, 70) → (320, 76)", error)

    def test_different_markup_is_paired_by_label_and_missing_elements_are_named(self):
        self.adopt(self.mockup.replace(self.BODY, self.BODY.replace(' data-component="Button"', '')))
        nested = self.product.replace(">검색<", "><span>검색</span><")
        self.assertEqual(self.render(nested), [])
        error, = self.render(self.product.replace("<p>주문 12건</p>", '<p style="color:#010101">주문 13건</p>'))
        self.assertIn('p "주문 12건": 구현에 없음', error)
        self.assertIn('p "주문 13건": 시안에 없음', error)

    def test_only_the_adopted_scope_can_be_an_implementation_reference(self):
        self.adopt(self.mockup, scope="SCR-001 | 오류 | 전체")
        with self.assertRaisesRegex(ValueError, "채택된 장면이 아닙니다"):
            self.render(self.product)
        self.adopt(self.mockup, status="Draft")
        with self.assertRaisesRegex(ValueError, "채택된 장면이 아닙니다"):
            self.render(self.product)

    def test_partial_area_and_approved_difference_still_need_a_baseline(self):
        version = self.adopt(self.mockup)
        self.screen["area"] = "main"
        self.assertIn("기준 이미지 없음", self.render(self.product)[0])
        del self.screen["area"]
        recolored = self.product.replace("<p>주문", '<p style="color:#010101">주문')
        self.screen["approved_difference"] = {"version": version, "review": "DEC-7"}
        errors = self.render(recolored)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("기준 이미지 없음", errors[0])
        self.assertEqual(self.report[0]["approved"], "DEC-7")
        self.adopt(self.mockup + "<!-- 새 버전 -->")
        self.assertIn("차이를 승인한 시안 버전이 다릅니다", self.render(recolored)[0])
        self.screen["approved_difference"]["version"] = self.adopt(self.mockup)
        self.assertIn("approved_difference를 제거하세요", self.render(self.product)[0])

    def test_theme_selection_must_match_the_mockup_and_unknown_settings_fail(self):
        self.adopt(self.mockup.replace("목차", '''<select id="mockup.theme"><option>기본<option>다크</select>
            <script>document.querySelector('select').onchange = event => document.body.style.color = event.target.value === '다크' ? '#fff' : ''</script>'''))
        with self.assertRaisesRegex(ValueError, "mockup_theme"):
            self.render(self.product)
        self.screen["mockup_theme"] = "기본"
        self.assertEqual(self.render(self.product), [])
        self.screen["mockup_theme"] = "다크"
        self.assertIn('p "주문 12건" 외 1개: color rgb(255, 255, 255) → rgb(0, 0, 0)\n', self.render(self.product)[0])
        self.screen["mokup_theme"] = "다크"
        with self.assertRaisesRegex(ValueError, "지원하지 않는 설정: mokup_theme"):
            self.render(self.product)

    def test_html_scene_shows_a_linked_capture_of_its_region(self):
        image = self.root / "docs/design/captures/map.png"
        image.parent.mkdir(parents=True)
        image.write_bytes(png("red"))
        shot = '<img alt="지도" src="{}">'
        self.adopt(self.mockup.replace("</p></section>", '</p><div id="map" data-screen="SCR-001" data-state="정상" '
                   f'data-region="지도">{shot.format("../captures/map.png?v=1").replace("<img", "<img data-capture=map")}'
                   "</div></section>"))
        page = self.product.replace("</p></main>", f'</p><div>{shot.format("docs/design/captures/map.png")}</div></main>')
        self.assertEqual(self.render(page), [])
        image.write_bytes(png("blue"))
        self.assertIn("픽셀 변경 영역", self.render(page)[0])

    def test_captured_scene_is_compared_with_the_page_and_shown_in_the_report(self):
        self.page.write_text(self.product, encoding="utf-8")
        page = self.browser.new_page(viewport={"width": 320, "height": 240}, locale="ko-KR")
        self.addCleanup(page.close)
        page.goto(self.page.as_uri())
        image = page.locator("body").screenshot()
        self.adopt(f'<section id="ready" data-screen="SCR-001" data-state="정상">{captured("orders", image)}</section>')
        settings = (f'only = "browser"\nbrowser_version = "{self.browser.version}"\n'
                    + SETTINGS[SETTINGS.index("[components]"):] + f'mockup = "{self.screen["mockup"]}"\n')

        def run(html, expected, *messages):
            self.page.write_text(html, encoding="utf-8")
            result = subprocess.run([sys.executable, "-B", "-c", "import sys; from pathlib import Path; "
                                     "import design_implementation as d; sys.exit(d.main(Path(sys.argv[1])))", str(self.root)],
                                    cwd=ROOT / "scripts", capture_output=True, env=dict(os.environ, PYTHONUTF8="1"))
            output = (result.stdout + result.stderr).decode("utf-8", errors="replace")
            self.assertEqual(result.returncode, expected, output)
            for message in messages:
                self.assertIn(message, output)

        (self.root / "design-check.toml").write_text(settings, encoding="utf-8")
        run(self.product, 0, "채택 시안 대조 1/1개 화면")
        run(self.product.replace("검색", "조회"), 1, "orders: 채택 시안과 다름", "픽셀 변경 영역")
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto((self.root / ".work/captures/design-check/compare.html").as_uri())
        expect(page.get_by_role("heading", name="orders · 다름")).to_be_visible()
        expect(page.locator(".panes img")).to_have_count(2)
        page.get_by_label("차이만").check()
        expect(page.locator(".region")).to_have_count(1)
        page.get_by_label("겹쳐 보기").check()
        page.get_by_label("구현 불투명도").fill("0")
        expect(page.locator(".panes img").nth(1)).to_have_css("opacity", "0")
        self.assertEqual(errors, [])


class BrowserTests(BrowserProject):
    def test_direct_browser_uses_pinned_source_instead_of_stored_baseline(self):
        self.config.update(tomllib.loads(self.source(png("white", size=(320, 240)))))
        self.baseline.unlink()
        self.assertEqual(self.render(self.html), [])
        self.assertEqual(self.report[0]["version"], "tag:fixed")
        self.baseline.write_bytes(png("red"))
        self.assertEqual(self.render(self.html), [])
        errors = self.render(self.html.replace("all: unset;", "all: unset; background: red;"))
        self.assertIn("픽셀 변경 영역: (0, 0, 8, 8)", errors[0])
        self.assertIn("공통 요소", self.render(self.html.replace('data-component="Button"', ""))[0])
        self.config["screens"]["orders"]["mockup"] = "mockups/orders.html#ready"
        with self.assertRaisesRegex(ValueError, "sources와 HTML"):
            self.render(self.html)

    def test_direct_browser_region_requires_implementation_selector(self):
        self.config.update(tomllib.loads(self.source(png("white", size=(8, 8)), region="버튼")))
        with self.assertRaisesRegex(ValueError, "screens.orders.area"):
            self.render(self.html)
        self.config["screens"]["orders"]["area"] = "#buy"
        self.assertEqual(self.render(self.html), [])

    def test_identical_pixels_do_not_hide_duplicate_controls_and_overrides(self):
        self.assertEqual(self.render(self.html), [])
        errors = self.render(self.html.replace('data-component="Button"', 'style="color:inherit"'))
        self.assertEqual(len(errors), 2, errors)
        self.assertIn("미사용", errors[0])
        self.assertIn("button#buy", errors[0])
        self.assertIn("인라인 스타일", errors[1])

    def test_named_screen_skips_other_screens_but_keeps_its_own_checks(self):
        self.config["screens"]["wide"] = dict(self.config["screens"]["orders"], width=800)
        self.config["components"]["input"] = ".ui-input"
        self.page.write_text(self.html, encoding="utf-8")
        self.assertEqual(checks.check_screens(self.browser, self.root, self.config, [], {"orders"}), [])
        self.assertIn("기준 이미지 없음", checks.check_screens(self.browser, self.root, self.config, [], {"wide"})[0])
        self.assertEqual(len(checks.check_screens(self.browser, self.root, self.config, [])), 2)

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
        for filename in ("docs_check.py", "design_check.py", "design_catalog.py", "design_compare.py", "design_sources.py",
                         "design_implementation.py", "design_adopted.py", "design_report.html", "catalog.css"):
            shutil.copy(ROOT / "scripts" / filename, scripts)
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
