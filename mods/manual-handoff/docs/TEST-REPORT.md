# Manual Handoff 0.1.2 검증 보고서

검사일: 2026-11-13. Windows 11, Node.js 24.21.0, Claude Code 엔진 2.1.321에서 실행했습니다. 업로드한 ZIP을 Desktop 세션에서 실제로 실행한 보고서는 아닙니다.

## 확인된 결함과 수정

**엔진이 0.1.1 훅 모듈을 거절함 (`/handoff` 미표시).** 계정 업로드·동기화는 정상이었고(`~/.claude/plugins/synced/…/manual-handoff~g2`, 사용 중 표시), 내용도 배포본과 같았습니다. 그런데 `claude plugin validate`가 다음 오류로 모듈을 거절했습니다.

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

| 검사 | 결과 | 범위 |
|---|---|---|
| `claude plugin validate` | 통과 | 매니페스트, 훅 8개, `$` 호출 경로 전체, 환경 변수 읽기/쓰기 목록 |
| `claude plugin test` (`tests/engine.test.ts`) | 6/6 통과 | 실제 엔진이 모듈을 불러옴: 등록, 다른 소유자 양보, 재로드 시 자기 등록 대체, help 무호출, 플러그인 호출 거절, 생성→저장 3개→미리보기를 terminal·desktop·vscode·mobile 요소 표로 그리기→복사 버튼 |
| Node 모의 검사 (`npm test`) | 82/82 통과 | 원문, 실패·취소·재개, Windows 경로, UI 모의 이벤트, 화면 갱신 요청 3건과 충돌 판정 2건 추가 |
| 소스·매니페스트·모듈 검사 (`npm run check`) | 통과 | 위 두 엔진 검사도 함께 실행 |
| 패키지 경계 검사 | 12/12 통과 | 중첩/누락/복수 manifest, 누락 모듈, 경로, 압축, 해시 목록 |
| 지정 결함 변이 | 7/7 검출 | Pane matcher, 화면 갱신 제거, 재로드 자기 충돌, 1,000자 절단, Windows 홈, 저장 불일치, 대화 변경 |

로그는 `test-output.txt`, `mutation-output.txt`, `package-tests.txt`, `check-output.txt`에 있습니다. 파일별 해시는 ZIP을 만들 때 `SHA256SUMS.txt`에 다시 기록됩니다.

엔진 테스트에서 새로 확인한 사실: 플러그인이 `C:/Users/…/handoff.md`로 쓰면 `fs.write` 이벤트에는 `C:\Users\…\handoff.md`로 정규화되어 도착합니다. 플러그인 내부의 경로 비교(포인터 범위 검사)는 자기 형식(`/`)끼리 비교하므로 영향이 없습니다.

## 실환경에서 남은 확인

- 새 ZIP의 실제 계정 업로드·서버 검사·동기화, 그 뒤 Desktop Code 세션에서 `/handoff help`가 보이는지는 확인하지 않았습니다.
- 엔진 테스트는 실제 엔진이 모듈을 실행하고 화면 트리를 검사하지만, 모델·파일·저장소·클립보드는 테스트가 대신 응답합니다. 실제 디스크 쓰기와 클립보드는 확인하지 않았습니다.
- `/reload-plugins` 직후 실제 `$.command.list()`에 직전 로드의 `/handoff`가 남는지, 남는다면 `plugin` 필드가 `manual-handoff`로 채워지는지는 실제 세션에서 확인하지 않았습니다. 엔진 테스트는 그런 목록을 주었을 때 다시 등록하는 것까지 확인합니다. `plugin` 이름이 비어 있으면 안전하게 양보하고 안내합니다.
- 실모델·실캐시·요약 정확성·Stable Router/Cache Tax 조합은 실행하지 않았습니다.

## 재현

```text
claude plugin validate .
claude plugin test .
npm run check
npm test
npm run test:mutations
python tools/test_package.py
python tools/package.py build ../manual-handoff-v0.1.2.zip
python tools/package.py check ../manual-handoff-v0.1.2.zip
```

Node.js 20 이상, 패키징 검사에만 Python 3.10 이상을 사용합니다. 외부 라이브러리는 없습니다. `build`는 기존 ZIP을 덮어쓰지 않습니다.

## 판단 근거

- 이 세션의 엔진(2.1.321)이 제공한 API 타입 선언과 `claude plugin validate`·`claude plugin test`의 실제 결과
- https://code.claude.com/docs/en/plugins/mods/reference
- https://platform.claude.com/docs/en/manage-claude/plugins-api#upload-requirements
