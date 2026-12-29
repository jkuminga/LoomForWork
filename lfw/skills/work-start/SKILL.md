---
name: work-start
description: 사용자 요청을 기존 WorkItem에 연결하거나 새 WorkItem과 Run을 시작할 때 UPS 상태 패킷을 처리하여 WorkItem 선택·검색·생성, get_work_context, start_work까지 수행한다.
---

# Work start

`<work-selection-context>`와 현재 사용자 요청을 함께 사용한다. 이 절차는 메인 Codex가 직접 수행한다.

## 오토런 `a/ WI_ID`

UPS 패킷의 `selection_status`가 `auto_run`이면 이 절에서 WI를 준비한 뒤 공통 6·7단계로 이동한다. 패킷이 없거나 UPS가 요청을 거절하면 Run을 시작하지 않는다.

1. `auto_run_request`(워커가 배정하고 UPS가 현재 턴에 연결한 실행 요청)의 `kind`와 `work_item_id`를 읽는다. `get_work_context(work_item_id)`로 WI의 목표·사용자 메모·완료 조건·최근 Run·`next_action`(다음 행동)을 확인한다.
   - `kind=work`이고 `is_draft=true`이면 먼저 목표와 사용자 메모, 필요한 프로젝트 자료를 읽는다. 범위에 맞는 AC, 다음 행동과 필요한 Feature를 정한다. `priority`(실행 우선순위)는 저장된 사용자 선택을 유지하도록 기본적으로 생략하고, 사용자가 변경을 요청한 경우에만 지정한다. `refine_draft_work_item(..., auto_run_request_id=auto_run_request.id)`를 호출하여 원자적으로 ready로 구체화한다. 성공하면 **같은 턴에서** `get_work_context(work_item_id)`를 다시 호출한다.
   - 중요한 사용자 결정이 필요하거나 구체화할 수 없는 경우, 첫 Run을 열기 전에 `pause_auto_run_before_work(work_item_id, auto_run_request_id, reason)`에 구체적인 질문이나 실패 사유를 저장하고 턴을 종료한다. 구체화 도구 호출이 실패해도 동일하게 처리한다. 워커가 프로세스 종료를 확인하고 세션을 paused로 마감한다.
   - 이미 ready로 구체화된 WI는 저장된 AC와 next_action을 사용한다.
2. WI 준비가 끝나면 **6. 과거 도구 기록 복구**로 이동한다. 1~5단계의 수동 선택 절차는 건너뛴다.


## 1. 입구 확인

상태 패킷이 없으면 요청의 성격만 분류한다. 단순 질의는 답할 수 있지만 프로젝트 작업은 변경하지 않고 다음과 같이 알린다.

> UPS 상태 패킷을 받지 못해 WorkItem과 Run을 안전하게 결정할 수 없습니다. 프로젝트 파일은 변경하지 않았습니다. Hook 상태를 확인한 후 다시 요청해 주세요.

스킬에서 UPS의 DB 조회나 stale Run 복구를 재현하지 않는다. 패킷의 `db_ok`가 `false`인 경우도 같은 방식으로 프로젝트 작업을 중단하고 `warnings`를 알린다.

## 2. 요청 분류

다음은 답변만 제공하는 일회성 요청이다.

- 프로젝트의 파일, 설계, 결정, 상태 또는 다음 행동을 바꾸지 않는 개념 설명과 짧은 질의응답

다음은 WorkItem과 Run이 필요한 프로젝트 작업이다.

- 설계·아이디어 구체화, 프로젝트 조사·결정
- 문서·코드 생성 또는 수정
- 테스트·검증·디버깅
- 프로젝트 결과, 진행 상태 또는 다음 행동을 바꾸는 일

## 3. 명시적 완료 분기

`selection_status`가 `selected`이고 사용자 요청이 선택한 WI 자체를 지금 완료하라는 명시적 요청이면 패킷의 `work_item_id`로 `close_work_item(work_item_id, reason)`을 호출하고 종료한다.

- 완료 요청: “이 WI 완료 처리해줘”, “선택한 작업을 done으로 닫아줘”
- 일반 작업: “WI 완료 기능을 구현해줘”, “완료됐는지 확인해줘”, “결과가 좋아”

이 분기에서는 Draft 구체화, 후보 비교·검색, WI 생성·수정, `intent`·`recall_query` 생성과 `start_work()`를 수행하지 않는다. 완료 함수가 현재 상태, 활성 Run과 AC·Evidence를 검증하며, 실패하면 이유를 보고하고 다른 흐름으로 우회하지 않는다.

## 4. 실행 중 충돌 확인

프로젝트 작업이면 `active_work_items`를 먼저 비교한다. 같은 목표의 WorkItem이 `other_session` 또는 `unknown` 소유로 실행 중이면 새 WorkItem과 Run을 만들지 않는다. 다음 문장으로 사용자 확인을 받는다.

> 이 WorkItem은 다른 세션에서 실행 중입니다. 해당 세션이 이미 종료됐다면 기존 Run을 `interrupted`로 정리하고 WorkItem을 `ready`로 되돌릴까요?

사용자가 세션 종료를 명시적으로 확인한 경우에만 패킷의 정확한 ID로 `recover_abandoned_work(work_item_id, expected_run_id, "confirmed")`를 호출한다. 복구 함수는 새 Run을 만들지 않으므로 이후 이 절차를 다시 이어간다.

`current_session` 소유의 같은 Turn Run은 Hook 재시도로 이미 시작된 작업이다. 같은 WorkItem에 `start_work()`를 다시 호출하지 않고 기존 Run을 사용한다.

## 5. WorkItem 결정

`selection_status`가 `selected`이면 사용자가 `w/` 선택기에서 고른 `work_item_id`를 이번 작업의 대상으로 사용한다. 후보 비교·검색·새 WorkItem 생성은 하지 않는다.

선택한 WorkItem의 `is_draft`가 `true`이면 먼저 `get_work_context(work_item_id)`를 호출한다. 제목·종류·목표·선택 메모(`description`)를 읽고, 이번 작업을 실제로 시작할 수 있도록 다음을 판단한다.

- `priority`(실행 우선순위): 저장된 값을 유지하도록 구체화 호출에서 기본적으로 생략한다. 사용자가 변경을 요청한 경우에만 지정한다.
- `feature_id`: 명확히 속하는 Feature가 있을 때만 설정
- `next_action`
- 결과 중심 Acceptance Criteria 1개 이상

그 결과를 `refine_draft_work_item()`에 한 번 전달한다. 이 도구는 Draft를 `ready`로 바꾸고 Acceptance Criteria를 함께 저장한다. 성공 후에는 `get_work_context(work_item_id)`를 다시 호출하고 6단계로 간다. 구체화 또는 저장에 실패하면 Run과 프로젝트 변경을 시작하지 않는다.

선택한 WI의 `is_draft`가 `false`이면 `get_work_context(work_item_id)`로 현재 DB 상태를 확인한다. `ready`이면 기존 흐름대로 6단계로 간다. `backlog`이고 여전히 일반 WI(`is_draft=false`)이면 다음 준비 절차를 수행한다. 그 밖의 상태로 바뀌었으면 선택 결과가 오래된 것이므로 상태를 보고하고 Run을 시작하지 않는다. 이 준비 절차는 선택기에서 직접 고른 일반 backlog WI에만 적용하며 Draft 구체화와 ready WI의 계획은 그대로 둔다.

1. WI의 `goal`(목표)과 이번 요청이 같은 작업인지 확인한다. 같은 범위에서 목표가 불충분할 때만 `revise_work_item(work_item_id, goal=...)`로 보강한다. 다른 목표의 요청이면 WI를 바꾸거나 Run을 시작하지 않고 불일치를 알린다.
2. 기존 Acceptance Criteria(AC, 완료 조건)를 확인한다. 이번 목표를 입증하는 데 필요한 결과가 빠졌거나 표현이 모호할 때만 `manage_criterion()`의 `add` 또는 `revise`로 보강한다. 충분한 AC는 그대로 두며 개수를 맞추려고 늘리지 않는다.
3. `next_action`(다음 행동)은 이번 사용자 요청에서 바로 시작할 구체적인 행동 한 문장으로 정한다. 기존 값이 비어 있지 않고 이번 요청·목표·AC와 맞으면 재사용한다. 값이 없거나 낡았으면 이번 요청과 남은 AC에서 작성한다. backlog에서는 `next_action`이 비어 있을 수도, 이미 있을 수도 있다.
4. `change_work_item_state(work_item_id, status="ready", reason=..., next_action=...)`에 정한 비어 있지 않은 값을 전달한다. 성공하면 6단계로 간다. 보강이나 상태 전이에 실패하면 Run을 시작하지 않고 원인을 보고한다.

`selection_status`가 없을 때만 아래의 자동 결정 절차를 사용한다.

1. `ready_candidates` 최대 3개를 비교한다. “이 요청의 완료가 기존 WorkItem의 `goal` 달성에 필요한가?”가 명확히 참인 항목만 재사용한다. 제목보다 `goal`과 `next_action`을 우선한다.
2. 맞는 후보가 없으면 요청에서 구별력 있는 핵심어 2~5개를 만들고 `search_work_items(terms, statuses=["backlog", "ready", "blocked"], limit=5)`를 한 번만 호출한다.
3. 검색 결과가 여러 개라 목표를 구분할 수 없으면 사용자에게 짧게 확인한다.
4. 같은 목표가 없을 때만 새 WorkItem을 만든다.

검색 결과 상태별 처리:

- `ready`: 선택한다.
- `backlog`: `next_action`이 실행 가능하면 `change_work_item_state(..., status="ready")`로 준비한다.
- `blocked`: 현재 요청이 차단 원인을 실제로 해결할 때만 `ready`로 바꾼다.
- `in_progress`: 중복 실행하지 않는다.
- `done`, `cancelled`: 새 Run 대상으로 재사용하지 않는다.

새 WorkItem에는 짧은 `title`, 결과 중심의 `goal`, 작업 `kind`, 바로 수행할 `next_action`, 4단계 `priority`, 구체적인 명령에 종속되지 않은 Acceptance Criteria를 넣는다. 명확히 속하는 기존 Feature가 있을 때만 연결한다. 생성 후 `ready`로 바꾼다.

## 6. 과거 도구 기록 복구

선택한 WI의 `get_work_context()`를 읽은 뒤, 새 Run 이전에 `list_runs_with_unreviewed_tool_events(work_item_id)`를 호출한다. `reviewed_at`(도구 기록의 마감 완료 시각)이 비어 있는 과거 Run만 복구한다. UPS의 stale Run 정리는 재현하지 않는다.

- 각 Run에 `recover_review_plan(work_item_id, run_id)`을 호출한다. 정상 Review Plan JSON이 있으면 도구가 이미 저장된 Artifact·Evidence를 재사용하고 누락분만 적용하며, 완료된 EVT(도구 사용 기록)의 요약을 제거한다.
- 결과의 `recovery_status`가 `plan_missing`이거나 손상된 JSON 오류가 나면 `get_run_review_context(run_id)`의 EVT·Artifact·Evidence·AC(완료 조건)와 현재 대화 맥락을 비교한다. 저장된 Artifact가 없는 것만으로 제외 대상이었다고 추측하지 않는다. 확신한 항목만 `apply_unplanned_review_recovery(work_item_id, run_id, decisions)`에 전달한다. `decisions`는 `save_review_plan`의 이벤트 판단 형식을 따른다. 손상된 JSON은 그대로 보존한다.
- 필요한 A/E 저장 또는 검토 완료 처리에 수정 가능한 오류가 있으면 MCP가 반환한 구체적인 실패 원인과 허용 값에 따라 입력을 고친 뒤 누락분만 최대 1회 재시도한다. 다시 실패하면 도구 이름과 실제 오류 메시지를 복구 실패 이유에 기록한다. 과거 도구 실행을 재현하거나 추가 복구 Run을 만들지 않는다.
- 미검토 항목이 남으면 Run·EVT ID와 실패 이유를 알리고 새 `start_work()`를 호출하지 않는다. 맥락 부족으로 판단 불가능한 경우에는 해당 EVT의 폐기 여부를 묻는다. 오토런에서는 사용자 결정이 필요하거나 복구가 완료되지 않으면 `pause_auto_run_before_work(work_item_id, auto_run_request_id, reason)`에 Run·EVT ID와 사유를 기록하고 턴을 종료한다. 명시 승인 없는 폐기는 수행하지 않으며, 구체적인 폐기 도구와 재개 구조는 후속 WI `WI-039899c092c9`의 범위다.

복구에는 위 MCP 도구만 사용한다. 종료된 Run에 쓰는 내부 DB 함수는 직접 호출하지 않는다. 모든 대상 Run의 미검토 기록이 처리되면 다음 단계로 간다.

## 7. Run 시작

1. 선택한 항목에 `get_work_context(work_item_id)`를 호출한다.
2. `goal`, `next_action`, Acceptance Criteria, 최근 Run, 활성 상태를 확인하고 낡은 계획만 필요한 범위에서 정리한다.
3. 이번 실행을 설명하는 짧은 자연어 문장 `intent`를 만든다.
4. 장기 기억 검색용 핵심어 2~5개를 공백으로 구분한 `recall_query`를 만든다.
5. 수동 요청은 `start_work(work_item_id, intent, recall_query)`를 호출한다. 오토런은 UPS 패킷의 정확한 `auto_run_request.id`를 `auto_run_request_id`로 추가 전달한다.

오토런 Run 시작과 Runtime Binding(현재 Codex 턴과 Run의 연결)이 확인되면 다음 실행 종류에 따라 작업하고 공통 `$work-finish`로 마감한다.

- `kind=work`이면 일반 작업을 수행한다. WI 변경의 커밋과 WI 완료는 최종 검토를 통과한 뒤 워커가 처리한다.
- `kind=final_check`이면 검토만 한다. `get_work_context`에서 AC를, `get_run_review_context`에서 앞선 일반 Run의 Evidence를 읽고, 일반 Run의 결과 및 실제 파일과 차이를 대조한다. 필요하면 기존 테스트를 다시 실행한다. 구현, AC, 기존 Evidence를 변경하지 않는다. 승인하면 공통 `finish_work`에 `outcome="progressed", final_check_approved=true`를 전달하고 판단 근거를 summary에 남긴다. 미충족 조건이나 근거 부족을 발견하면 `outcome="retry_needed"`로 마감하고 구체적인 사유와 다음 행동을 기록한다. 검토 완료 후 WI 종료는 워커가 수행한다.

WorkItem 선택을 위한 최소 조회는 허용된다. 실제 프로젝트 변경은 `start_work()` 성공과 PostToolUse의 Runtime Binding 생성 결과를 받은 뒤 시작한다. 실패하거나 Hook이 중단 경고를 주면 프로젝트를 변경하지 않는다.
