# Manual Handoff 0.1.3 검증 보고서

검사일: 2026-12-12. 이번 실행은 Linux(Ubuntu 24.04), Node.js 22.23.5, Python 3.13.18에서 했고, `claude plugin validate`는 Claude Code CLI 2.1.346으로 실행했습니다. 엔진 자체 테스트(`claude plugin test`)와 Windows에서의 실행은 이번에 다시 하지 않았습니다. 다시 하지 않은 항목은 아래 "이번에 다시 실행하지 않은 것"에 따로 적었습니다. 이 보고서는 검사 실행 기록이며, 실사용으로 확인한 범위는 [실환경 확인 절차](LIVE-CHECK.md)에 있습니다.

## 확인된 결함과 수정

### 0.1.3: 리로드 뒤 `/handoff`가 사라짐

0.1.2는 새 세션에서는 동작했지만 리로드 뒤 명령이 없어졌습니다. `/reload-plugins`, 모드 파일 저장, 또는 데스크톱 앱이 플러그인 설치·업데이트 뒤 모든 세션에 적용하는 리로드가 일어나면, Claude Code 2.1.332 엔진은 이 모드가 직전에 등록한 `/handoff`를 `$.command.list()`에 `plugin` 이름 없이 남깁니다. 0.1.2는 이를 이름을 알 수 없는 다른 플러그인의 명령으로 보고 등록을 포기했고, 직전 등록은 리로드가 끝나면서 사라졌습니다. 이 결함은 실제 엔진에서 헤드리스 세션을 리로드해 재현한 것입니다([변경 기록](../CHANGELOG.md)).

0.1.3은 이 세션에서 `/handoff`를 등록했다는 사실을 세션 상태 `$.state`(`manual-handoff.ownsCommand`)에 기록하고, 그 기록이 있을 때만 이름 없는 플러그인 `/handoff`를 자기 것으로 보고 다시 등록합니다. 0.1.2의 리로드 테스트는 `$.command.list()`를 모의로 대체하면서 `plugin: 'manual-handoff'`를 가정해 이 결함을 놓쳤습니다. 0.1.3에서 이름 없는 직전 등록을 쓰는 Node 검사 3개, 엔진 테스트 2개, 변이 2건이 늘었습니다.

### 0.1.2: 엔진이 0.1.1 훅 모듈을 거절함 (`/handoff` 미표시)

이 항목은 2026-11-13에 Windows 11, Node.js 24.21.0, Claude Code 엔진 2.1.321에서 확인한 기록입니다. 계정 업로드·동기화는 정상이었고(`~/.claude/plugins/synced/…/manual-handoff~g2`, 사용 중 표시), 내용도 배포본과 같았습니다. 그런데 `claude plugin validate`가 다음 오류로 모듈을 거절했습니다.

```text
register.js:34: $ itself is assigned (bound, passed, spread, returned or read);
$ is always spelled $.noun.event(...) at the call site
```

엔진은 모듈을 불러오기 전에 소스를 정적으로 검사합니다. 거절되면 `register()`와 `session.start`가 실행되지 않으므로 `$.command.register({ name: 'handoff' })`도 실행되지 않습니다. 계속 로드되는(hot-reload) 개발 폴더가 아닌 세션에서는 이 줄이 디버그 로그에만 남아, Desktop에서는 메시지 없이 명령만 보이지 않았습니다.

작은 시험 모듈로 확인한 규칙:

| 패턴 | 결과 |
|---|---|
| `host = $` (보관) | 거절 |
| `register` 안의 지역 함수에 `$` 전달 | 거절 |
| 객체 메서드에 `$` 전달 (`controller.load($)`, `ns.f($)`) | 거절 |
| `$.agent?.list` (noun을 값으로 읽기) | 거절 |
| 파일 최상위 함수나 이름으로 import한 함수에 `$` 전달 | 허용 |
| 훅 안 클로저의 `$.ui.invalidate(...)` 호출 | 허용 |

0.1.1의 Node 검사 77개는 직접 만든 모의 호스트(`tests/host.mjs`)에 객체를 넘겨 동작만 확인했으므로 이 정적 규칙을 볼 수 없었습니다.

## 이번 실행 결과

| 검사 | 결과 | 실행 환경과 범위 |
|---|---|---|
| Node 모의 검사 (`npm test`) | 85/85 통과 | 이번 실행, Linux, Node.js 22.23.5. 원문, 실패·취소·재개, Windows 경로 문자열 처리, UI 모의 이벤트, 화면 갱신 요청, 충돌 판정. 0.1.2의 82개에서 이름 없는 직전 등록 검사 3개가 늘었음 |
| 지정 결함 변이 (`npm run test:mutations`) | 9/9 검출 | 이번 실행, Linux, Node.js 22.23.5. Pane matcher, 재로드 자기 충돌, 이름 없이 남은 자기 등록 오인, 기록 없는 가로채기, 화면 갱신 제거, 1,000자 절단, Windows 홈, 저장 불일치, 대화 변경 |
| 패키지 경계 검사 (`python tools/test_package.py`) | 12/12 통과 | 이번 실행, Linux, Python 3.13.18. 중첩/누락/복수 manifest, 누락 모듈, 경로, 압축, 해시 목록 |
| `claude plugin validate` | 통과 | 이번 실행, Linux, Claude Code CLI 2.1.346. 매니페스트, 훅 8개, `$` 호출 경로 전체, 환경 변수 읽기/쓰기 목록, 세션 상태 `manual-handoff.ownsCommand` 읽기/쓰기 |
| 소스·매니페스트·모듈 검사 (`npm run check`) | 일부만 실행 | 이번 실행에서는 정적 검사와 native validate 두 단계만 통과했고, 엔진 테스트 단계에서 멈췄음. 아래 설명 참고 |
| `claude plugin test` (`tests/engine.test.ts` 8개) | 이번에 실행하지 않음 | 이번 환경은 정책으로 훅 모듈을 꺼 두어 엔진이 실행을 거절했음. 0.1.3의 통과는 README와 변경 기록에 Claude Code 2.1.332 엔진으로 적혀 있고, 그 실행의 운영체제·Node 버전과 출력 로그는 저장소에 없음 |

로그는 `test-output.txt`, `mutation-output.txt`, `package-tests.txt`에 있습니다. 세 파일은 이번 실행에서 명령이 출력한 내용 그대로입니다. `test-output.txt`는 TAP 형식입니다. Node.js 22는 출력이 터미널이 아니면 TAP 리포터를 기본으로 쓰기 때문입니다. 같은 환경의 Node.js 24.22.3으로도 `npm test`(85/85)와 `npm run test:mutations`(9/9)를 실행해 통과를 확인했고, 그 로그는 저장하지 않았습니다.

`check-output.txt`는 다시 만들지 않았습니다. 이 파일은 0.1.2를 2026-11-13에 Windows 11, Claude Code 엔진 2.1.321에서 실행한 기록 그대로이며, 출력 머리의 `manual-handoff@0.1.2 check`가 그 표시입니다. 이번 실행에서 `node tests/check.mjs`는 아래 두 줄을 출력한 뒤, `claude plugin test`가 `hooks modules are turned off here`라고 답하면서 종료 코드 1로 끝났습니다.

```text
PASS: one root plugin manifest, matching versions, 4 modules, local imports, syntax and capability exclusions
PASS: native claude plugin validate
```

2.1.346의 `claude plugin validate`는 통과 판정과 함께 플러그인 디렉터리 경고 1건(아이콘 없음)과 조언 1건(README에 마켓플레이스 설치 줄 없음)을 출력했습니다. 둘 다 판정을 바꾸지 않는다고 출력에 적혀 있습니다.

파일별 해시는 ZIP을 만들 때 `SHA256SUMS.txt`에 다시 기록됩니다. 이번에는 문서와 로그가 바뀌었으므로 `python tools/package.py build`로 목록을 다시 만들었고, 만든 ZIP은 `python tools/package.py check`를 통과했습니다. 그 ZIP은 배포하거나 업로드하지 않았습니다.

0.1.2의 엔진 테스트(2026-11-13, Windows)에서 확인한 사실: 플러그인이 `C:/Users/…/handoff.md`로 쓰면 `fs.write` 이벤트에는 `C:\Users\…\handoff.md`로 정규화되어 도착합니다. 플러그인 내부의 경로 비교(포인터 범위 검사)는 자기 형식(`/`)끼리 비교하므로 영향이 없습니다.

## 이번에 다시 실행하지 않은 것

- 엔진 자체 테스트 `claude plugin test`(`tests/engine.test.ts` 8개). 이번 환경은 정책으로 훅 모듈을 꺼 두었고, 이 차단을 풀거나 우회하지 않았습니다.
- 위 이유로 `npm run check`의 전체 통과도 이번에는 확인하지 못했습니다.
- Windows에서의 실행 전부. 저장소에 남은 Windows 실행 로그는 0.1.2 때(2026-11-13, Windows 11, Node.js 24.21.0)의 `check-output.txt`뿐이고, 0.1.3의 검사를 Windows에서 실행한 로그는 저장소에 없습니다. 검사가 다루는 Windows 경로는 문자열 처리여서 Linux에서도 실행되지만, 실제 파일 시스템에 쓰는 검사(`real local filesystem`)는 이번에 Linux의 임시 폴더에서만 실행했습니다.
- Claude Code 2.1.332에서의 재실행. 이번에 쓴 CLI는 2.1.346 하나입니다.

## 실환경에서 확인한 것과 남은 확인

실사용으로 확인한 것은 다음 세 가지입니다. 자세한 범위는 [실환경 확인 절차](LIVE-CHECK.md)에 있습니다.

- 0.1.3 ZIP을 업로드해 Claude Desktop의 Code 세션에서 불러왔습니다(2026-12-04부터 12-05까지).
- 실제 세션에서 `/handoff help`를 실행했습니다.
- 2026-12-05에 작업 중이던 세션에서 인계 자료를 한 번 생성했습니다. 인계 파일은 207줄이었고 일곱 항목 제목이 모두 있었으며, 시작 문구로 연 새 세션이 그 파일을 읽고 작업을 이어갔습니다.

남은 확인:

- `show`, `copy`, `copy body`, 추가 초점 인자는 실제 세션에서 확인하지 않았습니다.
- 엔진 테스트는 실제 엔진이 모듈을 실행하고 화면 트리를 검사하지만, 모델·파일·저장소·클립보드는 테스트가 대신 응답합니다. 실제 세션에서 확인한 것은 위 세 가지가 전부입니다.
- 리로드 결함은 2.1.332 엔진의 헤드리스 세션에서 재현했고 수정은 Node 검사와 엔진 테스트로 확인했습니다. 실제 Desktop 세션에서 리로드 뒤 `/handoff`가 남는지는 실사용 확인 범위에 없습니다.
- 실모델로 만든 인계는 위의 한 번뿐입니다. 그 밖의 인계 품질과 요약 정확성, 캐시·사용량 효과, Stable Router/Cache Tax 조합은 확인하지 않았습니다.

## 재현

```text
claude plugin validate .
claude plugin test .
npm run check
npm test
npm run test:mutations
python tools/test_package.py
python tools/package.py build ../manual-handoff-v0.1.3.zip
python tools/package.py check ../manual-handoff-v0.1.3.zip
```

Node.js 20 이상, 패키징 검사에만 Python 3.10 이상을 사용합니다. 외부 라이브러리는 없습니다. `build`는 기존 ZIP을 덮어쓰지 않습니다.

## 판단 근거

- 0.1.2 기록: 2026-11-13 세션의 엔진(2.1.321)이 제공한 API 타입 선언과 `claude plugin validate`·`claude plugin test`의 실제 결과
- 0.1.3 기록: README와 변경 기록에 적힌 Claude Code 2.1.332 엔진의 결과
- 이번 실행: 위 표의 명령이 Linux에서 실제로 출력한 결과와 Claude Code CLI 2.1.346의 `claude plugin validate` 결과
- https://code.claude.com/docs/en/plugins/mods/reference
- https://platform.claude.com/docs/en/manage-claude/plugins-api#upload-requirements
