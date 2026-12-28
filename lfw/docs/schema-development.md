# 상태 DB 스키마 개발

신규 생성과 업데이트는 동일한 SQL 이력을 사용한다. `schema.sql`은 최신 구조를 한 파일에서 읽기 위한 생성 결과물이며 런타임의 입력이 아니다.

## 원본과 실행 경로

| 파일 | 역할 |
| --- | --- |
| `schema/baseline-v1.sql` | 공개 0.1.0·0.2.0이 사용하는 공식 v1 구조. 기존 스키마 지문과 대조한 고정 기준 |
| `schema/migrations/001-to-002.sql` | 상태 DB v1에서 v2로 가는 이전 SQL |
| `schema/manifest.json` | 기준 버전, 연속된 이전 순서, 각 단계의 최종 스키마 해시 |
| `schema.sql` | 기준과 이전을 모두 실행한 임시 DB에서 추출한 전체 SQL |
| `schema-fingerprints.json` | 패키지가 지원하는 두 DB의 최종 버전과 공식 해시 |
| `src/harness/schema_history.py` | 기준과 이전 SQL 실행, 지문 비교 및 전체 SQL 생성 |

신규 생성은 빈 DB에 기준 v1을 만든 뒤 v1→v2를 실행한다. 설치기 업데이트는 설치된 DB의 공식 해시를 확인한 뒤 해당 버전 이후의 SQL만 실행한다. 설치기의 백업, DB 사용 중 확인, 격리 복사본 검증, 실패 복구 및 manifest 게시 절차는 유지한다. 패키지 버전 대신 DB 버전으로 남은 이전 순서를 결정한다.

스키마 지문은 SQLite 내부 객체를 제외한 테이블·인덱스·뷰·트리거 정의를 정렬하고 JSON으로 직렬화한 SHA-256이다. `user_version`은 DB의 스키마 버전이며 별도로 비교한다. 기존 v1·v2의 지문은 이 전환으로 바뀌지 않는다.

`memorygraph.db`의 구조 관리는 기존 MemoryGraph 백엔드가 담당한다. 이 상태 DB 이력에 섞지 않으며 설치기는 두 DB를 계속 별도로 검증한다.

## 구조를 변경할 때

1. 배포된 SQL은 그대로 보존하고 다음 버전의 이전 SQL을 추가한다. 각 파일은 하나의 버전에서 바로 다음 버전으로 이동하며 트랜잭션과 `PRAGMA user_version` 갱신을 포함한다.
2. `schema/manifest.json`에 새 단계를 추가한다. 격리 DB에 해당 SQL을 실행한 후 `schema_history.fingerprint(database)`로 구한 새 버전의 해시를 기록한다. `schema-fingerprints.json`의 상태 DB 버전과 해시도 새 버전에 맞춘다. 과거 버전의 해시는 덮어쓰지 않는다.
3. `npm run schema:generate`를 실행해 `schema.sql`을 갱신한다. 생성 결과에는 실행 시각이나 데이터 행이 들어가지 않으므로 동일 구조면 항상 같은 내용이 나온다.
4. `npm run schema:check`와 관련 테스트를 실행한다. 신규 생성, 지원하는 구버전부터의 순차 이전, 기존 레코드 보존, 무결성과 외래키 검사를 확인한다.

`npm pack`·`npm publish`는 `prepack`에서 검사 명령을 실행한다. 생성 SQL이 오래됐거나 이력의 순서·중간 지문·최종 지문이 다르면 패키지 생성을 중단한다. 검사 명령은 항상 임시 메모리 DB를 사용하며 개발 프로젝트의 공유 DB를 열거나 변경하지 않는다. 생성 파일 갱신은 자동 검사와 분리해, 검사 중 저장된 파일을 몰래 수정하지 않는다.

```sh
npm run schema:generate
npm run schema:check
PYTHONPATH=lfw uv run --project lfw --locked python -m unittest discover -s tests -p 'test_schema*.py' -q
```

## 기존 개발 DB의 예외

공식 v2 DB는 일반 초기화를 반복해도 구조가 변경되지 않는다. 공식 DB의 구조가 다르면 일반 초기화는 자동 수리하지 않고 거절한다. 배포 전 비공식 개발 DB를 위한 기존 Python 복구 함수는 `allow_legacy_schema=True`를 명시한 경우에만 유지한다. 이 경로는 공식 신규 설치·업데이트에 사용하지 않으며, 임의의 옛 구조를 공식 지문으로 정규화한다고 보장하지 않는다.
