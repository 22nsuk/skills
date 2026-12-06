# Skills

직접 만들어 쓰는 에이전트 스킬 모음입니다. 스킬 하나가 폴더 하나이고, 폴더를 통째로 복사하면 설치됩니다.

## 스킬

| 스킬 | 하는 일 | 버전 |
| --- | --- | --- |
| [pr-risk-gate](skills/pr-risk-gate/) | PR을 건드린 경로로 auto·review·critical로 나눠 사람이 봐야 할 PR을 골라냅니다. 과거 PR 백테스트, GitHub Actions 설치, PR 올리기 전 5단계 로컬 리뷰, REVIEW.md 규칙 학습, 등급 설정에 쓸 신호를 받는 PR 템플릿과 피드백 라벨을 다룹니다. | 1.5.0 |

각 스킬의 설계, 확인한 범위와 한계는 그 폴더의 README에 있습니다.

별도 저장소로 관리하는 스킬: [frontend-skill](https://github.com/22nsuk/frontend-skill) (웹페이지·제품 UI·보고서의 시각 설계와 검토).

## 설치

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

플러그인 선언은 `claude plugin validate`로 형식만 확인했고, 실제 설치 경로는 아직 확인하지 않았습니다.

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
scripts/check-skills.py   모든 스킬 폴더를 검사하고 테스트를 실행
.claude-plugin/           Claude Code 플러그인과 마켓플레이스 선언
```

## 스킬을 더할 때

1. `skills/<이름>/`을 만듭니다. 이름은 소문자 낱말을 하이픈으로 잇습니다.
2. `SKILL.md`의 frontmatter에 `name`(폴더 이름과 같게)과 `description`(무엇을 하고 언제 쓰는지)을 적습니다.
3. 위 "스킬" 표에 한 줄을 더합니다.
4. `python scripts/check-skills.py`를 실행합니다. 이름·설명·표 등록을 확인하고 `tests/`가 있으면 실행합니다. CI도 같은 명령을 Ubuntu와 Windows에서 돌립니다.

스킬 폴더는 복사만으로 동작해야 합니다. 폴더 밖의 파일에 기대지 않고, 링크를 두지 않습니다.

## 라이선스

아직 별도 배포 라이선스를 지정하지 않았습니다.
