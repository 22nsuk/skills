# 변경 기록

## 2026-12-12 문서·검증 기록 갱신 (버전은 0.1.3 그대로)

- 문서와 테스트 기록만 바꿨습니다. `hooks/`, `types/`, `tests/`, `tools/`, 매니페스트, 버전은 0.1.3 그대로입니다.
- `docs/TEST-REPORT.md`를 0.1.3 기준으로 다시 썼고, `docs/test-output.txt`, `docs/mutation-output.txt`, `docs/package-tests.txt`를 2026-12-12 Linux 실행의 출력으로 바꿨습니다. `docs/check-output.txt`는 0.1.2 때의 기록 그대로입니다.
- README와 `docs/LIVE-CHECK.md`에 2026-12-04부터 12-05까지의 실사용으로 확인한 것과 아직 확인하지 않은 것을 나눠 적었습니다.
- README의 개발·검증에 저장소 CI가 실행하는 검사(`npm test`, `npm run test:mutations`, `tools/test_package.py`)를 적었습니다. CI에서의 첫 실행 결과는 이 기록을 쓴 시점에 아직 확인하지 않았습니다.
- 이 변경으로 `SHA256SUMS.txt`의 문서 항목이 달라졌습니다. 이 날짜보다 먼저 만든 0.1.3 ZIP에는 이 문서 변경이 들어 있지 않습니다.

## 0.1.3 — 2026-12-05

- **리로드 뒤 `/handoff`가 사라지던 문제 수정.** `/reload-plugins`, 모드 파일 저장, 또는 데스크톱 앱이 플러그인 설치·업데이트 뒤 모든 세션에 적용하는 리로드가 일어나면, Claude Code 2.1.332 엔진은 이 모드가 직전에 등록한 `/handoff`를 `$.command.list()`에 **`plugin` 이름 없이** 남깁니다. 0.1.2는 이를 "플러그인 (이름 미상)"의 명령으로 보고 등록을 포기했고, 직전 등록은 리로드가 끝나면서 사라져 명령이 없어졌습니다. 실제 엔진에서 헤드리스 세션을 리로드해 재현했습니다.
- 세션 상태 `$.state`(`manual-handoff.ownsCommand`, 계약 `types/index.d.ts`)에 이 세션에서 `/handoff`를 등록했는지 기록합니다. 이 값은 모듈 리로드를 넘어 유지되므로, 기록이 있을 때만 이름 없는 플러그인 `/handoff`를 자기 것으로 보고 다시 등록합니다. 이 세션에서 등록한 적이 없거나 다른 소유자에게 양보한 뒤라면 이전처럼 양보합니다.
- 0.1.2의 리로드 테스트는 `$.command.list()`를 모의로 대체하며 `plugin: 'manual-handoff'`를 가정해 이 결함을 놓쳤습니다. 이름 없는 직전 등록을 쓰는 단위·엔진 테스트와 변이 2건을 추가했습니다.
- ZIP에 `types/`를 포함하도록 `tools/package.py`의 최상위 폴더 목록을 넓혔습니다.

## 0.1.2 — 2026-11-13

- **`/handoff`가 나타나지 않던 문제 수정.** 엔진은 훅 모듈 소스를 정적으로 검사해 `$`를 변수에 보관(`host = $`)하거나, 지역 함수·객체 메서드(`controller.load($)`)에 넘기거나, `$.agent?.list`처럼 값으로 읽으면 모듈 전체를 거절합니다. 0.1.1은 이 규칙에 걸려 `register`·`session.start`가 실행되지 않았고, Desktop에서는 오류도 표시되지 않았습니다.
- `controller.js`를 상태 객체(`createController`)와 최상위 함수(`load($, ctl)`, `generate($, ctl, …)`, `copy($, ctl, …)`)로 나눴습니다. 화면 갱신은 보관한 `host` 대신, 실행 중인 훅의 `$`로 상태가 바뀔 때마다 요청합니다(`change`).
- 미리보기 창 훅을 `{ component: 'Pane', requestId }` matcher로 좁혔습니다. 다른 창의 렌더링에는 호출되지 않습니다.
- `/handoff` 명령 훅에 `.catch`를 추가해, 예기치 않은 오류에도 명령이 "응답 없음"으로 끝나지 않고 안내를 남깁니다.
- 기존 `/handoff` 충돌 판정을 `findConflict`로 분리했습니다. 이 모드가 직전 로드에서 등록한 자기 `/handoff`(`/reload-plugins` 뒤 남은 것)는 다시 등록해 대체하고, 그 밖의 소유자(다른 플러그인, 이름을 알 수 없는 플러그인, 사용자 명령 파일, MCP, 기본 명령)에게는 양보하면서 소유자를 안내합니다.
- 에이전트 상태 판정을 실제 `AgentStatus` 값에 맞췄습니다(`stopped` 제거, 알 수 없는 상태는 계속 차단). 복사 실패 사유(`no-surface`, `no-clipboard`, `refused`)를 읽을 수 있는 문장으로 바꿨습니다.
- 엔진 위에서 실행되는 `tests/engine.test.ts`(6개)를 추가하고, `npm run check`가 `claude plugin validate`·`claude plugin test`를 함께 실행하도록 했습니다. 엔진 테스트에서 파일 API 경로가 Windows 형식(`\`)으로 정규화되는 것을 확인했습니다.
- 변이 검사에 Pane matcher, 화면 갱신 제거, 재로드 자기 충돌 3건을 추가했고, Node 24의 기본 `spec` 리포터에서도 동작하도록 `--test-reporter=tap`을 지정했습니다.

## 0.1.1 — 2026-11-13

- 배포 단위를 로컬 마켓플레이스 묶음에서 단일 플러그인으로 변경했습니다. ZIP 루트에 `.claude-plugin/plugin.json` 하나와 `hooks/`를 두며, 폴더를 다시 골라 압축할 필요가 없습니다.
- `Pane` 렌더링에서 잘못된 `props.id` 대신 공식 API의 `requestId`를 사용하도록 수정했습니다. 기존 모의 테스트도 실제 입력 형태로 바꾸고 다른 창을 가로채지 않는 검사를 추가했습니다.
- ZIP 자체를 검사하는 표준 라이브러리 도구를 추가했습니다. 과거 중첩 구조, 복수/누락 매니페스트, 누락 모듈, 파일 해시를 검사하며 출력은 기존 ZIP을 덮어쓰지 않습니다.
- 설치 안내를 ZIP 업로드와 플러그인 루트 로딩 기준으로 수정했습니다. 일반 Chat/스킬 가져오기와 Code Mod 실행의 차이, 구 설치본과의 충돌을 명시했습니다.
- 자동 압축·새 대화 전송·모델 변경·폴링은 추가하지 않았습니다. 원문 선저장·fork 1회·검증 후 파일 저장 구조는 유지합니다.

## 0.1.0 — 2026-11-13

- 특정 자동 압축/세션 전환 모드의 포크 대신 독립적인 수동 인계 모드로 구현.
- `/handoff [초점]`, `show`, `copy`, `copy body`, `help`와 평문 미리보기 제공.
- API에 노출된 사용자 역할 텍스트를 JSONL로 선저장·분할·읽기 확인.
- tool-free fork 1회, 최신 assistant 발화 보완, 인계 구조 검사와 명확한 저장 상태.
- Windows 로컬 홈 경로와 CLAUDE_CONFIG_DIR 지원. 셸·외부 프로세스 미사용.
- 중복 실행·취소·대화 변경·세션/작업 폴더 경합·저장 실패 처리.
- 74개 로컬 검사, 4개 지정 결함 검출, 설치·검토·미검증 범위 문서 포함.
- 실제 Claude Code·Windows Desktop·실모델·캐시 검증은 남아 있음.