# GitHub 쪽 설정: 자동 머지, 독립 리뷰어, 대안

## 설치된 워크플로가 하는 일

`pull_request_target` 또는 `pull_request`로 돈다(아래 "이벤트"). 어느 쪽이든 기본 브랜치의 한 커밋에서 `gate.py`와 `config.toml` 두 파일만 API로 받아 실행한다. 저장소를 체크아웃하지 않고 외부 액션도 쓰지 않으며, PR의 코드는 받지도 실행하지도 않는다. PR 정보는 API로 읽는다. 시크릿은 쓰지 않는다.

- 깨우는 일: PR 열기·다시 열기·새 커밋·draft 해제·라벨 변경·본문 수정. 본문 수정에도 도는 것은 작성자가 템플릿의 "민감한 곳"을 나중에 체크할 수 있어서다.
- 저장소에 라벨을 만든다: 등급 라벨 셋과 피드백 라벨 둘(`gate:too-strict`, `gate:too-loose`). 피드백 라벨은 사람이 붙이고, 등급을 바꾸지 않는다.
- observe: 라벨(`gate:auto`·`gate:review`·`gate:critical`)과 코멘트 하나(새 커밋마다 고쳐 쓴다). 같은 내용을 실행 요약에도 적는다.
- enforce: 위에 더해 `auto` 등급 PR에 GitHub의 auto-merge를 켠다. 새 커밋으로 등급이 올라가면 자기가 켠 auto-merge를 끈다.

게이트는 **직접 머지하지 않는다.** 머지는 GitHub이 브랜치 규칙(필수 체크)을 확인한 뒤 한다. CI 통과 여부를 스크립트가 어림하지 않게 하려는 것이다.

## 이벤트: pull_request_target과 pull_request

| | `pull_request_target` | `pull_request` |
|---|---|---|
| 실행되는 워크플로 파일 | 기본 브랜치의 것. PR이 고쳐도 쓰이지 않는다 | PR 쪽 사본. PR이 고칠 수 있다 |
| `gate.py`, `config.toml` | 기본 브랜치의 것 | 기본 브랜치의 것 |
| 같은 저장소 브랜치의 PR | 라벨, 코멘트 | 라벨, 코멘트 |
| 포크에서 온 PR | 라벨, 코멘트 | 토큰이 읽기 전용. 실행 요약에만 적는다 |
| 자동 머지(enforce) | 켤 수 있다 | 켜지 않는다. `install.py`와 `gate.py`가 둘 다 거절한다 |
| 공개 저장소 | 기본으로 막혀 있다 | 돈다 |
| `install.py`가 고르는 곳 | 비공개 저장소 | 공개 저장소, 공개 범위를 알 수 없을 때 |

**공개 저장소의 `pull_request_target` 차단.** GitHub은 2026-12-02부터, 적용되는 Actions 정책이 없는 공개 저장소에서 이 이벤트를 기본으로 막는다. 막힌 상태에서는 실행이 시작 단계에서 실패하고(`startup_failure`) 실행 페이지에 "GitHub restricts `pull_request_target` on public repositories by default"라고 나온다. 라벨도 코멘트도 붙지 않는다. 실제로 겪은 일이다.
- 문서: [Securely using pull_request_target](https://docs.github.com/en/actions/reference/security/securely-using-pull_request_target), [changelog 2026-11-02](https://blog.github.com/changelog/2026-11-02-pull_request_target-blocked-by-default-december-2/).
- 허용하는 곳: 저장소 Settings → Actions → Policies에서 이벤트 제한(Restrict events)에 `pull_request_target`을 허용하는 정책을 만든다([Control workflow execution](https://docs.github.com/en/actions/how-tos/administer/control-workflow-execution)). 워크플로 파일 쪽에서 선언해 통과하는 방법은 문서에 없다.
- 지금 값 읽기: `gh api repos/OWNER/REPO/actions/policies`. 정책이 없으면 `{"total_count":0,"policies":[]}`가 온다(확인함). 정책을 만드는 API의 필드는 직접 확인하지 않았다. 화면에서 만들게 안내한다.
- 이것은 저장소 설정이다. 사용자가 바꾼다. 바꾼 뒤 `install.py REPO --event pull_request_target --apply`로 워크플로의 이벤트 줄을 바꿔 기본 브랜치에 올린다.

`pull_request`에서 자동 머지를 켜지 않는 이유: 워크플로 파일이 PR 쪽 사본이라, PR이 워크플로를 고쳐 자기 PR에 자동 머지를 켜게 만들 수 있다. 라벨과 코멘트는 참고 정보라 그 위험을 감수하지만 머지는 아니다. 그 PR은 `.github/**`를 건드렸으니 정직한 게이트라면 `critical`로 표시했을 PR이다.

## enforce를 켜기 전에

순서대로 확인한다. 하나라도 아니면 observe에 둔다.

1. **observe로 지켜본 기록이 있다.** `learn.py audit`에서 `auto` 등급에 되돌려진 PR과 후속 수정이 가리킨 PR이 0건이고 PR이 20건 이상. "같은 파일 곧 수정(어림)"이 있으면 그 PR을 열어 실제 후속 수정이 아닌지 확인한다.
   - **워크플로가 `pull_request_target`으로 돈다.** `pull_request`면 위 "이벤트"부터 본다.
2. **저장소 설정에서 auto-merge를 허용했다.** Settings → General → Pull Requests → Allow auto-merge.
3. **기본 브랜치에 필수 상태 체크가 걸려 있다.** 브랜치 보호나 ruleset의 "Require status checks to pass"에 CI 체크를 넣는다. 필수 체크가 없으면 GitHub이 auto-merge 요청을 거절하고, 게이트는 코멘트에 "켜지 못함"이라고 적고 끝낸다(직접 머지로 넘어가지 않는다).
   - 무료 플랜의 비공개 저장소는 브랜치 보호를 쓸 수 없다. 그때는 enforce 대신 `gate.py sweep --merge`를 사람이 돌린다.
4. **사용자가 켜라고 했다.**

켜기: `python scripts/install.py REPO --enforce on --apply`. `config.toml`의 `mode`와 워크플로의 `contents` 권한(read → write)을 같이 바꾼다. 두 파일을 기본 브랜치에 올려야 적용된다.

알아 둘 것:
- **워크플로 토큰이 한 머지는 다른 워크플로를 깨우지 않는다.** GitHub은 `GITHUB_TOKEN`이 일으킨 이벤트로 새 워크플로를 시작하지 않는다. 기본 브랜치 push에 배포를 걸어 둔 저장소는 자동 머지된 커밋이 배포되지 않을 수 있다. 배포가 필요하면 `sweep --merge`(사용자 계정으로 머지)를 쓰거나 배포를 다른 방식으로 트리거한다.
- **승인 리뷰를 필수로 건 저장소**에서는 `auto` PR도 누군가 승인해야 머지된다. 게이트는 승인하지 않는다. 아래 "대안"의 Claude Approvals나 CODEOWNERS 조합을 본다.
- **필수 체크는 이름만으로 걸면 위조할 수 있다.** 쓰기 권한이 있는 누구든 같은 이름의 상태를 올릴 수 있다. 체크를 필수로 걸 때 출처 앱(GitHub Actions)을 지정한다. 이 게이트의 등급 판정은 필수 체크에 기대지 않는다(기본 브랜치의 스크립트가 직접 판정한다).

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

게이트는 코드를 판단하지 않는다. 판단은 리뷰어가 한다. 리뷰어의 "막음"을 게이트에 전하는 통로는 라벨 하나다.

- PR에 `gate:hold` 라벨이 붙으면 그 PR은 `critical`이 되고 auto-merge가 꺼진다.
- 사람이 붙여도 되고 리뷰 봇이 붙여도 된다.
- 방향이 한쪽이다. 리뷰어는 **막을 수만 있고 통과시킬 수는 없다.** 모델이 프롬프트 주입에 속아도 결과는 "사람이 본다"다.

리뷰어 선택지:
- **Claude의 관리형 Code Review**: 저장소 루트의 `REVIEW.md`를 읽는다. 이 스킬이 만든 규칙을 그대로 쓴다.
- **`anthropics/claude-code-action@v1`**: 같은 저장소 브랜치의 PR에서 `pull_request` 이벤트로 돌린다(포크 PR에는 시크릿이 가지 않는다). 프롬프트에 "REVIEW.md를 읽고 5단계로 리뷰하고, 막을 문제가 있으면 `gh api repos/OWNER/REPO/issues/번호/labels -f "labels[]=gate:hold"`"를 넣는다(`gh pr edit --add-label`은 토큰에 `read:org` 권한이 없으면 실패한다. 실제로 겪었다). 인증은 API 키나 구독 토큰(`claude setup-token`) 중 하나.
- 리뷰 워크플로가 끝나기 전에 auto-merge가 먼저 되지 않게, 리뷰 job을 필수 체크에 넣는다.

코드와 PR 내용이 모델 제공사로 나간다. 켜기 전에 사용자에게 그 점을 말한다.

## 대안: Claude Approvals

Claude Team·Enterprise 플랜이고 저장소에 Claude GitHub App이 설치돼 있으면, 같은 문제를 푸는 공식 기능이 있다. `.claude/approvals.yml`에 경로별로 "Claude가 승인해도 되나, 사람 몇 명이 승인해야 하나"를 적고, "Claude Approvals" 체크가 PR마다 판정한다. Code Review 결과를 규칙의 조건으로 쓸 수 있고 관찰 모드도 있다.

| | pr-risk-gate | Claude Approvals |
|---|---|---|
| 필요한 것 | GitHub Actions | Team·Enterprise 플랜, Claude GitHub App |
| 판정 근거 | 경로, 크기, 작성자 | 경로 규칙 + Code Review 등 분류기 결과 |
| 승인 | 하지 않음(자동 머지만 켬) | Claude가 승인 자리를 채울 수 있음 |
| 로컬 리뷰·훅, 백테스트, REVIEW.md 학습 | 있음 | 범위 밖 |

그 플랜이면 PR 쪽 판정은 Claude Approvals에 맡기고, 이 스킬은 로컬 리뷰(D), REVIEW.md 학습(C), 백테스트(A)에만 쓰는 조합이 맞다. 정책 파일을 만들 때는 `claude-approvals` 스킬을 먼저 읽는다.

## 실제 GitHub에서 확인하지 못한 것

라벨과 코멘트는 실제 공개 저장소의 Actions 실행(`pull_request`, observe)으로 확인했다. auto-merge 켜고 끄기와 `sweep --merge`는 가짜 gh로만 시험했다. 읽기 경로(`audit`, `learn`, `sweep` 목록, `ci` 미리보기)는 실제 공개 저장소 세 곳으로 돌려 봤다. 처음 설치한 저장소에서는 observe로 PR 한두 개를 지나가게 해 라벨과 코멘트가 붙는지 본 뒤에 다음 단계로 간다.

문서로 확인하지 못해 실제 동작을 봐야 하는 것:
- 워크플로의 `GITHUB_TOKEN`으로 GraphQL `enablePullRequestAutoMerge`가 되는지(공식 Dependabot 자동화 예시는 같은 토큰으로 `gh pr merge --auto`를 쓴다).
- 필수 체크가 없을 때 그 요청이 어떤 오류로 거절되는지.
