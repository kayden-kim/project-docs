# /// script
# requires-python = ">=3.11"
# dependencies = ["markdown-it-py==4.0.0", "mdurl==0.1.2", "PyYAML==6.0.3", "playwright==1.66.0"]
# ///
"""Template-only browser checks against the generated offline catalog and Git comparison."""

import os
import sys
import unittest

from playwright.sync_api import expect, sync_playwright

if __name__ == "__main__":
    sys.dont_write_bytecode = True

from test_design_catalog import CatalogProject


class CatalogBrowserTests(CatalogProject):
    @classmethod
    def setUpClass(cls):
        playwright = cls.enterClassContext(sync_playwright())
        cls.browser = playwright.chromium.launch(channel=os.environ.get("BROWSER_CHANNEL", "chrome"))
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        super().setUp()
        self.design.write_text(self.accepted, encoding="utf-8")
        self.run_catalog()
        self.page = self.browser.new_page()
        self.addCleanup(self.page.close)
        self.page.set_default_timeout(5000)
        errors = []
        self.page.on("pageerror", lambda error: errors.append(str(error)))
        self.addCleanup(self.assertEqual, errors, [])

    def test_navigation_theme_and_isolated_preview(self):
        page = self.page
        page.goto((self.published / "index.html").as_uri())
        page.get_by_role("link", name="버튼 Button").click()
        primary = '[data-variant="primary"][data-state="default"]'
        button = page.frame_locator("#Button iframe").locator(primary).first
        expect(button).to_be_visible()
        light, dark = (f"rgb{tuple(bytes.fromhex(theme['tokens']['colors.primary'][1:]))}"
                       for theme in self.catalog_data()["themes"])
        self.assertNotEqual(light, dark)
        expect(button).to_have_css("background-color", light)
        page.locator('nav a[href="#Input"]').click()
        expect(page.locator("#Input:target")).to_be_in_viewport()
        expect(page.locator("#Input")).to_have_css("outline-style", "none")
        page.keyboard.press("Tab")
        expect(page.locator("#Input h2 a")).to_be_focused()
        expect(page.locator("#Input h2 a")).to_have_css("outline-style", "solid")
        page.locator('nav a[href="#Button"]').click()
        page.get_by_label("테마").select_option(label="다크")
        expect(button).to_have_css("background-color", dark)
        expand = page.locator("#Button").get_by_role("button", name="예시만 보기")
        expand.click()
        isolated = page.frame_locator("dialog iframe").locator(primary).first
        expect(isolated).to_be_visible()
        expect(isolated).to_have_css("background-color", dark)
        page.keyboard.press("Escape")
        expect(page.get_by_role("dialog")).not_to_be_visible()
        expect(expand).to_be_focused()

    def test_narrow_window_and_layout_breakpoint(self):
        page = self.page
        page.set_viewport_size({"width": 390, "height": 844})
        page.goto((self.published / "layouts.html").as_uri() + "#LAY-001")
        frame = page.locator("#LAY-001 iframe")
        table = frame.content_frame.locator(".table")
        width = page.get_by_role("spinbutton", name="미리보기 폭(px)")
        expect(table).to_have_css("display", "block")
        for px, display in [(767, "block"), (768, "block"), (769, "table")]:
            width.fill(str(px))
            width.press("Enter")
            expect(frame).to_have_css("width", f"{px}px")
            expect(table).to_have_css("display", display)
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        expect(page.get_by_text("가로 스크롤", exact=True)).to_be_visible()
        page.get_by_role("button", name="화면에 맞춤").click()
        expect(table).to_have_css("display", "block")
        self.assertTrue(frame.evaluate("el => el.offsetWidth === el.parentElement.clientWidth"))
        self.assertTrue(table.evaluate("() => document.documentElement.scrollWidth <= innerWidth"))

    def test_comparison_distinguishes_unlisted_edits_from_no_changes(self):
        base = self.snapshot()
        self.run_catalog(compare=base)
        page = self.page
        page.goto((self.review / "compare.html").as_uri())
        expect(page.locator("#changes-empty")).to_be_visible()
        self.design.write_text(self.draft + "\n## 모션\n\n상태 전환 시 움직임을 사용하지 않는다.\n", encoding="utf-8")
        self.run_catalog(compare=base)
        page.reload()
        expect(page.locator("#changes-empty")).not_to_be_visible()
        expect(page.locator("#review-source")).to_be_visible()

    def test_comparison_rules_and_synchronized_width(self):
        base = self.snapshot()
        proposal = self.draft.replace("1,234건", "1234건").replace("조건과 결과가 멀어진다.", "검색이 늦어진다.")
        proposal += """
### 예외

| ID | 대상 스펙 | 화면 ID | 대상과 범위 | 예외 기준 | 이유·채택 근거 | 재검토 조건 |
| --- | --- | --- | --- | --- | --- | --- |
| DESIGN-EX-001 | [주문](orders.md) | SCR-001 | 검색 | 두 줄 허용 | 좁은 폭 | 필터 변경 |
"""
        self.design.write_text(proposal, encoding="utf-8")
        self.run_catalog(compare=base)
        page = self.page
        url = (self.review / "compare.html").as_uri()
        page.goto(url + "#page=layouts&item=LAY-001&width=767")
        formatting = page.get_by_role("table", name="공통 표기")
        expect(formatting).to_contain_text("1,234건")
        expect(formatting).to_contain_text("1234건")
        expect(page.get_by_role("table", name="디자인 예외")).to_contain_text("두 줄 허용")
        expect(page.locator("#review-source")).to_be_visible()
        expect(page.locator("#changes-empty")).not_to_be_visible()
        width = page.get_by_role("spinbutton", name="미리보기 폭(px)")
        for px in (767, 768, 769):
            if px != 767:
                width.fill(str(px))
                width.press("Enter")
            for side in ("before", "after"):
                panel = page.locator(f"#{side}-frame")
                expect(panel).to_have_css("width", f"{px}px")
                table = panel.content_frame.frame_locator("iframe").locator(".table")
                expect(table).to_have_css("display", "table" if px > 768 else "block")
        theme = page.get_by_role("combobox", name="테마", exact=True)
        theme.select_option(label="다크")
        page.reload()
        expect(width).to_have_value("769")
        expect(theme).to_have_value("다크")
        for invalid in ("0", "8193", "3.5"):
            width.fill(invalid)
            width.press("Enter")
            self.assertFalse(width.evaluate("el => el.validity.valid"))
            expect(page.locator("#after-frame")).to_have_css("width", "769px")
        page.goto(url + "#page=layouts&item=LAY-001&width=8193")
        expect(page.locator("#before-frame")).to_have_css("width", "390px")


if __name__ == "__main__":
    unittest.main(verbosity=2)
