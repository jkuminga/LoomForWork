# LoomForWork 변경 이력

npm 릴리스별 변경 사항을 최신 버전부터 기록한다. 새 변경은 미배포 섹션에 추가하고, 릴리스 범위가 확정되면 버전 섹션으로 옮긴다.

## 미배포

#### `a81ed33` — `feat: polish autorun console and grouped messenger activity` (2026-12-29)

- 오토런 생성 화면에 WI 상세 호버 카드를 추가하고, 작업 큐와 기본 모델·추론 수준 입력의 아이콘·크기·정렬을 통일했다. Auto-run 메뉴 순서·영문 표기와 개요 보조 문구, Feature 미지정 레이블을 정리했다.
- 상세 화면을 전체 너비의 세션 정보·실행 타임라인 카드로 분리했다. WI 큐의 상태 pill과 점선 화살표, 대화 목록·헤더, 식별자·모델·상태의 공통 pill을 적용하고 개요 카드의 6개 상태 색상을 차분한 팔레트로 조정했다.
- Codex 프로필과 에이전트 말풍선 안에 후속 도구·오류를 묶는 메신저 UI를 구현했다. 인라인 타입 표시, 원본 로그 펼침 보존, 새 항목·갱신 시 스크롤 앵커 유지와 새 메시지·맨 아래 이동 버튼을 제공한다.
- 정상 완료 전환에 한 번 표시되는 팝업을 추가했다. PR 게시 중·성공·실패·변경 없음 안내, 게시 재시도, 게시 완료 시의 PR 링크를 연결하고 Stitch 목업을 함께 보존했다.
- Python 전체 회귀 322개, JavaScript 문법 검사와 스키마 일치 검사가 통과했다. ego-browser로 6개 AC의 실제 WI 호버·상세 레이아웃과 브라우저 전용 상태 모의 검증을 완료했다. 실제 오토런 시작·원격 PR 게시 요청은 실행하지 않았다.

#### `8bab711` — `refactor: unify database initialization and migration SQL history` (2026-12-28)

- 상태 DB 신규 생성과 업데이트를 공식 v1 기준 및 순차 이전 SQL의 공통 이력으로 통합했다. 기존 v1·v2 스키마 해시는 유지하며 설치기는 DB 버전에 따라 남은 이전 SQL을 순서대로 실행한다.
- `lfw/schema.sql`을 자동 생성 결과물로 전환하고 `schema:generate`·`schema:check` 및 `prepack` 검사를 추가했다. AGENTS.md와 개발 문서에 원본 SQL·생성 파일의 역할과 변경 절차를 명시했다.
- Python 전체 회귀 320개, 최종 스키마 경로 검사 8개, 다단계 이전·실패 복구 검증 묶음 8개 및 설치기 JavaScript 테스트 17개가 통과했다. 실제 신규 설치와 공개 0.1.0·0.2.0에서 후보 0.3.0으로의 업데이트, 기존 WI·장기 기억·사용자 설정 보존과 오래된 생성 파일의 패키징 차단을 확인했다.

#### `758ca77` — `fix: replace verified installer config arrays during updates` (2026-12-28)

- 설치 당시 설정 해시가 일치하면 관리 배열을 새 버전의 값으로 교체하도록 개선했다. 도구 목록의 중간 추가·순서 변경·항목 삭제와 새 환경 변수 배열 추가를 지원하며, 사용자 설정 변경 및 배열 내부 주석 보호를 유지한다.
- 관련 JavaScript 테스트 13개와 설치기 회귀 테스트 13개가 통과했다. 공개 0.1.0·0.2.0에서 후보 0.3.0으로 실제 업데이트하고 기존 데이터·사용자 설정 보존, DB 스키마 및 갱신된 설정 해시를 확인했다.

#### `c66dded` — `fix: label autorun token usage as conversation cumulative` (2026-12-28)

- 오토런 실행 기록의 토큰 표시를 대화 누적 사용량으로 명시하고, 이전 턴 사용량과 캐시 입력의 포함 관계를 도움말에 설명했다. JavaScript 문법 검사를 통과했다.

#### `aab9ba9` — `feat: add turn-based autorun activity viewer and incremental logs` (2026-12-28)

- WI 정보와 실행 기록을 통합하고 턴 선택 목록, 메신저형 활동 카드, MCP 설명 문구, 토큰 사용량 종료 공지를 추가했다. Run 이력 및 완료 조건 표시와 개별 Run 이동도 개선했다.
- MCP 응답 오류와 경고를 구분하고, 턴별 로그 저장·기존 로그 분리·커서 기반 증분 조회·중복 조회 방지를 적용했다.
- 오토런 29개와 웹 콘솔 51개 테스트가 통과했다. 과거 턴의 첫 조회 및 추가 기록 없는 증분 조회를 확인했다. 새 워커의 실제 Codex 턴별 파일 기록 검증은 남아 있다.
- 후속 검토 사항은 실시간 갱신 시 원본 로그 펼침 상태 보존과 원본 로그의 임시 터미널 팝업 전환이다.

#### `64e9667` — `feat: refine autorun console and execution settings` (2026-12-26)

- 오토런 목록 카드·생성·상세 화면과 Stitch 목업을 추가했다. Feature별 WI 선택, 큐 순서 변경, 제공자 로고가 있는 모델 선택, 기본값 상속과 모델별 추론 수준을 지원한다.
- 세션 이름과 WI별 추론 수준을 스키마·이전 SQL·워커에 연결하고, 실시간 활동 표시와 PR의 WI 목표를 추가했다. Review Plan 오류 안내와 복구 지침을 구체화했다.
- 오토런 27개, 웹 콘솔 49개, MCP 16개 테스트 및 JavaScript 문법 검사가 통과했다.

#### `763c0e2` — `Merge autorun sessions into master` (2026-12-22)

- 오토런 구현과 설치 제거 기능을 병합하고 두 설계 검증 기록 및 설치기 테스트를 보존했다. 스키마 버전 2와 기존 Feature 편집 기능에 맞춰 테스트 기대값을 갱신했다. Python 테스트 307개와 설치 제거 미리보기 테스트 4개가 통과했다.

#### `c8c3997` — `docs: preserve project guidance and autorun verification` (2026-12-22)

- 수동·자동 작업의 완료 조건 변경 지침과 기존 배포 기록을 보존하고, 오토런 최소 실행 검증 및 작업 시작 흐름 그림을 기록했다.

#### `9ea519f` — `feat: implement autorun sessions and recovery` (2026-12-22)

- 오토런 세션을 웹 콘솔에서 생성·중지·재개·종료하고, WI를 순서대로 자동 실행하도록 구현했다. Draft 구체화, Codex 대화 재개, 중단 복구, 최종 검토와 자동 완료, 세션 PR 게시·재시도를 포함한다.
- 상태 DB 스키마 2 이전과 실행 요청의 배정 확인을 추가했다. 격리 DB에서 실제 Codex CLI의 일반 Run 세 개와 최종 검토 Run 성공을 확인했다.

#### `840031a` — `feat: add interactive harness uninstall command` (2026-12-15)

- 일반·강제·데이터 포함 제거와 변경 없는 미리보기를 설치기 CLI에 추가했다. 사용자 설정과 다른 워크트리의 공유 데이터를 보존하며, 중단된 제거는 진행 단계에 따라 복원하거나 삭제를 재개한다.
- README 추천 문장 : 진행 중이던 프로젝드에서 하네스를 제거할 수 있습니다.

#### `12597a3` — `docs: record autorun session design` (2026-12-15)

- 오토런 세션의 실행 요청, WI(작업 항목)별 Codex 대화, 중단 복구와 최종 검토 흐름을 설계 문서와 아키텍처 그림으로 기록했다. 외부 오케스트레이션 도구 조사도 포함했다.

#### `fb454b2` — `fix: refresh MCP baseline hashes on worktree setup` (2026-12-13)

- 워크트리 설정 명령에서 MCP 서버 실행 경로와 설치 기준 해시를 함께 갱신한다. 설치 후 별도로 수정된 MCP 설정은 보존한다.
- README 추천 문장 : 워크트리 설정 명령인 \`npm run worktree:setup\`를 적용한 후 하네스를 제거하려고 하면 기존의 managed_files의 해시 값과 config.toml 값이 달라 삭제가 거부되는 오류가 있었습니다. 해당 명령 실행 이후 config.toml의 해시값으로 자동 변경하도록 수정하였습니다.

#### `4a28954` — `feat: validate and migrate shared database schemas during updates` (2026-12-10)

- 설치기에서 공유 상태 DB와 장기 기억 DB의 스키마를 비교하고, 필요한 이전을 백업·검증·복구 절차와 함께 수행하도록 했다. 워크트리 순차 업데이트와 실패 시 복구를 검증했다.
- README 추천 문장 : 이제 업데이트 시 워크트리 간 공유 DB의 스키마 불일치 문제로 업데이트가 되지 않는 문제를 해결했습니다.

#### `b28e16c` — `fix: prevent feature picker cards from overlapping` (2026-12-09)

- 상위 Feature 선택 창에서 목록을 스크롤해도 카드가 내용 높이를 유지하도록 수정했다. Chrome 화면 크기 세 가지에서 카드 겹침과 마지막 항목 선택을 검증했다.
- README 추천 문장 : UI 버그 수정 - 웹 콘솔 - Draft WI 생성 - 상위 Feature 등록 창에서 Feature가 많아지면  UI가 깨지는 문제를 해결했습니다.

### 다음 배포 기준

- 현재 `HEAD` 기준 미배포 기능 변경은 `a81ed33`까지 반영한다. 후속 변경 이력 커밋은 이 기록을 갱신한다.

## 0.2.0 (2026-12-07)

### 웹콘솔과 작업 선택

- `w/`의 WI(작업 항목) 선택을 로컬 웹콘솔로 옮겼다. Ready·Backlog·Draft 필터, 검색, 상세 보기와 선택·취소를 제공한다.
- 콘솔에 프로젝트 이름을 표시하고, 선택 창에서 요청한 Codex 세션을 확인할 수 있다. 병렬 워크트리의 선택 결과는 각 요청에 연결된다.
- 전용 터미널 선택기와 설치·업데이트의 `fzf` 요구를 제거했다. `w/`를 사용하려면 로컬 콘솔 서버를 실행하고 브라우저 탭을 열어 둔다.

### Feature와 작업 항목 관리

- 기존 WI의 소속 Feature(여러 WI를 묶는 상위 목표)를 지정·변경·해제하고, Feature 상세에서 연결된 Draft WI를 만들 수 있다.
- Feature 페이지는 Active 필터로 열리며, 연결 목록에서 취소된 WI는 토글로 표시할 수 있다.

### 설치와 업데이트

- 공개 `0.1.0` 설치본에서 직접 업데이트할 수 있다. 설치 기록에 `shared_hashes`(공유 설정의 하네스 관리 영역별 기준 해시)가 없으면 공개 `0.1.0` 원본 기준으로 검사한다. 모든 관리 영역이 일치하면 바로 업데이트하고, 불일치하거나 누락된 항목이 있으면 해당 위치를 표시하고 쓰기 전에 중단한다.
- 공유 설정 다섯 파일의 하네스 관리 부분을 갱신하면서 나머지 사용자 설정을 보존한다. 설치·업데이트 실패에는 원인과 로그 경로가 표시된다.
- `0.2.0` 패키지로 신규 설치와 공개 `0.1.0`에서의 업데이트를 검증했다. 관리 항목 충돌 시 중단, 사용자 스크립트와 작업·기억 DB 레코드 보존, 업데이트 후 Chrome에서 `w/` 선택을 확인했다.

### 문서와 설계

- 한·영 설치 안내와 하네스 동작 문서를 웹콘솔 흐름에 맞춰 갱신했다.
- 공유 DB 스키마 검증과 이전 정책은 후속 설계로 기록했다.

### 커밋별 기록

#### `627e4a5` — `guide for update version and policy` (2026-11-26)

- `docs/release-version-guide.md`에 버전 선택과 게시 기준을 기록했다. 수정 버전은 기존 동작을 유지하는 버그 수정, 기능 버전은 새 기능이나 사용법 변경, `1.0.0`은 핵심 사용법과 업데이트가 안정된 뒤 사용하도록 권고한다.
- 기존 `0.1.0` 설치본의 업데이트를 검증하고 `installer/update-compatibility.json`의 `compatible_from`(업데이트 호환성이 검증된 기존 버전 목록)에 검증된 버전만 추가하도록 정했다.
- 최상위 `docs/` 문서만 추가한 커밋이며 npm 패키지 파일 목록에는 포함되지 않는다.

#### `85fd3de` — `feat: add Feature links to existing WorkItems` (2026-11-26)

- 기존 Draft·backlog·ready WI에서 `feature_id`(WI의 소속 Feature ID)를 연결·변경·해제할 수 있게 했다. API와 상태 저장소에서도 대상과 WI 상태를 검증한다.
- 기존 WI 편집은 Draft 생성과 같은 카드형 Feature 선택 팝업을 사용한다. 새 Draft 선택 목록과 서버 양쪽에서 `cancelled` Feature의 신규 연결을 막는다. 이미 취소 Feature가 연결된 WI는 기존 연결을 유지하거나 해제할 수 있다.
- Feature(여러 WI를 묶는 상위 목표)의 상태 자동 전이와 완료 제한은 설계 문서에 제안으로 기록했으며 이 커밋에서는 구현하지 않았다.
- `lfw/` 코드와 설계 문서 변경이므로 npm 패키지에 포함되는 영역의 변경이다.

#### `b728b68` — `feat: show project directory in Control Center` (2026-11-26)

- Control Center 실행기가 프로젝트 루트 경로를 서버에 전달한다.
- 읽기 전용 `/api/project-context` 응답은 프로젝트 폴더 이름만 제공한다. 전체 경로는 브라우저에 보내지 않는다.
- Control Center 상단과 브라우저 탭 제목에 프로젝트 이름을 표시한다. 경로를 확인할 수 없으면 표시를 생략한다.
- `lfw/` 실행기·서버·API·화면 변경이므로 npm 패키지에 포함되는 영역의 변경이다.

#### `e6a0910` — `Add draft creation from feature panel` (2026-11-27)

- Feature 상세 패널에 `Draft WI 추가` 버튼을 넣었다. 누르면 기존 Draft 생성 창을 열고, 현재 Feature를 `feature_id`(WI의 소속 Feature ID)에 미리 연결한 채 변경할 수 없도록 설정한다.
- Draft 생성이 끝나면 Feature 상세와 연결된 WI 목록을 새로 불러오고 해당 패널을 유지한다. 취소된 Feature에서는 추가 버튼을 비활성화한다.
- `lfw/` Control Center 화면 변경이므로 npm 패키지에 포함되는 영역의 변경이다.

#### `4f2d587` — `fix: hide cancelled work items by default` (2026-11-27)

- Feature 상세의 연결된 WI 목록에서 취소된 WI를 기본으로 숨긴다. 취소된 항목이 있으면 스위치형 “취소된 WI도 보기” 토글로 확인할 수 있고, 표시 개수는 취소 항목을 제외한다.
- 취소 WI 행에 초기 숨김 상태를 적용해 Feature 패널을 처음 열었을 때도 토글 상태와 목록이 일치하도록 수정했다.
- `lfw/` Control Center 화면 변경이므로 npm 패키지에 포함되는 영역의 변경이다.

#### `fe8930b` — `feat: default feature filter to active` (2026-11-27)

- Feature 페이지에 처음 들어오면 Active 상태만 선택되도록 기본 필터를 변경했다. 다른 상태 필터와 All은 처음에는 선택되지 않는다.
- `lfw/` Control Center 화면 변경이므로 npm 패키지에 포함되는 영역의 변경이다.

#### `b844a67` — `feat: update shared installer files with diagnostics` (2026-11-30)

- 새 설치 시 `install.json`의 `shared_hashes`(공유 파일에서 하네스가 관리하는 부분의 설치 기준 해시)를 기록하고, 업데이트 시 공유 파일 다섯 개의 관리 부분만 갱신하도록 했다. 사용자 내용과 주석을 보존하고 충돌·지원하지 않는 변경은 쓰기 전에 중단한다.
- 설치·업데이트 실패 시 영어 원인·확실한 해결책·상세 로그 경로를 터미널에 표시한다. 원본 오류와 실행·복구 기록은 프로젝트 최상위 로그 파일에 남기고 쓸 수 없는 경우 임시 경로로 대체한다.
- 설치 통합 테스트 6개와 오류 진단 테스트 6개가 통과했고 Bun 빌드 및 npm 패키지 포함 파일을 확인했다. 설치기·템플릿·의존성·테스트 변경이므로 npm 패키지에 포함되는 영역의 변경이다.

#### `48daf3e` — `feat: select work items in Control Center` (2026-12-01)

- `w/` 요청의 WI 선택 화면을 Terminal·`fzf`에서 실행 중인 로컬 Control Center 모달로 전환했다. Ready·Backlog·Draft 필터, 검색, 상세 보기, 선택·취소를 제공한다.
- 병렬 워크트리가 공유하는 서버 주소를 기록하고, 요청 등록 시 공유 상태 DB 일치를 확인한다. 선택 결과는 `request_id`(한 번의 선택 요청 ID)로 연결하며 첫 유효 결과만 확정한다.
- 훅·서버 API 테스트와 설계 문서를 추가했다. 설치기의 `fzf` 필수 요구 제거는 웹 선택기 검증을 마친 뒤 별도 작업으로 진행한다.
- `lfw/` 서버·화면·훅 변경이므로 npm 패키지에 포함되는 영역의 변경이다.

#### `15be0fc` — `feat: refine work item selection modal layout` (2026-12-02)

- WI 선택기 모달 크기를 고정하고, 필터와 검색창을 한 행에 배치했다. 선택기를 열 때는 Ready 필터만 활성화한다.
- WI 목록에는 상태 pill, 우선순위, 제목을 한 행에 표시한다. 상세 영역은 상태 pill과 WI ID를 나란히 두고 우선순위·종류를 각각 별도 행에 표시한다.
- 긴 상세 내용의 내부 스크롤, 모바일 표시, 검색·필터 조작을 확인했다. `lfw/` Control Center 화면 변경이므로 npm 패키지에 포함되는 영역의 변경이다.

#### `45f2034` — `feat: show requesting Codex session in work item picker` (2026-12-02)

- WI 선택 모달의 헤더에 요청한 Codex 세션 이름을 강조해 표시한다.
- 요청 시작 훅이 `threads.name`(Codex 세션 이름)을 로컬 DB에서 한 번 조회하고, 기존 선택 요청의 `session_label`(모달 표시용 이름)에 담는다. 조회할 수 없으면 짧은 식별자를 표시한다.
- 훅과 API 테스트 35개를 통과했다. 두 요청의 표시값과 선택·취소 결과가 각 요청에 연결되는지 확인했다.

#### `dba4fab` — `chore: remove fzf work item picker dependency` (2026-12-05)

- `w/` 요청의 전용 터미널 선택기와 설치·업데이트의 `fzf` 필수 명령 검사를 제거했다. 웹 선택 요청의 검증과 만료된 이전 버전 임시 파일 정리는 유지했다.
- 한·영 README와 하네스 문서를 웹 콘솔 선택 흐름으로 갱신하고 관련 테스트를 정리했다.
- `fzf`가 없는 환경에서 패키지를 설치하고 Chrome에서 선택한 작업 항목이 요청 시작 훅에 반환되는지 확인했다. 전체 Python 테스트 269건 중 268건이 통과했고, 상태 저장소 테스트 1건은 변경 전 코드에서도 같은 실패를 재현했다.

#### `cfd48b2` — `chore: prepare LoomForWork 0.2.0 release` (2026-12-06)

- 공개 `0.1.0` 설치본의 공유 설정 기준 해시를 설치기에 추가하고, 기준 일치 시 확인 입력 없이 업데이트하도록 했다. 충돌이 있으면 해당 항목을 표시한다.
- `0.1.0`을 직접 업데이트 허용 목록에 추가하고 npm 패키지 버전을 `0.2.0`으로 올렸다.

#### `433ced3` — `docs: fix LoomForWork title in Korean README` (2026-12-07)

- 한국어 README의 프로젝트 제목을 `LoomForWork`로 바로잡았다.

### 배포 기준

- npm에 게시된 패키지는 `a5c119e`에서 생성했다. 공개 레지스트리의 `latest`가 `0.2.0`을 가리키고 게시된 패키지의 SHA-256 해시가 게시에 사용한 파일과 일치함을 확인했다.

## 0.1.0

- npm registry의 `gitHead`(패키지 소스에 해당하는 Git 커밋 해시)는 `a7e9ec56f5e0c4013b92363b1c3122f97e13816b` (`chore: prepare npm package contents and metadata`, 2026-11-26)다.
- 기준 커밋의 `package.json` 버전도 `0.1.0`이다. 이 저장소에는 버전 태그가 없어 npm registry의 `gitHead`를 기준으로 삼았다.
- 확인 출처: [npm registry의 0.1.0 메타데이터](https://registry.npmjs.org/loomforwork/0.1.0)
