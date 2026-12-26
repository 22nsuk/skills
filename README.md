# Skills

직접 만들거나 고쳐 쓰는 에이전트 스킬과 Claude Code 모드, 도구 모음입니다. 스킬 하나, 모드 하나가 각각 폴더 하나입니다. 스킬은 폴더를 통째로 복사하면 설치되고, 모드는 Claude Code에 플러그인으로 불러옵니다.

## 스킬

| 스킬 | 하는 일 | 버전 |
| --- | --- | --- |
| [pr-risk-gate](skills/pr-risk-gate/) | PR을 건드린 경로로 auto·review·critical로 나눠 사람이 봐야 할 PR을 골라냅니다. 과거 PR 백테스트, GitHub Actions 설치, enforce 모드에서 CI를 통과하고 막는 리뷰가 없는 auto PR의 머지, PR 올리기 전 5단계 로컬 리뷰, REVIEW.md 규칙 학습, 등급 설정에 쓸 신호를 받는 PR 템플릿과 피드백 라벨을 다룹니다. | 1.9.1 |
| [skills-lint](skills/skills-lint/) | 스킬의 메타데이터, 링크, 경로와 이름 중복을 검사합니다. Codex의 스킬 경로 설정을 점검하고 설치본과 실제 등록 목록을 비교합니다. Python 3.11 이상이 필요합니다. | 1.3.0 |

각 스킬의 설계, 확인한 범위와 한계는 그 폴더의 README에 있습니다.

별도 저장소로 관리하는 스킬: [frontend-skill](https://github.com/22nsuk/frontend-skill) (웹페이지·제품 UI·보고서의 시각 설계와 검토).

## 모드

Claude Code의 함수 훅(Mods)으로 동작하는 플러그인입니다. 명령, 설정, 확인한 범위와 한계는 각 모드의 README에 있습니다.

| 모드 | 하는 일 | 버전 |
| --- | --- | --- |
| [cache-tax](https://github.com/22nsuk/cache-tax) | 쉬는 동안 1시간 프롬프트 캐시를 따뜻하게 유지하고, 캐시가 식은 상태로 보내기 전에 예상 재작성 비용을 보여 주며 묻습니다. 워밍은 모델 요청이라 토큰이 듭니다. 원본에 smart 자동 워밍을 더한 포크입니다. | 2.7.2 |
| [manual-handoff](mods/manual-handoff/) | 수동 `/handoff`로 새 대화용 인계 자료를 만듭니다. 압축·초기화·자동 전송·모델 전환은 하지 않습니다. | 0.1.3 |
| [prompt-enhancer](mods/prompt-enhancer/) | 대충 쓴 초안을 CLAUDE.md, 설치된 스킬, 지금까지의 대화를 참고해 구체적인 프롬프트로 다시 써서 입력창에 넣습니다. `/enhance <초안>`이나 입력창 위 버튼으로 실행하며, 다듬을 때마다 모델을 호출합니다. robinade가 만든 한국어판을 고친 사본이며 Opus 5.6 카드를 더했습니다. | 0.2.0-ko.4.1 |

`mods/cache-tax/`는 포크 [22nsuk/cache-tax](https://github.com/22nsuk/cache-tax)를 가리키는 서브모듈입니다. 원본은 [karanb192/cache-tax](https://github.com/karanb192/cache-tax)(MIT)입니다. 포크는 원본을 통째로 따라가지 않고 변경마다 판단해 필요한 것만 받습니다. 원본 2.7.0까지 반영했고, 일반 cold-send 수정과 공유 guard 설정은 받았으며 `/cache-tax guard limits`와 Codex CLI 플러그인은 뺐습니다. 받는 절차는 아래 [서브모듈로 연결한 모드](#서브모듈로-연결한-모드)에 있습니다. 포크에서 원본에 보낸 PR은 원본 저장소의 [author:22nsuk PR 목록](https://github.com/karanb192/cache-tax/pulls?q=is%3Apr+author%3A22nsuk)에서 볼 수 있습니다. 코드는 포크에서 고치고 이 저장소는 포크의 커밋 하나를 가리킵니다. `mods/manual-handoff/`는 이 저장소에서 관리합니다.

`mods/prompt-enhancer/`는 [robinade/claude-mods-ko](https://github.com/robinade/claude-mods-ko)(MIT)의 `prompt-enhancer/` 폴더를 커밋 `9ec0f2d`에서 옮겨 이 저장소에서 고친 사본입니다. 바꾼 것은 [모드 README의 "원본과 다른 점"](mods/prompt-enhancer/README.md#원본과-다른-점)에 있습니다. 서브모듈은 저장소 전체만 연결할 수 있는데 원본은 여러 모드를 한 저장소에 담고 있어서 폴더만 복사했습니다. 원본의 업데이트는 자동으로 들어오지 않으므로, 받을 때는 이 수정이 지워지지 않게 변경을 골라 옮깁니다.

## 도구

스킬이나 모드가 아닌, PC에서 따로 실행하는 프로그램입니다.

| 도구 | 하는 일 | 버전 |
| --- | --- | --- |
| [ai-dashboard](tools/ai-dashboard/) | PC에서 돌고 있는 클로드, 지피티(Codex), 믹스독 작업을 읽어 내 답 대기·진행 중·확인 필요·최근 끝남으로 한 화면에 보여 줍니다. 읽기만 합니다. Node.js 22.15 이상(23은 23.10 이상)이 필요합니다. | 0.2.0 |

## 설치

### 스킬

**폴더 복사.** 쓰려는 스킬의 폴더 전체를 호스트의 스킬 위치에 복사합니다. 복사한 경로 바로 아래에 `SKILL.md`가 있어야 합니다.

| 호스트 | 위치 (하나만 선택) |
| --- | --- |
| Claude Code | `<프로젝트>/.claude/skills/<스킬 이름>/` 또는 `~/.claude/skills/<스킬 이름>/` |
| Codex | `<프로젝트>/.agents/skills/<스킬 이름>/` 또는 `~/.agents/skills/<스킬 이름>/` |

```bash
git clone https://github.com/22nsuk/skills.git
mkdir -p ~/.claude/skills
cp -r skills/skills/pr-risk-gate ~/.claude/skills/
```

```powershell
git clone https://github.com/22nsuk/skills.git
New-Item -ItemType Directory -Force "$HOME\.claude\skills" | Out-Null
Copy-Item -Recurse skills\skills\pr-risk-gate "$HOME\.claude\skills\"
```

업데이트할 때는 설치 위치의 스킬 폴더를 지우고 새 폴더를 다시 복사합니다. 그래야 배포본에서 삭제되거나 이름이 바뀐 파일이 남지 않습니다.

**Claude Code 플러그인.** 이 저장소는 스킬 전체를 담은 플러그인 하나를 선언합니다. Claude Code에서 아래 두 줄을 실행하면 모든 스킬이 한 번에 들어옵니다.

```text
/plugin marketplace add 22nsuk/skills
/plugin install skills@22nsuk
```

플러그인 선언은 `claude plugin validate`로 형식만 확인했고, 이 경로로 실제 설치해 본 적은 아직 없습니다. 지금까지 실제로 쓴 경로는 위의 폴더 복사입니다.

### 모드

모드는 스킬 위치에 복사하지 않고, 위 `skills` 플러그인에도 들어 있지 않습니다. 설치 경로는 모드마다 다릅니다. 아래 경로는 실제로 설치해 쓰면서 확인한 것입니다.

**cache-tax (포크): 내 폴더 마켓플레이스.** cache-tax README의 "Install" 명령은 원본 배포본(`cache-tax@claude-code-mods`)을 설치합니다. 포크는 PC의 폴더 하나를 마켓플레이스로 등록해서 설치합니다. 폴더를 만들고 그 안의 `.claude-plugin/marketplace.json`에 포크를 `github` 소스로 적은 항목 하나를 둡니다. 마켓플레이스 이름은 정하기 나름이고, 아래는 `22nsuk-mods`로 쓴 예입니다.

```json
{
  "name": "22nsuk-mods",
  "owner": { "name": "22nsuk" },
  "plugins": [
    {
      "name": "cache-tax",
      "source": { "source": "github", "repo": "22nsuk/cache-tax" }
    }
  ]
}
```

```text
claude plugin marketplace add <그 폴더의 절대 경로>
claude plugin install cache-tax@22nsuk-mods
```

폴더는 절대 경로로 적습니다. 상대 경로는 `./`나 `../`로 시작해야 하고, 그렇지 않은 `이름/이름` 꼴의 값은 GitHub 저장소로 읽힙니다.

업데이트는 마켓플레이스를 먼저 새로 읽고 플러그인을 올립니다. 새 버전은 다음 세션부터 적용되고, 이미 열려 있는 세션에서는 `/reload-plugins`를 실행하면 적용됩니다.

```text
claude plugin marketplace update 22nsuk-mods
claude plugin update cache-tax@22nsuk-mods
```

이렇게 설치한 사본은 포크의 기본 브랜치를 따릅니다. 이 저장소의 서브모듈이 가리키는 커밋과는 따로 움직이므로, 설치본의 버전은 `claude plugin list`나 포크의 `plugin.json`으로 확인합니다. 플러그인의 `version`이 그대로면 Claude Code는 새 커밋이 있어도 설치된 사본을 바꾸지 않습니다([버전과 업데이트](https://code.claude.com/docs/en/plugins/loading#versions-and-updates)). 그래서 포크는 동작이 바뀌는 변경마다 버전을 올립니다.

**manual-handoff: ZIP 업로드.** `mods/manual-handoff/`에서 `python tools/package.py build ../manual-handoff-v<버전>.zip`으로 ZIP을 만들고, Claude의 사용자 지정 메뉴에 있는 플러그인 업로드(가져오기)에서 그 ZIP 파일을 그대로 선택합니다. 가져온 뒤 Code 세션에서 `/handoff help`가 실행되는지 봅니다. 자세한 절차와 주의할 점은 [manual-handoff README](mods/manual-handoff/README.md)에 있습니다.

**prompt-enhancer (고친 사본): 내 폴더 마켓플레이스.** cache-tax와 같은 `22nsuk-mods`를 씁니다. 사본은 이 저장소의 하위 폴더에 있으므로 소스를 `git-subdir`로 적습니다. 위 `marketplace.json`의 `plugins` 배열에 아래 항목을 더합니다.

```json
{
  "name": "prompt-enhancer",
  "source": {
    "source": "git-subdir",
    "url": "https://github.com/22nsuk/skills.git",
    "path": "mods/prompt-enhancer"
  }
}
```

마켓플레이스를 이미 등록했다면 새로 읽은 뒤 설치합니다. 처음이라면 첫 줄 대신 위의 `claude plugin marketplace add`로 등록합니다.

```text
claude plugin marketplace update 22nsuk-mods
claude plugin install prompt-enhancer@22nsuk-mods
```

원본(`prompt-enhancer@claude-mods-ko`)도 설치돼 있으면 `claude plugin disable prompt-enhancer@claude-mods-ko`로 끕니다. 업데이트 명령은 cache-tax와 같고 플러그인 이름만 `prompt-enhancer@22nsuk-mods`로 바꿉니다. 설치본은 이 저장소의 `main`을 따르고, `version`이 올라간 변경만 받습니다. 원본을 그대로 쓰는 방법은 [prompt-enhancer README](mods/prompt-enhancer/README.md#설치)에 있습니다.

그 밖에:

- 체크아웃에서 바로 불러오기(개발·시험용): `claude --plugin-dir mods/<모드 이름>`. 그 세션에서만 적용됩니다.
- 같은 모드를 두 곳에서 설치했다면(예: 원본 `cache-tax@claude-code-mods`와 포크 설치본) 하나만 켭니다. 명령과 훅이 겹칩니다.

## 구조

```text
skills/
  <스킬 이름>/
    SKILL.md        필수. frontmatter의 name은 폴더 이름과 같게
    README.md       사람이 읽는 설명: 설계, 확인한 것과 못 한 것, 바뀐 것
    scripts/        스킬이 실행하는 코드
    references/     필요할 때만 읽는 문서
    assets/         대상 저장소에 설치하거나 결과물에 쓰는 파일
    tests/          있으면 CI가 unittest로 실행
mods/
  <모드 이름>/
    .claude-plugin/plugin.json   필수. name은 폴더 이름과 같게
    hooks/hooks.json             필수. modules에 불러올 모듈을 적음
    README.md                    설치, 명령, 확인한 것과 못 한 것
tools/
  <도구 이름>/                 따로 실행하는 프로그램. 설치와 한계는 그 README에
scripts/check-skills.py   스킬과 모드 폴더를 검사하고 스킬 테스트와 모드가 선언한 테스트를 실행
.claude-plugin/           Claude Code 플러그인과 마켓플레이스 선언
.gitmodules               서브모듈로 연결한 모드
```

## 스킬을 더할 때

1. `skills/<이름>/`을 만듭니다. 이름은 소문자 낱말을 하이픈으로 잇습니다.
2. `SKILL.md`의 frontmatter에 `name`(폴더 이름과 같게)과 `description`(무엇을 하고 언제 쓰는지)을 적습니다.
3. 위 "스킬" 표에 한 줄을 더합니다.
4. `python scripts/check-skills.py`를 실행합니다. 이름·설명·표 등록을 확인하고 `tests/`가 있으면 실행합니다. 같은 실행에서 모드가 선언한 테스트도 npm으로 돌리므로, 스킬만 고쳤어도 Node.js 20 이상이 PATH에 있어야 합니다. 없으면 manual-handoff가 실패로 표시됩니다. CI도 같은 명령을 Ubuntu와 Windows에서 돌립니다.

스킬 폴더는 복사만으로 동작해야 합니다. 폴더 밖의 파일에 기대지 않고, 링크를 두지 않습니다.

## 모드를 더할 때

1. 이 저장소에서 만드는 모드는 `mods/<이름>/`에 플러그인 루트를 둡니다. 다른 저장소(포크 포함)에서 개발하는 모드는 복사하지 않고 서브모듈로 연결합니다: `git submodule add -b main <저장소 URL> mods/<이름>`. 모드가 그 저장소의 하위 폴더라서 서브모듈로 연결할 수 없으면 폴더를 복사하고, 원본 주소·커밋·LICENSE를 함께 남깁니다(예: prompt-enhancer).
2. `.claude-plugin/plugin.json`의 `name`을 폴더 이름과 같게 합니다.
3. 위 "모드" 표에 한 줄을 더하고, 표나 본문에 `mods/<이름>/` 경로를 적습니다.
4. `python scripts/check-skills.py`를 실행합니다. 매니페스트의 이름·버전·설명과 `hooks/hooks.json`이 가리키는 모듈 파일을 확인합니다. 모드에 `package.json`의 `test`·`test:mutations` 스크립트나 `tools/test_*.py`가 있으면 그것도 실행하며(스크립트는 npm으로 돌리므로 Node.js가 필요합니다), CI도 같은 명령을 Ubuntu와 Windows에서 돌립니다. `claude` CLI가 필요한 검사는 실행하지 않으니 그 README의 검사 명령을 따로 돌립니다.

## 서브모듈로 연결한 모드

- 처음 받을 때: `git clone --recurse-submodules https://github.com/22nsuk/skills.git`. 이미 받았다면 `git submodule update --init`. GitHub의 ZIP 다운로드에는 서브모듈 내용이 빠집니다.
- 모드를 고칠 때: `mods/cache-tax/`에서 커밋하고 포크에 push한 다음, 이 저장소에서 `git add mods/cache-tax`로 새 커밋을 기록하고 표의 버전을 맞춥니다.
- 포크의 새 커밋을 가져올 때: `git -C mods/cache-tax pull` 후 `git add mods/cache-tax`.
- 원본의 업데이트는 포크의 동기화 PR로 받습니다. 원본은 필요한 것을 골라 받는 대상이고, 늘 맞는 기준이 아닙니다.
  1. 포크에 동기화 브랜치를 만들어 원본(`upstream` 리모트)을 병합하고, 들어온 변경을 하나씩 판단합니다.
  2. guard limits의 코드, 문서, 사이트 문구와 그 기능만 검사하는 테스트는 뺍니다. 일반 cold-send 수정과 공유 guard 설정은 남깁니다.
  3. 받은 수정의 테스트는 포크에 맞게 고쳐 남기고, 그 수정을 되돌리면 테스트가 실패하는지 확인합니다.
  4. PR을 열고 squash가 아니라 merge commit으로 머지합니다. 원본 커밋이 포크의 조상으로 남아야 다음 동기화가 그 뒤의 변경만 가져옵니다.

  [포크 PR #4](https://github.com/22nsuk/cache-tax/pull/4)가 이 절차를 따른 예입니다: guard limits 제거 `f1524a5`, 남긴 수정의 테스트 `e605d77`, merge commit `8b77645`.

  GitHub 포크 페이지의 Sync fork나 포크 main에 원본을 바로 병합하는 방법은 쓰지 않습니다. 이미 뺀 코드가 병합만으로 되살아나지는 않지만, 그 뒤에 원본에 들어온 변경이 guard limits 관련까지 검토 없이 포크 main에 들어갑니다.

## 라이선스

pr-risk-gate와 ai-dashboard에는 아직 별도 배포 라이선스를 지정하지 않았습니다. skills-lint와 모드는 각 폴더의 LICENSE를 따릅니다(skills-lint, cache-tax, manual-handoff, prompt-enhancer 모두 MIT).
