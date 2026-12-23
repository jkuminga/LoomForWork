# 같은 저장소에서 여러 코딩 에이전트를 실행하는 도구

하네스의 오토런은 사용자가 WI(작업 항목) 목록과 순서를 정하고, 한 세션에서는 WI를 하나씩 실행하는 구조다. 여러 세션이 같은 저장소에서 동시에 실행될 때의 작업 격리와 결과 통합 방식을 조사했다. 아래 동작은 각 프로젝트의 공개 문서와 저장소에서 확인했다.

| GitHub 프로젝트 | 작업 배정과 작업 디렉터리 | 결과 통합 |
| --- | --- | --- |
| **Orca** | 코디네이터가 의존성이 있는 Task(작업)를 등록하고 개별 Dispatch(실행 시도)로 워커에 배정한다. 워커가 각자의 Git worktree(독립 작업 디렉터리)에서 작업할 수 있으며 서로 다른 CLI를 구동한다. | diff(변경 내용) 검토와 커밋 메시지·PR 초안 작성을 지원한다. 오케스트레이션의 Task 의존성은 실행 조건으로 모델링한다. [GitHub](https://github.com/stablyai/orca) · [Orca 오케스트레이션 문서](https://orca.dev/docs/cli/orchestration) |
| **OpenAI Symphony** | 이슈 트래커를 주기적으로 조회하고 동시 실행 수를 제한해 Codex에 배정한다. 이슈별 작업 디렉터리를 만든 뒤 재시도나 후속 실행에서 재사용한다. | Git 초기화나 브랜치 구성은 프로젝트 훅에서 정의할 수 있고, PR 메타데이터 등은 워크플로와 에이전트가 다룬다. 작업의 다음 상태가 사람 리뷰일 수도 있다. [GitHub 스펙](https://github.com/openai/symphony/blob/main/SPEC.md) |
| **Overstory** | 코디네이터가 에이전트 역할을 나누고 각 워커를 별도 Git worktree에서 실행한다. SQLite에 워커 완료, 병합 준비 같은 메시지를 기록한다. | FIFO(먼저 들어온 항목을 먼저 처리) 병합 큐와 충돌 해결 단계로 작업 브랜치의 변경을 기준 브랜치에 통합한다. Codex 어댑터는 README에서 실험 단계로 표기한다. [GitHub README](https://github.com/jayminwest/overstory#architecture) |
| **Gas Town** | Mayor(조정 에이전트)가 Bead(추적 가능한 작업)를 워커에게 배정하고, Convoy(여러 작업의 묶음)로 추적한다. 워커 작업 상태는 Git worktree로 보존한다. | Refinery(저장소별 병합 큐)가 완료된 브랜치를 배치로 합쳐 검사하고 기준 브랜치에 반영한다. 검사에 실패하면 배치를 나누어 실패 항목을 찾는다. [GitHub README의 병합 큐 설명](https://github.com/gastownhall/gastown#merge-queue-refinery) |

## 하네스 설계에 적용할 점

- **독립 실행 단위를 먼저 정한다.** 외부 사례들은 동시에 코드를 수정하는 단위별로 작업 디렉터리를 격리한다. 하네스는 세션끼리 동시에 실행하므로, 세션당 브랜치와 worktree를 하나씩 두고 그 안에서 순차 WI의 커밋을 이어갈 수 있다. 이 경우 동일 세션의 WI는 각자의 Codex 대화와 실행 기록을 가지면서 선행 WI의 변경을 볼 수 있다.
- **배정과 병합 정책은 별도로 정한다.** 한 WI를 두 세션에 배정하지 않는 규칙은 같은 WI의 중복 작업을 막는다. 서로 다른 WI가 같은 파일이나 API를 변경할 수 있으므로 서로 다른 세션의 PR은 최신 기준 브랜치에 합친 상태로 검사해야 한다. Overstory와 Gas Town은 이 단계를 전용 큐로 처리한다. 하네스에서는 사람이 PR을 검토하고 병합하되 CI(자동 검사)로 합친 결과를 확인하는 선택지가 있다. [GitHub 병합 큐 문서](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/configuring-pull-request-merges/managing-a-merge-queue)
- **세션 간 코드 의존성을 명시한다.** 세션 A의 변경을 필요로 하는 WI는 A 세션 안에 후속 작업으로 두거나, A의 PR을 병합한 후 별도 세션으로 실행한다. 순서를 정하는 기능과 어떤 커밋에서 시작하는지는 각각의 결정이다.

위 내용은 문서와 소스 공개 자료 기준이며, 도구의 실제 설치·실행 비교는 수행하지 않았다.
