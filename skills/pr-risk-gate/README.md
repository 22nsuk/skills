# pr-risk-gate

에이전트가 PR을 만드는 속도를 사람이 리뷰하는 속도가 못 따라갈 때, 사람이 봐야 할 PR을 골라내는 Claude Code 스킬이에요.

- **critical**: 인증·결제·마이그레이션·CI 설정 같은 민감 파일이 하나라도 있다 → 사람이 꼼꼼히
- **auto**: 저장소가 허용 목록에 적은 파일뿐이고 작다 → 자동 머지 가능
- **review**: 그 밖의 전부 → 사람이 훑어봄

어느 목록에도 없는 변경은 `review`예요. 통과할 근거가 있을 때만 자동으로 보내요.

## 구성

| 단계 | 하는 일 | 어디서 |
|---|---|---|
| 백테스트 | 과거 PR에 지금 설정을 적용해 등급 비율, 사고 건수, auto였을 PR이 건드린 곳을 본다 | `learn.py audit` |
| 로컬 | PR 올리기 전 5단계 리뷰와 검사 명령 실행, 통과 기록이 없으면 훅이 `gh pr create`를 막는다 | `gate.py paths·local·preflight·pr-body·hook` |
| GitHub | PR마다 등급 라벨과 코멘트, 켜면 auto 등급에 GitHub auto-merge | `gate.py ci` (Actions) |
| 정리 | 열린 PR을 등급별로 나열, 고르면 auto이고 CI 통과한 것을 머지 | `gate.py sweep` |
| 학습 | 리뷰 댓글과 수정 커밋에서 REVIEW.md 규칙 후보와 hotspot 후보를 모은다 | `learn.py learn` |

## 써 보기

Python 3.11+와 Git이 필요해요. GitHub 명령은 로그인된 `gh`도 필요해요.

```bash
python scripts/learn.py audit --repo OWNER/REPO --days 90 --config assets/config.toml   # 읽기만 해요
python scripts/install.py /path/to/repo                                                # 미리보기
python scripts/install.py /path/to/repo --apply                                        # observe로 설치
python scripts/gate.py paths /path/to/repo                                             # 지금 설정이 파일들을 어떻게 나누나
python scripts/gate.py local /path/to/repo --base main                                 # 지금 브랜치의 등급
python -m unittest discover -s tests -v
```

Claude Code에서 쓰려면 이 폴더를 통째로 `~/.claude/skills/pr-risk-gate/`(또는 프로젝트의 `.claude/skills/pr-risk-gate/`)에 둬요.

## 설계에서 정한 것

1. **기본값은 사람 리뷰.** 허용 목록에 든 것만 auto예요. 분류가 틀릴 때 사고가 아니라 "사람이 한 번 더 봄"으로 틀리게 하려는 거예요.
2. **민감 경로가 허용 목록보다 먼저.** `.github/workflows/test.yml`이나 `src/payments/test_helper.py`처럼 이름에 test·docs가 들어가도 critical이에요.
3. **글도 제품일 수 있어요.** `SKILL.md`, `CLAUDE.md`, 프롬프트처럼 에이전트가 읽고 따르는 글은 형식이 마크다운이어도 auto가 되지 않아요(`paths.review`). 저장소의 제품이 글이면 그 폴더를 여기에 더해요.
4. **점수 대신 근거.** 44/100 같은 숫자를 내지 않아요. 등급과 그렇게 된 이유, 먼저 볼 곳을 적어요.
5. **코드는 판단하지 않아요.** 게이트는 경로·크기·작성자만 봐요. 판단은 리뷰어(사람, 로컬 5단계 리뷰, 붙였다면 리뷰 봇)가 하고, 리뷰 봇은 `gate:hold` 라벨로 **막을 수만** 있어요. 모델이 속아도 결과는 "사람이 본다"예요.
6. **직접 머지하지 않아요.** enforce에서도 GitHub의 auto-merge를 켤 뿐이고, CI 통과 확인은 브랜치의 필수 체크가 해요. 필수 체크가 없으면 켜지 않아요.
7. **판정에 쓰는 스크립트와 설정은 기본 브랜치의 것만.** PR이 `gate.py`나 `config.toml`을 고쳐도 그 PR의 판정은 바뀌지 않아요. 로컬 명령도 기준 브랜치의 설정을 읽어요.
8. **자동 머지는 `pull_request_target`에서만.** 공개 저장소는 GitHub이 이 이벤트를 기본으로 막아서 `pull_request`로 깔려요. 그때는 워크플로 파일이 PR 쪽 사본이라 라벨과 코멘트까지만 해요.
9. **넓히는 것은 근거로.** 처음엔 문서만 auto예요. 백테스트를 보고 `safe`나 `safe_with_tests`(테스트가 함께 바뀐 작은 코드 변경)를 넓혀요.
10. **모델 호출도 시크릿도 외부 액션도 없어요.** 워크플로는 저장소를 체크아웃하지 않고 게이트 파일 두 개만 API로 받아요. API 키가 필요 없고 코드를 밖으로 보내지 않아요.

## 확인한 것과 못 한 것

확인한 것:
- 테스트 38개(Windows 11, Python 3.12). Git은 임시 저장소, GitHub은 가짜 gh.
- **실제 공개 저장소 한 곳에 설치해 GitHub Actions에서 돌렸어요**(`pull_request` 이벤트, observe). PR 5개에서 본 것: 등급 라벨 달기와 바꾸기, 코멘트 하나를 새로 달지 않고 고쳐 쓰기, 새 커밋·라벨 추가·라벨 제거·draft 해제마다 실행 1번, 봇이 붙인 라벨이 실행을 다시 깨우지 않는 것, `gate:hold`로 critical이 되는 것.
- 같은 저장소의 머지된 PR 26건과 다른 공개 저장소의 24건으로 `audit`·`learn`·`sweep` 목록 실행.
- 로컬 흐름(예상 등급 → 5단계 리뷰 JSON → `preflight`가 저장소의 검사 명령 실행 → `pr-body`)으로 실제 PR 3개를 만들었어요.
- 설치한 훅이 실제 Claude Code 세션(Windows)에서 `gh pr create`를 막고 안내문이 모델에 전달되는 것.
- 스킬만 받은 새 에이전트가 예시 저장소에서 로컬 리뷰와 설치를 끝까지 따라 하는 것(각 1회).

못 한 것:
- **자동 머지는 실제로 켜 보지 않았어요.** enforce에서 auto-merge를 켜고 끄는 것과 `sweep --merge`는 가짜 gh로만 시험했어요.
- **`pull_request_target`으로는 실제로 성공한 실행이 없어요.** 공개 저장소에서 막히는 것만 봤어요. 비공개 저장소에서 처음 쓰면 PR 하나로 라벨과 코멘트가 붙는지 확인하세요.
- 포크에서 온 PR(읽기 전용 토큰일 때 실행 요약으로 대신 적는 길)은 가짜 gh로만 시험했어요.
- 분류가 사고를 얼마나 걸러내는지는 재지 않았어요. 그걸 재는 도구(`audit`)를 넣었을 뿐이에요.
- macOS에서는 돌려 보지 않았어요. Linux는 Actions 러너에서 `gate.py ci`만 돌았어요.

알려진 한계:
- PR 대부분이 제품 본문을 고치는 저장소에서는 auto가 거의 나오지 않아요(위 저장소의 백테스트는 auto 0%, review 80%, critical 19%). 그런 곳에서 얻는 것은 critical 구분과 로컬 리뷰예요.
- `pull_request`로 깔면 설치 전에 열려 있던 PR은 브랜치가 갱신되기 전까지 게이트가 돌지 않아요. GitHub이 그 PR의 병합 커밋을 다시 만들기 전에는 옛 워크플로가 쓰이기 때문이에요. 그런 PR은 `gate.py sweep`으로 보세요.
- 경로 낱말 매칭은 영어 기준이에요. 한글 폴더 이름의 도메인 말은 `critical`에 glob으로 적어요.
- `audit`의 "곧 수정됨"은 fix 제목의 PR이 같은 파일을 며칠 안에 건드렸다는 어림이에요.
- 로컬 통과 기록은 작성자(에이전트) 쪽 확인이라 독립 리뷰가 아니에요. PR 본문이 그렇게 밝혀요.
- 워크플로 토큰으로 된 머지는 다른 워크플로(배포 등)를 깨우지 않아요. [references/github-setup.md](references/github-setup.md) 참고.

## 바뀐 것

### 1.1.0: 실제 저장소에 적용하면서 고친 것

- **공개 저장소에서 워크플로가 아예 시작되지 않던 문제.** GitHub이 2026-12-02부터 공개 저장소의 `pull_request_target`을 기본으로 막아요. 설치할 때 저장소의 공개 범위를 보고 이벤트를 고르고(`install.py --event`), `pull_request`에서는 자동 머지를 켜지 않게 했어요.
- **스킬 본문만 고친 PR이 auto로 나오던 문제.** `**/*.md`가 통째로 허용 목록이라 `SKILL.md`도 문서로 취급됐어요. "항상 사람이 보는 파일" 목록(`paths.review`)을 새로 두고 에이전트 지침 파일을 기본값으로 넣었어요.
- **되돌림 오탐.** PR 본문 어딘가의 "되돌렸습니다"와 무관한 `#2`를 묶어 "#2를 되돌린 PR"로 셌어요. 되돌린다고 말한 자리의 번호만 읽게 했어요.
- **"먼저 볼 곳"의 오탐.** `except KeyError:`처럼 종류를 지정한 줄과 설명문 속의 낱말 TODO를 임시 처리로 잡았어요.
- 백테스트가 auto였을 PR이 건드린 폴더를 보여 주고, 지금은 없는 폴더를 넓힐 후보나 hotspot 후보로 내지 않아요.
- 워크플로에서 `actions/checkout`을 뺐어요. 고정해 둔 버전이 이미 세 메이저 뒤처져 있었어요.
- 코멘트 꼬리말이 러너의 임시 경로 대신 설정을 읽은 커밋을 적어요. 같은 내용을 실행 요약에도 남겨요.
- 보류 라벨을 붙이는 안내를 `gh pr edit --add-label`에서 REST 호출로 바꿨어요. 앞의 것은 토큰에 `read:org`가 없으면 실패해요.

## 참고한 것

- [실밸개발자(SV. developer)의 코드 리뷰 병목 영상](https://www.youtube.com/watch?v=OuiJiD18ndU): 5단계 리뷰(의도·필요성·설계·코드·테스트), 로컬 → GitHub → 배포 뒤 구조, REVIEW.md, Test plan과 시각 증거. 배포 뒤 단계는 영상에서도 제작 중이라 이 스킬에 넣지 않았어요.
- [jha0313/skills_repo의 pr-review-lite](https://github.com/jha0313/skills_repo/tree/main/pr-review-lite) (MIT): 기본 브랜치의 스크립트만 쓰는 워크플로 구조와 REVIEW.md 규칙 ID를 참고했어요. 코드는 새로 썼어요. 다르게 한 점은 위 1~6번이에요.
- Meta, [Diff Risk Score](https://engineering.fb.com/2025/08/06/developer-tools/diff-risk-score-drs-ai-risk-aware-software-development-meta/): 위험 점수를 "위험한 변경을 막는 게이트"로 쓰는 사례. 변경 크기, 파일 중요도, 작성자를 입력으로 써요.
- GitHub Docs, [Securely using pull_request_target](https://docs.github.com/en/actions/reference/security/securely-using-pull_request_target): 공개 저장소의 기본 차단과 허용 방법.
- GitHub Security Lab, [Preventing pwn requests](https://securitylab.github.com/resources/github-actions-preventing-pwn-requests/): `pull_request_target`에서 PR 코드를 체크아웃하지 않는 이유.
- Claude Code 문서: [hooks](https://code.claude.com/docs/en/hooks.md), [Code Review 맞춤 설정(REVIEW.md)](https://code.claude.com/docs/en/code-review-customize.md), [GitHub Actions](https://code.claude.com/docs/en/github-actions.md).
