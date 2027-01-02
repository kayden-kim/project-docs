# 검증 최적화와 전후 비교

## 무엇을 줄일 수 있는가

목표는 **같은 결함을 더 적은 비용으로 발견하는 것**이다. 줄이기 전 채택한 조건 → 진입점과 환경 → 입력과 초기 상태 → 관찰값과 단언 → 검출했던 결함 → 실행 시점을 대조한다. 같은 줄을 실행하거나 같은 태그가 있어도 중복이 아니다.

| 관찰 | 조치와 보존 조건 |
| --- | --- |
| 동일한 경로·입력 분류·단언·실행 시점의 복제본 | 남은 시험이 각 경계·거절·실패 뒤 상태를 구별하는지 먼저 확인하고 삭제·통합한다. |
| 여러 명령에서 같은 시험 반복 | 환경과 목적까지 같을 때만 호출을 줄인다. 필수 명령의 수집·실패 전파와 결과 소비자를 유지한다. |
| E2E가 계산 조합까지 반복 | 같은 입력과 독립 기대값으로 조합만 단위·속성 시험으로 이관한다. 화면·권한·저장·복구 경계와 대표 실패 동선은 남긴다. |
| 느리거나 간헐적으로 실패 | 첫 실패를 보존해 재시도·단독·묶음 실행과 대조한다. 공유 상태·시계·대기·부하를 분리한다. 삭제하거나 건너뛰지 않는다. |
| 폐기된 동작 또는 항상 통과하는 시험 | 실제 폐기 결정과 남은 호환 경로를 먼저 확인한다. 유효한 요구라면 삭제 대신 판정을 고친다. 보장 자체를 없애는 결정은 별도로 받는다. |

예: 할인율 20개 중 계산만 다른 18개는 단위 시험으로 옮길 수 있다. 브라우저 통화 형식·반올림 표시·입력 제한에 영향이 있는 값은 화면에도 남긴다. 서버 권한과 저장 실패 뒤 복구는 단위 계산으로 대체할 수 없다.

알려진 회귀 입력은 원래 위반을 검출하는지 대체 검사로도 확인한다. 과거 실패 기록이 없다면 실제 입력·관찰·단언을 대조하고 실증하지 못한 부분을 적는다. **동등성을 설명할 수 없으면 줄이지 않는다.** 새 결함 주입은 별도 요청이나 기존 필수 범위에서만 한다.

## 필수 비교 리포트

삭제·축소·통합·이관을 포함한 **모든 최적화**에 적용한다. 기각·중단도 기록한다. 평가만 요청하면 기존 자료로 답한다. 유지보수를 맡았을 때만 아래 명령을 실행한다.

- Git 작업 트리 루트에서 Python 3.11 이상과 이 스킬의 [report.py](../scripts/report.py)를 쓴다. `scripts/` 전체가 필요하다. 아래 `REPORT`는 그 파일의 절대 경로다. 예시 `night-01` 대신 매 실행마다 고유 ID를 쓴다. ID는 영문 소문자·숫자로 시작하며 `-`, `_` 포함 최대 64자다.
- `.work/`를 Git에서 제외한다. `.work/reports/verification-maintenance/<실행 ID>/`에 `summary.md`, `summary.json`, `raw/`와 변경별 `comparison.md`, `comparison.json`을 남긴다. 실행 목록과 지문은 별도 `.work/verification-maintenance/`에서 관리한다. 진행 중에는 두 곳 모두 보존한다. 장기 보존할 결과는 두 곳을 함께 보관하고 중요한 기준 지문은 독립적인 저장소에 보관한다. 이 도구는 같은 계정으로 모든 기록을 다시 쓰는 행위까지 증명하지 않는다.
- 먼저 다른 작업·공유 자원과 충돌하지 않는지, 실제 적용할 필수 명령과 보호 기준이 모두 포함됐는지 확인한다. **명령과 사본은 직접 검토한 것만 사용한다.** 하위 프로세스는 실행 환경을 상속한다. 비밀·운영 연결·실데이터가 없는 환경에서 실행하고 명령·로그에 민감한 값을 넣지 않는다.

### 기존 근거로 초안 만들기

`python REPORT night-01 --draft .work/plan-source.json`은 명령을 실행하지 않고 검토할 JSON을 출력한다. 기존 `formal-coverage.json`, 집계 `summary.json` 또는 단일 형식·속성 검사 실행 기록도 직접 입력할 수 있다. 여러 자료를 묶는 예:

```json
{
  "scope":"장바구니 할인",
  "suites":{
    "price":{"layer":"unit","format":"junit","report":".work/reports/price.xml",
             "command":["python","-m","pytest","tests/test_price.py","--junitxml={result}"]}
  },
  "scenarios":".work/reports/tests.json"
}
```

경로는 프로젝트 루트 기준이다. `inventory`에는 규칙 목록이나 집계 보고서 경로를, `scenarios`에는 `revision`과 `tests` 아래 시험별 `scenarios`, `status`가 있는 일반 시험 보고서 경로를 지정한다. 없는 자료는 생략한다. 형식·속성 검사는 `report`에 기존 실행 기록 경로를 쓴다. `result`에는 새 실행이 결과를 기록할 파일을 지정한다.

`draft.review`에서 다른 버전·재사용·부분 대응·미연결 조건을 확인한다. 부분 대응의 `:remaining`은 아직 확인하지 않은 조건이다. 무엇이 남았는지 명시하고 검사에 연결한다. 시나리오별로 독립적인 단언을 나누고 실제 명령·조건·보호 대상과 모든 `null`을 채운 뒤 `draft`를 제거해야 실행할 수 있다. `permissions`, `impact`, `exceptions`도 초안 입력에서 옮길 수 있다. 기존 측정값을 필수 하한으로 추정하지 않는다.

### 시작 전 고정할 범위

작은 예시다. 실제 실행기·테스트 ID·조건으로 대체한다. `suites`는 매 회차 순서대로 실행하는 대상이다. `required`는 마지막에만 추가 실행할 프로젝트 필수 명령이다. 같은 시험을 두 곳에 중복 지정하지 않는다. 기존 필수 검사가 이미 전부 포함됐으면 `{}`를 쓴다. 공통 실행기의 보호 대조가 필수라면 그 완료 명령을 빠뜨리지 않는다.

```json
{
  "scope": "장바구니 할인",
  "conditions": "Python 3.12 / pytest 8 / 금액 표본 v3 / 한 작업자 / 준비된 캐시",
  "permissions": {"tests":["tests/test_price.py"], "protected":["tests/policy/"]},
  "impact": {"tests/test_price.py":["price"]},
  "suites": {
    "price": {"layer":"unit", "format":"junit", "command":["python","-m","pytest","tests/test_price.py","--junitxml={result}"]}
  },
  "required": {"lint":{"kind":"command","command":["just","lint"]}},
  "protected": ["price::tests.test_price.test_zero"],
  "coverage": {
    "zero": {"scenario":"cart.md:SCN-001", "layer":"unit", "observe":"잔액 0원에서 추가 차감 거절, 잔액 유지", "tests":["price::tests.test_price.test_zero"], "regressions":["price::tests.test_price.test_zero"]},
    "rate": {"scenario":"cart.md:SCN-001", "layer":"unit", "observe":"할인율 상한에서 최종 금액 일치", "tests":["price::tests.test_price.test_limit","price::tests.test_price.test_copy"]}
  }
}
```

- `permissions`가 없으면 **관찰 전용**이다. `tests`는 수정해도 되는 검증 파일이다. 제품 결함 수정까지 직접 맡겼을 때만 `"product":["src/price.py"],"approval":"담당자가 승인한 할인 오류 수정 범위"`를 추가한다. 승인 문구만으로 권한을 얻지는 못한다. 파일은 정확한 상대 경로, 폴더는 마지막에 `/`를 붙인다. 두 범위는 겹칠 수 없다. `permissions.protected`의 파일·폴더가 우선한다. CI, 배포, 요구사항·스펙, 규칙 목록, 지침 등 [고정 보호 경로](../scripts/scope.py)는 지정해도 수정할 수 없다. 프로젝트별 보호 파일도 빠뜨리지 않는다. 이 도구는 변경 채택을 제한하며 명령의 파일 접근 자체를 격리하지 않는다.
- `impact`에는 경로별 영향 묶음을 **호출자까지** 적는다. 예: `"impact":{"tests/":["unit"],"tests/api/":["integration","web"]}`이면 `tests/api/` 변경에는 세 묶음이 모두 필요하다. 변경 명세의 `suites`로 그 범위를 선택한다. 파일 하나라도 영향 범위가 없으면 전체를 실행한다. 추가·제거·대체·재현할 검사나 같은 관찰 조건에 속한 묶음은 분리하지 않는다.
- `exceptions`에는 작업과 무관하고 이미 승인한 예외만 남긴다. 예: `"exceptions":{"price::tests.test_price.test_linux":{"status":"skipped","reason":"Linux에서만 실행"}}`. `skipped`나 `expected_failure`만 허용한다. 전체 묶음에서 같은 상태로 수집돼야 한다. 새 제외·누락·상태 변경은 중단 사유다. 제외는 직접 통과가 아니며 제외만 남은 묶음은 실패한다. 관찰·회귀·보호·필수 검사와 하한이 있는 검사에는 쓸 수 없다.
- `coverage`의 키는 독립적으로 빠질 수 있는 관찰 조건이다. 각 조건을 `unit`, `integration`(계약 포함), `e2e`, `property`, `formal` 중 한 계층과 **실제로 수집하는** `묶음::시험 ID`에 연결한다. 화면 표시와 재시작 뒤 저장 상태는 따로 등록한다. 필요한 검사가 없으면 `tests: []`로 두고 먼저 보강한다. 계산만 옮겨도 되는 조건에 한해서 변경 전에 `move_to: "unit"` 또는 `"property"`를 지정한다. `protected`와 조건별 `regressions`의 검사 ID는 삭제·축소할 수 없다.
- 기존 결과는 시험 ID 확인에만 사용한다. 도구가 새 명령의 종료 코드·시각·경과 시간·원본·수집 ID·판정을 기록한다. `conditions`에는 자동으로 알 수 없는 도구 버전·입력·시드·탐색 한도·동시성·캐시를 명시한다. 숨겨진 캐시 재사용은 실행기에서 끈다. 시험 의미, 명령이 실제 제품을 호출하는지, 보고하지 않은 환경 차이는 사람이 따로 확인한다.

`minimums`는 `묶음::검사 ID`별로 미리 채택한 하한이다. 예: `"minimums":{"rules::orders/refund":{"cases":1000,"class_hits":{"retry":30},"test_ids":["refund_once"]}}`. `cases`, `states`, `proofs`, `depth`, `max_sequence`, `collected`, `depth_limit`, `sequence_limit`, `concurrency`는 양의 정수다. `class_hits`, `state_hits`, `test_cases`는 이름별 하한, `test_class_hits`는 시험별 분류 하한이다. `test_ids`, `checked_predicates`는 포함해야 하는 목록이고 `bounds`는 정확히 대조할 문자열이다. 하한이 있는 검사를 다른 ID로 바꿀 수 없다. 필수량이 측정되지 않으면 추정하지 않는다.

### 추가 필수 검사

`required`는 단계 이름과 아래 명세를 연결한다. 기존 인수 배열만 쓰는 계획은 종류와 근거를 명시해 갱신한다. 이름은 묶음·그룹·단계 사이에서 고유해야 한다. 동일 필수 명령은 한 번만 등록한다.

| `kind` | `command` 외 항목과 통과 기준 |
| --- | --- |
| `command` | 빌드·린트처럼 정상 종료가 판정의 전부인 경우만 사용한다. 시험 실행에는 쓰지 않는다. |
| `tests` | `format`, `tests`, 필요하면 `result`. `tests`는 묶음 접두사를 뺀 필수 ID 배열이다. 모두 직접 통과해야 하고 다른 시험도 실패·불안정하면 안 된다. |
| `formal`, `properties` | `tests`, `result` 파일 경로, `completion` 명시. 재사용 없는 전체 통과가 기본이다. 채택한 규칙 목록이 있으면 `completion: true`로 기존 완료 명령을 실행한다. 같은 명령에서 새로 만든 `completion.json`의 시각·시도 ID와 실행 기록 및 `.work/reports/formal-coverage/summary.json`의 지문을 대조한다. 집계한 버전·규칙 목록·검사 결과도 일치해야 한다. 프로젝트 완료 판정이 인정한 설계 결과만 재사용할 수 있고 직접 측정과 구분한다. |
| `group` | `command` 대신 `steps`에 이름별 필수 단계들을 넣는다. 순서대로 모든 하위 단계를 확인한다. |

예: `"release":{"kind":"group","steps":{"api":{"kind":"tests","command":["python","-m","pytest","tests/api","--junitxml={result}"],"format":"junit","tests":["api.Cart.adds"]},"rules":{"kind":"properties","command":["just","formal-verify"],"tests":["orders/refund"],"result":".work/reports/formal/properties.json","completion":true}}}`. 규칙 목록이 있는 측정 묶음은 같은 목록과 검증 축을 다룬 최종 완료 판정도 필요하다. 규칙 목록이 없는 단독 실행은 `completion: false`로 둘 수 있다. **보호 정책과 채택 범위는 프로젝트 완료 도구가 판정한다.** 유지보수 도구가 그 정책을 대신하지 않는다.

### 기존 결과 연결

`command`는 셸 문자열이 아닌 인수 배열이다. `{result}`와 `VERIFICATION_RESULT`는 매 명령마다 새 결과 경로다. 시험이 직접 파일을 쓰게 한다. 표준 출력만 결과인 경우 `result: "stdout"`을 쓴다. 이때 진단 문구까지 섞이면 파싱에 실패한다. 경로가 고정된 러너는 `result`에 프로젝트 기준 상대 파일 경로를 지정한다. 원본을 먼저 보관하며 실행 중 바뀌지 않은 파일은 거부한다.

| `format` | 실행기와 시험 ID 예시 |
| --- | --- |
| `junit` | pytest·JUnit·Gradle·Kotest·nextest XML. `shop.Cart.adds`처럼 클래스와 이름을 점으로 잇는다. 여러 XML은 새 `{result}` 폴더 바로 아래에 쓴다. |
| `jest`, `vitest` | JSON의 프로젝트 상대 파일과 전체 이름. `src/a.test.ts::cart > adds` |
| `playwright` | 전체 JSON의 프로젝트·파일·동선. `chromium::pay.spec.ts::pay > 완료`. 분할 결과는 먼저 병합한다. |
| `go` | `go test -count=1 -json ./...`의 출력. `example/cart::TestPay/retry` |
| `formal`, `properties` | 실행기의 `.work/reports/formal/formal.json`, `properties.json`에 있는 검사 ID. 전체 직접 실행만 사용하고 시간 외 실제 작업량·분류·상태 도달을 대조한다. |

종료 코드만으로 누락된 검사를 찾을 수 없다. 실행기가 보고하지 않는 필터·캐시 적중은 별도 확인한다. 이전 근거 재사용·부분 실행·재시도 후 성공은 직접 통과가 아니다. 보고서에 없는 도달 조건을 통과로 보지 않는다. `files`에는 변경할 실제 경로를 저장소 상대 경로(`/`)로 적는다. 지문에는 Git 추적 파일과 무시하지 않은 새 파일이 포함되며 외부 의존성·무시 파일은 포함되지 않는다. 하위 저장소·관찰 범위 밖의 링크가 있으면 중단한다.

Playwright 예상 실패와 JUnit에 명시된 `pytest.xfail` 등은 `expected_failure`로 기록하며 직접 통과에 넣지 않는다. 예상 실패 표시를 출력하지 않는 Vitest·구버전 Jest, pytest의 비엄격 XPASS는 일반 통과와 파일만으로 구별할 수 없다. 표식·단언을 직접 확인하고 근거가 없으면 보류한다. Kotest의 JUnit XML처럼 내부 생성량이 없는 결과는 속성 검사의 작업량 근거가 아니다.

### 실행과 판정

```sh
python REPORT night-01 --start .work/plan.json --seconds 21600 --reserve 600
python REPORT night-01 --before .work/change.json
```

`--seconds`는 승인된 마감까지 **남은** 초, `--reserve`는 최종 확인과 보고에 남길 초다. 기본값은 6시간과 5분이다. 시간이 지정되지 않았으면 한 차례만 수행한다. 실제 요청의 한도가 우선한다. 계획·판정 입력은 관찰할 제품 트리 밖이나 `.work/`에 둔다.

`change.json` 예시:

```json
{
  "id":"discount-duplicate", "goal":"simplify", "files":["tests/test_price.py"],
  "change":"할인율 상한의 중복 검사 하나 제거",
  "reductions":{"price::tests.test_price.test_copy":{"to":"price::tests.test_price.test_limit", "reason":"같은 상한 입력과 할인액·최종 결제액을 각각 단언"}}
}
```

| 목적 | 변경 전후 판정 |
| --- | --- |
| `simplify` | 제거·교체한 ID마다 `reductions`의 `to`와 `reason` 필수. 같은 ID도 내부 시험·도달·명제·탐색량을 대조한다. 같은 ID의 수량 감소는 줄어든 항목마다 미리 정한 하한과 보존 근거가 있을 때만 허용한다. 필수 항목 누락은 허용하지 않는다. |
| `speed` | 같은 명령과 검사·작업량으로 전후 각 `warmups`(최소 1회) 제외 후 `rounds`(최소 3회) 교대 측정. 변경 후 최댓값이 변경 전 최솟값보다 작을 때만 단축. 반대는 악화, 겹치면 보류한다. 통계적 유의성을 뜻하지 않는다. |
| `coverage` | `add`에 조건별로 추가 검사를 적는다. 기존 ID를 보강하면 실측 범위가 늘어야 한다. 이전 관찰을 줄일 수 없다. |
| `repair` | 같은 반례와 단언으로 수정 전 실패와 수정 후 통과를 대조한다. 예를 들어 37번째 입력에서 실패했다면 수정 후에는 `minimums.cases`에 고정한 계획량 1,000건까지 확인한다. 조기 종료·축소 중 실행량과 같을 필요는 없다. 제품 수정 권한은 별도다. |

`suites`를 생략하면 전체가 대상이다. 선택한 묶음만 반복 측정하며, 선택 밖 묶음의 최초 기준이 없다면 한 번 별도로 확보한다. 직전 채택본의 변경 후 결과와 다음 변경 전 결과에서 검사 ID·판정·작업량을 대조한다. 단독 재현 명령은 묶음 기준을 바꾸지 않는다. `--accept`에는 이번에 측정한 관찰 조건만 제출한다.

`--before`가 성공하면 **기준 사본은 건드리지 않고** 같은 커밋·같은 시작 입력의 격리된 Git 사본 하나에서 해당 변경만 적용한다. 변경 후 경로는 절대 경로 또는 원본 기준 상대 경로다. 명령은 항상 처음 시작한 저장소 루트에서 호출한다.

```sh
python REPORT night-01 --after ../checkout-trial
python REPORT night-01 --accept .work/review.json
```

`--after`가 생성한 원본과 실제 시험 코드를 대조한다. `review.json`은 작성자가 직접 확인한 관찰별 근거다. `direct`는 모든 관련 입력·결과·실패 뒤 상태를 확인했을 때만 쓴다. 자동 수집값을 이 파일에 적어 바꿀 수 없다.

```json
{
  "zero":{"status":"direct", "tests":["price::tests.test_price.test_zero"], "evidence":"동일 거절 코드와 차감 뒤 잔액 0원을 확인"},
  "rate":{"status":"direct", "tests":["price::tests.test_price.test_limit"], "evidence":"상한 양쪽 입력과 독립 산출한 할인액·최종 결제액을 기존 두 검사와 대조"}
}
```

- 대조하지 못하면 `--defer "이유"`, 개선하지 못하면 `--reject "이유"`로 남긴다. `--accept`는 후보 등록이지 제품 반영이나 완료가 아니다. 같은 변경 ID를 재사용하지 않는다. 다음 변경은 직전 채택 사본을 기준으로 새 사본에서 실험한다. 작업 중인 사본을 지우거나 이전 시험 결과를 복사하지 않는다.
- 실험이 끝나면 충돌 여부를 다시 확인하고 채택한 차이만 원래 작업 트리에 옮긴다. 도구는 소스 복사·복구·커밋을 하지 않는다. 원래 변경과 섞였으면 중단하고 인계한다.

```sh
python REPORT night-01 --finish
python REPORT night-01 --check
```

`--finish`는 최종 파일 지문과 마지막 채택본을 대조하고 대상 묶음과 필수 단계를 실행한다. 성공해도 `ready`이며 잠금은 유지된다. `--check`는 시험을 다시 실행하지 않고 보고서·실행 원본·필수 판정·현재 입력을 대조한다. 처음 통과할 때만 `complete`와 결함 수정을 확정하고 이력에 반영한다. 이후에도 같은 명령으로 대조할 수 있다. 종료 코드 `0`은 해당 단계 성공, `1`은 미완료·보류·기각·실패, `2`는 입력·경로·기록 오류다. `summary.md`와 각 비교 리포트를 사용자에게 연결한다.

최종 판정은 모든 묶음의 마지막 채택 결과 또는 최초 기준과 대조한다. `comparison.json`은 실험 원본이다. `comparison.md`와 `summary.md`는 `--check`를 통과하면 최종 채택, `--close`로 닫으면 미확정으로 표시한다. 같은 환경의 직전 완료 기록과 입력 지문·관찰 조건·명령·대상 시험·작업량이 일치하고 이번 최종 검사도 통과하면 직접 대조 근거와 출처를 이어 쓴다. 맞지 않으면 새 대조가 필요하다. 미완료 기록의 보류·첫 실패·결함은 남기되 커버리지 기준으로 쓰지 않는다.

### 반례 재현

`repair`에는 수정 전 실패한 검사마다 `replays`가 필요하다. 예를 들어 `zero`가 관찰하는 실패를 아래처럼 고정한다. `src/price.py`는 별도 승인을 받아 시작 계획의 `product`에 명시해야 한다.

```json
{
  "id":"floor-fix", "goal":"repair", "files":["src/price.py"], "change":"잔액 아래로 추가 차감되는 오류 수정",
  "replays":{
    "price::tests.test_price.test_zero":{
      "rule":"zero", "input":"tests/cases/zero.json", "repro":"잔액 0원에서 1원 차감 요청",
      "command":["python","tests/replay_price.py","--case={input}","--junitxml={result}"]
    }
  }
}
```

- 시작 전에 최소 입력과 재현 프로그램을 준비한다. `input`은 Git이 관찰하는 일반 파일이다. 명령이 `{input}`을 실제로 읽고 같은 제품 진입점과 단언을 실행하는지 확인한다. 생성기 `seed`나 축소 경로 `path`를 지정하면 명령에 각각 `{seed}`, `{path}`도 넣는다. 실행기는 입력 지문과 규칙·명령·인수를 대조한다. 재현 프로그램이 인수를 무시하는지는 별도 검토한다.
- 단일 대상의 **수정 전 실패 → 사본 통과 → 최종 원본 통과**와 전체 묶음의 통과를 구분한다. Jest·Vitest 이름 필터의 다른 미선택 항목, Go 하위 시험의 부모 판정은 대상이 아니다. 형식·속성 검사에서 전체 실행 기록으로 단독 재현을 표현할 수 없으면 `format: "junit"`과 해당 `case` ID를 지정한다. 고정 회귀 시험을 따로 만들었다면 `regression`에 전체 ID를 적는다. 이전에도 통과하던 시험은 대체 근거가 아니다.
- `--notes`로 `verified_in_trial`을 제출할 때 `test`와 `repro`는 해당 반례와 정확히 같아야 한다. 한 검사에서 반례가 둘이면 변경을 나눈다. 동일 검사 ID 하나로 다른 입력의 결함까지 닫지 않는다.

## 중단과 이력

- 다른 작업이 필요하면 `python REPORT night-01 --stop`으로 요청한다. 한 작업 트리에 활성 실행은 하나다. 작업 중단 요청은 현재 명령의 프로세스 그룹(Windows는 작업 개체)에 적용한다. 플랫폼별 정리에 여유를 둔다. 외부 서비스·컨테이너·새 세션으로 분리된 프로세스·공유 DB와 다른 작업 트리는 잠금 범위 밖이다. 강제 종료 후 자원과 남은 작업을 확인한다.
- 우선 작업이 끝난 뒤 버전·변경·자원·마감 승인을 다시 확인해 `--resume --seconds 1800 --reserve 300`으로 재개한다. 중단된 실험은 새 결과와 섞지 말고 보류한 뒤 새 ID로 시작한다. 계속하지 않으면 `--close "이유와 재개 조건"`으로 미완료 기록을 남기고 활성 실행을 닫는다. 보관 중인 보고서·원본이 다르면 채택하지 않는다.
- `--probe 파일`은 원본 작업 트리에서 `{"suite":"price","mode":"first"}`처럼 실제 시험을 관찰한다. `first`, `retry`, `isolated`, `suite` 중 하나를 쓴다. 단독 실행은 같은 결과 형식으로 `command` 인수 배열도 지정한다. 실패한 실행도 기록하며 같은 입력에서 통과한 재시도로 지울 수 없다.
- `--notes 파일`은 아래 형태로 우선순위·실제 결함 근거만 갱신한다. `frequency`는 측정할 **같은 묶음**의 하루 실행 횟수, `wall_ms`는 회당 경과, `setup_ms`와 `critical_ms`는 그중 준비 시간과 전체 완료 지연이다. 명령·CI 기록이 없으면 네 필드를 모두 생략한다. 비용 미상이어도 실패·누락은 먼저 기록한다.

```json
{
  "candidates":[{"id":"browser", "kind":"cost", "fingerprint":"chromium-131-cart-v3", "status":"open", "reason":"결제 스위트의 브라우저 중복 기동", "frequency":20, "wall_ms":4000, "setup_ms":1500, "critical_ms":2000}],
  "defects":[{"id":"D-1", "test":"price::tests.test_price.test_zero", "status":"open", "repro":"python -m pytest tests/test_price.py -k test_zero"}]
}
```

후보 종류는 `failure`, `gap`, `cost` 순이다. 상태는 `open`, `defer`로 제출한다. `change.json`의 `candidate`에 원래 후보 ID를 쓴다. 생략하면 첫 변경 ID가 후보 이름이다. `--defer`와 미결 실험의 `--close`는 보류를 기록한다. 목적·대상 파일과 반례 입력·검사 범위·환경이 같으면 이름만 바꾸거나 관련 없는 파일을 편집해도 재시도할 수 없다. 원인이 달라지면 같은 후보 ID와 새 지문·근거를 `--notes`에 기록한다. `conditions`에는 커밋 ID 대신 비교할 환경을 쓴다. `done`은 최종 대조 뒤에만 기록된다.

결함은 `open`으로 기록한다. 격리 사본에서 같은 검사로 수정 전 실패와 수정 후 통과를 확인한 뒤 `verified_in_trial`을 제출한다. 중단·실패한 작업의 수정 후보는 미해결로 남는다. 원본에 반영하고 `--finish`와 `--check`를 통과해야 `fixed`가 된다. 재발을 확인하면 `reopened`로 기록한다.

**비용과 추세**: 같은 환경·후보·작업량의 반복 측정만 비교한다. 이전 변경 후와 이번 변경 전이 각각 3회 이상이고 범위가 분리된 경우만 차이를 판정한다. 최종 묶음의 단발 실측을 개별 변경에 귀속하지 않는다. 채택한 `speed`에 대해서만 회당 중앙값 차이 × 하루 횟수로 일일 절감 시간을 추정한다. 준비 실행을 포함한 해당 후보의 전후 비교 명령 시간만 일일 절감 시간으로 나눠 **명령 시간 회수 일수**를 구한다. 중단 후 재개한 후보의 회수 일수는 계산하지 않는다. 검토·대기 시간과 인건비, 에이전트 사용량을 포함한 전체 투자비 추정이 아니다. 개별 절감량을 합산하지 않는다.

`summary.json`의 `summary.cost.commands`는 관찰·최초 기준·채택·기각·보류·재현·최종 묶음·필수 단계별 명령 시간이다. 명령 준비는 명령 시간에 포함된다. 입력 대조, 실행 원본 재검사, 결과 판독, 이력 조회와 이전 보고서·저널 기록 비용은 따로 표시한다. 마지막 기록 자체와 외부 사본 준비·수동 검토 시간은 따로 재지 않는다. 항목 합계로 전체 경과를 역산하지 않는다.

**손상 복구**: 원본이나 저널이 손상되면 `--resume`으로 덮어쓰지 않는다. 프로세스와 외부 자원을 확인한 뒤 `--close "손상 사유와 재개 조건"`으로 종료한다. 실행 잠금이나 기록된 자식 프로세스가 남아 있으면 종료하지 않는다. 손상된 자료는 그대로 두고 `interrupted.md`를 남기며 채택 이력에 넣지 않는다. 새 실행 ID에서 기준부터 다시 잡는다.

**보존 정책**: 저널·종합 보고서·범위별 요약은 버전 `2`다. 이전 실행은 원래 도구로 닫는다. 버전 `1`의 종료 요약에서 결함·보류 등은 읽지만 직접 확인 근거를 추정하지 않는다. `.work/verification-maintenance/history/`의 범위별 색인은 최근 30회와 마지막 기록, 환경별 마지막 완료 근거, 보류·결함·회귀 이력과 미해결 실패 등을 유지한다. 추세와 비교 횟수는 보존한 범위의 값이다. 색인 손상·누락 시 종료 요약으로 재구성하므로 요약을 삭제하지 않는다. 과거 원본 전체를 매번 다시 검사하지 않는다. 채택 근거를 재확인하려면 저널과 `raw/`를 포함한 전체 보고서를 함께 보관한다. 기각한 실험도 개별 원본을 지우지 않는다. 자동 삭제하지 않는다.
