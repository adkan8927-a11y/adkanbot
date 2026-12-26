# System Architecture

본 문서는 프로젝트의 전체 기술 스택, 폴더 구조, 핵심 모듈의 역할 및 데이터 흐름을 정의합니다. 
앞으로 중요한 구조 변경이 생길 경우, **반드시 본 문서(`architecture.md`)를 함께 최신화**해야 합니다.

## 1. 기술 스택 (Tech Stack)
- **언어 및 프레임워크**: Python 3.9+
- **보안 및 환경 변수**: `python-dotenv` (`.env` 파일 기반 API 키 및 보안 자격증명 관리)
- **주요 라이브러리**: 
  - `pandas` (데이터베이스 CSV 조작 및 전처리)
  - `BeautifulSoup`, `requests`, `selenium` (웹 크롤링 및 API 통신)
  - `pdfplumber` (PDF 정적 데이터 파싱)
  - `sentence-transformers` (VIP 모멘텀 임베딩 기반 의미적 중복 제거)
- **프론트엔드**: Vanilla HTML, CSS, JavaScript (정적 웹호스팅 최적화)
- **자동화 인프라**: GitHub Actions, Mac `launchd`, `cron-job.org`

## 2. 폴더 구조 (Directory Structure)
```
/ (Project Root)
├── .env                         # 🔒 API 키 및 자격증명 (Git 추적 제외)
├── docs/                        # 시스템 아키텍처 등 주요 문서
│   └── architecture.md          # 👈 현재 문서
├── AGENTS.md                    # 전체 에이전트 목록 및 역할 (참조 필수)
├── index.html                   # 🎯 메인 대시보드 (뉴스 리포트 + 주간 캘린더 + 베타테스트 패널)
├── generate_index.py            # 메인 대시보드(index.html) 생성기
├── reports/                     # 에이전트가 요약한 데일리 뉴스 리포트 HTML (장전/장중/장후/주말)
├── news_config.json             # 25섹터 v5.1 키워드·쿼리·5계층 언론사 티어·국내/외신 RSS·임계치 중앙 설정
├── news_sources.py              # 네이버 API(originallink) + 국내 RSS 20피드 + 외신 1~3계층 27피드 + DART 공시
├── news_ranker.py               # 25섹터 라우팅 + Title 보정 + P3+ 5계층 랭킹 + 1차 임베딩 디듀프(0.60/0.64)
├── today_issue_curator.py       # Gemini 3.5 Flash-Lite 1회(문맥 중복/잡음/기반영/TODAY ISSUE 5줄) + 안전장치 4줄
├── news_pipeline.py             # 통합 데일리 뉴스 실행 엔진 (analytics 일괄 저장 · 텔레그램 알림)
├── 데일리뉴스*.py                # news_pipeline.py를 호출하는 얇은 래퍼 4종 (장전/장중/장후/주말)
└── schedule check/              # 글로벌 투자 일정 및 VIP 모멘텀 스케줄러 시스템
    ├── master_schedule_db.csv   # 전체 일정이 누적되는 마스터 데이터베이스
    ├── vip_momentum_alerts.csv  # VIP 돌발 핫 모멘텀 데이터베이스
    ├── broker_upgrades.csv      # 🚀 당일 목표가 상향 증권사 리포트 및 PDF 링크 DB
    ├── schedule.html            # 🎯 투자 일정 전용 대시보드
    ├── schedule_orchestrator.py # 모든 일정 에이전트를 조율하는 중앙 컨트롤러
    └── agents/                  # 데이터 소스별 개별 크롤러/파서 (DART, FRED, KSD 등)
```

## 3. 주요 모듈 역할 (Key Modules)
- **`schedule_orchestrator.py`**:
  - `agents/` 내부에 있는 모든 단위 에이전트를 순차적으로 호출하여 일정을 수집합니다.
  - 수집된 일정을 병합하고, 과거 데이터를 지우며, `SentenceTransformer`를 활용해 중복된 VIP 모멘텀 이슈를 필터링합니다.
  - 대시보드 렌더링 시 **권리락(`[종목명] 유상/무상증자 권리락`) 및 보호예수(`[종목명] 의무보유 해제`) 텍스트를 깔끔하게 자동 정제**합니다.
  - 베타테스트 패널 및 6분할 그리드가 적용된 투자 일정 대시보드 `schedule.html`을 렌더링하고 배포합니다.
- **`run_sector_report_pipeline.py` & `cron_weekly_briefing.sh`**:
  - 매주 일요일 정기적으로 실행되며, KRX 전 종목 시세 데이터를 Parquet 형태로 캐싱하여 대규모 데이터를 빠르게 로드합니다.
  - Gemini 2.5 Flash를 활용해 5대 주도 섹터의 트렌드, 외인/기관 수급, 주요 테마 및 관련주를 심층 분석하여 `_위클리브리핑.md` 리포트를 발행합니다.
- **`generate_index.py`**:
  - 데일리 뉴스 파이프라인에서 생성된 `reports/` 리포트들과 `master_schedule_db.csv`의 단기 일정을 읽어옵니다.
  - 대시보드 메인 배너 상단에 `📖 사용법 가이드(guide.html)` 바로가기 링크를 제공하여 첫 방문자도 손쉽게 정보에 접근할 수 있게 지원합니다.
  - 메인 레이아웃을 `티커배너` ➔ `🌟 핵심주도이벤트` ➔ `⚡ 실시간최신통합포털(탭전환: 📅 주간캘린더 default / 📈 추천매매종목 / 🔥 기관리포트)` ➔ `📂 뉴스아카이브` 순서로 직관적으로 조립합니다.
  - `broker_upgrades.csv`를 조회하여 당일 목표가 상승률 상위 리포트들을 제목 미등록 제외 및 동일 종목 중복 제거 후 **`종목명 | 증권사 | 상승률(%)` 3개 컬럼 표** 형태로 깔끔하게 렌더링합니다.
  - `실전플랜 1` 스크리닝 배너를 생성할 때, 하드코딩된 JSON을 읽는 대신 **가장 최신의 `_스크리닝.md` 리포트를 직접 실시간으로 파싱**하여 종목 추천 목록을 동적으로 구성합니다.
  - `위클리브리핑` 필터 클릭 시 자바스크립트를 이용해 현재 월과 주차(예: 8월 2주차)를 자동 연산하여 직관적인 뱃지 형태로 렌더링합니다.
  - 동일한 이벤트 텍스트 정제 룰을 적용하여 메인 포털 화면인 `index.html`을 생성합니다.
- **`agents/*`**:
  - 각각의 외부 소스(DART 공시, FRED 매크로 API, 정부 부처 RSS, 예탁결제원 PDF 등)에 맞게 특화된 파싱 로직을 담당합니다. 자세한 목록은 `AGENTS.md`를 참고하세요.

## 4. 데이터 흐름 및 NLP 정제 알고리즘 (Data Flow & NLP Processing)
1. **[Trigger]**: 크론잡(Cron-job.org / Launchd)이 지정된 시간(예: 05:30, 11:30, 17:30, 23:30)에 백그라운드에서 스크립트를 실행합니다.
2. **[Security Authentication]**: `python-dotenv`가 `.env`에서 보안키를 로드하여 안전하게 외부 API(DART, Gemini, Telegram 등)와 통신합니다.
3. **[통합 데일리 뉴스 파이프라인 (`news_pipeline.py` · 25섹터 `v5.1` · `P3+` 5계층)]**:
   - **1단계 (멀티 소스 수집 — `news_sources.py`)**: 네이버 검색 API(`originallink` 보존 · `178` 전용 쿼리) + 국내 검증 RSS 14개 매체(20피드) + 해외 외신 1~3계층(27피드, 영문 프리필터 60건 `gemini-3.5-flash-lite` 1회 번역, `Investing KR` 무번역) + 당일 OpenDART 핵심 공시(`M&A / 주요 공시` 직통).
   - **2단계 (25섹터 라우팅·`P3+` 랭킹·1차 디듀프 — `news_ranker.py`)**: `부동산`→`건설 / 인프라` 통합 25섹터 `ko-sroberta` 라우팅(국내 `0.55` / 외신 `0.52` / 2차 Title-Only `0.48`) + `Title` 중심 보정 + `P3+` 5계층(`T1/S전문지/T2/T3/T4`) + 콘텐츠 하드컷 + 포화(`T1+T2+S >= 2`) 무촉매 `T4` 컷 + 기획 시리즈 섹터당 1건 + 1차 2단계 디듀프(동일 섹터 `0.60`/본문 보조 `0.54+0.68`, 전역 `0.64`).
   - **3단계 (2차 문맥 중복 제거 · 기반영 판별 · `TODAY ISSUE 5줄` — `today_issue_curator.py`)**: 직전 리포트(`reports/`+`YYYY-MM/` 폴백, 최대 95건) 대조 + `gemini-3.5-flash-lite` 단일 1회 호출(`dedup_groups`, `noise_drops`, `🔁 ［기반영］`, `TODAY ISSUE 5줄`) + 파이썬 안전장치 4줄(기업명/금액 불일치 거부 · 최고 티어 자동 승격 · 단독 거시지표/타 섹터 보호 · `기반영` URL/코사인 유사도 실측 검증).
4. **[Financial Amount & Tier Priority Deduplication]**:
   - 동일 섹터 중복 검사 시, 동급 이상 언론사 티어이면서 구체적인 투자/수주 금액 수치(예: `29조원`, `1367억`, `198억달러`)가 명시된 고가치 기사를 우선 채택하고 단순 중복 기사는 자동 소거합니다.
5. **[Storage & Rendering]**:
   - 원본 일정 데이터는 `master_schedule_db.csv` 와 `vip_momentum_alerts.csv` 에 유지합니다.
   - 렌더링 직전 `[권리락] [종목명] ...` 형태를 `[종목명] 유상/무상증자 권리락` 형태로 일관되게 정제합니다.
   - `generate_index.py`를 호출하여 `schedule.html` 및 메인 포털 화면 `index.html`을 각각 렌더링합니다.
6. **[Deploy]**: 변경된 파일(CSV, HTML, MD)을 `git commit & push` 하여 GitHub Pages 라이브 서버에 실시간 배포합니다.

## 5. 🔑 GitHub Secrets & API 키 동기화 체크리스트 (GitHub Secrets Checklist)

깃허브 액션(GitHub Actions) 자동 실행 시 `Process completed with exit code 1` 등의 오류를 방지하기 위해 **GitHub Repository Secrets**가 최신 상태로 관리되어야 합니다.

### 필수 등록 Secrets 목록 (`Settings -> Secrets and variables -> Actions`)
| Secret 이름 | 용도 및 설명 | 필수 여부 |
| :--- | :--- | :---: |
| `GEMINI_API_KEY` | 구글 Gemini AI 리포트 섹터별 3줄 요약 및 영문 기사 한국어 번역 | **필수** |
| `NAVER_CLIENT_ID` | 네이버 뉴스 검색 API 클라이언트 ID | **필수** |
| `NAVER_CLIENT_SECRET` | 네이버 뉴스 검색 API 클라이언트 Secret | **필수** |
| `DART_API_KEY` | 금융감독원 DART 전자공시 OpenAPI 인증키 | **필수** |
| `TELEGRAM_BOT_TOKEN` | 리포트 생성 완료 텔레그램 알림 봇 토큰 | 선택 |
| `TELEGRAM_CHAT_ID` | 텔레그램 알림 수신 채널 / 채팅방 ID | 선택 |
| `TELEGRAM_GROUP_ID` | 텔레그램 추가 그룹방/채널 ID (하드코딩 제거 대응) | 선택 |

### 🚨 트러블슈팅 및 장애 예방 규칙
1. **API 키 재발급 시 동기화 의무**: API 키(Gemini, Naver, Telegram 등)나 깃허브 PAT 토큰을 새로 발급받았을 경우, **로컬 `.env` 파일과 GitHub Secrets 양쪽 모두에 즉시 동기화 반영**해야 합니다. (Secrets 미업데이트 시 API 예외로 깃허브 액션 종료됨)
2. **Node.js Deprecation 경고 해석**: 깃허브 액션 로그의 `Node.js 20 is deprecated...` 문구는 Runner 런타임 버전 변경 안내 경고(Warning)이며, 빌드 실패(Exit Code 1)의 직접 원인이 아닙니다. Exit Code 1 발생 시 Secrets 키의 유효성을 최우선 점검해야 합니다.

---

## 6. 📝 시스템 변경 이력 (Architecture Changelog)

### [2026-12-19] 저장소 단일화 1차 정리 & `adkan연구3` Phase 2·3 연동 정렬
- **`adkan연구2` 루트 레거시 정리 (커밋 `ac0afd2b`)**: 어디서도 import되지 않던 8월 구버전 `연구3` 복제본 8개 파일 삭제. `run_sector_report_pipeline.py` 의존성(`collector.py`, `screener.py`, `config.py`)은 유지.
- **`adkan연구3` 독립 Git 저장소 도입 (`daa6733`, `887205e`)**: `.env`, `state/`, `logs/`, `data_cache/` 등을 `.gitignore`로 제외하고 Phase 2(모듈화·Rate Limiter·비동기 손절·부분체결 동기화·`15:18` 크론 확장) 및 Phase 3(OHLCV `universe`/`session` 캐시 분리·`count=520`·단일 `targets.json` TOP3 스키마·`master_schedule_db.csv` 직접 조회·뉴스 매칭 교정) 기준선 구축.
- **남은 보안/용량 후속 항목**: `adkan연구2/.git/config` 내 GitHub PAT Keychain 이전, `TELEGRAM_GROUP_ID` `.env`/GitHub Secrets 분리, `charts/`(`665M`, `.git` `1.0G`) 보존/압축 정책 결정.

### [2026-12-19] Wave 1·2 CSV 정합성, 수집기 보강, 대시보드 보안 & CI 단일화
- **CSV 정합성 회복**: `master_schedule_db.csv`(`3,038` ➔ `3,007`행) 및 `vip_momentum_alerts.csv`(`690` ➔ `689`행) 충돌 마커 및 비정상 날짜 제거, `adkan연구3` `check_archive_schedule_risk()`의 `date` 소문자/BOM 정규화 연동 완료.
- **섹터 분류 & 위클리 연동**: `sector_classifier.py`의 최장 키워드 매칭 전환 및 전력기기 3종 오분류 해소; `adkan연구3/news_momentum_parser.py`가 직전 `*_위클리브리핑.md` 섹터 헤더와 연동(`+0.5점`).
- **수집 에이전트 & 대시보드·CI**: `dart_agent.py` 8종 공시 누락 복구, `dapa_agent.py` 키 이중 인코딩 방지, `broker_report_agent.py` 정규화·`±1일` 매칭, `keyword_manager.py` 후보 저장 및 섹터별 30일 가지치기, `rss_global`/`rss_policy` 기준일 주입, `schedule_orchestrator.py` HTML 태그 정리, `generate_index.py` `mtime` 증분 빌드·VIP 3건 보장·티커 XSS 방지(`esc()`), `git_sync_helper.py --prefer-theirs-data` 및 `daily_news.yml` 동기화 로직 통합, `requirements.txt` 의존성 보완.
- **Wave 4 보류**: `데일리뉴스(장전|장중|장후|주말).py` 4종 개편, `charts/`(`665M`) 보존·압축 정책, PAT/텔레그램 보안 키 이전·교체, `adkan연구3` 원격 저장소 연결.

### [2026-12-19] `reports/` 월별 자동 아카이브 구조 전환 (옵션 A)
- **`reports/` 디렉토리 정책**: 루트에는 **당월(`YYYY-MM`) 리포트**와 활성 파일(`broker_upgrades.csv`, `latest_screening_snapshot.json`, `charts -> ../charts`)만 유지하고, 과거 월 리포트(`.md`, `.html`, `*_targets.json`)는 `reports/YYYY-MM/`에, 과거 백테스트 CSV는 `reports/archive/`에 보관(`archive_monthly_reports.py`).
- **경로·정본 무결성**: `generate_index.py`가 빌드 시작 시 전월 파일을 자동 아카이브하며, 중복 `.md`는 큰 정본 우선 보존, 하위 HTML의 `../../index.html`·`../../charts/`·월 경계 `../YYYY-MM/` 링크를 멱등 보정, `(date, type)` 중복을 제거(`1,154개 → 135개`, `reportsData` 537건·중복 0건).
- **교차 저장소 호환**: `keyword_manager.py`, `restore_deleted_reports.py`, `adkan연구3`(`news_momentum_parser.py`, `trade_agent.py`, `run_feedback_pipeline.py`) 모두 `reports/` 및 `reports/YYYY-MM/` 폴백 탐색을 지원.

### [2026-12-25] Wave 4 × `Signal Report` 통합 뉴스 파이프라인 전환 (`v5.1` 25섹터 · `P3+` 5계층 · `gemini-3.5-flash-lite`)
- **모듈 단일화**: 4종 복붙 스크립트(`3,959줄`)를 `news_config.json` + `news_sources.py` + `news_ranker.py` + `today_issue_curator.py` + `news_pipeline.py`로 통합하고 기존 `데일리뉴스(장전|장중|장후|주말).py`는 얇은 래퍼로 전환.
- **소스·품질 고도화**: 네이버 API(`originallink` 보존) + 국내 검증 RSS 20피드 + 해외 외신 1~3계층 27피드 + OpenDART 당일 핵심 공시 병합(슬롯 캡 `장전` 3건 / `장중·장후·주말` 4건), 25섹터(`부동산`→`건설 / 인프라` 통합), `P3+` 5계층 티어, 1차 임베딩(`0.60`/`0.64`) + 2차 `gemini-3.5-flash-lite` 1회(`dedup_groups`, `noise_drops`, `🔁 ［기반영］`, `TODAY ISSUE 5줄`) + 파이썬 안전장치 4줄 적용.
- **CI · 정합성**: `daily_news.yml` `concurrency` 및 `DART_API_KEY`/`TELEGRAM_GROUP_ID` 주입, `git_sync_helper.py` `AUTO_GENERATED_FILES`에 `keyword_analytics.csv` 추가(오염 1,367행 정제 완료), 월요일 새벽 `04:50 장전`(`일 17:00~월 04:30`) 지원. *(보안 키 교체 · `charts/` 용량 정리 · Phase E `장전긴급` 3슬롯 전환은 추후 별도 트랙)*

### [2026-12-26] P0 운영 안정화 (무한 아카이브 루프 차단 · 모드별 요약 · 필터 정교화)
- **`schedule_orchestrator.py` 당월 선별 동기화**: `adkan연구3/reports/`의 과거 8월 파일 47건이 매 6시간마다 `adkan연구2/reports/`로 복사→재아카이브되던 Git 비대화 루프를 원천 차단.
- **뉴스 품질 미세 보강**: 모드별(`장전`/`장중`/`장후`/`주말`) 상단 5줄 헤더·큐레이션 기준 분리, `[시론]`/`[논설실]`/`[논현광장]` 하드컷 추가, PRNewswire/BusinessWire 홍보성·비영문 노이즈 차단.

