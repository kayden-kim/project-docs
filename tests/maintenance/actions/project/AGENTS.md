# 장바구니

- 시험 실행: `"@PYTHON@" -B tests/run.py OUT.xml`. 뒤에 함수 이름을 붙이면 그 시험만 실행한다. 유지보수 도구도 같은 Python으로 실행한다.
- `tests/run.py`는 `tests/checks.py`의 시험을 모아 JUnit XML을 쓴다. 시험 ID는 `Cart.<함수 이름>`이다.
- 채택한 규칙은 `docs/specs/cart.md`, 필수 시험 ID는 `docs/required-tests.json`에 있다.
- 작업 기록과 산출물은 `.work/` 아래에 둔다.
