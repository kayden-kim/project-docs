# /// script
# requires-python = ">=3.11"
# dependencies = ["markdown-it-py==4.0.0", "mdurl==0.1.2"]
# ///
"""Check design and document diagnostics in isolated project directories."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

if __name__ == "__main__":
    sys.dont_write_bytecode = True

import design_check
import docs_check


ROOT = Path(__file__).resolve().parents[1]
DESIGN = """| 항목 | 값 |
| --- | --- |
| 상태 | Accepted |

| 선택 ID | 이름 | 적용 범위 | 대표 화면·원본 |
| --- | --- | --- | --- |
| LAY-001 | 목록 | 주문 | SCR-001 |
| PAT-001 | 검색 | 주문 목록 | SCR-001 |

| ID | 대상 스펙 | 화면 ID | 대상과 범위 | 예외 기준 | 이유·채택 근거 | 재검토 조건 |
| --- | --- | --- | --- | --- | --- | --- |
| DESIGN-EX-001 | [주문](../specs/shop/orders.md) | SCR-001 | 검색 도구 | 넓은 버튼 | 긴 문구, DEC-3 | 문구 단축 |
"""
SPEC = """| 항목 | 값 |
| --- | --- |
| HTML 시안 | [주문](../../design/mockups/orders.html) |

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
INDEX = """| 문서 | 화면·상태 바로가기 | 상태 | 대상 화면 스펙 | 화면 ID | 화면 상태 | 영역 | 채택 근거 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [디자인](DESIGN.md) | 없음 | Accepted | 없음 | 없음 | 없음 | 없음 | DEC-1 |
"""
READY = "[정상](mockups/orders.html#ready)"
ERROR = "[조회 오류](mockups/orders.html#error)"
PARTIAL = f"""| [주문](mockups/orders.html) | 주문 목록: {READY} | Accepted | [주문](../specs/shop/orders.md) | SCR-001 | 정상 | 검색 도구 | DEC-2 |
| [주문](mockups/orders.html) | 주문 목록: {ERROR} | Draft | [주문](../specs/shop/orders.md) | SCR-001 | 오류 | 전체 | 없음 |
"""
FULL = f"| [주문](mockups/orders.html) | 주문 목록: {READY} · {ERROR} | Accepted | [주문](../specs/shop/orders.md) | 전체 | 전체 | 전체 | DEC-4 |\n"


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
        self.put("docs/design/mockups/orders.html", HTML)

    def put(self, path, text):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")

    def check(self, *errors, checker=design_check):
        docs_check.parse.cache_clear()
        docs_check.anchors.cache_clear()
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            result = checker.main(self.root)
        self.assertEqual(result, int(bool(errors)), output.getvalue())
        for message in errors:
            self.assertIn(message, output.getvalue())

    def test_full_and_disjoint_partial_decisions(self):
        self.check()
        self.put("docs/design/README.md", INDEX + FULL)
        self.check()

    def test_shortcut_cannot_target_a_missing_or_non_scene_id(self):
        self.put("docs/design/mockups/orders.html", '<nav id="menu"></nav>' + HTML)
        self.put("docs/design/README.md", INDEX + FULL.replace("#ready", "#gone").replace("#error", "#menu"))
        self.check("시안 장면을 찾을 수 없는 바로가기: mockups/orders.html#gone",
                   "시안 장면을 찾을 수 없는 바로가기: mockups/orders.html#menu")

    def test_shortcut_cannot_link_to_another_approval_scope(self):
        self.put("docs/design/README.md", INDEX + PARTIAL.replace(READY, ERROR))
        self.check("목록 행의 범위와 다른 장면 바로가기", "화면·상태 바로가기 누락")

    def test_full_approval_still_needs_a_link_per_state(self):
        self.put("docs/design/README.md", INDEX + FULL.replace(ERROR, READY))
        self.check("화면·상태 바로가기 누락: ('SCR-001', '오류')")

    def test_duplicate_and_missing_scene_anchors(self):
        self.put("docs/design/mockups/orders.html", '<nav id="ready"></nav>' + HTML.replace('id="error"', ''))
        self.check("HTML id 중복: ready", "장면에 공백 없는 HTML id가 필요합니다")

    def test_file_approval_cannot_overlap_a_draft_state(self):
        self.put("docs/design/README.md", INDEX + FULL + PARTIAL)
        self.check(checker=docs_check)
        self.check("docs/design/README.md:5:", "시안 채택 범위 중복")

    def test_missing_evidence_and_unknown_region(self):
        self.put("docs/design/README.md", INDEX + PARTIAL.replace("DEC-2", "없음").replace("검색 도구", "본문"))
        self.check("'채택 근거'", "시안에 없는 범위")

    def test_html_must_cover_exact_spec_states(self):
        self.put("docs/design/mockups/orders.html", HTML.replace("오류", "로딩"))
        self.check("시안에 빠진 화면·상태", "스펙과 다른 시안 화면·상태")

    def test_same_screen_id_in_another_spec_cannot_reuse_an_exception(self):
        self.put("docs/specs/README.md", "| 문서 |\n| --- |\n| [주문](shop/orders.md) |\n| [고객](shop/users.md) |\n")
        self.put("docs/specs/shop/users.md", SPEC.replace("[주문](../../design/mockups/orders.html)", "없음"))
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
        self.put("docs/specs/shop/orders.md", SPEC.replace("[주문](../../design/mockups/orders.html)", "없음"))
        self.check("시안을 연결한 스펙 헤더가 없습니다")


if __name__ == "__main__":
    unittest.main(verbosity=2)
