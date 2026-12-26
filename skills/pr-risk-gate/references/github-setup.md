# GitHub 쪽 설정: 자동 머지, 독립 리뷰어, 대안

## 설치된 워크플로가 하는 일

분류 워크플로(`pr-risk-gate.yml`)는 `pull_request_target` 또는 `pull_request`로 돈다(아래 "이벤트"). enforce면 병합 워크플로(`pr-risk-gate-merge.yml`)가 `workflow_run`으로 따로 돈다. 어느 쪽이든 기본 브랜치의 한 커밋에서 `gate.py`와 `config.toml` 두 파일만 API로 받아 실행하고, 하나라도 못 받으면 기본값으로 판정하지 않고 실패한다. 저장소를 체크아웃하지 않고 외부 액션도 쓰지 않으며, PR의 코드는 받지도 실행하지도 않는다. PR 정보는 API로 읽는다. 시크릿은 쓰지 않는다.

- 깨우는 일: PR 열기·다시 열기·새 커밋·draft 해제·라벨 변경·본문 수정. 본문 수정에도 도는 것은 작성자가 템플릿의 "민감한 곳"을 나중에 체크할 수 있어서다.
- 저장소에 라벨을 만든다: 등급 라벨 셋과 피드백 라벨 둘(`gate:too-strict`, `gate:too-loose`). 피드백 라벨은 사람이 붙이고, 등급을 바꾸지 않는다. 붙이는 사람이 없어도 된다. 설정이 맞는지는 백테스트를 주기적으로 다시 돌려서 본다(SKILL.md G).
- 코멘트 끝에 알림 한 줄을 붙일 수 있다: 머지된 PR 본문의 "다음에도 지킬 것" 줄이 REVIEW.md의 검토 표식 뒤로 `[upkeep] lessons`(기본 5)줄 이상 쌓였을 때다. 이를 위해 기본 브랜치의 REVIEW.md와 최근 갱신된 닫힌 PR 최대 100건을 읽는다(읽기 요청 두 번). 읽지 못하면 알림 없이 평소대로 돈다. 이 표본은 완료 표식을 갱신하는 근거가 아니다. 수동 upkeep은 전체 페이지를 읽는다.
- observe: 라벨(`gate:auto`·`gate:review`·`gate:critical`)과 코멘트 하나(새 커밋마다 고쳐 쓴다). 같은 내용을 실행 요약에도 적는다.
- enforce: 위에 더해 병합 워크플로(`pr-risk-gate-merge.yml`)가 깔린다. 게이트나 CI 워크플로가 끝날 때마다 `workflow_run`으로 깨어나, head가 그 커밋인 PR을 기본 브랜치의 `gate.py`와 `config.toml`로 다시 분류한다. `auto`이고, 그 커밋의 CI가 모두 통과했고, 막는 리뷰(변경 요청, 또는 막을 지적이 있는 독립 리뷰)가 없으면 그 커밋을 머지한다. 리뷰가 하나도 없으면 기다리지 않는다. `review`와 `critical`은 머지하지 않고 라벨과 코멘트만 바로잡는다(observe와 같다). 코멘트의 "자동 머지" 줄에 기다리는 중인지, 왜 머지하지 않았는지, 머지했는지를 적는다.

**머지는 판정한 커밋만 한다.** 머지 요청에 그 커밋의 SHA를 실어 보내서, 그 사이 새 커밋이 올라오면 GitHub이 거절한다. 새 커밋은 그 커밋의 실행이 다시 분류한다.
- GitHub의 auto-merge를 켜 두는 방식(1.6까지)은 쓰지 않는다. auto-merge는 쓰기 권한이 **없는** 사람이 커밋을 올릴 때만 꺼진다([문서](https://docs.github.com/en/pull-requests/how-tos/merge-and-close-pull-requests/automatically-merging-a-pull-request)). 에이전트처럼 쓰기 권한으로 올린 새 커밋에는 켜진 채로 남아서, 게이트가 다시 분류하기 전에 CI가 끝나면 등급이 올라갔을 새 커밋이 머지될 수 있다. 또 필수 체크가 걸린 브랜치에서만 켜진다. 1.6이 켜 둔 auto-merge는 병합 워크플로가 만나는 대로 끈다.
- CI 통과는 그 커밋의 체크, 커밋 상태, Actions 실행 목록을 모두 보고 정한다. 하나라도 실패·취소면 머지하지 않고, 하나라도 도는 중이면 기다린다. 통과한 것이 하나도 없어도 머지하지 않는다. Actions 실행 목록까지 보는 것은, 막 시작해 아직 체크가 붙지 않은 워크플로를 놓치지 않으려는 것이다. 같은 워크플로가 같은 이벤트로 다시 돌았으면(PR을 닫았다 다시 열기 등) 마지막 실행만 센다. 체크도 GitHub이 이름마다 마지막 것만 준다(`filter=latest`). 게이트 자신의 실행은 세지 않는다.
- 브랜치에 필수 체크를 걸어 두면 GitHub도 머지 요청을 한 번 더 확인한다. 걸려 있지 않아도 동작한다.

**머지가 거절되면** 코멘트에 GitHub의 답과 할 일을 적는다. PR의 `mergeable_state`로 나눈다.
- 브랜치가 뒤처짐(`behind`): 저장소 규칙이 최신 상태를 요구할 때다. Update branch 단추를 누르거나 `gh api -X PUT repos/OWNER/REPO/pulls/번호/update-branch`를 **사용자 계정으로** 실행한다. 게이트가 대신 하지 않는 것은, `GITHUB_TOKEN`이 만든 커밋의 `pull_request` 실행이 승인을 기다리는 상태로 만들어지기 때문이다([문서](https://docs.github.com/en/actions/concepts/security/github_token)).
- 충돌(`dirty`): 풀어서 올리면 새 커밋을 다시 확인한다.
- 규칙이 막음(`blocked`): 필수 체크, 승인, 풀리지 않은 대화 가운데 하나다.

## 이벤트: pull_request_target과 pull_request

| | `pull_request_target` | `pull_request` |
|---|---|---|
| 실행되는 워크플로 파일 | 기본 브랜치의 것. PR이 고쳐도 쓰이지 않는다 | PR 쪽 사본. PR이 고칠 수 있다 |
| `gate.py`, `config.toml` | 기본 브랜치의 것 | 기본 브랜치의 것 |
| 같은 저장소 브랜치의 PR | 라벨, 코멘트 | 라벨, 코멘트 |
| 포크에서 온 PR | 라벨, 코멘트 | 토큰이 읽기 전용. 실행 요약에만 적는다 |
| 자동 머지(enforce) | 병합 워크플로가 한다 | 병합 워크플로가 한다. 분류 워크플로에서는 `gate.py merge`가 거절한다 |
| 공개 저장소 | 기본으로 막혀 있다 | 돈다 |
| `install.py`가 고르는 곳 | 비공개 저장소 | 공개 저장소, 공개 범위를 알 수 없을 때 |

**공개 저장소의 `pull_request_target` 차단.** GitHub은 2026-12-02부터, 적용되는 Actions 정책이 없는 공개 저장소에서 이 이벤트를 기본으로 막는다. 막힌 상태에서는 실행이 시작 단계에서 실패하고(`startup_failure`) 실행 페이지에 "GitHub restricts `pull_request_target` on public repositories by default"라고 나온다. 라벨도 코멘트도 붙지 않는다. 실제로 겪은 일이다.
- 문서: [Securely using pull_request_target](https://docs.github.com/en/actions/reference/security/securely-using-pull_request_target), [changelog 2026-11-02](https://blog.github.com/changelog/2026-11-02-pull_request_target-blocked-by-default-december-2/).
- 허용하는 곳: 저장소 Settings → Actions → Policies에서 이벤트 제한(Restrict events)에 `pull_request_target`을 허용하는 정책을 만든다([Control workflow execution](https://docs.github.com/en/actions/how-tos/administer/control-workflow-execution)). 워크플로 파일 쪽에서 선언해 통과하는 방법은 문서에 없다.
- 지금 값 읽기: `gh api repos/OWNER/REPO/actions/policies`. 정책이 없으면 `{"total_count":0,"policies":[]}`가 온다(확인함). 정책을 만드는 API의 필드는 직접 확인하지 않았다. 화면에서 만들게 안내한다.
- 이것은 저장소 설정이다. 사용자가 바꾼다. 바꾼 뒤 `install.py REPO --event pull_request_target --apply`로 워크플로의 이벤트 줄을 바꿔 기본 브랜치에 올린다.

머지를 분류 워크플로에서 하지 않는 이유: `pull_request`로 돌면 워크플로 파일이 PR 쪽 사본이라, PR이 워크플로를 고쳐 자기 PR을 머지하게 만들 수 있다. 라벨과 코멘트는 참고 정보라 그 위험을 감수하지만 머지는 아니다. 그래서 머지 판정은 `workflow_run`으로 도는 병합 워크플로가 한다. `workflow_run`은 PR이 무엇을 고쳤든 기본 브랜치의 워크플로 파일로 돌고, 공개 저장소에서도 막혀 있지 않다. 병합 워크플로가 다시 분류하므로, 분류 워크플로가 PR 쪽 사본으로 붙인 라벨은 머지에 쓰이지 않고 바로잡힌다. 포크에서 온 PR은 머지하지 않는다.

## enforce를 켜기 전에

순서대로 확인한다. 하나라도 아니면 observe에 둔다.

1. **observe로 지켜본 기록이 있다.** `learn.py audit`에서 `auto` 등급에 되돌려진 PR과 후속 수정이 가리킨 PR이 0건이고 PR이 20건 이상. "같은 파일 곧 수정(어림)"이 있으면 그 PR을 열어 실제 후속 수정이 아닌지 확인한다.
2. **`auto`가 될 PR에도 CI가 돌고, 대개 통과한다.** 통과한 CI가 하나도 없는 커밋은 머지하지 않는다. CI 워크플로가 `paths-ignore`로 문서만 바뀐 PR을 건너뛰면 그런 PR은 머지되지 않는다. 늘 도는 요약 job(`ci-required` 같은)이 있으면 된다. 최근 PR의 CI가 코드와 상관없이 자주 실패하면(아래 "러너를 받지 못한 작업") auto PR도 그만큼 머지되지 않는다. 켜기 전에 사용자에게 그 비율을 말한다.
3. **기본 브랜치 규칙이 머지 전 승인을 요구하지 않는다.** 요구하면 워크플로 토큰의 머지가 거절되고 코멘트에 그 오류가 적힌다. 게이트는 승인하지 않는다. 아래 "대안"의 Claude Approvals나 CODEOWNERS 조합을 본다. 대화 해결을 요구하는 규칙(Require conversation resolution)이 있으면, 풀리지 않은 리뷰 대화가 남은 PR도 GitHub이 거절하고 코멘트에 적힌다.
4. **`merge.method`가 저장소에서 허용한 방식이다.** 평소 병합 커밋으로 머지하는 저장소면 `"merge"`. `install.py --enforce on`이 기본 브랜치의 최근 커밋을 보고 다르면 알린다.
5. **사용자가 켜라고 했다.**

켜기: `python scripts/install.py REPO --enforce on --apply`. `config.toml`의 `mode`를 바꾸고 `.github/workflows/pr-risk-gate-merge.yml`을 쓴다. 두 파일을 기본 브랜치에 올려야 적용된다. 이벤트(`pull_request`·`pull_request_target`)는 그대로 둬도 된다. 분류 워크플로의 권한도 바뀌지 않는다(읽기). 끄기는 `--enforce off`(mode를 되돌리고 병합 워크플로를 지운다).

병합 워크플로를 깨우는 목록(`workflows:`)은 install이 저장소의 워크플로 가운데 `pull_request`나 `push`로 도는 것의 이름으로 채운다. `workflow_run`은 워크플로를 이름으로만 고를 수 있어서다. CI 워크플로를 더하거나 이름을 바꾸면 `--enforce on`을 다시 돌린다(`--update`도 목록을 다시 만든다).

알아 둘 것:
- **멈추는 법**: PR에 `gate:hold`를 붙이면 `critical`이 되어 머지되지 않는다. 머지 직전에 라벨과 본문을 다시 읽어 다시 분류하므로, CI를 기다리는 사이에 붙여도 된다. 리뷰어가 변경을 요청한 PR도 머지하지 않는다.
- **워크플로 토큰이 한 머지는 다른 워크플로를 깨우지 않는다.** GitHub은 `GITHUB_TOKEN`이 일으킨 이벤트로 새 워크플로를 시작하지 않는다. 기본 브랜치 push에 배포를 걸어 둔 저장소는 자동 머지된 커밋이 배포되지 않을 수 있다. 배포가 필요하면 `sweep --merge`(사용자 계정으로 머지)를 쓰거나 배포를 다른 방식으로 트리거한다.
- **러너를 받지 못한 작업도 실패다.** macOS처럼 러너가 모자라면 작업이 "not acquired by Runner"로 취소되고, 요약 job이 있는 CI는 실패로 끝난다. 운영 중인 저장소 두 곳에서 최근 PR 24건 중 10건이 그랬고, 그 CI 실패는 모두 이 취소였다. 코드는 고칠 것이 없으니 실패한 작업만 다시 돌린다(Re-run failed jobs). 다시 돈 실행이 끝나면 병합 워크플로가 다시 볼 것으로 보지만, 문서에 직접 적혀 있지 않고 실제로 보지 못했다(아래 "확인하지 못한 것"). 다시 보지 않으면 `sweep --merge`를 쓴다. 이런 취소가 잦은 저장소에서는 그 작업을 CI의 통과 조건에서 뺄지 사용자가 정한다. 게이트가 취소를 통과로 치지는 않는다.
- **Actions 밖의 CI**(외부 앱의 체크·상태)는 끝나도 병합 워크플로를 깨우지 않는다. 그런 체크가 가장 늦게 끝나는 저장소에서는 PR이 "CI를 기다려요"에 머문다. 그때는 `sweep --merge`를 사람이 돌린다.
- **필수 체크는 이름만으로 걸면 위조할 수 있다.** 쓰기 권한이 있는 누구든 같은 이름의 상태를 올릴 수 있다. 체크를 필수로 걸 때 출처 앱(GitHub Actions)을 지정한다. 게이트의 판정은 필수 체크에 기대지 않는다. 등급은 기본 브랜치의 스크립트가 정하고, 실패나 대기가 하나라도 있으면 머지하지 않으므로 성공 상태를 하나 더 올려 실패를 덮을 수는 없다. CI가 아예 없는 커밋에 성공 상태를 올려 통과로 만드는 것은 쓰기 권한이 있어야 하고, 그런 사람은 게이트 없이도 머지할 수 있다.

## 봇의 버전 올림 (Dependabot 등)

의존성 봇이 고치는 파일(잠금 파일, 매니페스트, 워크플로의 액션 버전)은 전부 민감 경로다. 그래서 `authors.auto_bots`에 봇을 넣는 것만으로는 등급이 `critical`에서 내려오지 않는다. `paths.bot_updates`에 그 봇이 고쳐도 되는 파일을 적어야 한다.

```toml
[paths]
bot_updates = ["**/uv.lock", ".github/workflows/*.yml"]
[authors]
auto_bots = ["dependabot[bot]"]
```

- **PR의 커밋이 전부 그 봇의 것일 때만 열린다.** 작성자 이름은 누구나 적을 수 있어서 GitHub이 서명한 커밋만 믿는다. Dependabot의 커밋은 작성자가 `dependabot[bot]`, 커미터가 `web-flow`, 서명 확인됨으로 온다(실제 PR에서 확인). 로컬에서 rebase하거나 수정 커밋을 얹은 PR은 작성자 이름이 봇이어도 커미터가 사람이고 서명이 없어서 걸러진다(이것도 실제 PR에서 확인).
- "Update branch" 버튼이 만든 병합 커밋(부모 둘, `web-flow` 서명)은 봇의 변경을 바꾸지 않으므로 허용한다. 웹의 충돌 편집기로 만든 병합 커밋도 같은 모양이라 구분하지 못한다. 충돌을 손으로 푼 봇 PR은 `gate:hold`를 붙여 사람이 보게 한다.
- 크기 한도(`auto_max_lines`)는 그대로 적용된다. 잠금 파일이 크게 바뀐 PR은 `review`가 된다.
- 게이트는 버전이 얼마나 올랐는지 보지 않는다. 큰 버전 올림을 자동에서 빼려면 `dependabot.yml`의 `update-types`로 묶음을 나눈다.
- 봇의 변경이 맞는지는 CI가 본다는 전제다. 잠금 파일과 워크플로를 실제로 검사하는 CI(설치·테스트, Dependency Review 등)가 없으면 이 통로를 열지 않는다.
- 이 확인은 봇 브랜치에 얹힌 커밋(에이전트가 고쳐 올린 것, 로컬 rebase)을 걸러내려는 것이다. 쓰기 권한이 있는 사람이 일부러 봇의 서명된 커밋을 흉내 내는 것까지 막는다고 보지 않는다. 그런 사람은 게이트 없이도 머지할 수 있다.
- `pull_request`로 깔린 저장소에서 Dependabot이 깨운 실행은 토큰이 기본 읽기 전용이다. 워크플로의 `permissions:`가 쓰기를 요청하므로 라벨과 코멘트가 붙을 것으로 보지만 실제 실행으로 확인하지 않았다. 안 붙으면 실행 요약에 적힌다.
- Renovate는 확인하지 않았다. 앱이 직접 서명한 커밋(커미터가 봇 자신)도 받도록 해 두었지만 실제 PR로 본 것은 Dependabot뿐이다.

## 독립 리뷰어 붙이기 (선택)

게이트는 코드를 판단하지 않는다. 판단은 리뷰어가 한다. 리뷰어의 "막음"을 게이트에 전하는 통로는 둘이다. 리뷰가 없는 PR은 막지도 기다리지도 않는다.

**라벨**

- PR에 `gate:hold` 라벨이 붙으면 그 PR은 `critical`이 되고 머지되지 않는다.
- 사람이 붙여도 되고 리뷰 봇이 붙여도 된다.

**리뷰의 글** (1.9.0부터. enforce와 `sweep`에서 auto PR을 머지할지에만 쓰고 등급은 바꾸지 않는다)

리뷰 봇이 PR 작성자와 같은 계정을 쓰면 GitHub이 "변경 요청"을 받지 않아 의견(COMMENTED)으로만 올릴 수 있다. 그래서 리뷰 본문을 읽는다.

막는 것으로 읽는 리뷰:
- 본문의 맨 앞이나 맨 끝에 `<!-- gate:review block -->` 표식이 있다. 다른 리뷰 봇을 붙일 때는 막을 문제가 있으면 이 표식을 적게 한다.
- `<!-- dot-automatic-review: … -->` 표식이 있는 자동 리뷰에 `[P0]`·`[P1]`·`[P2]` 지적이 있다. `[P3]`은 막지 않는다. 같은 커밋에 뒤이어 올리는 보충 리뷰(`<!-- dot-automatic-review-supplement: … -->`)도 똑같이 읽는다(1.9.1부터).

**막힌 뒤 PR에 새 커밋이 올라오면 막음이 풀린다.** 지적을 고친 것으로 보고 다시 CI만 본다. 푸는 데 새 리뷰는 필요하지 않다. 리뷰가 늘 달리는 것은 아니어서, 필요하게 하면 고친 PR이 멈춘다.
- 기본 브랜치를 합친 커밋은 새 커밋으로 세지 않는다. 그래서 막힌 PR은 그대로 막혀 있고, 막히지 않은 PR은 다시 리뷰할 필요가 없다. 합치는 커밋 안에서 고쳤으면 커밋을 하나 더 올려야 풀린다.
- 고친 것이 맞는지는 판단하지 않는다. 지적과 상관없는 커밋, 빈 커밋, rebase로도 풀린다. 새 리뷰가 CI보다 먼저 와서 막으면 다시 막힌다.
- 커밋을 비교하지 못하면 막음이 남는다.
- 후속 작업으로 넘길 지적이면 리뷰는 그대로 두고 사람이 직접 머지한다(기준과 순서는 아래). 틀린 지적처럼 후속 작업 없이 받아들일 것이면 사람이 직접 머지하거나, 리뷰 본문에서 지적의 대괄호나 표식을 지운다. 지운 뒤에는 `sweep --merge`를 쓰거나 PR의 라벨을 하나 붙였다 떼어 다시 확인하게 한다.
- `author_association`이 `authors.trusted`에 든 작성자의 리뷰만 센다. 앱 계정으로 리뷰하는 봇이 여기에 들지 않으면 라벨을 쓴다.
- 표식은 본문의 맨 앞이나 맨 끝에 한 줄로 따로 적는다. 다른 도구가 끝에 서명을 붙일 수 있으니 맨 앞이 낫다. 한 줄짜리 HTML 주석이 여럿 이어지면 모두 읽는다(빈 줄은 건너뛴다). 그래서 첫 줄이 봇의 메타데이터이고 둘째 줄이 막는 표식이어도 막는다. 주석이 아닌 줄을 지난 뒤의 표식은 사용법을 설명하는 예문으로 보고 읽지 않는다. 지적은 대괄호로 묶은 심각도만 읽는다. "기존 P2 해소"는 막지 않지만 "기존 [P2] 해소"는 막는다.
- 머지 요청 바로 앞에서 PR(라벨, 본문, 상태)과 리뷰를 차례로 한 번 더 읽는다. 앞선 막음이 풀렸는지 커밋을 비교했으면 그 뒤에 다시 읽는다. 머지된 뒤에 올라온 리뷰는 막지 못한다. CI가 리뷰보다 먼저 끝나면 리뷰 없이 머지된다.

**P2를 후속 작업으로 넘길 때.** 막는 리뷰는 자동 머지만 멈춘다. 고치기 전에는 머지하지 말라는 뜻이 아니다. 같은 P2라도 무게가 달라서, 심각도가 아니라 머지한 뒤 기본 브랜치가 전보다 나빠지는지로 정한다. 사람이 머지하는 `review`·`critical` PR에도 같은 기준을 쓴다.

| 먼저 고친다 | 머지하고 후속 작업으로 넘겨도 된다 |
|---|---|
| P0, P1 | |
| 이 PR 때문에 데이터 손실, 비밀값 노출, 되던 기능의 고장이 생기는 P2 | 이 PR 전부터 있었고 이 PR이 더 나쁘게 하지 않는 P2 |
| 어느 쪽인지 분명하지 않은 P2 | 드문 조건에서만 생기고 revert로 쉽게 되돌릴 수 있는 P2 |

- 양쪽에 다 걸리면 먼저 고친다. 드문 조건이어도 데이터가 사라지면 넘기지 않는다.
- 넘기기로 했으면 머지하기 전에 이슈나 후속 PR을 만들고 이 PR에 링크한다. 본문에 "따로 고친다"고만 적으면 잊기 쉽다.
- 후속 PR의 "후속 수정 대상"에는 문제를 만든 PR의 번호만 적는다. 이 PR이 만든 문제면 이 PR의 번호다. 전부터 있던 문제면 만든 PR을 아는 경우에만 그 번호를 적고, 모르면 "없음"으로 둔다. 문제를 찾은 PR을 적으면 백테스트가 그 PR을 나중에 고쳐진 PR로 잘못 센다. 찾은 PR은 후속 이슈에 링크한다. 고치는 PR의 제목이나 "후속"·"리뷰"가 든 문장에 그 번호를 적어도 똑같이 세니 거기에는 적지 않는다.
- 머지할지는 사용자가 정하고, CI가 통과한 뒤 사람이 직접 머지한다. 게이트가 대신 넘기지는 않는다. 넘겨도 되는지는 지적을 읽어야 알 수 있고, 게이트는 심각도만 읽는다.

어느 통로든 방향이 한쪽이다. 리뷰어는 **막을 수만 있고 통과시킬 수는 없다.** 모델이 프롬프트 주입에 속아도 결과는 "사람이 본다"다.

리뷰어 선택지:
- **Claude의 관리형 Code Review**: 저장소 루트의 `REVIEW.md`를 읽는다. 이 스킬이 만든 규칙을 그대로 쓴다.
- **`anthropics/claude-code-action@v1`**: 같은 저장소 브랜치의 PR에서 `pull_request` 이벤트로 돌린다(포크 PR에는 시크릿이 가지 않는다). 프롬프트에 "REVIEW.md를 읽고 5단계로 리뷰하고, 막을 문제가 있으면 `gh api repos/OWNER/REPO/issues/번호/labels -f "labels[]=gate:hold"`"를 넣는다(`gh pr edit --add-label`은 토큰에 `read:org` 권한이 없으면 실패한다. 실제로 겪었다). 인증은 API 키나 구독 토큰(`claude setup-token`) 중 하나.
- 리뷰 워크플로도 그 커밋의 Actions 실행이라, 병합 워크플로는 리뷰가 끝날 때까지 기다린다. 리뷰 워크플로가 `pull_request`로 돌면 `--enforce on`이 깨울 목록에 넣고, 끝나면 다시 분류해서 `gate:hold`를 본다. 필수 체크에 넣으면 GitHub도 한 번 더 막는다.

코드와 PR 내용이 모델 제공사로 나간다. 켜기 전에 사용자에게 그 점을 말한다.

## 대안: Claude Approvals

Claude Team·Enterprise 플랜이고 저장소에 Claude GitHub App이 설치돼 있으면, 같은 문제를 푸는 공식 기능이 있다. `.claude/approvals.yml`에 경로별로 "Claude가 승인해도 되나, 사람 몇 명이 승인해야 하나"를 적고, "Claude Approvals" 체크가 PR마다 판정한다. Code Review 결과를 규칙의 조건으로 쓸 수 있고 관찰 모드도 있다.

| | pr-risk-gate | Claude Approvals |
|---|---|---|
| 필요한 것 | GitHub Actions | Team·Enterprise 플랜, Claude GitHub App |
| 판정 근거 | 경로, 크기, 작성자 | 경로 규칙 + Code Review 등 분류기 결과 |
| 승인 | 하지 않음(auto PR을 CI 통과 뒤 머지만 함) | Claude가 승인 자리를 채울 수 있음 |
| 로컬 리뷰·훅, 백테스트, REVIEW.md 학습 | 있음 | 범위 밖 |

그 플랜이면 PR 쪽 판정은 Claude Approvals에 맡기고, 이 스킬은 로컬 리뷰(D), REVIEW.md 학습(C), 백테스트(A)에만 쓰는 조합이 맞다. 정책 파일을 만들 때는 `claude-approvals` 스킬을 먼저 읽는다.

## 실제 GitHub에서 확인하지 못한 것

라벨과 코멘트는 실제 공개 저장소의 Actions 실행(`pull_request`, observe)으로 확인했다. 읽기 경로(`audit`, `learn`, `sweep` 목록, `ci` 미리보기)는 실제 공개 저장소 세 곳으로 돌려 봤다. 병합 워크플로가 읽는 API의 모양도 실제 저장소에서 확인했다. Actions 실행의 `path`는 `.github/workflows/이름.yml` 그대로이고, `commits/{sha}/pulls`는 head가 그 커밋인 PR을 주며, PR의 `base.repo.default_branch`가 있다. `pull_request`로 돈 실행의 `head_sha`는 PR의 head와 같다. CI 판정(`ci_status`)은 세 저장소의 최근 PR 36건의 커밋에 읽기로만 돌려 봤다. 상태(status)가 하나도 없는 커밋도 결합 상태는 `state: pending`으로 오므로(`total_count: 0`) 개수가 0이면 상태를 보지 않는다. 실행의 `pull_requests`는 PR이 돌린 실행에서도 비어 올 수 있어서, 같은 실행을 묶을 때 쓰지 않는다.

처음 설치한 저장소에서는 observe로 PR 한두 개를 지나가게 해 라벨과 코멘트가 붙는지 본 뒤에 다음 단계로 간다. enforce를 켠 뒤에는 첫 `auto` PR 하나를 지켜본다.

실제 동작을 봐야 하는 것(가짜 gh로만 시험했다):
- `workflow_run`이 install이 채운 이름 목록으로 깨는지, 그때 `GITHUB_TOKEN`의 머지 요청(`PUT pulls/{n}/merge`, SHA 포함)이 저장소 규칙 아래에서 통과하는지.
- 1.6이 켠 auto-merge를 끄는 GraphQL `disablePullRequestAutoMerge`가 같은 토큰으로 되는지.
- 실패한 작업을 다시 돌린 실행이 끝날 때 `workflow_run`이 다시 깨는지. 이벤트 문서와 다시 돌리기 문서에서 이를 밝힌 곳을 찾지 못했다.
- `sweep --merge`.
- 막는 리뷰가 달린 PR에 고친 커밋을 올렸을 때 병합 워크플로가 막음을 풀고 머지하는지. 커밋 비교에 쓰는 API(`compare`)는 실제 PR의 커밋으로 확인했다.
