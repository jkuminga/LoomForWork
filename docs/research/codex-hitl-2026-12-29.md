# Codex 오토런의 사용자 개입 지원 조사

조사일: 2026-12-29. 설치된 CLI: `codex-cli 0.180.0`. 대상 WI: `WI-6df40f6bf5a4`. 실제 모델 대화나 사용자 권한 설정은 변경하지 않았다. 아래의 지원 사실과 Harness 설계 제안은 구분한다.

## 결론

현재의 `codex exec --json`(비대화형 실행 및 JSONL 이벤트 출력)에 응답 입력창을 붙이는 것만으로 네이티브 승인·질문을 처리할 수 없다. 0.180.0의 `handle_server_request()`(서버가 클라이언트에 보내는 요청의 처리 함수)는 명령·파일·권한 승인과 `request_user_input`(사용자 질문 도구)을 거절하고 MCP elicitation(도구 서버의 양식·외부 절차 요청)은 취소한다. `stdin`을 파이프로 바꾸는 것만으로 해결되지 않는 이유다. [버전 고정 공식 구현](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/exec/src/lib.rs#L2634-L2759)

현재 Harness도 `run_turn()`(한 Codex 대화 실행 함수)에서 `stdin=DEVNULL`(입력 없음), `stdout=PIPE`(출력 수집)로 실행한다. `codex_thread_id`(WI가 사용하는 Codex 대화 식별자)는 저장하지만 살아 있는 실행에 응답할 연결은 보유하지 않는다. [현재 워커](../../lfw/src/harness/auto_run.py)

따라서 단기에는 **명시적 요청 저장 → 대화 종료 → 사용자 응답 → 같은 대화의 새 실행**을 설계하고, 네이티브 승인까지 진행 중인 대화에서 처리하려면 **app-server(양방향 Codex 호스트 인터페이스)** 통합을 별도로 검증하는 것이 타당하다. 이는 설계 제안이며 이번 조사에서 구현하지 않았다.

## 공식 프로토콜과 설치 버전 교차 확인

공식 문서는 app-server를 승인·대화·이벤트 통합용으로 설명한다. `turn/steer`는 실행 중 입력, `turn/start`는 새 대화 실행, `thread/resume`은 기록 재사용이다. WebSocket 전송은 실험적이며, 원격 연결에는 별도 인증이 필요하다. [공식 app-server 문서](https://developers.openai.com/codex/app-server/)

CLI가 제공하는 다음 명령으로 **설치 버전 자체의 스키마**를 생성했다. 생성만 했으며 모델을 호출하지 않았다.

```sh
codex app-server generate-json-schema --experimental --out /tmp/lfw-hitl-schema-20261229
```

| 요청 종류 | 0.180.0 스키마의 정확한 메서드 | 의미와 응답 |
|---|---|---|
| 명령 실행 승인 | `item/commandExecution/requestApproval` | 실행 명령·위치를 표시하고 `decision`(승인/거절 결정)을 반환 |
| 파일 변경 승인 | `item/fileChange/requestApproval` | 제안한 변경을 표시하고 승인/거절 결정 반환 |
| 추가 권한 | `item/permissions/requestApproval` | 요청된 권한 중 허용할 `permissions`(권한 집합), `scope`(효력 범위) 반환 |
| 선택지·텍스트 질문 | `item/tool/requestUserInput` | `questions`(질문 목록)를 표시하고 질문 ID별 `answers`(답변 목록) 반환. 실험적 API |
| MCP 양식·외부 URL 절차 | `mcpServer/elicitation/request` | 요청 양식 또는 URL 절차를 표시하고 수락·거절·취소 및 내용 반환 |

표는 로컬 생성 파일 `ServerRequest.json`, `*RequestApprovalParams.json`, `*RequestApprovalResponse.json`, `ToolRequestUserInputParams.json`, `ToolRequestUserInputResponse.json`, `McpServerElicitationRequest*.json`을 직접 확인한 결과다. 웹 문서의 개요에는 `tool/requestUserInput`라는 약칭이 섞여 있으므로 구현에는 해당 CLI 버전의 생성 스키마를 따른다.

특히 설치 버전 질문 스키마에는 `isBlocking`(답변을 기다리는 요청인지)이 필수다. `autoResolutionMs`(기존 자동 응답 대기시간)는 deprecated로 표시되므로 이것만으로 대기 여부나 자동 승인을 추론하지 않는다. 모든 모델·모드에서 이 질문 도구가 항상 노출된다는 보장은 이번 조사에서 확인하지 않았다.

프로토콜 응답은 원래 요청의 JSON-RPC `id`(응답 매칭 번호)에 반환한다. 일반 텍스트를 `turn/steer`로 보내는 것과 승인 요청을 해결하는 것은 별개다. `threadId`(Codex 대화 ID), `turnId`(현재 실행 ID), `itemId`(도구 항목 ID)도 함께 검증해야 한다. `serverRequest/resolved`(처리되거나 해제된 요청 알림) 이후에는 버튼을 비활성화해야 한다. [공식 승인·질문 설명](https://developers.openai.com/codex/app-server/#approvals)

`turn/steer`의 설치 버전 스키마에는 `expectedTurnId`(입력 대상 실행이 맞는지 확인하는 조건)가 필수다. 완료된 실행에 보내는 기능이 아니며, 실행이 없으면 새 `turn/start`가 필요하다. [공식 실행 중 입력 설명](https://developers.openai.com/codex/app-server/#steer-an-active-turn)

## 직접 Codex 대화 열기

`codex resume --help`에서 UUID 지정과 `-C`(작업 디렉터리 지정)를 확인했다. 다음 명령은 **기록된 대화를 대화형 TUI로 재개**하는 안내로 사용할 수 있다.

```sh
codex resume <CODEX_THREAD_ID> -C <SESSION_WORKTREE>
```

`--include-non-interactive`는 선택기와 `--last`에서 비대화형 기록도 포함하는 옵션이다. 특정 UUID로 재개하는 경우와 구분한다. 해당 옵션 및 `--remote` 지원은 설치된 0.180.0의 도움말로 확인했다. [공식 CLI 구현](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/cli/src/main.rs)

이 명령은 현재 살아 있는 워커 실행의 터미널에 연결하는 명령이 아니다. Harness가 워커 소유권을 인계하고 기존 Codex의 종료를 확인하기 전에 실행하면 동일 WI·대화·worktree를 두 실행 주체가 변경할 수 있다. 수동 TUI가 `a/`의 실행 요청 환경 변수를 상속한다고 가정해서도 안 된다. `a/ WI_ID`는 현재 워커의 요청 검증과 연결된 진입점이다.

`codex --remote <endpoint>`는 기존 app-server에 연결할 수 있지만 현 워커는 해당 endpoint를 제공하지 않는다. 새 app-server를 열고 같은 UUID로 resume하는 것과 기존 서버의 활성 실행에 붙는 것은 다르다. 실제 동시 클라이언트의 승인 소유권·알림 전달은 최소 실험에서 확인해야 한다.

웹 페이지의 일반 버튼은 로컬 터미널이나 VSCode 실행을 보장하지 않는다. 우선 명령 복사를 제공하고, 추후 로컬 콘솔 서버의 허용된 실행기로 여는 방식은 별도 구현할 수 있다. 플랫폼별 앱·경로·인자 처리가 필요하며, 임의 명령 실행 API로 일반화하지 않는 편이 좋다. 이는 Harness UI 설계 판단이다.

## 외부 브라우저에서 사용자 작업이 필요한 경우

MCP의 URL elicitation은 외부 URL 절차의 확인 흐름이다. 이것이 브라우저 플러그인의 페이지 인계, CAPTCHA 해결 후 복귀, 기존 탭 접근을 자동 지원한다는 뜻은 아니다. 현재 도구의 명시적 takeover/hand-off(조작권 인계) 기능 및 실제 브라우저 프로필을 따로 확인해야 한다.

도구의 프로토콜화된 개입 요청이 없는 자연어 메시지에 대해서는 “질문처럼 보인다”는 이유만으로 워커가 자동 대기를 결정하면 오탐 가능성이 있다. Harness 전용 명시적 요청 기록 또는 지원되는 서버 요청으로 표시하는 설계가 필요하다. 사용자 개입 후에는 실제 결과를 다시 검사하고, 사용자가 “했음”을 눌렀다는 이유만으로 AC(완료 조건)를 통과시키지 않는다. 이 두 항목은 설계 제안이다.

## 구현 전에 필요한 최소 검증

- exec 경로: 명시적 사용자 질문 저장, Run(하네스 개별 실행) 정상 마감, 새 요청에서 답변 1회 전달, 대화 ID 유지 확인.
- app-server 경로: 승인·질문·MCP 요청의 실제 수신 및 답변, 거절·취소·실행 완료 뒤 오래된 버튼 차단 확인.
- 전송 변경: 현 UPS(요청 시작 훅)의 실행 요청 환경 변수와 Codex session/turn 식별자가 app-server 실행에서도 맞게 전달되는지 먼저 증명. 장기 실행 서버의 환경 변수가 실행마다 자동 교체된다고 가정하지 않음.
- 인계: 워커·Codex 생존 여부가 불확실하면 직접 열기/재개 차단. 사용자 작업과 워커 재개의 동시 시작, 이미 실행 중인 최종 검토 및 중단된 최종 검토의 경로를 각각 확인.
- 브라우저: 사용 중인 도구의 실제 조작권 인계·복귀 API를 별도 검증. 일반 Codex 대화 재개로 브라우저 권한 문제가 해결된다고 표시하지 않음.

이번 결과는 공식 문서·버전 고정 소스·설치 CLI 도움말·생성 스키마 및 현재 워커 읽기에 근거한다. 실서비스 승인, 실제 사용자 답변, 터미널 인계, 브라우저 인계는 실행하지 않았으므로 실검증 완료로 취급하지 않는다.
