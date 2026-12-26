# 스케줄 에이전트 가이드 (AGENTS.md)

> [!IMPORTANT]
> 본 프로젝트의 전체 시스템 아키텍처, 폴더 구조 및 데이터 흐름은 **반드시 [`docs/architecture.md`](file:///Users/adkan/adkan연구2/docs/architecture.md) 를 참고**해 주시기 바랍니다. 시스템 구조 변경 시 본 문서와 아키텍처 문서를 함께 업데이트해야 합니다.

이 문서는 `schedule check/agents/` 디렉토리에 존재하는 개별 데이터 수집 에이전트(크롤러/파서)들의 목록과 역할을 정의합니다. 모든 에이전트는 `schedule_orchestrator.py`에 의해 호출됩니다.

## 🤖 에이전트 목록 및 역할

### 1. 공시 및 실적 에이전트
- **`dart_agent.py`**: DART(금융감독원 전자공시시스템)에서 당일 접수된 기업들의 핵심 공시(유상증자, 무상증자, 합병, 분할 등)를 크롤링하여 주요 이벤트로 등록합니다.
- **`earnings_agent.py`**: 국내 기업들의 잠정 실적 발표 및 기업설명회(IR) 개최 일정을 추출합니다.
- **`cb_agent.py` (CB 백필링 에이전트)**: 1년 전에 발행된 전환사채(CB)/신주인수권부사채(BW) 공시를 역추적하여, 보호예수가 풀리는 당일의 잠재 매도 리스크(Overhang) 일정을 생성합니다.
- **`broker_report_agent.py`**: 와이즈리포트 목표가 상향 데이터와 네이버 금융 리서치 PDF 링크를 교차 수집하여 `broker_upgrades.csv`에 기록, 메인 대시보드와 자동매매(가산점)에 연동합니다.

### 2. 거시 경제 및 글로벌 에이전트
- **`fred_macro_agent.py`**: 미국 세인트루이스 연방준비은행(FRED) API 등을 활용하여 금리 발표(FOMC) 및 주요 거시 경제 지표 발표 일정을 수집합니다.
- **`rss_global_agent.py`**: PR Newswire 및 Google Alerts RSS를 파싱하여 글로벌 테크/바이오 기업들의 주요 학회 및 컨퍼런스 일정을 수집합니다.

### 3. 정부 정책 및 수주 에이전트
- **`rss_policy_agent.py`**: 과기부, 식약처, 산업부 등 국내 주요 정부 부처의 공식 보도자료 RSS를 모니터링하여 정책 발표 일정을 추출합니다.
- **`customs_agent.py`**: 관세청 수출입 동향 발표일(매월 1일, 11일, 21일 등)을 자동 산출하여 일정에 추가합니다.
- **`dapa_agent.py`**: 방위사업청 등의 수주 계약 정보를 모니터링하여 방산 섹터 일정을 수집합니다.
- **`assembly_agent.py`**: 국회 사무처 관련 법안 발의 및 본회의 일정을 크롤링합니다.

### 4. 증시 일정 및 보호예수 에이전트
- **`stock_market_agent.py`**: 공모청약, 신규상장, 선물/옵션 만기일(파생만기) 등 국내 주식 시장 자체의 캘린더 이벤트를 수집합니다.
- **`pdf_lockup_agent.py`**: 한국예탁결제원(KSD)에서 매월 말 배포하는 '의무보유등록 해제' 안내 보도자료(PDF)를 파싱하여, 다음 달 보호예수 해제 일정을 100%의 정확도로 추출합니다.


### 5. VIP 돌발 모멘텀 에이전트
- **`vip_momentum_agent.py`**: 구체적인 날짜가 지정된 강력한 호재성 테마/섹터 재료(VIP 모멘텀)를 웹에서 스크래핑하여 `vip_momentum_alerts.csv`에 독립적으로 기록합니다.

### 6. 유틸리티 및 키워드 최신화 에이전트
- **`static_calendar.py`**: 변하지 않는 고정된 정적 이벤트나 공휴일 데이터를 병합할 때 사용됩니다.
- **`keyword_manager.py` (동적 키워드 최신화 엔진)**: 뉴스 매칭 히트 트래킹(`keyword_analytics.csv`), 30일 무반응 키워드 가지치기(`--prune`), 당일 주도주/상한가 이슈 기반 로컬 Ollama LLM(`gemma4:e4b`) 신규 주도재료 추출(`--discover`), 안전 백업 동기화(`--sync`)를 총괄합니다.

### 7. 🧪 로컬 신규 수집 후보 에이전트 (베타 파이프라인)
- **`test_bio.py` (A-1)**: FDA 공식 보도자료 RSS 및 식약처 보도자료에서 신약 승인(PDUFA) 및 임상 관련 일정을 추출하는 에이전트.
- **`test_asia_macro.py` (A-2)**: Investing.com 등에서 중국 LPR 대출우대금리 및 일본은행(BOJ) 금리 결정을 수집하는 에이전트.
- **`test_raw_materials.py` (B-3)**: OilPrice 및 CNBC Commodities RSS에서 유가, 원자재, 지정학적 리스크 모멘텀 가중치를 분석하는 에이전트.

### 8. 📊 위클리 브리핑 파이프라인 (`run_sector_report_pipeline.py`)
- 매주 일요일 정기 실행(`cron_weekly_briefing.sh`)되어 KRX 전 종목 시세(Parquet 캐싱)를 수집하고, `Gemini 2.5 Flash`를 활용해 5대 핵심 주도 섹터의 트렌드를 요약하여 주간 브리핑 리포트를 발행합니다.

### 9. 🌐 메인 대시보드 포털 빌더 (`generate_index.py`)
- `reports/` 내의 모든 스크리닝(`_스크리닝`), 피드백(`_피드백`), 뉴스시황(`장전`, `장후`, `주말`, `위클리브리핑`) 및 분석 카드를 수집하여 `index.html` 대시보드를 자동 빌드합니다.
- **보고서 정렬 우선순위**: `당일상한가급등` > `피드백` > `스크리닝` > `장후` > `장중` > `장전` > `주말` > `위클리브리핑` (동일 날짜 내에서 밤 22시 발행되는 장후 뉴스 리포트가 주말 리포트보다 항상 우위에 오도록 제어).
- **메인 대시보드 배치 레이아웃 구조**:
  - `상단 배너`: 헤더 타이틀, 실시간 티커 및 `📖 사용법 가이드(guide.html)` 바로가기 버튼 제공.
  - `🌟 핵심 주도 이벤트`: VIP 돌발 모멘텀 및 3대 핵심 매크로/학회/실적 일정 전면 배치.
  - `⚡ 실시간 최신 종합 투자 정보 포털`: `📅 주간캘린더(기본 선택)` ➔ `📈 추천매매종목` ➔ `🔥 기관리포트` 탭 버튼 클릭 시 개별 화면으로 즉시 전환되는 인터랙티브 단일 컨테이너 구성.
- **[기관 리포트] 3컬럼 포맷팅 규격**:
  - `종목명` | `증권사` | `상승률(%)` 3개 컬럼으로 간결하게 구성하며, 제목 미등록 행은 자동 제외하고 동일 종목 내 중복 리포트는 목표가 상승률 최상위 1건으로 자동 정제합니다.
- **[실전플랜 1] 추천 매매 종목 대시보드 배너 규격 (동적 마크다운 파싱)**:
  - JSON 하드코딩 의존성을 탈피하여 가장 최신의 `*_스크리닝.md` 리포트를 직접 실시간으로 파싱해 메인 배너를 조립합니다.
  - 전략 1 카드: `🔵 전략 1 눌림목` ➔ `★ [종목명] 기준가격 | 특정선지치 (특정조건/검색식)`
  - 전략 2 카드: `🟡 전략 2 매집봉` ➔ `★ [종목명] 기준가격 | 특정선지치 (이일홍)`
  - 전략 3 카드: `🟢 전략 3 수급바닥` ➔ `★ [종목명] 기준가격 | 기관/외인 순매수 규모`
- **[위클리 브리핑] 대시보드 하단 카드 뉴스 렌더링**:
  - `위클리브리핑` 리포트는 대시보드 필터 탭에 연동되며, Javascript를 통해 수집일의 날짜를 동적으로 계산하여 "8월 2주차" 등 주차 단위의 직관적인 배지 형태로 표기합니다.

---

## 🔒 보안, 뉴스 라우팅 및 표기 정제 규칙 (Common Guidelines)
1. **보안 API 키 관리**: 코드 내부 하드코딩 금지. 반드시 최상위 `.env` 파일에 기재하고 `load_dotenv`를 사용해야 합니다.
2. **통합 데일리 뉴스 파이프라인 (`news_pipeline.py` · `news_config.json` · 25섹터 `v5.1`)**:
   - **멀티 소스 수집 (`news_sources.py`)**: 네이버 검색 API(`originallink` 보존 · `178` 전용 쿼리) + 국내 검증 RSS 14개 매체(20피드) + 해외 외신 1~3계층(27피드, 영문 프리필터 최대 60건 `gemini-3.5-flash-lite` 1회 번역, `Investing KR` 무번역) + 당일 OpenDART 핵심 공시(`M&A / 주요 공시` 직통).
   - **1차 라우팅·가치점수·임베딩 디듀프 (`news_ranker.py`)**: 25섹터(`부동산`→`건설 / 인프라` 통합) `ko-sroberta` 라우팅(국내 `0.55` / 외신 `0.52` / 2차 Title-Only `0.48`) + `Title` 중심 보정 + `P3+` 5계층 티어(`T1/S전문지/T2/T3/T4`) + 콘텐츠 기반 무조건 하드컷 + 포화(`T1+T2+S >= 2`) 무촉매 `T4` 컷 + 기획 시리즈 섹터당 1건 캡 + 1차 2단계 디듀프(동일 섹터 `0.60`/본문 보조 `0.54+0.68`, 전역 `0.64`).
   - **2차 문맥 중복 제거·기반영 판별·큐레이션 (`today_issue_curator.py`)**: 직전 리포트(`reports/` + `YYYY-MM/` 폴백, 전체 최대 95건) 대조 + `gemini-3.5-flash-lite` 단일 1회 호출(`dedup_groups`, `noise_drops`, `priced_in_items`, `TODAY ISSUE 5줄`) + 파이썬 안전장치 4줄(기업명/금액 불일치 거부 · 최고 티어 자동 승격 · 단독 거시지표/타 섹터 보호 · `기반영` URL/코사인 유사도 실측 검증).
   - **월요일 새벽 장전 지원**: 월요일 `04:50 장전` 자동 실행 시 `일요일 17:00 ~ 월요일 04:30`으로 연결하여 일요일 `주말.md`와 공백·중복 없이 연동.
3. **구체적 금액 수치(예: `29조원`) 명시 기사 우선 채택 룰**:
   - 동일 섹터 중복 검사 시, 동급 이상 언론사 티어이면서 **구체적인 투자/수주 금액 수치(예: `29조원`, `1367억`, `58억`, `198억달러`)**가 명시된 고가치 기사로 자동 교체하여 최고가치 뉴스만 리포트에 수용합니다.
4. **대시보드 표기 정제**:
   - `[권리락] [종목명] 유상증자 권리락` ➔ `[종목명] 유상증자 권리락`
   - `[보호예수] 종목명 의무보유 해제 (주수)` ➔ `[종목명] 의무보유 해제 (주수)`
   - 데이터베이스(CSV) 원본은 그대로 보존하고, HTML 렌더링 시점에만 텍스트를 자동 가공합니다.
5. **GitHub Secrets 동기화 의무**: API 키(Gemini, Naver, DART 등) 변경 시 로컬 `.env`뿐만 아니라 GitHub 저장소의 `Secrets and variables -> Actions` 항목도 동일하게 업데이트해야 원격 액션(`exit code 1`) 장애를 방지할 수 있습니다. 자세한 리스트는 [`docs/architecture.md`](file:///Users/adkan/adkan연구2/docs/architecture.md)의 5절을 참고하세요.

---
각 에이전트는 독립적인 스크립트로 구성되어 있으며 단독 실행(`python3 agent_name.py`)을 통해 수집 결과를 테스트할 수 있습니다. 에이전트를 추가하거나 삭제할 때는 오케스트레이터(`schedule_orchestrator.py`)의 호출 로직도 함께 수정해야 합니다.

---

## 🛠️ 최근 변경 이력 (Changelog)

### [2026-12-19] 인프라 정리 및 `adkan연구3` 연동 정합성 반영
- **미사용 8월 구버전 `연구3` 복제 파일 8종 제거 (커밋 `ac0afd2b`)**:
  - 삭제: `kis_client.py`, `telegram_bot.py`, `run_screening_pipeline.py`, `run_feedback_pipeline.py`, `run_daily_surge_report_pipeline.py`, `cron_all_pipelines.sh`, `AGENTS_연구3.md`, `ARCHITECTURE_연구3.md`
  - 유지: `collector.py`, `screener.py`, `config.py` (매주 일요일 `09:00` 실행되는 `run_sector_report_pipeline.py`가 직접 import)
- **일정 DB·뉴스 연동 안내**: `adkan연구3`의 `trade_agent.py`가 `schedule check/master_schedule_db.csv`(`-1~+7일` 유상증자·의무보유·보호예수·권리락·전환사채 등)를 직접 참조하고, `news_momentum_parser.py`가 `reports/*_장전.md` 헤드라인 내 종목명/코드 포함 매칭을 수행하도록 정렬됨.
- **용량 점검 기준**: `data_cache/`(`20M`), `docs_cache/`(`8.3M`), `local_schedule_run.log`(`20M`)는 `.gitignore` 적용(Git 추적 0건). 현재 `.git` `1.0G` / `charts/` `665M`(5,269 PNG)로 추후 30~60일 경과 차트 정리 또는 WebP 압축 검토 필요.

### [2026-12-19] Wave 1·2 데이터 정제, 수집 에이전트 & 대시보드·CI 안정화
- **CSV 충돌·오류 날짜 정리**: `schedule check/master_schedule_db.csv`(`3,038` ➔ `3,007`행), `vip_momentum_alerts.csv`(`690` ➔ `689`행) 내 Git 충돌 마커(`<<<<<<<`/`=======`/`>>>>>>>`), `0000-00-00`, 2025년 이전 오류 행 제거.
- **일정·리포트 에이전트 보강**:
  - `schedule_orchestrator.py`: 고아 `</div>` 태그 제거.
  - `dart_agent.py`: 기존 누락되던 8종 공시(`소각`/`분할`/`단기과열`/`투자경고`/`투자주의`/`거래정지`/`추가상장`/`불성실`/`상장폐지`) `else:` 분기 수집 추가(`rcept_dt_formatted`).
  - `dapa_agent.py`: `DAPA_API_KEY` 미설정 가드 및 `urllib.parse.unquote(DAPA_API_KEY)` 이중 인코딩 방지.
  - `broker_report_agent.py`: `_norm_stock`(전각 `＆` 정규화·공백 제거), `_norm_broker`(`증권`/`투자`/`금융` 제거) 및 `±1일` 매칭 폴백 추가.
  - `keyword_manager.py`: `--discover` 결과를 `"신규발굴_후보"`로 영속 저장(`save_keywords_with_backup()`), `--prune` 전역 카운터 버그를 섹터별 `sector_pruned`로 수정 및 30일 미반응/0히트 기준 정리.
  - `rss_global_agent.py` · `rss_policy_agent.py`: LLM 프롬프트에 `today_iso` 기준일 주입.
- **섹터 분류·대시보드·CI 개선**:
  - `sector_classifier.py`: `LS ELECTRIC`·`HD현대일렉트릭`·`효성중공업`을 `신재생에너지(태양광·풍력·ESS)`에서 제거하고 `classify_stock_to_sector()`를 완전 일치 우선 ➔ 최장 키워드 일치 순으로 교정(모두 `전력기기·전선·변압기`로 정상 분류).
  - `generate_index.py`: `mtime` 기반 증분 HTML 컴파일(`is_fresh`), 티커 내 VIP 전용 3건 보장(`vip_added >= 3`), `const esc =` XSS 이스케이프·`^https?://` 프로토콜 검증·`rel="noopener noreferrer"` 적용.
  - `git_sync_helper.py` · `.github/workflows/daily_news.yml`: `--prefer-theirs-data` 옵션 추가 및 원격 CI 인라인 `git merge --ours` 블록을 `git_sync_helper.py sync --prefer-theirs-data`로 일원화.
  - `requirements.txt`: `numpy`, `pyarrow`, `beautifulsoup4`, `python-dotenv`, `pdfplumber`, `yfinance`, `markdown` 추가.
- **보류 항목 (Wave 4)**: `데일리뉴스(장전|장중|장후|주말).py` 4종, `charts/` 용량 정리, `.git/config` PAT Keychain 이전 및 `TELEGRAM_GROUP_ID`/BotFather 토큰 교체.

### [2026-12-19] `reports/` 월별 자동 아카이브 도입 (옵션 A: 당월만 루트 유지)
- **`archive_monthly_reports.py` 신규 추가**: KST 현재 월(`YYYY-MM`)보다 이전인 날짜 기반 리포트(`.md`, `.html`, `*_targets.json`)를 `reports/YYYY-MM/`으로 이동하고, 과거 백테스트 CSV 2종(`backtest_*.csv`)은 `reports/archive/`로 이동(`broker_upgrades.csv`, `latest_screening_snapshot.json`, `charts` 심볼릭 링크는 루트 유지).
  - 첫 실행 결과: `reports/` 루트 **1,154개 → 135개**(약 88% 축소). 중복 `.md` 65건(`2026-06` 16건 빈 더미 포함)은 크기 기준 정본 보존(루트정본 15 / 하위정본 50), `2026-08`·`2026-09` 단독 `주말.md` 8건 유지(총 543 `.md` 무손실).
  - 하위 폴더 HTML 상대경로 멱등 보정(`href="../index.html"` → `../../index.html`, `src="charts/` → `../../charts/`, 월 경계 형제 링크 `../YYYY-MM/파일명.html`): 총 **416건**(초기 408건 + 월 경계 8건) 자동 교정.
- **`generate_index.py` 연동**: 시작 시 `archive_old_months()` 자동 호출, `archive`/`charts` 제외 및 `(date, type)` 중복 제거(63건 이중 등록 해소, `reportsData` 537건 / 중복 0건 / 누락 0건), 당월 HTML 하위 사본 생성 시 상대경로 자동 보정, `scr_files` 재귀 탐색 및 최신 스크리닝 링크 동적화.
- **참조 경로 폴백 보강**: `keyword_manager.py`(`os.walk`), `restore_deleted_reports.py`(`reports/YYYY-MM/` 기존 파일 인식), `adkan연구3`의 `news_momentum_parser.py`·`trade_agent.py`·`run_feedback_pipeline.py`(루트+`YYYY-MM/` 폴백).
- **참고**: `데일리뉴스(장전|장중|장후|주말).py` 4종은 이후 Wave 4 통합으로 `news_pipeline.py` 얇은 래퍼로 전환되었으며, 매월 1일 이후 `generate_index.py` 실행 시 전월 리포트가 자동 아카이브됩니다. 과거 월 루트 `.html`은 제거되어 예전 텔레그램 루트 URL은 404이며, 대시보드(`index.html`) 링크는 정상 동작합니다.

### [2026-12-25] Wave 4 × `Signal Report` 뉴스 파이프라인 통합 개편 (`v5.1` 25섹터 · `P3+` 5계층 · `gemini-3.5-flash-lite`)
- **4종 복붙 스크립트 단일화 (`3,959줄` → 모듈 4종 + 11줄 래퍼 4종)**:
  - 신규: `news_config.json`, `news_sources.py`, `news_ranker.py`, `today_issue_curator.py`, `news_pipeline.py`.
  - 기존 `데일리뉴스(장전|장중|장후|주말).py`는 CLI 인자 100% 호환 래퍼로 전환(`장중.py` 2중 정의 및 `has_financial_amount` 미정의 버그 해소, `"-1004406319941"` 하드코딩 제거 → `TELEGRAM_GROUP_ID` 환경변수화).
- **멀티 소스 확장**: 네이버 API(`originallink` 보존 · `178` 전용 쿼리) + 국내 검증 RSS 14개 매체(20피드) + 해외 외신 1~3계층(27피드, `Reuters`/`Bloomberg`/`TrendForce`/`BioSpace`/`FDA`/`BusinessWire` GoogleRSS 우회 포함, `korea_terms` 과잉 삭제 제거, 영문 프리필터 60건 `gemini-3.5-flash-lite` 1회 번역) + 당일 OpenDART 핵심 공시(`DART_API_KEY` 연동).
- **25섹터 `v5.1` + `P3+` 5계층 + 2중 중복 제거**:
  - `부동산` → `건설 / 인프라` 25섹터 통합 (`키워드3.json` 278개 호환 갱신, `keyword_analytics.csv` 오염 1,367행 정제 → 278행 1:1 복구 및 종료 시 `best_sector` 기준 1회 일괄 저장).
  - `P3+` 5계층(`T1`/`S 전문지 19개`/`T2`/`T3`/`T4`) + 콘텐츠 하드컷 + 포화(`T1+T2+S >= 2`) 무촉매 `T4` 컷 + 기획 시리즈 섹터당 1건 + DART 공시 섹터 슬롯 캡(`장전` 3건 / `장중·장후·주말` 4건) + 1차 임베딩 디듀프(`0.60`/`0.54+0.68`/`0.64`) + 2차 `gemini-3.5-flash-lite` 1회(`dedup_groups`, `noise_drops`, 직전 리포트 대조 `🔁 ［기반영］`, `🔥 TODAY ISSUE 5줄`) + 파이썬 안전장치 4줄.
  - 월요일 새벽 `04:50 장전` 자동 시간창(`일 17:00 ~ 월 04:30`) 지원 (`장중`/`장전긴급` 3슬롯 전환은 추후 별도).
- **CI · 동기화 · 호환성**: `daily_news.yml`에 `concurrency` 추가 및 `DART_API_KEY`/`TELEGRAM_GROUP_ID` env 주입, `git_sync_helper.py` `AUTO_GENERATED_FILES`에 `keyword_analytics.csv` 등록, `keyword_manager.py` 구형 `2.0/1.5-flash` 폴백 → `3.5-flash-lite`/`3.1-flash-lite` 교체, `연구1`·`연구3` 파서 `🔁 ［기반영］` 중복 스킵 반영.

### [2026-12-26] P0 운영 안정화 & 필터 정교화
- **8월 아카이브 무한 복사·삭제 루프 차단**: `schedule_orchestrator.py`가 `adkan연구3/reports/`에서 당월(`YYYY-MM-*`) 최신 파일만 선별 동기화하도록 수정하고, `adkan연구3/reports/` 잔여 8월 파일 47건을 `_archived_202608/`로 격리.
- **모드별 5줄 요약 분리 & 오피니언/PR 필터 강화**: `장전`/`장중`/`장후`/`주말`별 상단 5줄 헤더·LLM 큐레이션 기준 분리(`news_pipeline.py`, `today_issue_curator.py`), `[시론]`·`[논설실]`·`[논현광장]` 하드컷(`news_ranker.py`) 및 PRNewswire/BusinessWire 홍보성·비영문 보도자료 차단(`news_sources.py`).
