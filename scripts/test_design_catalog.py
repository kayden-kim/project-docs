# /// script
# requires-python = ">=3.11"
# dependencies = ["markdown-it-py==4.0.0", "mdurl==0.1.2", "PyYAML==6.0.3"]
# ///
"""Exercise the catalog against a disposable copy of the example project."""

from base64 import b64encode
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from html.parser import HTMLParser
from io import StringIO
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

if __name__ == "__main__":
    sys.dont_write_bytecode = True

import design_catalog
import docs_check
from design_sources import Sources
from design_compare import comparison


ROOT = Path(__file__).resolve().parents[1]
ENTRY = "[디자인 예시](catalog/index.html)"
MINIMAL = '''---
name: '기호 & "인용" </script><p>본문 안의 예시</p>'
colors:
  text: "#111111"
---

| 항목 | 값 |
| --- | --- |
| 상태 | Draft |
| 토큰 원본 | 이 문서의 YAML |

| 선택 ID | 이름 | 기본 조합 | 시각 예시 |
| --- | --- | --- | --- |
| LAY-001 | 목록 | 본문 | [목록](List.html) |

| 항목 | 기준 |
| --- | --- |
| 용도 | 선택 |
| 시각 예시 | [선택](Select.html) |
| 필수 조합 | primary:default |
'''


class PageText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_script = False
        self.visible = []

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self.in_script = True

    def handle_endtag(self, tag):
        if tag == "script":
            self.in_script = False

    def handle_data(self, data):
        if not self.in_script:
            self.visible.append(data)


class CatalogProject(unittest.TestCase):
    def setUp(self):
        tmp = ROOT / ".work/tmp"
        tmp.mkdir(parents=True, exist_ok=True)
        project = tempfile.TemporaryDirectory(prefix="catalog-test-", dir=tmp)
        self.addCleanup(project.cleanup)
        self.root = Path(project.name)
        self.folder = self.root / "docs/design"
        self.published = self.folder / "catalog"
        self.review = self.root / ".work/tmp/design-compare"
        shutil.copytree(ROOT / "scripts/catalog-example", self.folder)
        self.design = self.folder / "DESIGN.md"
        self.draft = self.design.read_text(encoding="utf-8").replace(
            "| 시각 카탈로그 | 없음 |", f"| 시각 카탈로그 | {ENTRY} |")
        self.accepted = self.draft.replace("| 상태 | Draft |", "| 상태 | Accepted |")
        (self.folder / "README.md").write_text(ENTRY, encoding="utf-8")

    def git(self, *args):
        return subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=test@example.org",
                                        *args], cwd=self.root, text=True).strip()

    def snapshot(self, ref="HEAD"):
        if not (self.root / ".git").exists():
            self.git("init", "-q", "-b", "main")
        files = (p.relative_to(self.root).as_posix() for p in self.folder.rglob("*") if p.is_file())
        self.git("update-index", "--add", "--", *files)
        commit = self.git("commit-tree", self.git("write-tree"), "-m", "catalog")
        self.git("update-ref", ref, commit)
        return commit

    def catalog_data(self):
        html = (self.published / "components.html").read_text(encoding="utf-8")
        return json.JSONDecoder().raw_decode(html.split("const data = ", 1)[1])[0]

    def run_catalog(self, error=None, **options):
        docs_check.parse.cache_clear()
        output = StringIO()
        with redirect_stderr(output), redirect_stdout(output):
            result = design_catalog.main(self.root, **options)
        self.assertEqual(result, int(error is not None), output.getvalue())
        if error:
            self.assertIn(error, output.getvalue())
        return output.getvalue()


class DirectCatalogTests(CatalogProject):
    def set_source(self, url, status="Accepted"):
        self.design.write_text(
            f"| 항목 | 값 |\n| --- | --- |\n| 상태 | {status} |\n"
            f"| 원본 대조 | 직접 |\n| 시각 카탈로그 | [원본]({url}) |\n", encoding="utf-8")
        (self.folder / "README.md").write_text(f"공통 기준: [카탈로그]({url})", encoding="utf-8")

    def test_source_only_checks_links_and_redirects_html_commands(self):
        url = "https://www.figma.com/design/abc/shop?node-id=1-2"
        self.set_source(url)
        output = self.run_catalog(check=True)
        self.assertIn("시각 대조가 필요", output)
        for options in ({}, {"mockups": True}, {"compare": "HEAD"}):
            with self.subTest(options=options):
                self.run_catalog(url, **options)
        self.assertFalse(self.published.exists())
        self.assertFalse((self.folder / "mockups").exists())
        self.assertFalse(self.review.exists())

    def test_index_must_link_the_same_frame(self):
        self.set_source("https://design.example.org/#/view?frame=1", "Draft")
        (self.folder / "README.md").write_text("[다른 장면](https://design.example.org/#/view?frame=2)",
                                              encoding="utf-8")
        self.run_catalog("README.md", check=True)

    def test_local_source_must_exist_and_can_use_equivalent_paths(self):
        self.set_source("shop.fig#components")
        self.run_catalog("시각 카탈로그", check=True)
        (self.folder / "shop.fig").touch()
        (self.folder / "README.md").write_text("[공통](./shop.fig#components)", encoding="utf-8")
        self.run_catalog(check=True)

    def test_invalid_mode_fails_instead_of_publishing_html(self):
        self.design.write_text(self.draft.replace("| 상태 |", "| 원본 대조 | Figma |\n| 상태 |"), encoding="utf-8")
        self.run_catalog("원본 대조")
        self.assertFalse(self.published.exists())

    def test_html_comparison_points_to_direct_base_instead_of_reading_tokens(self):
        url = "https://design.example.org/workspace#catalog"
        self.set_source(url)
        base = self.snapshot()
        self.design.write_text(self.accepted, encoding="utf-8")
        self.run_catalog(url, compare=base)
        self.assertFalse((self.review / "compare.html").exists())


class MixedCatalogTests(CatalogProject):
    remote = "[공통](https://design.example.org/workspace#catalog)"

    def configure(self, default, product, *, mode="직접", override="HTML", styles=True):
        text = self.accepted if styles else f"| 항목 | 값 |\n| --- | --- |\n| 상태 | Accepted |\n| 시각 카탈로그 | {ENTRY} |\n"
        if mode:
            text = text.replace("| 상태 | Accepted |", f"| 상태 | Accepted |\n| 원본 대조 | {mode} |")
        text = text.replace(ENTRY, default)
        text += ("\n\n| 제품 | 스펙 경로 | 시안 방식 | 원본 대조 | 시각 카탈로그 |\n"
                 "| --- | --- | --- | --- | --- |\n"
                 f"| 모바일 | mobile/ | 앱 캡처 | {override} | {product} |\n")
        self.design.write_text(text, encoding="utf-8")
        index = self.folder / "README.md"
        index.write_text(default if product == "기본" else f"{default}\n\n{product}", encoding="utf-8")
        return index

    def screen(self, product, *, fragment=True):
        specs = self.root / "docs/specs" / product
        specs.mkdir(parents=True)
        text = ("| 항목 | 값 |\n| --- | --- |\n"
                f"| HTML 시안 | [주문](../../design/mockups/{product}/orders.html) |\n")
        if fragment:
            text += "| HTML 시안 원본 | [장면](../../design/orders.html) |\n"
        (specs / "orders.md").write_text(text, encoding="utf-8")
        return self.folder / "mockups" / product / "orders.html"

    def test_html_product_can_bootstrap_shared_catalog_and_compare_only_its_generated_pages(self):
        index = self.configure(self.remote, ENTRY)
        self.run_catalog()
        base = self.snapshot()
        self.assertIn("design.example.org", self.run_catalog(compare=base))
        self.assertTrue((self.review / "compare.html").is_file())
        index.write_text(self.remote, encoding="utf-8")
        self.run_catalog("catalog/index.html", check=True)
        index.write_text(ENTRY, encoding="utf-8")
        self.run_catalog("design.example.org", check=True)
        index.write_text(f"{ENTRY}\n\n{self.remote}", encoding="utf-8")
        self.run_catalog(check=True)
        (self.published / "layouts.html").unlink()
        self.run_catalog("layouts.html", check=True)

    def test_html_override_reuses_remote_without_copy_or_tokens_for_manual_screen(self):
        self.git("init", "-q")
        self.configure(self.remote, "기본", styles=False)
        manual = self.screen("mobile", fragment=False)
        manual.parent.mkdir(parents=True)
        manual.write_text("<main>직접 작성</main>", encoding="utf-8")
        self.run_catalog(check=True)
        self.run_catalog(mockups=True)
        self.assertEqual(manual.read_text(encoding="utf-8"), "<main>직접 작성</main>")
        self.run_catalog("design.example.org")
        self.run_catalog("design.example.org", compare="HEAD")
        self.assertFalse(self.published.exists())

    def test_only_html_specs_generate_and_check_fragments_even_with_external_catalog(self):
        self.git("init", "-q")
        mobile = self.screen("mobile")
        desktop = self.screen("desktop")
        self.configure(self.remote, "기본", styles=False)
        self.run_catalog("토큰 원본", mockups=True)
        self.configure(self.remote, "기본")
        self.run_catalog(mockups=True)
        self.assertIn("colors.primary", mobile.read_text(encoding="utf-8"))
        self.assertFalse(desktop.exists())
        self.run_catalog(check=True)
        mobile.write_text("보존", encoding="utf-8")
        self.run_catalog("orders.html", check=True)
        self.configure(self.remote, "기본", mode="HTML", override="직접")
        self.run_catalog(mockups=True)
        self.run_catalog(check=True)
        self.assertEqual(mobile.read_text(encoding="utf-8"), "보존")
        self.assertTrue(desktop.is_file())
        self.assertFalse(self.published.exists())

    def test_only_resolved_direct_screens_do_not_activate_unmatched_html_default(self):
        self.git("init", "-q")
        specs = self.root / "docs/specs"
        (specs / "mobile").mkdir(parents=True)
        (specs / "mobile/orders.md").write_text(
            f"| 항목 | 값 |\n| --- | --- |\n| 디자인 원본 | {self.remote} |\n", encoding="utf-8")
        (specs / "service.md").write_text(
            "| 항목 | 값 |\n| --- | --- |\n| HTML 시안 | 없음 |\n| 디자인 원본 | 없음 |\n",
            encoding="utf-8")
        for mode in (None, "HTML"):
            with self.subTest(mode=mode):
                self.configure(ENTRY, self.remote, mode=mode, override="직접", styles=False)
                self.run_catalog(check=True)
                self.run_catalog("직접 대조", mockups=True)
                self.run_catalog("직접 대조")
                self.assertFalse(self.published.exists())
        self.configure(self.remote, "기본", mode=None, override="직접", styles=False)
        self.run_catalog(check=True)
        self.screen("shop")
        self.run_catalog("catalog/index.html", check=True)
        self.configure(ENTRY, self.remote, mode=None, override="직접")
        self.run_catalog()
        self.run_catalog(mockups=True)
        self.run_catalog(check=True)
        self.assertTrue((self.folder / "mockups/shop/orders.html").is_file())

    def test_local_override_requires_file_and_matching_readme_anchor(self):
        index = self.configure(ENTRY, "[모바일](app.fig#button)", mode=None, override="직접")
        self.run_catalog("시각 카탈로그", check=True)
        (self.folder / "app.fig").touch()
        self.run_catalog()
        index.write_text(f"{ENTRY}\n\n[모바일](app.fig#input)", encoding="utf-8")
        self.run_catalog("README.md", check=True)
        index.write_text(f"{ENTRY}\n\n[모바일](./app.fig#button)", encoding="utf-8")
        self.run_catalog(check=True)

    def test_remote_default_requires_explicit_mode_and_cannot_be_compared_as_local_base(self):
        self.configure(self.remote, "기본", mode=None)
        self.run_catalog("catalog/index.html", check=True)
        self.configure(self.remote, "기본", mode="HTML", styles=False)
        self.run_catalog(check=True)
        base = self.snapshot()
        self.configure(ENTRY, "기본", mode="HTML")
        self.run_catalog("design.example.org", compare=base)
        self.assertFalse((self.review / "compare.html").exists())


class CatalogTests(CatalogProject):
    def compare_draft(self, text, base):
        self.design.write_text(text.replace("| 상태 | Accepted |", f"| 상태 | Draft |\n| 이전 채택 커밋 | {base} |"),
                               encoding="utf-8")
        self.run_catalog(compare=base)
        page = (self.review / "compare.html").read_text(encoding="utf-8")
        return json.JSONDecoder().raw_decode(page.split("const data = ", 1)[1])[0]

    def test_notation_and_exceptions_come_from_definitions_and_other_source_edits_are_flagged(self):
        exception = ("\n### 예외\n\n| ID | 대상 스펙 | 화면 ID | 대상과 범위 | 예외 기준 | 이유·채택 근거 | 재검토 조건 |\n"
                     "| --- | --- | --- | --- | --- | --- | --- |\n"
                     "| DESIGN-EX-001 | [주문](../specs/orders.md) | SCR-001 | 요약 표 | 넓은 표 | 결정 D-1 | 표 개편 시 |\n")
        self.design.write_text(self.accepted, encoding="utf-8")
        self.run_catalog()
        base = self.snapshot()

        def summary(text):
            payload = self.compare_draft(text, base)
            self.assertEqual(payload["changes"], [])
            return payload["documentRules"], payload["reviewSource"]

        self.assertEqual(summary(self.accepted), ([], False))
        notation = (self.accepted.replace("`128400` → `128,400원`", "`128400` → `128,400 원`")
                    .replace("| 주문번호 |", "| 주문 번호 |")
                    .replace("- 표시 시간대: `Asia/Seoul`. 상단 바에 ‘한국 시간 기준’을 표시한다.\n", ""))
        groups, review = summary(notation)
        self.assertFalse(review)
        self.assertEqual([group["name"] for group in groups], ["공통 표기"])
        rules = {rule["name"]: rule for rule in groups[0]["rules"]}
        self.assertEqual({name: (rule["before"] is None, rule["after"] is None) for name, rule in rules.items()},
                         {"표시 시간대": (False, True), "금액 (주문 목록)": (False, False),
                          "주문번호": (False, True), "주문 번호": (True, False)})
        self.assertEqual(rules["표시 시간대"]["before"], "`Asia/Seoul`. 상단 바에 ‘한국 시간 기준’을 표시한다.")
        self.assertEqual(rules["금액 (주문 목록)"]["after"],
                         "기본 표기와 전환 조건: 세 자리마다 `,`를 넣고 `원`을 붙인다.\n"
                         "입력 → 화면 표시 예시: `128400` → `128,400 원`")
        # The base predates the exception table: adding the section is an exception change only.
        groups, review = summary(self.accepted + exception)
        self.assertFalse(review)
        self.assertEqual([(g["name"], [(r["name"], r["before"]) for r in g["rules"]]) for g in groups],
                         [("디자인 예외", [("DESIGN-EX-001", None)])])
        self.assertIn("대상 스펙: [주문](../specs/orders.md)", groups[0]["rules"][0]["after"])

        self.design.write_text(self.accepted + exception, encoding="utf-8")
        base = self.snapshot()
        moved = exception.replace("orders.md", "returns.md")
        groups, review = summary(self.accepted + moved)
        self.assertFalse(review)
        [rule] = groups[0]["rules"]
        self.assertIn("orders.md", rule["before"])
        self.assertIn("returns.md", rule["after"])
        self.assertEqual(summary(self.accepted + exception), ([], False))
        usage = self.accepted.replace("[목록 검색에서 보기](PAT-001.html), [주문 목록에서 보기](LAY-001.html)",
                                      "[주문 목록에서 보기](LAY-001.html)")
        motion = ("\n### 모션\n\n| 대상 | 목적 | 토큰·사용 조건 | 움직임 감소 설정에서의 표현 |\n| --- | --- | --- | --- |\n"
                  "| Button | 눌림 확인 | 짧은 전환 | 사용하지 않음 |\n")
        for text in (usage + exception, self.accepted + exception + motion):
            self.assertEqual(summary(text), ([], True))
        detail = self.folder / "components/Input.md"
        definition = detail.read_text(encoding="utf-8")
        detail.write_text(definition.replace("[목록 검색에서 보기](../PAT-001.html), ", ""), encoding="utf-8")
        self.assertEqual(summary(self.accepted + exception), ([], True))

    def test_draft_without_product_code_or_patterns_keeps_examples_inside_the_viewer(self):
        self.design.write_text(MINIMAL.replace("| 상태 | Draft |", f"| 상태 | Draft |\n| 시각 카탈로그 | {ENTRY} |"),
                               encoding="utf-8")
        (self.folder / "List.html").write_text("<main>목록</main>", encoding="utf-8")
        (self.folder / "Select.html").write_text(
            '<button data-variant="primary" data-state="default" title="A &amp; B">선택 &lt;/script&gt;</button>',
            encoding="utf-8")
        self.run_catalog()
        page = PageText()
        page.feed((self.published / "components.html").read_text(encoding="utf-8"))
        page.close()
        self.assertNotIn("본문 안의 예시", "".join(page.visible))
        self.assertFalse((self.root / ".work").exists())
        self.run_catalog(check=True)
        self.run_catalog("채택 후", mockups=True)
        (self.folder / "Select.html").unlink()
        self.run_catalog("Select.html")
        self.run_catalog("Select.html", check=True)

    def test_linked_output_cannot_overwrite_a_source_or_publish_partial_results(self):
        self.design.write_text(self.accepted, encoding="utf-8")
        self.published.mkdir()
        source = self.folder / "Button.html"
        original = source.read_bytes()
        (self.published / "layouts.html").hardlink_to(source)
        self.run_catalog("출력 경로")
        self.assertEqual(source.read_bytes(), original)
        self.assertFalse((self.published / "index.html").exists())

    def test_direct_edit_keeps_the_approved_revision_even_when_head_is_a_draft(self):
        self.design.write_text(self.accepted, encoding="utf-8")
        self.run_catalog()
        base = self.snapshot()
        self.design.write_text(self.draft.replace("| 상태 | Draft |",
                               f"| 상태 | Draft |\n| 이전 채택 커밋 | {base} |"), encoding="utf-8")
        self.run_catalog("index.html", check=True)
        self.run_catalog("Accepted가 아닙니다", compare=self.snapshot())  # Stale Accepted catalog, Draft definition.
        with (self.folder / "Button.html").open("a", encoding="utf-8") as button:
            button.write('<button disabled>승인 대기</button>')
        self.run_catalog()
        self.run_catalog(check=True)
        self.snapshot()
        self.run_catalog("Accepted가 아닙니다", compare="HEAD")
        self.run_catalog(compare=base)
        self.assertIn("승인 대기", (self.published / "components.html").read_text(encoding="utf-8"))
        self.assertIn("승인 대기", (self.review / "after/components.html").read_text(encoding="utf-8"))
        self.assertNotIn("승인 대기", (self.review / "before/components.html").read_text(encoding="utf-8"))
        summary = (self.review / "compare.html").read_text(encoding="utf-8")
        self.assertIn(base, summary)
        self.assertIn('"status":"Draft"', summary)
        self.design.write_text(self.accepted, encoding="utf-8")
        self.run_catalog("index.html", check=True)
        self.run_catalog()
        self.run_catalog(check=True)
        self.assertEqual(self.catalog_data()["status"], "Accepted")

    def test_changed_fragment_and_missing_page_are_reported_not_repaired(self):
        self.design.write_text(self.accepted, encoding="utf-8")
        self.run_catalog()
        pattern = self.published / "patterns.html"
        before = pattern.read_bytes()
        (self.folder / "PAT-001.html").write_text('<input aria-label="새 검색어">', encoding="utf-8")
        self.run_catalog("patterns.html", check=True)
        self.assertEqual(before, pattern.read_bytes())
        self.run_catalog()
        self.run_catalog(check=True)
        self.assertIn("새 검색어", pattern.read_text(encoding="utf-8"))
        pattern.unlink()
        self.run_catalog("patterns.html", check=True)
        self.assertFalse(pattern.exists())

    def test_registration_is_required_in_both_directions(self):
        self.design.write_text(self.accepted, encoding="utf-8")
        self.run_catalog()
        index = self.folder / "README.md"
        index.write_text(f"`{ENTRY}`", encoding="utf-8")
        self.run_catalog("README.md", check=True)
        index.write_text(ENTRY, encoding="utf-8")
        self.design.write_text(self.accepted.replace(ENTRY, "없음"), encoding="utf-8")
        self.run_catalog("'시각 카탈로그'", check=True)

    def test_aliases_follow_theme_and_external_source(self):
        self.design.write_text("| 항목 | 값 |\n| --- | --- |\n| 토큰 원본 | [기준](tokens.json) |\n"
                               "| 추가 테마 | [어두움](theme.yaml) |\n", encoding="utf-8")
        (self.folder / "tokens.json").write_text(
            '{"colors":{"action":"#002244"},"components":{"save":"{colors.action}"}}', encoding="utf-8")
        (self.folder / "theme.yaml").write_text('colors: {action: "#ffeedd"}', encoding="utf-8")
        metadata = {row.text("항목"): row for row in docs_check.rows(self.design)}
        _, themes, _ = design_catalog.design_styles(Sources(self.root), self.design, metadata)
        self.assertEqual([(t["name"], t["tokens"]["components.save"]) for t in themes],
                         [("기본", "#002244"), ("어두움", "#ffeedd")])

    def test_branch_comparison_reads_current_sources_without_changing_project_files(self):
        self.design.write_text(self.accepted, encoding="utf-8")
        self.run_catalog()
        base = self.snapshot("refs/remotes/origin/main")
        self.design.write_text(self.draft.replace("가온 운영 콘솔", "변경 검토"), encoding="utf-8")
        (self.folder / "dark.yaml").write_text('colors: {primary: "#123456"}', encoding="utf-8")
        (self.folder / "shared.css").write_text("body{color:var(--colors-primary)}", encoding="utf-8")
        before = {p: p.read_bytes() for p in self.folder.rglob("*") if p.is_file()}
        self.run_catalog(compare="origin/main")
        summary = (self.review / "compare.html").read_text(encoding="utf-8")
        self.assertIn(base, summary)
        self.assertIn("다크 · colors.primary", summary)
        self.assertIn("공통 표현 스타일", summary)
        self.assertIn("변경 검토", (self.review / "after/index.html").read_text(encoding="utf-8"))
        self.assertEqual({p: p.read_bytes() for p in self.folder.rglob("*") if p.is_file()}, before)
        self.run_catalog("index.html", check=True)
        self.run_catalog()
        self.run_catalog(check=True)

    def test_missing_incomplete_or_moved_base_cannot_report_no_changes(self):
        self.design.write_text(self.accepted, encoding="utf-8")
        self.snapshot()
        self.run_catalog("기준 커밋을 찾을 수 없습니다", compare="missing")
        self.run_catalog("index.html", compare="HEAD")
        self.run_catalog()
        base = self.snapshot()
        self.design.write_text(self.accepted.replace("가온 운영 콘솔", "다른 채택본"), encoding="utf-8")
        self.run_catalog()
        self.snapshot()
        self.design.write_text(self.draft.replace("| 상태 | Draft |",
                               f"| 상태 | Draft |\n| 이전 채택 커밋 | {base} |"), encoding="utf-8")
        self.run_catalog("이전 채택 커밋과 다릅니다", compare="main")
        self.assertFalse(self.review.exists())

    def test_stale_base_or_invalid_working_tree_cannot_leave_an_old_comparison(self):
        self.design.write_text(self.accepted, encoding="utf-8")
        self.run_catalog()
        base = self.snapshot()
        entry = self.review / "compare.html"
        shared = self.folder / "parts/button.html"
        shared.write_text(shared.read_text(encoding="utf-8").replace("[[label]]", "변경: [[label]]"),
                          encoding="utf-8")
        self.run_catalog(compare=base)
        self.assertIn("변경:", (self.review / "after/components.html").read_text(encoding="utf-8"))
        self.assertTrue(entry.is_file())
        self.run_catalog("당시 원본이 다릅니다", compare=self.snapshot())
        self.assertFalse(entry.exists())
        self.run_catalog(compare=base)
        self.design.write_text("", encoding="utf-8")
        self.run_catalog("상태를 지정", compare=base)
        self.assertFalse(entry.exists())

    def test_comparison_entry_cannot_unlink_a_source(self):
        self.review.mkdir(parents=True)
        entry = self.review / "compare.html"
        entry.hardlink_to(self.design)
        self.run_catalog("출력 경로", compare="HEAD")
        self.assertTrue(entry.samefile(self.design))

    def test_same_specimens_show_rule_differences_without_visual_changes(self):
        self.design.write_text(self.accepted, encoding="utf-8")
        self.run_catalog()
        self.snapshot()
        changed = self.draft.replace("모든 화면 폭 | LAY-001 |", "넓은 화면 | LAY-001, LAY-002 |")
        changed = changed.replace("필터가 셋 이상이면", "필터가 넷 이상이면")
        self.design.write_text(changed, encoding="utf-8")
        detail = self.folder / "components/Input.md"
        detail.write_text(detail.read_text(encoding="utf-8").replace("레이블은 항상 입력 위에", "레이블은 입력 옆에"),
                          encoding="utf-8")
        self.run_catalog()
        self.run_catalog(compare="HEAD")
        page = (self.review / "compare.html").read_text(encoding="utf-8")
        payload, _ = json.JSONDecoder().raw_decode(page.split("const data = ", 1)[1])
        self.assertFalse(payload["missingRules"])
        self.assertEqual(len(payload["changes"]), 2)
        fields = {entry["id"]: {rule["name"]: rule for rule in entry["rules"]} for entry in payload["changes"]}
        self.assertEqual(set(fields["PAT-001"]), {"적용 범위", "허용 배치", "전환 조건"})
        self.assertEqual(fields["PAT-001"]["허용 배치"]["before"], "LAY-001")
        self.assertEqual(fields["PAT-001"]["허용 배치"]["after"], "LAY-001, LAY-002")
        self.assertIn("입력 옆에", fields["Input"]["용도"]["after"])
        self.run_catalog(check=True)

    def test_visual_and_rule_changes_are_independent_and_old_catalogs_are_identified(self):
        self.design.write_text(self.accepted, encoding="utf-8")
        self.run_catalog()
        before = self.catalog_data()
        after = self.catalog_data()
        self.assertEqual(comparison(before, after)["changes"], [])
        button = after["sections"]["components"][0]
        button["html"] = "<button>발송</button>"
        button["rules"]["지원 변형"] = "발송 전용"
        result = comparison(before, after)
        self.assertEqual([(c["id"], "rules" in c) for c in result["changes"]],
                         [("Button", False), ("Button", True)])
        del before["sections"]["components"][0]["rules"]
        result = comparison(before, after)
        self.assertTrue(result["missingRules"])
        self.assertEqual([c["id"] for c in result["changes"]], ["Button"])

    def test_comparison_keeps_added_and_removed_items_distinct(self):
        self.design.write_text(self.accepted, encoding="utf-8")
        self.run_catalog()
        before = self.catalog_data()
        data = self.catalog_data()
        data["sections"]["components"][0]["id"] = "Replacement"
        data["themes"].pop()
        result = comparison(before, data)
        changed = {(entry["id"], entry["kind"]) for entry in result["changes"]}
        self.assertIn(("Button", "삭제"), changed)
        self.assertIn(("Replacement", "추가"), changed)
        self.assertEqual(result["themes"][-1], {"name": "다크", "before": True, "after": False})

    def test_split_definition_and_missing_explicit_state(self):
        self.design.write_text(self.accepted, encoding="utf-8")
        detail = self.folder / "components/Input.md"
        definition = detail.read_text(encoding="utf-8")
        self.run_catalog()
        data = self.catalog_data()
        inputs = next(c for c in data["sections"]["components"] if c["id"] == "Input")
        self.assertTrue(any(link.get("url") == "../Input.html" for link in inputs["links"]))
        detail.write_text(definition.replace("| 필수 조합 |", "| 필수 조합 | `regular:pending`,"), encoding="utf-8")
        self.run_catalog("regular:pending", check=True)
        detail.write_text(definition.replace("| 시각 예시 |", "| 상태 예시 |"), encoding="utf-8")
        self.run_catalog("'시각 예시'")
        detail.write_text(definition, encoding="utf-8")
        self.design.write_text(self.accepted.replace("| Input |", "| Other |"), encoding="utf-8")
        self.run_catalog("상세 정의 ID 불일치")

    def test_non_cartesian_states_and_duplicate_component_id(self):
        self.design.write_text(MINIMAL.replace("primary:default", "primary:default, danger:disabled"),
                               encoding="utf-8")
        (self.folder / "List.html").write_text("<main>목록</main>", encoding="utf-8")
        select = self.folder / "Select.html"
        select.write_text('<button data-variant="primary" data-state="default">확인</button>'
                          '<button disabled data-variant="danger" data-state="disabled">취소</button>',
                          encoding="utf-8")
        self.run_catalog()
        self.assertIn("취소", (self.published / "components.html").read_text(encoding="utf-8"))
        self.design.write_text(MINIMAL + "\n| 항목 | 기준 |\n| --- | --- |\n| 용도 | 선택 반복 |\n"
                               "| 시각 예시 | [선택](Select.html) |\n| 필수 조합 | primary:default |\n", encoding="utf-8")
        self.run_catalog("중복")
        self.design.write_text(MINIMAL, encoding="utf-8")
        select.write_text('<button data-variant="primary" data-state="disabled">취소</button>', encoding="utf-8")
        self.run_catalog("primary:default")

    def test_nested_shared_markup_propagates_to_opted_in_screen_only(self):
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        self.design.write_text(self.accepted, encoding="utf-8")
        specs = self.root / "docs/specs/shop"
        specs.mkdir(parents=True)
        (specs / "orders.md").write_text(
            "| 항목 | 값 |\n| --- | --- |\n"
            "| HTML 시안 | [주문](../../design/mockups/shop/orders.html) |\n"
            "| HTML 시안 원본 | [원본](../../design/orders.html) |\n", encoding="utf-8")
        (specs / "manual.md").write_text(
            "| 항목 | 값 |\n| --- | --- |\n"
            "| HTML 시안 | [직접 작성](../../design/mockups/shop/manual.html) |\n", encoding="utf-8")
        output = self.folder / "mockups/shop/orders.html"
        output.parent.mkdir(parents=True)
        manual = output.with_name("manual.html")
        manual.write_text("<p>수동 시안</p>", encoding="utf-8")
        with (self.folder / "orders.html").open("a", encoding="utf-8") as scenes:
            scenes.write('<section id="failed" data-screen="SCR-001" data-state="오류">조회 오류</section>')
        self.run_catalog()
        self.run_catalog(mockups=True)
        screen = output.read_text(encoding="utf-8")
        self.assertIn('href="#ready"', screen)
        self.assertIn('href="#failed"', screen)
        self.run_catalog(check=True)
        shared = self.folder / "parts/button.html"
        shared.write_text(shared.read_text(encoding="utf-8").replace("[[label]]", "새 표현: [[label]]"),
                          encoding="utf-8")
        self.run_catalog("orders.html", check=True)
        self.run_catalog()
        self.run_catalog(mockups=True)
        self.run_catalog(check=True)
        for page in ("components", "patterns", "layouts"):
            self.assertIn("새 표현", (self.published / (page + ".html")).read_text(encoding="utf-8"))
        self.assertIn("새 표현", output.read_text(encoding="utf-8"))
        self.assertEqual("<p>수동 시안</p>", manual.read_text(encoding="utf-8"))

    def test_captured_images_are_embedded_from_the_matching_revision(self):
        image = self.folder / "captures/ready.png"
        image.parent.mkdir()
        image.write_bytes(b"\x89PNG before")
        button = self.folder / "Button.html"
        button.write_text(button.read_text(encoding="utf-8")
                          + '<img alt="네이티브 버튼" src="captures/[[missing]].png">', encoding="utf-8")
        self.design.write_text(self.accepted, encoding="utf-8")
        self.run_catalog("입력값 누락: missing")
        button.write_text(button.read_text(encoding="utf-8").replace("[[missing]]", "ready"), encoding="utf-8")
        self.run_catalog()
        self.snapshot()
        before = b64encode(b"\x89PNG before").decode()
        self.assertIn(f"data:image/png;base64,{before}", self.catalog_data()["sections"]["components"][0]["html"])
        image.write_bytes(b"\x89PNG after")
        self.run_catalog("원본과 불일치", check=True)
        self.run_catalog(compare="HEAD")
        page = (self.review / "compare.html").read_text(encoding="utf-8")
        changes = json.JSONDecoder().raw_decode(page.split("const data = ", 1)[1])[0]["changes"]
        self.assertEqual([change["id"] for change in changes], ["Button"])
        image.unlink()
        self.run_catalog("ready.png")

    def test_mockups_link_captures_by_content_and_embed_other_images(self):
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        self.design.write_text(self.accepted, encoding="utf-8")
        specs = self.root / "docs/specs/shop"
        specs.mkdir(parents=True)
        (specs / "orders.md").write_text(
            "| 항목 | 값 |\n| --- | --- |\n"
            "| HTML 시안 | [주문](../../design/mockups/shop/orders.html) |\n"
            "| HTML 시안 원본 | [원본](../../design/orders.html) |\n", encoding="utf-8")
        output = self.folder / "mockups/shop/orders.html"
        self.run_catalog()
        self.run_catalog(mockups=True)
        self.assertIn("img-src data:;", output.read_text(encoding="utf-8"))

        captures = self.folder / "captures"
        captures.mkdir()
        for name in ("dark", "light", "icon"):
            (captures / f"{name}.png").write_bytes(f"\x89PNG {name}".encode("latin-1"))
        (self.folder / "parts/shot.html").write_text(
            '<img src="../captures/[[theme]].png" alt="주문" data-capture="ready-[[theme]]">', encoding="utf-8")
        with (self.folder / "orders.html").open("a", encoding="utf-8") as scenes:
            scenes.write('<section id="native" data-screen="SCR-001" data-state="오류">'
                         '<img data-capture="ready-dark" src="captures/dark.png"><img src="captures/icon.png">'
                         '<!-- include: parts/shot.html {"theme":"light"} --></section>')
        self.run_catalog(mockups=True)
        screen = output.read_text(encoding="utf-8")
        for name in ("dark", "light"):
            version = sha256(f"\x89PNG {name}".encode("latin-1")).hexdigest()[:12]
            self.assertIn(f'src="../../captures/{name}.png?v={version}"', screen)
        self.assertEqual(screen.count("data:image/png;base64,"), 1)
        self.assertIn("img-src data: 'self';", screen)
        self.run_catalog(check=True)
        (captures / "light.png").write_bytes(b"\x89PNG changed")
        self.run_catalog("orders.html 누락 또는 원본과 불일치", check=True)

    def test_includes_are_relative_escape_values_and_reject_cycles(self):
        nested = self.folder / "nested"
        nested.mkdir()
        target = nested / "child.html"
        target.write_text("<b>[[name]]</b>", encoding="utf-8")
        top = self.folder / "top.html"
        top.write_text('<!-- include: nested/child.html {"name":"A & <B>"} -->', encoding="utf-8")
        self.assertEqual(Sources(self.root).fragment(top), "<b>A &amp; &lt;B&gt;</b>")
        top.write_text("<!-- include: nested/child.html -->", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "입력값 누락"):
            Sources(self.root).fragment(top)
        target.write_text("<!-- include: ../top.html -->", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "순환 참조"):
            Sources(self.root).fragment(top)

    def test_bad_token_or_source_cannot_publish(self):
        for old, new, error in [
            ("{colors.primary}", "{colors.missing}", "colors.missing"),
            ("{colors.primary}", "{components.button-primary.backgroundColor}", "순환 참조"),
            ("[버튼](Button.html)", "[버튼](catalog/components.html)", "생성한 파일"),
            ("[버튼](Button.html)", "[버튼](../../.work/tmp/design-compare/after/components.html)", "임시 파일"),
            ("[버튼](Button.html)", "[버튼](../../../Button.html)", "저장소 안"),
        ]:
            with self.subTest(error=error):
                self.design.write_text(self.accepted.replace(old, new), encoding="utf-8")
                self.run_catalog(error)
                self.assertFalse(self.published.exists())


if __name__ == "__main__":
    unittest.main()
