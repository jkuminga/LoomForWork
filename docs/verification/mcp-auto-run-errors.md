# Harness MCP·오토런 오류 안내

`domain_tool()`은 기존 MCP 도구를 등록하면서 함수 설명과 입력 스키마를 유지하는 공통 오류 어댑터다. 도구와 DB 구조를 추가하지 않는다. `not_found`는 없는 엔터티 ID, `state_error`는 도메인 입력·현재 상태 충돌, `binding_error`는 현재 턴과 Run의 연결 문제, `system_error`는 파일·SQLite 접근 실패를 뜻한다. 도메인 오류는 원래 메시지와 전달된 ID, 재조회·입력 수정 안내를 제공한다. 시스템 오류는 환경 점검을 안내한다. 예상하지 못한 프로그래밍 오류는 MCP 기본 처리에 맡긴다. 기존 Review Plan 상세 오류와 memory 서버의 `ok: false` 실패 패킷은 그대로 유지한다.

오토런 상세 API의 `failure_diagnostics`는 저장된 실패를 표시하는 읽기 전용 객체다. `stage`는 원인 문자열에서 구분한 실패 단계(worker: 워커 실행, ups: 요청 시작 훅, codex: Codex 실행, git: Git 작업, publish: PR 게시, run: 기타 작업 실행), `reason`은 원문, `recovery`는 확인·복구 안내다. `session_id`는 오토런 세션, `work_item_id`는 WI(작업 항목), `run_id`는 Run(실행 기록), `request_id`는 워커의 실행 요청을 가리킨다. 생성되지 않은 식별자는 null이며 UI에서는 생략한다. 실패가 없으면 객체 자체가 null이다. 게시 실패 시 마지막 작업의 요청을 조회한다. 상태 전이·프로세스 종료 확인·복구 로직과 DB 스키마는 바꾸지 않는다.

검증은 임시 DB에서 MCP 클라이언트·stdio CLI 전송, 오토런 API와 기존 워커·복구·게시 테스트를 사용한다. 테스트를 오토런 내부에서 실행할 때에는 부모 요청·기억 DB 환경이 격리 DB에 전달되지 않도록 `env -u HARNESS_AUTO_RUN_REQUEST_ID -u HARNESS_MEMORY_DB_PATH`를 사용한다. 웹 콘솔은 임시 서버의 UPS 실패를 실제 브라우저에서 펼쳐 확인한다.

새 MCP 도구가 없으므로 PostToolUse(도구 실행 후 기록 훅)의 서버 단위 제외 규칙은 변경하지 않는다.
