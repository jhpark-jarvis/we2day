# WE2DAY

**약속을 잡고, 데이트 코스를 짜고, 함께한 날을 기록하는 두 사람의 달력입니다.**

WE2DAY는 직접 설치해 쓰는 커플용 웹앱입니다. 각자 계정으로 로그인해 하나의 달력을 공유합니다. PC에서 코스에 넣어 둔 네이버 지도 링크를 약속 당일 휴대폰으로 열고, 나중에 달력에서 그날을 눌러 다녀온 곳과 사진을 다시 볼 수 있습니다.

[화면 미리보기](#screens) · [빠른 시작](#quickstart) · [사용법](#usage) · [위투 AI](#we2-ai) · [시스템 구성](#architecture) · [개발과 검증](#development)

<a id="screens"></a>

## 화면 미리보기

<p align="center">
  <a href="assets/screenshots/calendar-mobile.png"><img src="assets/screenshots/calendar-mobile.png" width="31%" alt="공동 약속과 개인 일정을 함께 보는 월간 달력"></a>
  <a href="assets/screenshots/day-course-mobile.png"><img src="assets/screenshots/day-course-mobile.png" width="31%" alt="브런치부터 산책과 카페까지 시간순으로 정리한 데이트 코스"></a>
  <a href="assets/screenshots/memories-mobile.png"><img src="assets/screenshots/memories-mobile.png" width="31%" alt="사진과 짧은 메모를 함께 보는 날짜별 앨범"></a>
</p>

왼쪽부터 **일정**, **데이트 코스**, **기록**입니다. 이미지를 누르면 크게 볼 수 있습니다. 가상 계정 두 개와 생성한 예시 사진을 사용했습니다.

<details>
<summary>PC에서 일정과 플랜 확정 화면 보기</summary>

![PC에서 월간 달력 옆에 선택한 날짜의 일정을 표시하는 화면](assets/screenshots/calendar-desktop.png)

![달력에 반영하기 전 활동별 시간과 장소를 검토하는 화면](assets/screenshots/plan-desktop.png)

</details>

<a id="quickstart"></a>

## 빠른 시작

### 로그인 없이 둘러보기

Git과 Docker Compose가 설치된 환경에서 Linux 컨테이너를 실행합니다. 미리보기에는 Supabase 계정이나 외부 API 키가 필요 없습니다.

```sh
git clone https://github.com/jhpark-jarvis/we2day.git
cd we2day
docker compose up --build --detach
```

[미리보기](http://127.0.0.1:3000/preview)를 열면 **10월 24일**의 약속 두 개가 보입니다. 달력에서 **10월 10일 → 가을 산책**을 눌러 예시 사진도 확인해 보세요. 미리보기에서는 일정을 저장하지 않습니다.

- 서버가 시작됐는지 확인하려면 `docker compose ps`와 [API 상태 확인](http://127.0.0.1:8000/health/live)을 이용하세요.
- 둘러보기를 마치면 저장소 루트에서 `docker compose down`을 실행합니다.

### 두 계정으로 사용하기

실제 기록을 저장하려면 직접 운영할 Supabase 프로젝트가 필요합니다. [설치 가이드](guides/setup.md)에 계정 생성과 SQL 적용 순서가 있습니다.

1. [웹 환경 예제](apps/web/.env.example)와 [API 환경 예제](apps/api/.env.example)를 각각 같은 폴더의 `.env`로 복사합니다. 두 파일에 같은 프로젝트의 URL과 publishable key를 설정합니다.
2. Supabase SQL Editor에서 [마이그레이션 폴더](supabase/migrations/)의 SQL 파일을 파일명 순서대로 실행합니다. 기존 설치에서는 적용하지 않은 파일만 실행합니다.
3. [아이디로 로그인할 계정 두 개](guides/setup.md#password-accounts)를 만들거나 Google·Kakao 로그인을 설정합니다.
4. `docker compose up --build --detach`를 다시 실행하고 [앱 홈](http://127.0.0.1:3000/)을 엽니다. 한 사람이 공간을 만들고 초대 코드를 발급하면 상대방이 자기 계정에서 수락합니다.

로컬 주소는 실행한 PC에서만 열립니다. 두 휴대폰에서 사용하려면 [HTTPS 배포 가이드](guides/deployment.md)를 따라 서버에 배포하세요. iPhone은 Safari의 **공유 → 홈 화면에 추가**, Android는 지원 브라우저의 **앱 설치** 메뉴를 이용합니다. 푸시 알림은 받을 기기마다 따로 켭니다.

<a id="usage"></a>

## 둘이 사용하는 방법

### 약속 전에는 가고 싶은 곳부터 모으기

**함께 → 위시**에 가고 싶은 장소와 메모를 남겨 두세요. 장소를 직접 입력하거나 네이버 지도에서 검색하고, 공유 링크도 붙여 넣을 수 있습니다. 자주 만나는 장소는 **설정 → 자주 가는 곳**에 별칭으로 저장하면 두 사람 모두 약속이나 코스에 다시 쓸 수 있습니다.

준비물은 **목록**에서 같이 체크하고, 함께 이루고 싶은 **목표**를 정하세요. **질문**에 각자 답을 남기거나, 저녁 메뉴를 고르기 어려울 때 **룰렛**을 돌릴 수도 있습니다.

### 일정은 언제 달력에 올라가나요?

**일정**에서 날짜를 고른 뒤 **＋**를 누릅니다. 시간만 정했다면 공동 약속을 등록하세요. 여러 곳을 방문한다면 **코스 등록**에서 활동을 순서대로 추가합니다. 예산과 활동 비용은 생략해도 됩니다.

| 종류 | 달력에 표시되는 시점 | 수정 권한 |
| --- | --- | --- |
| 공동 약속 | 저장 즉시 | 두 사람 |
| 개인 일정 | 저장 즉시, 작성자 이름과 함께 표시 | 작성자만 수정·삭제 |
| 데이트 플랜 | 확정 후 첫 활동의 시간·장소로 약속 하나 표시 | 두 사람 |

**개인 일정도 상대방에게 보입니다.** 달력에서 연한 배경은 공동 약속, 날짜 아래 점은 개인 일정, 체크는 만난 날입니다. 오늘은 테두리로, 선택한 날짜는 채운 원으로 표시합니다.

저장한 초안은 **일정 → ⋯ → 플랜**에서 다시 열 수 있습니다. 이미 확정한 코스를 수정하면 변경안을 다시 확정할 때까지 달력에는 기존 코스가 보입니다.

### 만나는 날에는 코스와 지도를 한곳에서

1. 달력에서 날짜를 고른 뒤 **데이트 코스** 아이콘을 누릅니다. 같은 날 코스가 여러 개라면 원하는 코스를 선택합니다.
2. 활동별 **네이버 지도**를 누르면 저장한 공유 링크가 열립니다. 링크가 없으면 저장한 장소 정보로 검색합니다.
3. 방문한 곳은 **방문 완료**, 들르지 않은 곳은 **건너뜀**으로 표시합니다.

**만난 날**을 새로 체크해 저장하면 그날의 확정 코스 활동이 모두 방문 완료로 바뀝니다. 체크를 해제해도 방문 상태는 유지됩니다. 건너뛴 곳은 활동별로 다시 바꿀 수 있습니다.

### 지난 데이트 다시 보기

- **기록**에서 사진을 한 번에 최대 20장까지 올리고, 날짜별로 가로로 넘겨 봅니다. **기록 → 검색**에서는 사진, 약속, 플랜, 위시, 회고와 월간 추억을 찾을 수 있습니다.
- **회고**는 각자 작성합니다. 직접 공유한 내용만 상대방에게 보이며, 공유를 취소할 수 있습니다.
- **설정 → 기록 내보내기**에서 기간과 종류를 골라 JSON으로 내려받습니다. 사진 파일은 앨범에서 선택해 ZIP으로 받습니다.

> **사진 원본은 따로 보관하세요.** 기기에서 사진을 압축한 뒤 업로드합니다. 앱에서 내려받는 파일도 저장된 압축본입니다. 삭제한 사진은 **설정 → 사진 휴지통**에서 복원할 수 있습니다.

<a id="we2-ai"></a>

## 위투 AI와 코스 짜기

**일정** 상단의 로봇 아이콘을 누르면 위투 AI가 열립니다. 날짜와 조건을 단계별로 입력하거나 바로 대화를 시작하세요.

| 이렇게 말해 보세요 | 확인할 내용 |
| --- | --- |
| “이번 주 토요일에 데이트 코스 같이 짜보자.” | 지역이 정해지지 않았다면 어디에서 만날지 묻습니다. |
| “부산 서면에서 밥 먹고 카페 가고 싶어.” | 식사할 곳과 카페를 나눠 검색합니다. 장소 카드에서 지도를 열고 원하는 곳을 고릅니다. |
| “선택한 이 장소로만 코스 초안 만들어줘.” | 고른 장소로 초안을 만듭니다. |
| “첫 번째 활동 시작 시간만 오후 5시로 바꿔줘.” | 나머지 조건을 유지한 채 첫 활동의 시간을 수정합니다. |

대화는 작성자만 다시 열 수 있습니다. **초안 저장**을 누르면 두 사람이 플랜을 함께 편집할 수 있습니다. 달력에 반영하려면 플랜에서 **확정 내용 확인 → 이 내용으로 확정하기**를 누르세요.

장소 검색 결과만으로 메뉴, 주차, 영업 여부나 실제 이동 시간을 보장할 수 없습니다. **확인 필요** 표시가 있는 후보는 지도에서 세부 정보를 확인한 뒤 선택하세요.

<details>
<summary>위투 AI와 외부 ChatGPT 연결의 차이</summary>

- [위투 AI](guides/ai-roadmap.md)는 앱 안에서 코스를 제안합니다. API 서버가 Cloudflare Workers AI로 대화를 처리하고, 장소와 날씨를 조회합니다. 공동 약속과 저장 플랜의 조회 결과는 서버가 직접 요약합니다.
- [외부 에이전트 연결](guides/agent-api.md)은 **설정 → 에이전트 연결**에서 별도로 허용합니다. 기본 권한은 공동 일정·코스 조회와 새 초안 작성입니다. 관리 권한을 추가하면 수정·확정 등도 가능해집니다. 개인 일정, 사진, 계정 정보는 이 API로 조회할 수 없습니다.

</details>

<a id="architecture"></a>

## 시스템 구성

<details>
<summary>웹, API, 데이터베이스와 외부 서비스 연결 구조 보기</summary>

![브라우저, Next.js, FastAPI, Supabase와 선택적으로 연결하는 외부 서비스](assets/diagrams/system-architecture-ai.png)

</details>

| 구성 | 역할 |
| --- | --- |
| [웹](apps/web/) · Next.js, React, TypeScript | 모바일·PC 화면, 로그인 세션, 사진 압축, 홈 화면 설치와 푸시 알림 |
| [API](apps/api/) · FastAPI, Python | 사용자 권한과 입력 검증, 코스 처리, 사진 저장, 외부 서비스 호출 |
| [데이터베이스](supabase/migrations/) · Supabase | Auth로 계정 관리, PostgreSQL의 행 수준 보안(RLS)으로 접근 제한, 비공개 Storage에 사진 저장 |

웹과 API를 같은 서버에 배포하고 데이터는 본인의 Supabase 프로젝트에 저장할 수 있습니다. **NAVER 지역 검색**을 연결하면 앱 안에서 장소를 검색할 수 있습니다. 장소 직접 입력과 저장한 네이버 지도 링크 열기에는 검색 키가 필요 없습니다. 위투 AI, 외부 에이전트, 자동 알림은 각각 별도로 설정합니다.

[아키텍처와 데이터 흐름](guides/architecture.md) · [서버 배포](guides/deployment.md) · [백업](guides/deployment.md#backup-bundles) · [장애 복구](guides/recovery.md)

<a id="development"></a>

## 개발과 검증

로컬 개발에는 Node.js 24.15 이상 24.x, npm 11, Python 3.13, uv를 사용합니다. 저장소 루트에서 의존성을 설치합니다.

```sh
npm ci
uv sync --project apps/api --locked
```

웹과 API를 서로 다른 터미널에서 실행합니다.

| 작업 | 명령 |
| --- | --- |
| 웹 개발 서버 | `npm run dev` |
| API 개발 서버 | `npm run dev:api` |
| 타입과 코드 스타일 검사 | `npm run typecheck`, `npm run lint`, `npm run lint:api` |
| API 테스트 | `npm run test:api` |
| 데이터베이스 권한 검사 | `npm run test:database` |
| 두 계정의 브라우저 사용 흐름 검사 | `npm run test:journey` |
| 이 문서의 예시 화면 다시 촬영 | `npm run screenshots` |

DB 검사는 Docker가 필요합니다. 브라우저 검사와 화면 촬영에는 Playwright 브라우저도 필요합니다. [검사별 준비 사항](guides/setup.md#checks)을 확인하세요.

환경 파일에는 본인 프로젝트의 값을 사용하고, 비밀 키와 실제 사용자 자료는 저장소에 올리지 마세요.

---

기본 테마는 **웜 클린**입니다. [화이트 테마](assets/screenshots/white-mobile.png)와 네 가지 캐릭터 테마도 선택할 수 있습니다. 캐릭터 테마는 [MINI HIGHLIGHT](https://highlightshop.co.kr/product/detail.html?product_no=396) 그림을 바탕으로 만든 비공식 팬 테마입니다.
