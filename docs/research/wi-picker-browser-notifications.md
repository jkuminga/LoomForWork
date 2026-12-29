# WI 선택기 활성화 알림 조사

조사일: 2026-12-29. 대상 WI: `WI-f3ce7c9c4056`. 이번 범위는 조사와 설계 제안이며 소스 코드·브라우저 권한·시스템 설정은 변경하지 않았다. 아래의 웹 플랫폼 사실과 Harness 권장안을 구분한다.

## 후속 확정안: UPS에서 macOS 알림 전송

사용자는 조사 이후 **고정된 시스템 소리를 포함한 OS 알림만 제공하고 클릭 이동은 제외**하는 1차안을 승인했다. 아래의 브라우저 설정형 권장안은 조사 당시 대안으로 보존한다.

- `notify_selection_required()`(작업 선택이 필요하다는 macOS 알림 전송 함수)를 UPS에 추가했다. `wait_for_web_selection()`(선택 요청 등록 및 결과 대기 함수)이 등록 응답의 요청·DB 일치를 확인한 뒤, 아직 유효한 요청에 한 번 호출한다. 결과 조회 반복과 브라우저 탭 수는 알림 횟수에 영향을 주지 않는다.
- `/usr/bin/osascript`(AppleScript 실행 명령)의 `display notification`(OS 알림 표시 명령)을 사용한다. 제목은 `Harness · 작업 선택 필요`, 본문은 `웹 콘솔에서 작업 항목을 선택해주세요.`, `sound name`(시스템 소리 지정)은 `Glass`로 고정한다. [Apple 공식 안내](https://developer.apple.com/library/archive/documentation/LanguagesUtilities/Conceptual/MacAutomationScriptingGuide/DisplayNotifications.html)
- URL 저장·클릭 핸들러·브라우저 포커스 변경을 추가하지 않는다. 알림 전송은 브라우저 자동재생 권한과 무관하지만 실제 표시·소리는 OS 알림·무음 설정을 따른다. macOS 이외에서는 건너뛴다.
- 알림 프로세스에 2초 제한을 두고, 실행 파일 오류·시간 초과·실패 종료를 선택 실패로 전파하지 않는다. 표준 출력·오류도 버려 훅 응답 JSON(에이전트에 전달하는 구조화된 결과)을 오염시키지 않는다. 별도 알림 재시도는 하지 않는다.
- 자동 검증은 실제 선택 API를 통한 등록→알림 시도→반복 결과 조회→취소 응답→정리 경로를 확인한다. 등록 실패·DB/요청 식별 불일치 시 미호출, OS 실행 실패·시간 초과 시 계속 진행, 비 macOS 시 건너뛰기를 포함한다. OS 명령 호출 성공만으로 실제 배너 표시·가청 출력이 확인됐다고 간주하지 않는다.

## 권장 접근

**기존 선택기 감지에 사용자 설정형 알림음과 데스크톱 알림을 붙이고, 알림 클릭으로 콘솔에 돌아오게 하는 방식을 우선한다.** 서버 이벤트만으로 브라우저를 강제로 전면화하는 동작을 필수 성공 조건으로 삼지 않는다. 콘솔 탭이 닫혔을 때도 알려야 한다면, 브라우저 페이지 외부의 전달 경로를 별도로 설계해야 한다.

| 방식 | 웹 플랫폼 사실 | Harness 적용 판단 |
|---|---|---|
| 페이지 알림음 | Chrome은 Web Audio에도 자동 재생 정책을 적용한다. 사용자 조작 전 생성된 `AudioContext`(오디오 처리 컨텍스트)는 `suspended`(중지) 상태가 될 수 있고, 클릭 안에서 `resume()`(처리 재개)을 호출해야 한다. [Chrome 공식 정책](https://developer.chrome.com/blog/autoplay#web_audio) | 설정 화면의 ‘소리 켜기·테스트’ 버튼으로 준비한다. 서버 이벤트 수신을 사용자 클릭으로 취급하지 않는다. |
| 데스크톱 알림 | `Notification`(OS에 표시하는 웹 알림)은 권한이 필요하며, 권한 요청은 사용자 조작에 응답해서 실행한다. [Firefox/MDN 사용 안내](https://developer.mozilla.org/en-US/docs/Web/API/Notifications_API/Using_the_Notifications_API) | ‘데스크톱 알림 켜기’ 버튼에서만 허용을 요청한다. 선택기 이벤트마다 권한 팝업을 띄우지 않는다. |
| 자동 포커스 | `window.focus()`(창의 탐색 컨텍스트에 포커스를 요청하는 함수)는 허용 검사로 실패할 수 있고, OS 수준 전면화의 보장이 아니다. [HTML 표준](https://html.spec.whatwg.org/multipage/interaction.html#dom-window-focus) | 기본안에서 제외한다. 모달 검색창의 DOM 포커스와 브라우저 앱 활성화를 구분한다. |
| 알림 클릭 후 이동 | 일반 `Notification`의 클릭 기본 동작은 관련 페이지로 포커스를 옮긴다. [MDN 클릭 이벤트](https://developer.mozilla.org/en-US/docs/Web/API/Notification/click_event) | 클릭 시 해당 요청이 아직 유효한지 확인한 뒤 선택기를 표시한다. 처리·만료된 요청이면 현재 콘솔 상태를 보여준다. |

## 현재 프로젝트 경로와 삽입 지점

메인 조사에서 확인한 현재 경로는 다음과 같다. 이 문서의 구현 제안은 아직 반영하지 않았다.

1. UPS(사용자 요청 시작 훅)의 `wait_for_web_selection()`(웹 선택 결과 대기 함수)이 `POST /api/selections`(선택 요청 등록 API)로 등록한다. 0.25초마다 결과를 조회하며 종료 시 `DELETE`로 해제한다. [user_prompt_submit.py](../../lfw/src/harness/hooks/user_prompt_submit.py)
2. `SelectionStore`(프로세스 메모리의 선택 요청 저장 객체)는 만료 요청을 정리한다. `GET /api/selections`(대기 목록 조회)는 `request_id`(요청 고유 식별자), `expires_at`(만료 시각), `work_items`(선택 후보 목록), `session_label`(요청 세션 표시 이름)을 제공한다. [selection_api.py](../../lfw/src/harness/control_center/selection_api.py)
3. 프런트엔드 `poll()`(대기 요청 주기 조회 함수)은 500ms마다 목록을 가져오고, 표시 중인 요청이 없으면 첫 요청으로 모달을 연다. `search.focus()`(모달 검색 입력의 DOM 포커스)만 있고 알림음·웹 알림·브라우저 전면화는 없다. [selection-picker.js](../../lfw/src/harness/control_center/static/selection-picker.js)

삽입 위치는 **조회 성공 후 전체 pending 목록을 비교하는 단계**가 적절하다. 모달 `render()`(화면 생성 함수) 안에서 알리면 재렌더링이 울림을 만들고, 현재 표시 요청만 보면 뒤에 대기 중인 다른 세션의 요청을 놓친다. `request_id`로 신규 요청 감지와 표시 중인 요청을 분리한다. 기존 500ms 조회를 우선 재사용하고 알림만을 위해 SSE(서버가 연결을 통해 이벤트를 전달하는 방식)를 도입할 필요는 없다. 이는 현재 폴링 지연과 변경 규모를 고려한 설계 판단이다.

## 권한·오디오 상태

`Notification.permission`(현재 사이트의 알림 권한)은 `default`(미결정), `granted`(허용), `denied`(거절)로 다룬다. 허용일 때만 알림을 생성하고, 거절이면 브라우저 설정 안내를 표시한다. [Notifications 표준](https://notifications.spec.whatwg.org/#permissions-integration)

웹 알림 지원은 `Notification` 존재 여부와 `window.isSecureContext`(보안 컨텍스트 여부)를 확인한다. HTTPS 외에도 루프백 IP인 `127.0.0.1`·`::1`은 신뢰 가능한 출처이며, `localhost`는 이름 해석 조건에 따라 인정된다. 임의 LAN IP의 HTTP까지 같은 예외로 가정하지 않는다. 실제 콘솔 주소에서 검사한다. [W3C Secure Contexts](https://www.w3.org/TR/secure-contexts/#is-origin-trustworthy)

현재 `reserve_port()`(콘솔 서버 수신 포트 확보 함수)는 요청 포트가 사용 중이면 임시 포트로 대체한다. [server.py](../../lfw/src/harness/control_center/server.py) `origin`(출처)은 프로토콜·호스트·포트 조합이므로 포트 변경은 새 출처가 된다. 브라우저 저장소 설정과 알림 권한을 기존 주소에서 그대로 이어받는다고 가정하지 않고 실제 주소에서 다시 확인해야 한다. `localhost`와 `127.0.0.1`의 혼용도 피한다. [HTML 출처 정의](https://html.spec.whatwg.org/multipage/browsers.html#origin)

소리 설정값과 실제 재생 가능 상태를 구분한다. 사용자가 전에 켰다는 저장값만으로 새로고침 후 재생을 보장하지 않는다. `AudioContext.state`(현재 오디오 처리 상태)를 검사하고, 준비되지 않았다면 다시 ‘소리 켜기’ 버튼을 보여준다. `HTMLMediaElement.play()`(오디오 파일 재생)를 택한다면 반환 Promise(비동기 성공·실패 결과)의 거절도 처리해야 한다. [Chrome 자동 재생 정책](https://developer.chrome.com/blog/autoplay)

알림 자체의 소리는 OS 관례와 설정에 영향을 받는다. `silent`(알림 무음 선호)와 `renotify`(같은 태그 교체 시 재알림 선호)는 알림음 파일을 지정하거나 가청 출력을 보장하는 수단이 아니다. [Notifications 표준의 알림 모델](https://notifications.spec.whatwg.org/#notifications) 따라서 페이지 소리와 OS 알림이 겹쳐 울리지 않도록 조합 정책을 정하고 실제 브라우저에서 확인한다.

## 권장 동작 정책

다음은 제품 정책 제안이며 브라우저의 강제 규칙이 아니다.

- 첫 화면에 대기 요청이 이미 있으면 유효한 요청만 모달·배지로 보여주고, 알림 준비 전의 요청에 뒤늦게 소리를 몰아서 재생하지 않는다. 설정이 이미 준비된 살아 있는 탭에서 새로 발견한 요청은 한 번 알린다.
- 보이는 콘솔에 포커스가 있으면 모달과 선택형 짧은 소리만 제공한다. 다른 탭·앱 사용 중이면 허용된 데스크톱 알림과 설정된 소리를 시도한다. 소리·알림 실패가 선택기 표시와 결과 제출을 막지 않게 한다.
- 동일 `request_id`의 재조회·재렌더·연결 회복은 재알림하지 않는다. 새 ID는 같은 세션이라도 새 요청이다. 만료·취소·선택 완료 시 해당 알림과 배지를 정리한다.
- 요청 여러 개가 동시에 들어오면 배지에 총 대기 수를 표시하고 소리는 묶어 한 번 낸다. 알림 클릭이 선택 완료를 대신하지 않게 한다.
- 알림 본문에는 프로젝트 표시 이름과 ‘작업 항목 선택이 필요합니다’ 정도를 사용한다. 요청 전문·전체 로컬 경로는 OS 알림에 기본 노출하지 않는다.

여러 콘솔 탭은 같은 요청을 동시에 관찰한다. `localStorage`(출처별 브라우저 저장소)의 읽기 후 쓰기만으로 원자적 소유권을 확보할 수 있다고 가정하지 않는다. 1차 구현부터 탭 간 조정 방식을 선택해야 한다. 예를 들어 서버의 원자적 알림 claim(한 탭이 해당 알림을 맡는 연산), 또는 지원 브라우저를 확인한 Web Locks(동일 출처 실행 간 잠금)와 탭 간 통신을 검토한다. 모달 중복 방지와 소리 중복 방지는 별개 검증 항목이다. 최종 탭 조정 구현은 후속 구현 단계에서 결정한다.

중복 방지 보장의 범위도 명시한다. 메모리의 처리 ID 집합은 현재 페이지 수명까지만, 세션 저장은 새로고침을 포함한 해당 탭까지만, 서버 claim은 서버가 정한 수명까지만 유효하다. 영구 저장으로 끝없이 ID를 쌓기보다 요청 만료 시각을 기준으로 제한한다.

## 닫힌 탭과 macOS의 한계

백그라운드 탭도 항상 실행 중인 것은 아니다. Chrome의 `frozen`(작업 실행 중지)·`discarded`(자원 회수를 위해 페이지 해제) 상태에서는 타이머·콜백이 지연되거나 실행되지 않는다. 따라서 현재 페이지 폴링으로 ‘즉시 전달’을 보장할 수 없다. [Chrome Page Lifecycle](https://developer.chrome.com/docs/web-platform/page-lifecycle-api)

Service Worker(페이지와 별도 수명을 가진 이벤트 처리자)의 `showNotification()`(지속 알림 표시 함수)은 페이지의 `new Notification()`(일반 알림 생성)과 수명 모델이 다르다. **Service Worker를 등록하기만 해서는 현재 서버의 선택 요청이 전달되지 않는다.** 닫힌 탭까지 지원하려면 Push 등 별도 이벤트 전달과 운영 구조를 설계해야 한다. [Notifications 표준의 수명과 Service Worker API](https://notifications.spec.whatwg.org/#lifetime-and-ui-integration) 이를 1차 웹 알림의 보장 범위에 포함하지 않는다.

Safari는 닫힌 사이트·종료된 Safari에서도 웹 알림을 받을 수 있는 경로를 제공하지만, 현재 폴링 페이지가 자동으로 그 기능을 얻는 것은 아니다. 사이트 알림은 macOS 알림 설정에서도 관리되며, Focus(집중 모드)는 알림을 보류·무음 처리할 수 있다. [Apple Safari 알림 안내](https://support.apple.com/guide/safari/customize-website-notifications-sfri40734/mac), [Apple Focus 안내](https://support.apple.com/en-euro/guide/mac-help/mchl613dc43f/27/mac/27)

탭이 닫혀도 확실히 알려야 하는 로컬 전용 요구라면 UPS나 콘솔 서버의 네이티브 OS 알림 경로를 후속 옵션으로 비교할 수 있다. macOS AppKit의 `NSRunningApplication.activate(options:)`(실행 중 앱 활성화 시도)는 성공 여부를 반환하지만 특정 콘솔 탭을 식별·선택하는 API는 아니다. [Apple AppKit](https://developer.apple.com/documentation/appkit/nsrunningapplication/activate(options:)) 브라우저 종류·프로필·창·탭 선택과 OS 권한은 추가 설계 대상이므로 자동 전면화를 공통 웹 기능으로 약속하지 않는다.

## 구현 순서와 검증

1. 기존 폴링에 신규 요청 감지·중복 방지·알림 설정·소리 테스트·배지를 추가한다. 소리 파일이나 재생 코드는 이번 조사에서 만들지 않았다.
2. 데스크톱 알림을 사용자 동의로 활성화하고 클릭 시 요청 유효성을 확인한다. 선택과 만료 경로의 정리까지 검증한다.
3. 사용자에게 필요한 범위가 ‘열린 콘솔의 주의 환기’인지 ‘콘솔을 닫아도 전달’인지 확인한 뒤, 후자가 필요하면 네이티브 알림 또는 Push 구조를 별도 비교한다.

| 검증 조건 | 기대 결과 |
|---|---|
| 새 브라우저 프로필, 조작 전 이벤트 | 선택기·배지는 동작하고 자동 권한 팝업이나 처리되지 않은 재생 오류는 없음 |
| 소리 버튼 클릭 후 새 요청, 새로고침 후 요청 | 준비 상태에 따라 한 번 재생하거나 활성화 안내; 저장값만으로 재생 성공이라 표시하지 않음 |
| 권한 미결정·허용·거절·API 미지원 | 각각의 설정 상태 표시; 선택 흐름은 유지 |
| 같은 요청 반복 조회·UI 재렌더·네트워크 복구 | 같은 보장 범위에서 소리·알림 중복 없음 |
| 두 요청 동시 도착·현재 모달 처리 중 새 요청 | 모든 신규 요청을 감지하고 정해진 묶음 알림 정책 적용 |
| 콘솔 탭 두 개, 재로드, 한 탭 종료 | 정한 소유권·재알림 범위대로 작동하고 영구 알림 잠금 없음 |
| 다른 탭·다른 앱·최소화·Focus·OS 무음 | 알림 시도와 실제 가청/표시를 구분; 강제 전면화 성공으로 표시하지 않음 |
| 알림 클릭 전 요청 완료·취소·만료 | 잘못된 선택 제출 없이 현재 상태 표시 |
| 장시간 백그라운드·탭 discard·닫힌 탭 | 미지원 전달 범위를 명시하고 복귀 시 현재 상태 재동기화 |
| macOS의 Chrome·Safari·Firefox 및 실제 콘솔 URL | 지원·권한·소리·클릭 동작을 실제 사용자 조작으로 확인 |

이번 조사는 공식 정책과 현재 소스 경로를 확인한 결과다. 브라우저별 실제 가청 출력, 알림 클릭의 OS 전면화, 멀티탭 중복 방지는 아직 구현·실험하지 않았다.
