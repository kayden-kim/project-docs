# /// script
# requires-python = ">=3.11"
# dependencies = ["markdown-it-py==4.0.0", "mdurl==0.1.2"]
# ///
"""Check design and document diagnostics in isolated project directories."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

if __name__ == "__main__":
    sys.dont_write_bytecode = True

import design_check
import design_sources
import docs_check


ROOT = Path(__file__).resolve().parents[1]
GIT_ENV = {**os.environ, "GIT_AUTHOR_NAME": "design-check", "GIT_AUTHOR_EMAIL": "design-check@example.org",
           "GIT_COMMITTER_NAME": "design-check", "GIT_COMMITTER_EMAIL": "design-check@example.org"}
DESIGN = """| 항목 | 값 |
| --- | --- |
| 상태 | Accepted |

| 선택 ID | 이름 | 적용 범위 | 허용 배치 | 기본 조합 | 전환 조건 | 대표 화면·원본 |
| --- | --- | --- | --- | --- | --- | --- |
| PAT-001 | 검색 | 주문 목록 | LAY-001, LAY-002 | 검색어·필터 | 좁으면 필터 접기 | SCR-001 |
| LAY-001 | 목록 | 주문 | 없음 | 탐색·목록 | 없음 | SCR-001 |
| LAY-002 | 비교 | 주문 | 없음 | 목록 둘 | 없음 | SCR-002 |
| LAY-003 | 상세 | 주문 | 없음 | 본문 | 없음 | SCR-003 |

| ID | 대상 스펙 | 화면 ID | 대상과 범위 | 예외 기준 | 이유·채택 근거 | 재검토 조건 |
| --- | --- | --- | --- | --- | --- | --- |
| DESIGN-EX-001 | [주문](../specs/shop/orders.md) | SCR-001 | 검색 도구 | 넓은 버튼 | 긴 문구, DEC-3 | 문구 단축 |
"""
SPEC = """| 항목 | 값 |
| --- | --- |
| 상태 | Draft |
| HTML 시안 | [주문](../../design/mockups/shop/orders.html) |

| 화면 ID | 페이지 템플릿 | 패턴 | 예외 | 선택 근거 |
| --- | --- | --- | --- | --- |
| SCR-001 | LAY-001 | PAT-001 | DESIGN-EX-001 | [목록 검색](../../design/DESIGN.md) |

| 화면 ID | 상태 | 진입 조건 |
| --- | --- | --- |
| SCR-001 | 정상 | 조회 성공 |
| SCR-001 | 오류 | 조회 실패 |
"""
HTML = """<section id="ready" data-screen="SCR-001" data-state="정상" data-region="검색 도구">검색</section>
<section id="error" data-screen="SCR-001" data-state="오류">조회 실패</section>
"""
INDEX = """| 문서 | 화면·상태 바로가기 | 상태 | 대상 화면 스펙 | 화면 ID | 화면 상태 | 영역 | 채택 근거 | 결정일 | 시안 버전 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [디자인](DESIGN.md) | 없음 | Accepted | 없음 | 없음 | 없음 | 없음 | DEC-1 | 없음 | 없음 |
"""
READY = "[정상](mockups/shop/orders.html#ready)"
ERROR = "[조회 오류](mockups/shop/orders.html#error)"
PARTIAL = f"""| [주문](mockups/shop/orders.html) | 주문 목록: {READY} | Accepted | [주문](../specs/shop/orders.md) | SCR-001 | 정상 | 검색 도구 | DEC-2 | 2024-02-29 | tag:orders-v2 |
| [주문](mockups/shop/orders.html) | 주문 목록: {ERROR} | Draft | [주문](../specs/shop/orders.md) | SCR-001 | 오류 | 전체 | 없음 | 없음 | 없음 |
"""
# COMMIT becomes the abbreviated hash of this test's recorded snapshot (`self.full`).
FULL = f"| [주문](mockups/shop/orders.html) | 주문 목록: {READY} · {ERROR} | Accepted | [주문](../specs/shop/orders.md) | 전체 | 전체 | 전체 | DEC-4 | 2026-03-01 | COMMIT |\n"
MOCKUP = "docs/design/mockups/shop/orders.html"
SPEC_PATH = "docs/specs/shop/orders.md"
SECOND_SCREEN = SPEC.replace(
    "| [목록 검색](../../design/DESIGN.md) |\n",
    "| [목록 검색](../../design/DESIGN.md) |\n| SCR-002 | LAY-001 | 없음 | 없음 | [목록](../../design/DESIGN.md) |\n"
) + "| SCR-002 | 정상 | 조회 성공 |\n"


def with_evidence(table, *values):
    """Append the optional `범위 대조 근거` column; rows after the DESIGN.md row take values in order."""
    head, rule, design, *rest = table.splitlines()
    lines = [f"{head} 범위 대조 근거 |", f"{rule} --- |", f"{design} 없음 |"]
    lines += [f"{line} {value} |" for line, value in zip(rest, values, strict=True)]
    return "\n".join(lines) + "\n"


SOURCE = "https://www.figma.com/design/shop/orders"
DIRECT_DESIGN = DESIGN.replace("| 상태 | Accepted |",
                               f"| 상태 | Accepted |\n| 원본 대조 | 직접 |\n| 시각 카탈로그 | [주문]({SOURCE}) |")
DIRECT_SPEC = SPEC.replace("| HTML 시안 | [주문](../../design/mockups/shop/orders.html) |",
                           f"| 디자인 원본 | [주문]({SOURCE}) |")
DIRECT_INDEX = with_evidence(
    INDEX + PARTIAL.replace(READY, f"[정상]({SOURCE}#ready)").replace(ERROR, f"[오류]({SOURCE}#error)")
                   .replace("mockups/shop/orders.html", SOURCE).replace("tag:orders-v2", f"[버전]({SOURCE}?v=2)"),
    "DEC-3", "없음",
)


class DesignChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = ROOT / ".work/tmp"
        tmp.mkdir(parents=True, exist_ok=True)
        project = tempfile.TemporaryDirectory(prefix="design-check-", dir=tmp)
        cls.addClassCleanup(project.cleanup)
        cls.repo = Path(project.name)
        subprocess.run(["git", "init", "-q"], cwd=cls.repo, check=True)

    def setUp(self):
        self.root = self.repo / self._testMethodName
        self.put("docs/specs/README.md", "| 문서 |\n| --- |\n| [주문](shop/orders.md) |\n")
        self.put("docs/specs/shop/orders.md", SPEC)
        self.put("docs/design/DESIGN.md", DESIGN)
        self.put("docs/design/README.md", INDEX + PARTIAL)
        self.put(MOCKUP, HTML)
        self.commit = self.snapshot({MOCKUP: HTML})
        self.tag("orders-v2", self.commit)
        self.full = FULL.replace("COMMIT", self.commit[:7])

    def put(self, path, text):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")

    def git(self, *args, data=None, **env):
        done = subprocess.run(["git", *args], cwd=self.repo, input=data, capture_output=True, check=True,
                              env={**GIT_ENV, **env})
        return done.stdout.decode().strip()

    def snapshot(self, files):
        """Write a commit object holding files under this test's project directory; HEAD and branches stay unchanged."""
        index = self.repo / ".git" / "snapshot-index"
        index.unlink(missing_ok=True)
        for path, text in files.items():
            blob = self.git("hash-object", "-w", "--stdin", data=text.encode())
            self.git("update-index", "--add", "--cacheinfo", f"100644,{blob},{self.root.name}/{path}",
                     GIT_INDEX_FILE=str(index))
        tree = self.git("write-tree", GIT_INDEX_FILE=str(index))
        return self.git("commit-tree", tree, "-m", "snapshot")

    def tag(self, name, target, annotated=True):
        self.git("tag", "-f", *(["-a", "-m", name] if annotated else []), name, target)

    def check(self, *errors, checker=design_check):
        docs_check.parse.cache_clear()
        docs_check.anchors.cache_clear()
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            result = checker.main(self.root)
        self.assertEqual(result, int(bool(errors)), output.getvalue())
        for message in errors:
            self.assertIn(message, output.getvalue())
        return output.getvalue()

    def use_direct(self):
        (self.root / MOCKUP).unlink()
        self.put("docs/design/DESIGN.md", DIRECT_DESIGN)
        self.put(SPEC_PATH, DIRECT_SPEC)
        self.put("docs/design/README.md", DIRECT_INDEX)

    def test_legacy_design_metadata_does_not_replace_html_comparison(self):
        for value in (f"[피그마]({SOURCE}) · 2026-01-01", "디자인팀 원본, 2025-07-01"):
            with self.subTest(value=value):
                self.put(SPEC_PATH, SPEC.replace("| HTML 시안 |", f"| 디자인 원본 | {value} |\n| HTML 시안 |"))
                self.check()
        self.put(MOCKUP, HTML.replace("오류", "대기"))
        self.check("시안에 빠진 화면·상태", "스펙과 다른 시안 화면·상태")

    def test_mixed_products_keep_separate_scopes_and_share_choices(self):
        mobile_path = "docs/specs/mobile/orders.md"
        mobile = DIRECT_SPEC.replace("DESIGN-EX-001", "없음")
        self.put(mobile_path, mobile)
        products = "\n| 제품 | 스펙 경로 | 시안 방식 | 원본 대조 | 시각 카탈로그 |\n| --- | --- | --- | --- | --- |\n"
        design = DESIGN + products + f"| 앱 | mobile/ | Figma | 직접 | [앱]({SOURCE}) |\n"
        mobile_rows = "\n".join(DIRECT_INDEX.splitlines()[-2:]).replace("../specs/shop/", "../specs/mobile/") + "\n"
        index = with_evidence(INDEX + PARTIAL, "없음", "없음") + mobile_rows
        self.put("docs/design/README.md", index)
        for rules in (design, DIRECT_DESIGN + products + "| 웹 | shop/ | Figma | HTML | 기본 |\n"):
            self.put("docs/design/DESIGN.md", rules)
            self.assertIn("수동 확인 필요: SCR-001 / 정상 / 검색 도구", self.check())
        self.put(mobile_path, DIRECT_SPEC.replace("LAY-001", "LAY-003"))
        self.check("허용되지 않은 배치", "이 스펙·화면에 허용되지 않은 예외")
        self.put(mobile_path, mobile)
        self.put("docs/design/README.md", index + mobile_rows.replace("../specs/mobile/", "../specs/shop/"))
        self.check("시안을 연결한 스펙과 대상 화면 스펙이 다릅니다")
        self.put("docs/design/README.md", index + PARTIAL.replace("../specs/shop/", "../specs/mobile/"))
        self.check("디자인 원본과 다릅니다")
        self.put("docs/design/README.md", index.replace("#ready", "#gone", 1))
        self.check("시안 장면을 찾을 수 없는 바로가기")

        base = self.snapshot({"docs/design/DESIGN.md": design, "docs/design/README.md": index,
                              SPEC_PATH: SPEC, MOCKUP: HTML, mobile_path: mobile})
        self.put("docs/design/DESIGN.md", design.replace("| 상태 | Accepted |",
                 f"| 상태 | Draft |\n| 이전 채택 커밋 | {base} |"))
        self.put("docs/design/README.md", index.replace("Accepted", "Draft", 1))
        self.put(mobile_path, mobile.replace("| 오류 |", "| 실패 |"))
        self.put(SPEC_PATH, SECOND_SCREEN)
        output = self.check()
        self.assertIn(f"{mobile_path}의 화면 상태가", output)
        self.assertIn(f"{SPEC_PATH}의 화면 상태가", output)
        self.assertIn("오류 → 실패", output)
        self.assertIn("추가 SCR-002 / 정상", output)

    def test_unknown_document_cannot_add_an_approval_to_a_valid_html_index(self):
        extra = PARTIAL.splitlines()[0].replace("shop/orders.html", "shop/missing.html")
        self.put("docs/design/README.md", INDEX + PARTIAL + extra + "\n")
        self.check("시안을 연결한 스펙과 대상 화면 스펙이 다릅니다")

    def test_direct_source_needs_inspection_even_with_a_fixed_version(self):
        self.use_direct()
        output = self.check()
        self.assertIn("실제 원본을 열어 확인", output)
        self.assertIn("수동 확인 필요: SCR-001 / 정상 / 검색 도구", output)
        self.put("docs/design/README.md", DIRECT_INDEX.replace("DEC-3", "없음").replace("2024-02-29", "2025-02-29")
                 .replace(f"[버전]({SOURCE}?v=2)", "latest").replace("DEC-2", "없음"))
        self.check("'범위 대조 근거'", "유효한 날짜", "고정 버전 링크", "'채택 근거'")

    def test_direct_local_nodes_match_the_spec_relative_to_each_document(self):
        self.use_direct()
        self.put("docs/design/orders.fig", "orders")
        self.put("docs/design/other.fig", "other")
        self.put("docs/design/DESIGN.md", DIRECT_DESIGN.replace(SOURCE, "orders.fig"))
        self.put(SPEC_PATH, DIRECT_SPEC.replace(SOURCE, "../../design/orders.fig"))
        index = DIRECT_INDEX.replace(f"[버전]({SOURCE}?v=2)", "tag:orders-v2").replace(SOURCE, "orders.fig")
        self.put("docs/design/README.md", index)
        self.assertIn("수동 확인 필요", self.check())
        for link in ("orders.fig", "other.fig#error", "missing.fig#error"):
            with self.subTest(link=link):
                self.put("docs/design/README.md", index.replace("orders.fig#error", link))
                self.check("노드 링크")

    def test_direct_index_requires_the_right_source_spec_and_node(self):
        self.use_direct()
        for old, new, message in (
            (f"[주문]({SOURCE})", "[주문](https://example.org/other)", "디자인 원본과 다릅니다"),
            ("../specs/shop/orders.md", "../specs/README.md", "대상 화면 스펙이 필요"),
            (f"[오류]({SOURCE}#error)", "없음", "노드 링크"),
            (f"[정상]({SOURCE}#ready)", f"[A]({SOURCE}#a) [B]({SOURCE}#b)", "노드 링크"),
        ):
            with self.subTest(new=new):
                self.put("docs/design/README.md", DIRECT_INDEX.replace(old, new))
                self.check(message)

    def test_direct_scope_covers_drafts_and_disjoint_regions_only(self):
        self.use_direct()
        ready, failed = DIRECT_INDEX.splitlines()[-2:]
        self.put("docs/design/README.md", DIRECT_INDEX.replace(failed, ""))
        self.check("목록에 없는 디자인 원본 장면", "SCR-001 / 오류")
        for scope in ("전체 | 정상", "SCR-001 | 전체", "SCR-001 | 대기"):
            with self.subTest(scope=scope):
                self.put("docs/design/README.md", DIRECT_INDEX.replace("SCR-001 | 정상", scope))
                self.check("화면 상태를 각각 명시")
        for region in ("검색 도구", "전체", "결과"):
            with self.subTest(region=region):
                self.put("docs/design/README.md", DIRECT_INDEX + ready.replace("검색 도구", region) + "\n")
                if region == "결과":
                    self.check()
                else:
                    self.check("채택 범위 중복")

    def test_direct_spec_keeps_selection_rules_and_excludes_html(self):
        self.use_direct()
        self.put(SPEC_PATH, DIRECT_SPEC.replace("LAY-001", "LAY-003").replace("DESIGN-EX-001", "없음")
                 .replace("| 상태 | Draft |", "| HTML 시안 | [시안](orders.html) |\n| HTML 시안 원본 | orders.html |"))
        self.check("'HTML 시안'", "'HTML 시안 원본'", "허용되지 않은 배치", "디자인 선택에 예외가 없습니다")
        self.put(SPEC_PATH, DIRECT_SPEC.replace(SOURCE, "http://example.org/orders"))
        self.check("디자인 원본에 HTTPS 링크")
        self.put(SPEC_PATH, DIRECT_SPEC.replace("| 상태 | Draft |", "| HTML 시안 | 없음 |\n| HTML 시안 원본 | 없음 |"))
        self.check()

    def direct_draft(self, files, index=DIRECT_INDEX):
        self.use_direct()
        base = self.snapshot({"docs/design/DESIGN.md": DIRECT_DESIGN, "docs/design/README.md": index, **files})
        self.put("docs/design/DESIGN.md", DIRECT_DESIGN.replace("| 상태 | Accepted |",
                 f"| 상태 | Draft |\n| 이전 채택 커밋 | {base} |"))
        draft = index.replace("Accepted", "Draft", 1)
        self.put("docs/design/README.md", draft)
        return draft

    def test_direct_approval_cannot_move_or_expand_during_a_design_draft(self):
        index = self.direct_draft({SPEC_PATH: DIRECT_SPEC})
        self.check()
        for changed in (index.replace("#ready", "#another"), index.replace("검색 도구", "전체"),
                        index.replace("DEC-3", "DEC-4")):
            self.put("docs/design/README.md", changed)
            self.check("이전 채택 커밋의 시안 승인")
        self.put(SPEC_PATH, DIRECT_SPEC + "| SCR-001 | 대기 | 조회 중 |\n")
        self.put("docs/design/README.md", index + index.splitlines()[-2].replace("정상", "대기") + "\n")
        self.check("이전 채택 커밋의 시안 승인", "화면 상태를 각각 명시")

    def test_direct_draft_cannot_retarget_a_reference_link_without_editing_the_approval_row(self):
        index = DIRECT_INDEX.replace(f"[정상]({SOURCE}#ready)", "[정상][ready]") + f"\n[ready]: {SOURCE}#ready\n"
        draft = self.direct_draft({SPEC_PATH: DIRECT_SPEC}, index)
        self.check()
        self.put("docs/design/README.md", draft.replace("#ready", "#another"))
        self.check("이전 채택 커밋의 시안 승인")

    def test_direct_draft_rejects_a_changed_original_even_if_both_links_change(self):
        index = self.direct_draft({SPEC_PATH: DIRECT_SPEC}, DIRECT_INDEX.replace("Accepted | [주문]", "Draft | [주문]"))
        other = "https://example.org/other"
        self.put(SPEC_PATH, DIRECT_SPEC.replace(SOURCE, other))
        self.put("docs/design/README.md", index.replace(SOURCE, other))
        self.check("디자인 원본이 이전 채택 커밋과 다릅니다")

    def test_direct_draft_needs_the_adopted_spec_for_existing_approvals(self):
        self.direct_draft({})
        self.check(f"{SPEC_PATH}:1: 이전 채택 커밋", "스펙으로 기존 시안을 대조할 수 없습니다")

    def test_direct_draft_allows_a_new_unapproved_spec_without_a_previous_version(self):
        self.direct_draft({}, INDEX)
        self.put("docs/design/README.md", DIRECT_INDEX.replace("Accepted", "Draft"))
        self.check()

    def test_full_and_disjoint_partial_decisions(self):
        self.check()
        self.put("docs/design/README.md", INDEX + self.full)
        self.check()

    def test_draft_can_keep_but_not_extend_or_modify_a_previous_approval(self):
        base = self.snapshot({"docs/design/DESIGN.md": DESIGN, "docs/design/README.md": INDEX + PARTIAL, MOCKUP: HTML,
                              SPEC_PATH: SPEC})
        draft = DESIGN.replace("| 상태 | Accepted |", "| 상태 | Draft |")
        index = INDEX.replace("Accepted", "Draft").replace("DEC-1", "없음")
        self.put("docs/design/DESIGN.md", draft)
        self.put("docs/design/README.md", index + PARTIAL)
        self.check("이전 채택 커밋의 시안 승인")
        self.put("docs/design/DESIGN.md", draft.replace("| 상태 | Draft |",
                 f"| 상태 | Draft |\n| 이전 채택 커밋 | {base} |"))
        self.check()
        self.put("docs/design/README.md", index + self.full)
        self.check("이전 채택 커밋의 시안 승인")
        self.put("docs/design/README.md", index + PARTIAL)
        self.put(MOCKUP, HTML.replace("조회 실패", "다시 시도"))
        self.check("기존 시안은 공통 디자인 채택 후에 갱신")

    def draft_on(self, files):
        """Record an adopted commit holding `files` and switch DESIGN.md and its index row to a Draft of it."""
        base = self.snapshot({"docs/design/DESIGN.md": DESIGN, "docs/design/README.md": INDEX + PARTIAL, MOCKUP: HTML,
                              **files})
        self.put("docs/design/DESIGN.md", DESIGN.replace("| 상태 | Accepted |",
                                                         f"| 상태 | Draft |\n| 이전 채택 커밋 | {base} |"))
        self.put("docs/design/README.md", INDEX.replace("Accepted", "Draft").replace("DEC-1", "없음") + PARTIAL)
        return base

    def test_draft_checks_kept_mockup_against_the_adopted_spec_and_reports_spec_changes(self):
        base = self.draft_on({SPEC_PATH: SPEC})
        self.put(SPEC_PATH, SECOND_SCREEN.replace("| SCR-001 | 오류 |", "| SCR-001 | 실패 |"))
        output = self.check()
        self.assertIn(f"{MOCKUP}:1: 채택 후 시안 갱신 필요: {SPEC_PATH}의 화면 상태가 이전 채택 커밋 {base[:12]}와 다릅니다"
                      "(추가 SCR-002 / 정상; 이름 변경(추정) SCR-001 / 오류 → 실패)", output)
        self.assertIn("구현이나 새 시안 승인의 근거가 아닙니다", output)
        self.assertIn("수동 확인 1개, 오류 0개", output)

        # Other errors of the current spec still count while the mockup waits for the new design.
        self.put(SPEC_PATH, SPEC.replace("| SCR-001 | 오류 | 조회 실패 |\n", "") + "| SCR-003 | 정상 | 조회 성공 |\n")
        output = self.check("디자인 선택이 없습니다: SCR-003")
        self.assertIn("(추가 SCR-003 / 정상; 삭제 SCR-001 / 오류)", output)

        # A changed mockup is still rejected, and the adopted design checks the current spec again.
        self.put(SPEC_PATH, SECOND_SCREEN)
        self.put(MOCKUP, HTML + '<section id="other" data-screen="SCR-002" data-state="정상"></section>')
        self.check("기존 시안은 공통 디자인 채택 후에 갱신", "스펙과 다른 시안 화면·상태: ('SCR-002', '정상')")
        self.put(MOCKUP, HTML)
        self.put("docs/design/DESIGN.md", DESIGN)
        self.put("docs/design/README.md", INDEX + PARTIAL)
        self.check("시안에 빠진 화면·상태: ('SCR-002', '정상')")

    def test_draft_without_the_adopted_spec_fails_closed(self):
        for name, files in [("missing", {}),
                            ("unlinked", {SPEC_PATH: SPEC.replace("[주문](../../design/mockups/shop/orders.html)", "없음")}),
                            ("no states", {SPEC_PATH: SPEC.split("\n| 화면 ID | 상태 |")[0]})]:
            with self.subTest(name):
                self.draft_on(files)
                self.check(f"{SPEC_PATH}:1: 이전 채택 커밋", "스펙으로 기존 시안을 대조할 수 없습니다")

    def test_shared_style_tokens_and_shell_changes_flag_only_affected_scenes(self):
        ready, error = HTML.splitlines()
        value = '<input id="value" data-screen="SCR-001" data-state="정상" data-region="본문" value="1">'
        shell = f'<main class="list"><aside>메뉴</aside>\n{ready}\n{value}</main>'
        themes = [{"name": "기본", "tokens": {"colors.primary": "#145657"}},
                  {"name": "다크", "tokens": {"colors.primary": "#7fd1d2"}}]
        css = ":root { color: var(--colors-primary); }"

        def build(body=f"{shell}\n{error}", themes=themes, css=css):
            return design_sources.mockup_html(body, themes, css, "주문")

        adopted = build()
        self.put(MOCKUP, adopted)
        self.put("docs/design/README.md", INDEX + FULL.replace("COMMIT", self.snapshot({MOCKUP: adopted})))
        self.assertIn("수동 확인 0개, 오류 0개", self.check())
        style = "공통 스타일·토큰(<style>·<script>)이 채택 당시와 다릅니다: #error, #ready, #value"
        cases = [
            ("theme token", build(themes=[themes[0], {"name": "다크", "tokens": {"colors.primary": "#ffffff"}}]),
             [style], []),
            ("shared css", build(css=css + "\nmain { gap: 1rem; }"), [style], []),
            ("layout class", build(f"{shell.replace('list', 'grid')}\n{error}"),
             ["#ready를 감싼 상위 배치·셸", "#value를 감싼 상위 배치·셸"], ["#error"]),
            ("shell content", build(f"{shell.replace('메뉴', '전체 메뉴')}\n{error}"),
             ["#ready를 감싼 상위 배치·셸", "#value를 감싼 상위 배치·셸"], ["#error"]),
            ("sibling scene", build(shell.replace('value="1"', 'value="2"') + f"\n{error}"),
             ["#value의 HTML이 채택 당시와 다릅니다"], ["상위 배치", "#ready", "#error"]),
            ("contents order and theme name", build(f"{error}\n{shell}", [themes[0], {**themes[1], "name": "어두운"}]),
             [], ["장면 검토 필요"]),
        ]
        for name, html, present, absent in cases:
            with self.subTest(name):
                self.put(MOCKUP, html)
                output = self.check()
                self.assertIn(f"수동 확인 {len(present)}개, 오류 0개", output)
                for text in present:
                    self.assertIn(text, output)
                for text in absent:
                    self.assertNotIn(text, output)

        # A region approval names only its own scene for shared style changes.
        self.tag("orders-v2", self.snapshot({MOCKUP: adopted}))
        self.put("docs/design/README.md", INDEX + PARTIAL)
        self.put(MOCKUP, cases[1][1])
        output = self.check()
        self.assertIn("공통 스타일·토큰(<style>·<script>)이 채택 당시와 다릅니다: #ready\n", output)
        self.assertIn("수동 확인 1개, 오류 0개", output)

        # A second state makes the generator add its contents-list CSS; that alone is not a shared style change.
        alone = build(ready, themes[:1])
        self.assertNotIn("mockup-tools", alone)
        self.put(SPEC_PATH, SPEC.replace("| SCR-001 | 오류 | 조회 실패 |\n", ""))
        self.put("docs/design/README.md", INDEX + PARTIAL.splitlines(keepends=True)[0])
        self.put(MOCKUP, alone)
        self.tag("orders-v2", self.snapshot({MOCKUP: alone}))
        self.assertIn("수동 확인 0개, 오류 0개", self.check())
        self.put(SPEC_PATH, SPEC)
        self.put("docs/design/README.md", INDEX + PARTIAL)
        self.put(MOCKUP, build(f"{ready}\n{error}", themes[:1]))
        self.assertIn("수동 확인 0개, 오류 0개", self.check())

    def test_pattern_layout_and_required_selection_rules(self):
        self.put("docs/specs/shop/orders.md", SPEC.replace("LAY-001", "LAY-002"))
        self.put("docs/design/DESIGN.md", DESIGN.replace("좁으면 필터 접기", "없음"))
        self.check()
        self.put("docs/specs/shop/orders.md", SPEC.replace("LAY-001", "LAY-003"))
        self.check("PAT-001에 허용되지 않은 배치: LAY-003")
        self.put("docs/specs/shop/orders.md", SPEC)
        self.put("docs/design/DESIGN.md", DESIGN.replace("LAY-001, LAY-002", "LAY-001, LAY-999")
                 .replace("검색어·필터", "").replace("좁으면 필터 접기", "{{조건}}"))
        self.check("현행 페이지 템플릿이 아닙니다: LAY-999", "'기본 조합'", "'전환 조건'")

    def test_unlisted_state_needs_an_index_row_even_before_approval(self):
        self.put("docs/design/README.md", INDEX + PARTIAL.splitlines(keepends=True)[0])
        self.check("목록에 없는 시안 장면: mockups/shop/orders.html SCR-001 / 오류")

    def test_partial_region_does_not_require_every_region_to_be_listed(self):
        self.put("docs/design/mockups/shop/orders.html", HTML +
                 '<section id="body" data-screen="SCR-001" data-state="정상" data-region="본문"></section>')
        self.check()

    def test_approval_needs_a_calendar_date_and_version(self):
        for day, version in [("2026-02-29", "main"), ("20260301", "tag:"), ("없음", "없음"),
                             ("", "[현재](mockups/shop/orders.html)"), ("2026-03-01", "tag:orders..v2"),
                             ("2026-03-01", "tag:orders-v2~1"), ("2026-03-01", "tag:-orders"),
                             ("2026-03-01", "tag:orders/"), ("2026-03-01", "tag:orders.lock")]:
            with self.subTest(day=day, version=version):
                self.put("docs/design/README.md", INDEX + self.full.replace("2026-03-01", day)
                         .replace(self.commit[:7], version))
                self.check("결정일" if day != "2026-03-01" else "시안 버전", "시안 버전")

    def test_recorded_snapshot_rejects_newly_approved_frames(self):
        index = INDEX + self.full.replace(self.commit[:7], self.snapshot({MOCKUP: HTML.splitlines()[0]})[:7])
        self.put("docs/design/README.md", index)
        self.check("에 없던 장면을 채택 범위에 넣었습니다: SCR-001 / 오류 / -")
        self.put("docs/design/README.md", with_evidence(index, "DEC-9"))
        self.check("에 없던 장면을 채택 범위에 넣었습니다: SCR-001 / 오류 / -")

        self.tag("orders-v2", self.snapshot({MOCKUP: HTML.replace(' data-region="검색 도구"', "")}))
        self.put("docs/design/README.md", INDEX + PARTIAL)
        self.check("(tag:orders-v2)에 없던 장면을 채택 범위에 넣었습니다: SCR-001 / 정상 / 검색 도구")

        self.tag("orders-v2", self.commit)
        self.put(MOCKUP, HTML + '<section id="body" data-screen="SCR-001" data-state="정상" data-region="본문"></section>')
        self.put("docs/design/README.md", INDEX + PARTIAL.replace("| 검색 도구 |", "| 전체 |"))
        self.check("에 없던 장면을 채택 범위에 넣었습니다: SCR-001 / 정상 / 본문")

    def test_approved_anchor_cannot_be_renamed_even_with_a_new_shortcut(self):
        self.put(MOCKUP, HTML.replace('id="ready"', 'id="found"'))
        self.put("docs/design/README.md", INDEX + PARTIAL.replace("#ready", "#found"))
        self.check("채택 장면 주소 변경", "#ready → #found")
        self.put(MOCKUP, HTML.replace('id="error"', 'id="failed"'))
        self.put("docs/design/README.md", INDEX + PARTIAL.replace("#error", "#failed"))
        self.assertIn("수동 확인 0개", self.check())

    def test_ambiguous_history_does_not_allow_approval_to_expand(self):
        old = HTML.splitlines()[0]
        revision = self.snapshot({MOCKUP: old + old.replace('id="ready"', 'id="another"')})
        index = INDEX + FULL.replace("COMMIT", revision)
        self.put("docs/design/README.md", with_evidence(index, "DEC-9"))
        self.check("에 없던 장면을 채택 범위에 넣었습니다: SCR-001 / 오류 / -")

    def test_approval_requires_unambiguous_scene_even_with_different_ids(self):
        self.put(MOCKUP, HTML + HTML.splitlines()[0].replace('id="ready"', 'id="copy"'))
        self.check("시안 장면 중복", "검색 도구")

    def test_only_changed_approved_markup_is_flagged_for_review(self):
        original = HTML.replace(">검색<", '><section>조건</section>\n<button>검색</button><')
        self.tag("orders-v2", self.snapshot({MOCKUP: original.replace("\n", "\r\n")}))
        reordered = "<nav>목차</nav>\n" + original.replace("조회 실패", "실패한 조회")
        self.put(MOCKUP, reordered)
        self.assertIn("수동 확인 0개", self.check())
        for changed in [original.replace("<button>검색</button>", ""),
                        original.replace('id="ready"', 'class="compact" id="ready"')]:
            self.put(MOCKUP, changed)
            output = self.check()
            self.assertIn("장면 검토 필요", output)
            self.assertIn("#ready", output)
            self.assertIn("수동 확인 1개, 오류 0개", output)
            self.assertNotIn("#error", output)

    def test_linked_capture_must_be_the_image_the_mockup_was_made_with(self):
        capture = self.root / "docs/design/captures/ready.png"
        capture.parent.mkdir()
        old, new = b"\x89PNG before", b"\x89PNG after"
        version = design_check.image_version

        def linked(source):
            return HTML.replace(">검색<", f'><img data-capture="ready" src="{source}"><')

        before = linked(f"../../captures/ready.png?v={version(old)}")
        capture.write_bytes(old)
        self.put(MOCKUP, before)
        self.tag("orders-v2", self.snapshot({MOCKUP: before}))
        self.assertIn("수동 확인 0개, 오류 0개", self.check())
        capture.write_bytes(new)
        self.check("시안에 연결한 캡처가 바뀌었습니다")
        self.put(MOCKUP, before.replace(version(old), version(new)))
        self.assertIn("#ready의 HTML이 채택 당시와 다릅니다", self.check())
        self.put(MOCKUP, linked("data:image/png;base64,iVBORw0KGgo="))
        self.check()
        jpeg = b"\xff\xd8\xff"
        capture.with_name("ready.jpg").write_bytes(jpeg)
        for source, message in (("../../captures/ready.png", "시안에 연결한 캡처가 바뀌었습니다"),
                                ("../../captures/absent.png?v=1", "시안에 연결한 캡처를 읽을 수 없습니다"),
                                (f"../../captures/ready.jpg?v={version(jpeg)}", "시안에 연결한 캡처가 PNG가 아닙니다"),
                                ("data:image/jpeg;base64,/9j/", "저장소 안의 PNG 캡처를 연결하세요"),
                                ("../../../../../ready.png?v=1", "저장소 안의 PNG 캡처를 연결하세요"),
                                ("https://example.org/ready.png?v=1", "저장소 안의 PNG 캡처를 연결하세요")):
            with self.subTest(source):
                self.put(MOCKUP, linked(source))
                self.check(message)

    def test_unclosed_scene_requires_review_instead_of_matching_a_partial_snapshot(self):
        self.put(MOCKUP, HTML.replace("</section>", "</aside>", 1))
        output = self.check()
        self.assertIn("#ready의 끝을 확인할 수 없습니다", output)
        self.assertIn("수동 확인 1개, 오류 0개", output)

    def test_region_change_is_reported_for_the_correct_sibling(self):
        both = HTML + '<input id="value" data-screen="SCR-001" data-state="정상" data-region="본문" value="1">'
        self.put("docs/design/README.md", INDEX + FULL.replace("COMMIT", self.snapshot({MOCKUP: both})))
        self.put(MOCKUP, both.replace('value="1"', 'value="2"'))
        output = self.check()
        self.assertIn("#value", output)
        self.assertNotIn("#ready", output)
        self.assertIn("수동 확인 1개, 오류 0개", output)

    def test_recorded_snapshot_rejects_a_new_screen_under_full_scope(self):
        self.put(SPEC_PATH, SECOND_SCREEN)
        self.put(MOCKUP, HTML + '<section id="other" data-screen="SCR-002" data-state="정상"></section>')
        self.put("docs/design/README.md", INDEX + self.full.replace(ERROR, f"{ERROR} · [반품](mockups/shop/orders.html#other)"))
        self.check(f"채택 당시 시안({self.commit[:7]})에 없던 장면을 채택 범위에 넣었습니다: SCR-002 / 정상 / -")

    def test_recorded_snapshot_allows_old_unchanged_subset_and_new_draft_state(self):
        extra = '<section id="load" data-screen="SCR-001" data-state="로딩"></section>'
        older = self.snapshot({MOCKUP: HTML + extra, "docs/design/mockups/shop/other.html": extra})
        self.put("docs/design/README.md", INDEX + self.full.replace(self.commit[:7], older))
        self.check()
        self.tag("orders-v2", self.snapshot({MOCKUP: HTML.splitlines()[0]}), annotated=False)
        self.put("docs/design/README.md", INDEX + PARTIAL)
        self.check()

    def test_unavailable_history_needs_recorded_manual_evidence(self):
        moved = self.snapshot({"docs/design/mockups/orders.html": HTML})[:7]
        for version, reason in [("0000000000", "커밋 0000000000이 없습니다"), ("tag:orders-gone", "태그 orders-gone가 없습니다"),
                                (moved, f"{MOCKUP} 파일이 없습니다"),
                                ("[v2](https://example.org/orders/v2)", "고정 버전 링크")]:
            with self.subTest(version=version):
                index = INDEX + self.full.replace(self.commit[:7], version)
                self.put("docs/design/README.md", index)
                self.check(f"수동 확인 필요: {MOCKUP} 범위 전체 / 전체 / 전체, 시안 버전", reason, "'범위 대조 근거'")
                self.put("docs/design/README.md", with_evidence(index, "없음"))
                self.check("수동 확인 필요", "'범위 대조 근거'")
                for evidence in ["DEC-7", "[검토](https://example.org/reviews/7)"]:
                    self.put("docs/design/README.md", with_evidence(index, evidence))
                    output = self.check()
                    self.assertIn(f"수동 확인 필요: {MOCKUP}", output)
                    self.assertIn("수동 확인 1개, 오류 0개", output)

    def test_recorded_hash_must_name_a_local_commit(self):
        blob = self.git("hash-object", "-w", "--stdin", data=b"not a mockup")
        self.tag("orders-blob", blob, annotated=False)
        self.git("update-ref", "refs/heads/facade0", self.commit)
        self.addCleanup(self.git, "update-ref", "-d", "refs/heads/facade0")
        for version, message in [(blob[:10], "커밋이 아닌 Git 개체"), ("tag:orders-blob", "커밋을 가리키지 않습니다"),
                                 ("facade0", "같은 이름의 Git 참조")]:
            with self.subTest(version=version):
                self.put("docs/design/README.md", with_evidence(INDEX + self.full.replace(self.commit[:7], version), "DEC-7"))
                self.check(message)
        self.put("docs/design/README.md", INDEX + self.full.replace(self.commit[:7], self.commit.upper()))
        self.check()

    def test_same_spec_names_in_different_directories_keep_distinct_mockups(self):
        self.put("docs/specs/README.md", "| 문서 |\n| --- |\n| [주문](shop/orders.md) |\n| [관리](admin/orders.md) |\n")
        admin = SPEC.replace("shop/", "admin/").replace("DESIGN-EX-001", "없음")
        self.put("docs/specs/admin/orders.md", admin)
        self.put("docs/design/mockups/admin/orders.html", HTML)
        both = self.snapshot({MOCKUP: HTML, "docs/design/mockups/admin/orders.html": HTML})
        self.put("docs/design/README.md", INDEX + PARTIAL + self.full.replace(self.commit[:7], both[:7]).replace("shop/", "admin/"))
        self.check(checker=docs_check)
        self.check()
        self.put("docs/specs/admin/orders.md", admin.replace("mockups/admin/", "mockups/"))
        self.check("mockups/admin/orders.html 파일을 링크해야 합니다.")

    def test_shortcut_cannot_target_a_missing_or_non_scene_id(self):
        self.put("docs/design/mockups/shop/orders.html", '<nav id="menu"></nav>' + HTML)
        self.put("docs/design/README.md", INDEX + self.full.replace("#ready", "#gone").replace("#error", "#menu"))
        self.check("시안 장면을 찾을 수 없는 바로가기: mockups/shop/orders.html#gone",
                   "시안 장면을 찾을 수 없는 바로가기: mockups/shop/orders.html#menu")

    def test_shortcut_cannot_link_to_another_approval_scope(self):
        self.put("docs/design/README.md", INDEX + PARTIAL.replace(READY, ERROR))
        self.check("목록 행의 범위와 다른 장면 바로가기", "화면·상태 바로가기 누락")

    def test_full_approval_still_needs_a_link_per_state(self):
        self.put("docs/design/README.md", INDEX + self.full.replace(ERROR, READY))
        self.check("화면·상태 바로가기 누락: ('SCR-001', '오류')")

    def test_duplicate_and_missing_scene_anchors(self):
        self.put("docs/design/mockups/shop/orders.html", '<nav id="ready"></nav>' + HTML.replace('id="error"', ''))
        self.check("HTML id 중복: ready", "장면에 공백 없는 HTML id가 필요합니다")

    def test_file_approval_cannot_overlap_a_draft_state(self):
        self.put("docs/design/README.md", INDEX + self.full + PARTIAL)
        self.check(checker=docs_check)
        self.check("docs/design/README.md:5:", "시안 채택 범위 중복")

    def test_missing_evidence_and_unknown_region(self):
        self.put("docs/design/README.md", INDEX + PARTIAL.replace("DEC-2", "없음").replace("검색 도구", "본문"))
        self.check("'채택 근거'", "시안에 없는 범위")

    def test_html_must_cover_exact_spec_states(self):
        self.put("docs/design/mockups/shop/orders.html", HTML.replace("오류", "로딩"))
        self.check("시안에 빠진 화면·상태", "스펙과 다른 시안 화면·상태")

    def test_same_screen_id_in_another_spec_cannot_reuse_an_exception(self):
        self.put("docs/specs/README.md", "| 문서 |\n| --- |\n| [주문](shop/orders.md) |\n| [고객](shop/users.md) |\n")
        self.put("docs/specs/shop/users.md", SPEC.replace("[주문](../../design/mockups/shop/orders.html)", "없음"))
        self.check("docs/specs/shop/users.md:", "이 스펙·화면에 허용되지 않은 예외")

    def test_invalid_choices_and_unused_exception(self):
        self.put("docs/specs/shop/orders.md",
                 SPEC.replace("LAY-001 | PAT-001 | DESIGN-EX-001", "PAT-001 | PAT-009 | 없음"))
        self.check("현행 페이지 템플릿이 아닙니다", "현행 패턴이 아닙니다", "디자인 선택에 예외가 없습니다")

    def test_duplicate_choice_and_retired_id(self):
        self.put("docs/design/DESIGN.md", DESIGN.replace("PAT-001", "LAY-001") +
                 "\n| 이전 ID | 대체 ID |\n| --- | --- |\n| LAY-001 | 폐기 |\n")
        self.check("선택 ID 형식 오류 또는 중복", "이전 ID를 현행 기준으로 재사용")

    def test_unlinked_html_is_not_a_spec(self):
        self.put("docs/specs/shop/orders.md", SPEC.replace("[주문](../../design/mockups/shop/orders.html)", "없음"))
        self.check("시안을 연결한 스펙 헤더가 없습니다")


if __name__ == "__main__":
    unittest.main(verbosity=2)
