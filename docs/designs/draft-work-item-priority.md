# Draft WI 생성 시 우선순위 선택 가능 여부

확인일: 2026-12-29. WI: `WI-d2fc64bf6482`. 첫 실행에서 코드·제약 확인과 격리 DB 검증을 수행했고, 후속 실행에서 아래 변경을 구현했다.

## 구현 결과

- 생성 폼에 Priority(실행 우선순위) 선택을 추가했다. `normal`을 기본으로 네 값을 지원하며 웹 API·저장 함수·MCP 생성 도구까지 선택값을 전달한다. 기존 호출은 값을 생략해도 `normal`로 생성된다.
- 사용자 피드백을 반영해 생성·수정 폼 모두 같은 pill 라디오 스타일을 사용한다. 왼쪽부터 Low → Normal → High → Urgent 순서이며, 수정 폼은 Kind 바로 아래에 배치한다. 색상은 낮음 파랑·보통 초록·높음 주황·긴급 빨강이고 키보드 방향키 선택을 지원한다. 실제 브라우저에서 단일 선택·FormData 전달·390px 한 줄 배치를 확인했다.
- Draft의 웹 편집 허용 필드에도 `priority`를 추가해 기존 초안의 값을 변경할 수 있다.
- `refine_draft_work_item()`(초안 구체화 함수)의 `priority`를 선택 인자로 바꿨다. 생략 또는 `None`이면 현재 DB에 저장된 값을 유지하고, 명시된 유효값은 기존처럼 적용한다. 수동·오토런 work-start 지침은 사용자 변경 요청이 없으면 생략하도록 맞췄다.
- 웹 API 테스트는 네 값의 생성·조회·편집과 구체화 시 보존, 잘못된 입력 거부, 기존 기본값을 검증한다. MCP 테스트도 기본값·허용값·거부와 생성→구체화 보존을 확인한다. 기존 명시적 구체화 우선순위 변경 테스트는 유지한다.
- 스키마·이전 SQL과 DB 버전은 변경하지 않았다. 기존 MCP 도구의 입력만 확장했으며 새 도구를 추가하지 않았다.

## 결론

DB 스키마 변경 없이 가능하다. `priority`(실행 우선순위)는 Draft에도 `urgent / high / normal / low`를 허용한다. 현재 생성 경로가 `normal`을 고정해서 넣고, 웹 입력·제출·MCP 입력에 선택값이 없는 것이 원인이다.

## 근거와 수정 지점

- [baseline-v1.sql](../../lfw/schema/baseline-v1.sql): `work_items.priority`(작업 우선순위 컬럼)는 네 값을 허용한다. Draft 트리거(초안 제약)는 완료 조건 추가와 실행 상태 전환을 제한하며 우선순위를 `normal`로 제한하지 않는다. [manifest.json](../../lfw/schema/manifest.json)의 v2/v3 이전에도 이 제한을 추가하지 않는다.
- [state_store.py](../../lfw/src/harness/state_store.py): `create_draft_work_item()`(초안 생성 함수)에 `priority` 인자가 없고 INSERT에 `'normal'`이 고정되어 있다. 기본값 `normal`의 선택 인자를 추가해 기존 호출을 유지할 수 있다.
- [work_items_api.py](../../lfw/src/harness/control_center/work_items_api.py): `DraftWorkItemRequest`(초안 생성 API 입력 모델)에 기존 `WorkItemPriority`(네 우선순위의 허용 타입)를 기본값 `normal`로 추가하고 저장 함수로 전달한다.
- [index.html](../../lfw/src/harness/control_center/static/index.html)·[app.js](../../lfw/src/harness/control_center/static/app.js): 생성 폼에 Priority 선택을 추가하고 `submitDraft()`(초안 제출 함수)의 요청 본문에 포함한다.
- [mcp_server.py](../../lfw/src/harness/mcp_server.py): `create_draft_work_item`(에이전트용 초안 등록 도구)에도 선택 인자를 추가하면 웹·에이전트 경로를 일치시킬 수 있다. 새 MCP 도구 추가는 필요 없다.
- 기존 Draft도 편집하려면 `get_work_item_management_capabilities()`(웹에서 수정 가능한 필드 목록 계산 함수)의 Draft `editable_fields`(수정 허용 필드)에 `priority`를 추가해야 한다. 현재 웹 편집에서는 숨겨져 있지만 `revise_work_item()`(계획 필드 수정 함수)과 DB는 Draft 우선순위 변경을 이미 허용한다.
- `refine_draft_work_item()`(초안을 실행 가능한 작업으로 구체화하는 함수)은 필수 인자 `priority`로 저장값을 덮어쓴다. 생성 시 사용자가 고른 값을 유지하는 정책을 work-start의 수동·오토런 구체화 지침과 함께 맞추는 것을 권장한다. 이번에는 정책이나 함수 계약을 바꾸지 않았다.

## 검증과 후속 구현

공식 초기화 함수를 사용한 임시 DB에서 Draft 4개를 만들고 기존 수정 함수로 각 우선순위를 저장했다. 네 경우 모두 `is_draft=1`(초안), `status=backlog`(실행 준비 전 상태)를 유지하면서 저장에 성공했다. 웹 수정 허용 목록에 `priority`가 없다는 점도 확인했다. 공유 개발 DB에 시험 변경은 하지 않았다.

후속 구현의 검증 항목은 생략 시 `normal` 유지, 네 값의 생성·조회 일치, 잘못된 값 거부, 웹·MCP 입력 전달, Draft 편집 허용 및 구체화 이후 값 보존이다. 스키마 이전·기존 데이터 변환은 필요 없다.
