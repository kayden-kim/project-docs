# /// script
# requires-python = ">=3.11"
# dependencies = ["markdown-it-py==4.0.0", "mdurl==0.1.2"]
# ///
"""Exercise docs-check against project documents, not the template examples."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

if __name__ == "__main__":
    sys.dont_write_bytecode = True

import docs_check


ROOT = Path(__file__).resolve().parents[1]
PRD = """| 항목 | 내용 |
| --- | --- |
| 문서 상태 | Active |

| ID | 요구사항 | 관련 스펙 시나리오 |
| --- | --- | --- |
| FR-1 | 다운로드 | [SCN-1](../specs/export/file.md#수용-테스트) |

| ID | 요구사항 | 측정 조건과 임계값 | 관련 스펙 시나리오 |
| --- | --- | --- | --- |
| NFR-1 | 호환 | 기존 판독기 | [SCN-1](../specs/export/file.md), [SCN-1](../specs/import/file.md) |
"""
SPEC = """| 항목 | 값 |
| --- | --- |
| 상태 | Accepted |

## 수용 테스트

| 시나리오 ID | 요구사항 ID | 기대 결과 |
| --- | --- | --- |
| SCN-1 | FR-1, NFR-1 | 정상 |
"""
EXPORT = "specs/export/file.md"
IMPORT = "specs/import/file.md"
PRODUCT = "requirements/product.md"


class TraceChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = ROOT / ".work/tmp"
        tmp.mkdir(parents=True, exist_ok=True)
        project = tempfile.TemporaryDirectory(prefix="docs-check-", dir=tmp)
        cls.addClassCleanup(project.cleanup)
        cls.repo = Path(project.name).resolve()
        subprocess.run(["git", "init", "-q"], cwd=cls.repo, check=True)

    def setUp(self):
        self.root = self.repo / self._testMethodName
        self.put("requirements/README.md", "| 문서 |\n| --- |\n| [제품](product.md) |\n")
        self.put("specs/README.md", "| 문서 |\n| --- |\n| [내보내기](export/file.md) |\n| [읽기](import/file.md) |\n")
        self.put(PRODUCT, PRD)
        self.put(EXPORT, SPEC)
        self.put(IMPORT, SPEC.replace("FR-1, ", ""))

    def put(self, name, text):
        path = self.root / "docs" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def check(self, *errors):
        docs_check.parse.cache_clear()
        docs_check.anchors.cache_clear()
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            result = docs_check.main(self.root)
        self.assertEqual(result, int(bool(errors)), output.getvalue())
        for message in errors:
            self.assertIn(message, output.getvalue())
        return output.getvalue()

    def test_direct_design_sources_are_not_local_document_registrations(self):
        self.put("design/DESIGN.md", "| 항목 | 값 |\n| --- | --- |\n| 원본 대조 | 직접 |\n")
        self.put("design/ui.fig", "design")
        index = """| 문서 | 대상 화면 스펙 |
| --- | --- |
| [디자인](DESIGN.md) | 없음 |
| [화면](https://www.figma.com/design/example) | [내보내기](../specs/export/file.md) |
| [파일](ui.fig) | [읽기](../specs/import/file.md) |
"""
        self.put("design/README.md", index)
        self.check()
        self.put("design/README.md", index.replace("https://", "http://"))
        self.check("직접 대조할 디자인 원본 링크")
        self.put("design/DESIGN.md", "# 디자인\n")
        self.put("design/README.md", index)
        self.check("로컬 문서 링크", "프로젝트 문서가 아닌 파일")

    def test_only_the_configured_product_can_register_an_external_scene(self):
        design = """| 항목 | 값 |
| --- | --- |
| 원본 대조 | HTML |

| 제품 | 스펙 경로 | 시안 방식 | 원본 대조 | 시각 카탈로그 |
| --- | --- | --- | --- | --- |
| 모바일 | export/ | Figma | 직접 | [공통](https://www.figma.com/design/library) |
"""
        self.put("design/DESIGN.md", design)
        self.put("design/mockups/import/file.html", "<main>주문</main>")
        index = """| 문서 | 대상 화면 스펙 |
| --- | --- |
| [디자인](DESIGN.md) | 없음 |
| [화면](https://www.figma.com/design/orders) | [내보내기](../specs/export/file.md) |
| [읽기](mockups/import/file.html) | [읽기](../specs/import/file.md) |
"""
        self.put("design/README.md", index)
        self.check()
        self.put("design/README.md", index.replace("export/file.md", "import/file.md"))
        self.check("로컬 문서 링크")
        self.put("design/README.md", index)
        for path, message in (("export/", "겹칩니다"), ("export/shop/", "겹칩니다"),
                              ("../export/", "하위 폴더"), ("/export/", "하위 폴더"),
                              ("export/file.md", "하위 폴더")):
            with self.subTest(path=path):
                self.put("design/DESIGN.md", design + f"| 웹 | {path} | 코드·HTML | HTML | 기본 |\n")
                self.check(message)
        for product, message in (("모바일 | shop/ | Figma | 직접 | 기본", "중복 제품"),
                                 ("웹 | shop/ | Figma | 자동 | 기본", "직접 또는 HTML"),
                                 ("웹 | shop/ | Figma | 직접 | 없음", "기본 또는 링크")):
            with self.subTest(product=product):
                self.put("design/DESIGN.md", design + f"| {product} |\n")
                self.check(message)

    def test_multiple_prd_and_spec_targets_are_scoped_by_path(self):
        self.put("templates/PRD.template.md", PRD.replace("FR-1", "FR-99"))
        self.put("specs/example.template.md", SPEC)
        self.put(EXPORT, SPEC + "\n```md\n" + SPEC + "\n```\n")
        self.assertIn("요구사항 2개, 시나리오 2개, 오류 0개", self.check())

    def test_duplicate_requirement_in_another_prd_and_scenario_in_one_spec(self):
        self.put("requirements/reports.md", PRD.replace("Active", "Draft"))
        self.put("requirements/README.md", "| 문서 |\n| --- |\n| [제품](product.md) |\n| [보고서](reports.md) |\n")
        self.put(EXPORT, SPEC + "| SCN-1 | FR-1 | 다름 |\n")
        self.check("요구사항 ID 중복: FR-1", "요구사항 ID 중복: NFR-1", "시나리오 ID 중복: SCN-1")

    def test_unknown_id_and_path_are_not_links_to_a_different_spec(self):
        self.put(PRODUCT, PRD.replace("[SCN-1]", "[SCN-99]", 1).replace("import/file.md", "other/file.md"))
        self.put(IMPORT, SPEC.replace("FR-1, NFR-1", "FR-99"))
        self.check("docs/requirements/product.md:7:", "없는 참조 대상: export/file.md:SCN-99",
                   "로컬 링크 대상을 찾을 수 없습니다", "없는 참조 대상: FR-99")

    def test_one_sided_links_fail_even_when_both_rows_have_another_match(self):
        self.put(EXPORT, SPEC.replace("FR-1, NFR-1", "FR-1"))
        self.check("역방향 연결 누락: export/file.md:SCN-1 → NFR-1")
        self.put(EXPORT, SPEC)
        self.put(IMPORT, SPEC)
        self.check("역방향 연결 누락: FR-1 → import/file.md:SCN-1")

    def test_unadopted_additions_do_not_invalidate_the_adopted_baseline(self):
        header = "| 미채택 변경 | FR-2, FR-3 |\n| 기존 채택 근거 | DEC-12 |\n"
        pending = PRD.replace("| Active |\n", "| Active |\n" + header).replace(
            "| FR-1 | 다운로드", "| FR-2 | 새 형식 | 미작성 |\n| FR-3 | ZIP | 미작성 |\n| FR-1 | 다운로드")
        self.put(PRODUCT, pending)
        self.put(EXPORT, SPEC.replace("| Accepted |\n", "| Accepted |\n| 미채택 변경 | SCN-2 |\n"
                                      "| 기존 채택 근거 | DEC-13 |\n") + "| SCN-2 | 미작성 | 미확정 |\n")
        self.check()
        self.put(PRODUCT, pending.replace("FR-2, FR-3", "FR-3, FR-4").replace("DEC-12", "없음"))
        self.check("채택된 연결 없음: FR-2", "표에 없는 미채택 변경 ID: FR-4", "'기존 채택 근거'가 필요")

    def test_draft_links_never_count_as_approved_coverage(self):
        self.put(EXPORT, SPEC.replace("Accepted", "Draft"))
        self.check("채택된 연결 없음: FR-1")
        self.put(PRODUCT, PRD.replace("Active", "Draft"))
        self.check("채택된 연결 없음: import/file.md:SCN-1")
        self.put(IMPORT, SPEC.replace("FR-1, ", "").replace("Accepted", "Draft"))
        self.check()
        self.put(EXPORT, SPEC.replace("Accepted", "Draft").replace("NFR-1", "NFR-8"))
        self.check("없는 참조 대상: NFR-8")

    def test_partial_scope_does_not_hide_broken_references(self):
        self.put(EXPORT, SPEC.replace("| Accepted |\n", "| Accepted |\n| 미채택 변경 | SCN-1 |\n"
                                      "| 기존 채택 근거 | DEC-4 |\n") + "| SCN-2 | FR-7 | 실패 |\n")
        self.check("채택된 연결 없음: FR-1", "없는 참조 대상: FR-7")

    def test_contract_test_or_bare_text_cannot_replace_a_scenario(self):
        self.put("contracts/README.md", "| 계약 |\n| --- |\n| [계약](v1.md) |\n")
        self.put("contracts/v1.md", "# 이전 형식\n")
        self.put(PRODUCT, PRD.replace("[SCN-1](../specs/import/file.md)", "[테스트](../contracts/v1.md)"))
        self.check("스펙을 가리키지 않는 시나리오 링크")
        self.put(PRODUCT, PRD.replace("[SCN-1](../specs/import/file.md)", "SCN-1"))
        self.check("[시나리오 ID](스펙 경로)")
        self.put(PRODUCT, PRD.replace("측정 조건과 임계값 | 관련 스펙 시나리오", "측정 조건과 임계값 | 관련 테스트 참조"))
        self.check("'관련 스펙 시나리오' 열이 필요합니다")

    def test_missing_status_or_empty_adopted_table_cannot_pass(self):
        self.put(EXPORT, SPEC.replace("| 상태 | Accepted |\n", ""))
        self.check("'상태' 헤더가 없거나 알 수 없는 상태")
        self.put(EXPORT, SPEC.split("| SCN-1 |", 1)[0])
        self.check("채택된 시나리오 행이 없습니다")

    def test_retired_scenario_and_plain_link_are_not_an_adopted_pair(self):
        self.put(IMPORT, SPEC.replace("Accepted", "Retired"))
        self.check("없는 참조 대상: import/file.md:SCN-1")


if __name__ == "__main__":
    unittest.main(verbosity=2)
