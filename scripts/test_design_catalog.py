# /// script
# requires-python = ">=3.11"
# dependencies = ["markdown-it-py==4.0.0", "mdurl==0.1.2", "PyYAML==6.0.3"]
# ///
"""Exercise the catalog against a disposable copy of the example project."""

from contextlib import redirect_stderr, redirect_stdout
from html.parser import HTMLParser
from io import StringIO
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

if __name__ == "__main__":
    sys.dont_write_bytecode = True

import design_catalog
import docs_check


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


class CatalogTests(unittest.TestCase):
    def setUp(self):
        tmp = ROOT / ".work/tmp"
        tmp.mkdir(parents=True, exist_ok=True)
        project = tempfile.TemporaryDirectory(prefix="catalog-test-", dir=tmp)
        self.addCleanup(project.cleanup)
        self.root = Path(project.name)
        self.folder = self.root / "docs/design"
        self.published = self.folder / "catalog"
        shutil.copytree(ROOT / "scripts/catalog-example", self.folder)
        self.design = self.folder / "DESIGN.md"
        self.draft = self.design.read_text(encoding="utf-8")
        self.accepted = self.draft.replace("| 상태 | Draft |", "| 상태 | Accepted |").replace(
            "| 시각 카탈로그 | 없음 |", f"| 시각 카탈로그 | {ENTRY} |")
        (self.folder / "README.md").write_text(ENTRY, encoding="utf-8")

    def run_catalog(self, error=None, *, check=False):
        docs_check.parse.cache_clear()
        output = StringIO()
        with redirect_stderr(output), redirect_stdout(output):
            result = design_catalog.main(self.root, check=check)
        self.assertEqual(result, int(error is not None), output.getvalue())
        if error:
            self.assertIn(error, output.getvalue())

    def test_draft_without_product_code_or_patterns_keeps_examples_inside_the_viewer(self):
        self.design.write_text(MINIMAL, encoding="utf-8")
        (self.folder / "List.html").write_text("<main>목록</main>", encoding="utf-8")
        (self.folder / "Select.html").write_text(
            '<button title="A &amp; B">선택 &lt;/script&gt;</button>', encoding="utf-8")
        self.run_catalog()
        preview = self.root / ".work/tmp/design-catalog/components.html"
        page = PageText()
        page.feed(preview.read_text(encoding="utf-8"))
        page.close()
        self.assertNotIn("본문 안의 예시", "".join(page.visible))
        self.assertFalse(self.published.exists())
        (self.folder / "Select.html").unlink()
        self.run_catalog("Select.html")
        self.run_catalog(check=True)  # A draft has no publication to compare.

    def test_linked_output_cannot_overwrite_a_source_or_publish_partial_results(self):
        self.design.write_text(self.accepted, encoding="utf-8")
        self.published.mkdir()
        source = self.folder / "Button.html"
        original = source.read_bytes()
        (self.published / "layouts.html").hardlink_to(source)
        self.run_catalog("출력 경로")
        self.assertEqual(source.read_bytes(), original)
        self.assertFalse((self.published / "index.html").exists())

    def test_draft_never_replaces_approved_components(self):
        self.design.write_text(self.accepted, encoding="utf-8")
        self.run_catalog()
        self.run_catalog(check=True)
        live = self.published / "components.html"
        approved = live.read_bytes()
        self.design.write_text(self.draft, encoding="utf-8")
        (self.folder / "Button.html").write_text('<button disabled>승인 대기</button>', encoding="utf-8")
        self.run_catalog()
        preview = self.root / ".work/tmp/design-catalog/components.html"
        self.assertIn("승인 대기", preview.read_text(encoding="utf-8"))
        self.assertEqual(live.read_bytes(), approved)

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
        metadata = {row.text("항목"): row for row in design_catalog.rows(self.design)}
        _, themes, _ = design_catalog.design_styles(self.root, self.design, metadata)
        self.assertEqual([(t["name"], t["tokens"]["components.save"]) for t in themes],
                         [("기본", "#002244"), ("어두움", "#ffeedd")])

    def test_bad_token_or_missing_second_component_cannot_publish(self):
        for old, new, error in [
            ("{colors.primary}", "{colors.missing}", "colors.missing"),
            ("{colors.primary}", "{components.button-primary.backgroundColor}", "순환 참조"),
            ("| 시각 예시 | [입력](Input.html) |", "", "'시각 예시'"),
            ("[입력](Input.html)", "[입력](Button.html)", "중복"),
            ("[버튼](Button.html)", "[버튼](catalog/components.html)", "생성한 파일"),
            ("[버튼](Button.html)", "[버튼](../../.work/tmp/design-catalog/components.html)", "임시 파일"),
            ("[버튼](Button.html)", "[버튼](../../../Button.html)", "저장소 안"),
        ]:
            with self.subTest(error=error):
                self.design.write_text(self.accepted.replace(old, new), encoding="utf-8")
                self.run_catalog(error)
                self.assertFalse(self.published.exists())


if __name__ == "__main__":
    unittest.main()
