# 오토런 Slack 상태 알림

2026-12-29. Discord 개요 이후 사용자가 Slack 단방향 알림으로 변경하고 사용자 종료를 제외했다. 현재 구현은 일시정지·이상 중단·정상 완료 세 가지이며, 정상 완료에 PR 게시 결과와 링크를 포함한다. 원격 승인·재개, 협업 서버·공유 DB 구축은 포함하지 않는다.

## 전환과 메시지

`session_transaction()`(세션 변경을 관찰하는 트랜잭션 함수)은 기존 `BEGIN IMMEDIATE` 쓰기 잠금 안에서 변경 전후를 비교한다. 같은 트랜잭션에서 만들어진 알림 본문을 DB commit 이후 `_send()`(Slack 단발 전송 함수)로 보낸다. 알림용 테이블·스키마 이전·전송 대기함은 추가하지 않았다.

- `paused`(일시정지)로 실제 바뀔 때 한 번 보낸다. `pause_requested`(실행 경계에서 정지를 요청한 상태)에는 보내지 않는다. 사용자 정지 요청·사용량 보호는 일시정지, 기타 오류 사유는 이상 중단으로 표시한다. 원문 오류·경로·토큰 대신 고정된 안전한 사유를 보낸다.
- 이미 paused인 세션의 사유 갱신·반복 조회·동시 복구는 중복 발송하지 않는다. 재개 후 다시 paused가 되면 새 알림이다.
- `cancelled`(사용자 종료)에는 보내지 않는다.
- `completed`(작업 전체 완료)만으로 즉시 보내지 않는다. `publish_status`(PR 게시 상태)가 `published / failed / skipped`로 확정될 때 완료 메시지를 보낸다. `published`이면 저장된 `pr_url`(PR 주소)을 링크로 제공한다. `failed`이면 작업은 완료됐으나 PR 게시 실패임을 알리고, `skipped`이면 변경이 없어 PR이 없음을 알린다. 게시 재시도로 결과가 바뀌면 갱신된 완료 알림을 보낼 수 있다.

메시지에는 원본 프로젝트 디렉터리 이름(워커의 임시 worktree 식별자 대신 `source_path` 우선), 세션 이름, 변경된 상태, 완료 수/전체 수, 안전한 사유 및 상태 갱신 시각을 포함한다. 사용자 문자열은 Slack `plain_text`(서식·멘션을 해석하지 않는 텍스트)로 보낸다. PR 링크만 검증 후 제한적으로 링크 서식을 사용한다.

## 연결 위치와 설정

[auto_run_notifications.py](../../lfw/src/harness/auto_run_notifications.py)에 공통 관찰·설정·전송을 둔다. [auto_run.py](../../lfw/src/harness/auto_run.py)의 일시정지·재개 실패·워커 복구·실행 종료 경계, [auto_run_api.py](../../lfw/src/harness/control_center/auto_run_api.py)의 워커 실패 감시, [auto_run_publish.py](../../lfw/src/harness/auto_run_publish.py)의 게시 결과 저장에 연결한다. 읽기용 API나 UI 폴링에서 발송하지 않는다.

`HARNESS_SLACK_WEBHOOK_URL`(발송 주소 환경 변수)이 우선이며, 없으면 상태 DB 디렉터리의 `slack-webhook.url`(비공개 로컬 설정 파일)을 읽는다. 값은 일반 API·도구 응답에 추가하지 않는다. 환경 변수의 비밀값은 Codex 자식 프로세스 환경에서 제거한다. 설정 UI·자격증명 DB는 추가하지 않는다. 지원 URL은 HTTPS `hooks.slack.com/services/...` 및 GovSlack의 `hooks.slack-gov.com/services/...`이며 HTTP 리다이렉트는 따르지 않는다.

실제 채널 연결에는 사용자가 Slack 앱에서 발급한 Webhook URL이 필요하다. 구현 테스트는 모의 HTTP 전송만 사용하고 실제 Slack 메시지를 전송하지 않았다. [Slack 공식 Webhook 문서](https://docs.slack.dev/messaging/sending-messages-using-incoming-webhooks/)

## 실패와 보장 범위

3초 네트워크 제한시간의 단발 전송이다. 미설정·잘못된 설정·파일 읽기 오류·HTTP 실패·네트워크 오류는 세션 상태를 되돌리거나 실패시키지 않는다. 로그에는 고정 오류 유형과 HTTP 상태 코드만 남기고 URL·응답 본문은 출력하지 않는다. 429(전송량 제한)에서도 즉시 재시도하지 않는다.

브라우저가 닫혀 있어도 살아 있는 워커/서버가 발송한다. 워커 강제 종료는 서버 감시 또는 복구 시점에 알리며 서버까지 꺼졌으면 즉시 알릴 수 없다. DB commit 직후 프로세스가 죽거나 전송에 실패하면 유실될 수 있다. 응답 유실 시 실제 수신 여부도 확인할 수 없다. 재시도·정확히 한 번 전달·과거 이벤트 재전송은 현재 범위 밖이다. PR 게시 처리 전 프로세스가 사라지면 완료 알림도 게시 재시도 전까지 지연될 수 있다.

## 검증

격리 DB와 모의 HTTP로 상태 저장 이후 발송, 요청/실제 정지 구분, 동시 전환 중복 방지, 재개 후 재정지, 사용자 종료 무알림, 게시 대기·PR 링크·게시 실패·변경 없음, 워커 감시·복구, rollback 무발송, 설정 검증·파일 설정, 시간 초과·429 및 비밀정보 비노출을 검증한다. 기존 Git/PR 연동 테스트에서도 실제 로컬 작업 완료 후 모의 GitHub 게시 결과의 링크가 Slack 본문에 연결됨을 확인한다.
