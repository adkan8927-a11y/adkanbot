#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
멀티 소스 뉴스 수집 모듈 (news_sources.py)
- 네이버 뉴스 검색 API (originallink 보존)
- 국내 검증 RSS 14개 매체(20피드) 병렬 수집
- 해외·글로벌 외신 1~3계층(27피드) 병렬 수집 + 영문 프리필터 + Gemini 1회 일괄 번역
  (korea_terms 과잉 삭제 버그 제거, Investing KR 무번역 직통)
- 당일 OpenDART 핵심 공시 병합 (KOSPI/KOSDAQ 상장사 대형 공시)
"""

import re
import html
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import requests
import feedparser

KST = timezone(timedelta(hours=9))

HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "application/rss+xml, application/xml, text/xml, application/json, */*",
}

# OpenDART 핵심 공시 우선순위 패턴 (무조건 삭제 대신 규모·시총으로 차등 — 대형주 담보·소각·수주 생존!)
DART_PRIORITY_PATTERNS = [
    (10, re.compile(r"(공개매수|회사합병결정|회사분할결정|영업양수결정|영업양도결정|유상증자결정|무상증자결정)")),
    (9, re.compile(r"(기술이전|품목허가|임상시험|거래정지|상장폐지|신규시설투자|타법인주식및출자증권취득결정|자기주식취득결정|자기주식소각결정|주식소각결정)")),
    (8, re.compile(r"(단일판매|공급계약체결)")),
    (7, re.compile(r"(전환사채권발행결정|신주인수권부사채권발행결정)")),
    (6, re.compile(r"최대주주변경(?!.*주식담보)")),
    (5, re.compile(r"주식담보제공계약")),
]
DART_EXCLUDE_PAT = re.compile(
    r"(자회사의\s*주요경영사항|종속회사의\s*주요경영사항|증권발행실적보고서|첨부정정|안내공시|소유상황보고서|임원ㆍ주요주주|"
    r"\[기재정정\]\s*단일판매|\[기재정정\]\s*공급계약|\[기재정정\].*주식담보)"
)


def _parse_market_cap_eok(raw_val: str) -> int:
    """'1,047조 685억' / '1,859억' 형태를 억원 정수(int)로 변환."""
    if not raw_val:
        return 0
    s = str(raw_val).replace(",", "")
    jo = 0
    eok = 0
    m_jo = re.search(r"(\d+)\s*조", s)
    m_eok = re.search(r"(\d+)\s*억", s)
    if m_jo:
        jo = int(m_jo.group(1))
    if m_eok:
        eok = int(m_eok.group(1))
    return jo * 10000 + eok


def _fetch_market_cap_eok(stock_code: str) -> int:
    """네이버 증권 경량 JSON API로 시가총액(억원) 조회 (실패 시 0)."""
    sc = (stock_code or "").strip()
    if not re.match(r"^\d{6}$", sc):
        return 0
    try:
        r = requests.get(
            f"https://m.stock.naver.com/api/stock/{sc}/integration",
            headers={"User-Agent": HTTP_HEADERS["User-Agent"]},
            timeout=3,
        )
        if r.status_code != 200:
            return 0
        infos = r.json().get("totalInfos", [])
        for x in infos:
            if isinstance(x, dict) and x.get("code") == "marketValue":
                return _parse_market_cap_eok(x.get("value", ""))
    except Exception:
        return 0
    return 0


def _fmt_mcap_label(eok: int) -> str:
    if eok >= 10000:
        return f"시총 {eok / 10000:.1f}조원"
    if eok > 0:
        return f"시총 {eok:,}억원"
    return ""


def clean_html(text: str) -> str:
    if not text:
        return ""
    text = re.sub(r"<[^>]+>", " ", str(text))
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _parse_entry_dt_kst_naive(entry):
    """RSS entry의 published/updated 시각을 KST naive datetime으로 변환합니다."""
    for field in ("published", "updated", "pubDate"):
        raw = entry.get(field)
        if raw:
            try:
                dt = parsedate_to_datetime(raw)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt.astimezone(KST).replace(tzinfo=None)
            except Exception:
                pass
            # ISO-8601 fallback
            try:
                iso = str(raw).replace("Z", "+00:00")
                dt = datetime.fromisoformat(iso)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt.astimezone(KST).replace(tzinfo=None)
            except Exception:
                pass

    for parsed_field in ("published_parsed", "updated_parsed"):
        tp = getattr(entry, parsed_field, None)
        if tp:
            try:
                dt_utc = datetime(*tp[:6], tzinfo=timezone.utc)
                return dt_utc.astimezone(KST).replace(tzinfo=None)
            except Exception:
                pass
    return None


def _norm_title_key(title: str) -> str:
    t = re.sub(r"\[[^\]]{1,12}\]|［[^］]{1,12}］", "", title or "")
    t = re.sub(r"[^가-힣a-zA-Z0-9]+", "", t).lower()
    return t[:32]


# ==========================================================
# 1. 네이버 뉴스 검색 API 수집 (originallink 보존)
# ==========================================================
def collect_naver_news(
    queries,
    start_time: datetime,
    end_time: datetime,
    client_id: str,
    client_secret: str,
    max_news_per_query: int = 10,
    max_pages: int = 1,
    sleep_sec: float = 0.06,
):
    if not client_id or not client_secret:
        print("⚠️ NAVER API 키가 없어 네이버 수집을 건너뜁니다.")
        return []

    url = "https://openapi.naver.com/v1/search/news.json"
    headers = {
        "X-Naver-Client-Id": client_id,
        "X-Naver-Client-Secret": client_secret,
    }
    collected = []
    seen_links = set()
    seen_titles = set()

    print(f"🔍 [네이버 API] {len(queries)}개 전용 쿼리 수집 시작...")
    for idx, query in enumerate(queries, 1):
        stop_q = False
        q_count = 0
        for page in range(max_pages):
            if stop_q or q_count >= max_news_per_query:
                break
            start_idx = 1 + page * 100
            try:
                r = requests.get(
                    url,
                    headers=headers,
                    params={"query": query, "display": 100, "start": start_idx, "sort": "date"},
                    timeout=10,
                )
                if r.status_code != 200:
                    break
                items = r.json().get("items", [])
                if not items:
                    break
                for item in items:
                    try:
                        pub_dt = datetime.strptime(item["pubDate"], "%a, %d %b %Y %H:%M:%S +0900")
                    except Exception:
                        continue
                    if pub_dt < start_time:
                        stop_q = True
                        break
                    if pub_dt > end_time:
                        continue
                    link = item.get("link", "").strip()
                    orig_link = item.get("originallink", "").strip()
                    title = clean_html(item.get("title", ""))
                    if not link or not title or link in seen_links:
                        continue
                    tkey = _norm_title_key(title)
                    if tkey and tkey in seen_titles:
                        continue
                    seen_links.add(link)
                    if tkey:
                        seen_titles.add(tkey)
                    collected.append({
                        "title": title,
                        "desc": clean_html(item.get("description", ""))[:300],
                        "link": link,
                        "originallink": orig_link or link,
                        "pub_time": pub_dt.strftime("%Y-%m-%d %H:%M:%S"),
                        "source_type": "naver_api",
                        "is_foreign": False,
                    })
                    q_count += 1
                    if q_count >= max_news_per_query:
                        break
            except Exception:
                break
        if sleep_sec > 0:
            time.sleep(sleep_sec)
        if idx % 50 == 0 or idx == len(queries):
            print(f"   [{idx}/{len(queries)}] 누적 네이버 {len(collected)}건")

    print(f"📥 [네이버 API] 중복제거 완료: 총 {len(collected)}건")
    return collected


# ==========================================================
# 2. 국내 검증 RSS 14개 매체 (20피드) 병렬 수집
# ==========================================================
def _fetch_single_domestic_rss(feed_cfg, start_time: datetime, end_time: datetime):
    url = feed_cfg["url"]
    name = feed_cfg["name"]
    max_n = int(feed_cfg.get("max", 40))
    items = []
    try:
        resp = requests.get(url, headers=HTTP_HEADERS, timeout=6)
        if resp.status_code != 200:
            return name, []
        feed = feedparser.parse(resp.content)
        for entry in feed.entries[:max_n]:
            link = (entry.get("link") or "").strip()
            title = clean_html(entry.get("title", ""))
            if not link or not title:
                continue
            pub_dt = _parse_entry_dt_kst_naive(entry)
            if pub_dt is not None:
                if pub_dt < start_time or pub_dt > end_time:
                    continue
            else:
                # 날짜 없는 RSS 항목은 오수집 방지를 위해 스킵
                continue
            desc = clean_html(entry.get("summary") or entry.get("description") or "")[:300]
            items.append({
                "title": title,
                "desc": desc,
                "link": link,
                "originallink": link,
                "pub_time": pub_dt.strftime("%Y-%m-%d %H:%M:%S"),
                "source_type": f"rss:{name}",
                "is_foreign": False,
            })
    except Exception:
        return name, []
    return name, items


def collect_domestic_rss(feeds, start_time: datetime, end_time: datetime, existing_links=None, existing_titles=None):
    if not feeds:
        return []
    seen_links = set(existing_links or ())
    seen_titles = set(existing_titles or ())
    collected = []
    ok_feeds = 0

    print(f"📡 [국내 검증 RSS] {len(feeds)}개 피드 병렬 수집 중...")
    with ThreadPoolExecutor(max_workers=8) as ex:
        futures = [ex.submit(_fetch_single_domestic_rss, cfg, start_time, end_time) for cfg in feeds]
        for fut in as_completed(futures):
            _, items = fut.result()
            if items:
                ok_feeds += 1
            for it in items:
                link = it["link"]
                tkey = _norm_title_key(it["title"])
                if link in seen_links or (tkey and tkey in seen_titles):
                    continue
                seen_links.add(link)
                if tkey:
                    seen_titles.add(tkey)
                collected.append(it)

    print(f"📥 [국내 검증 RSS] 완료: {ok_feeds}/{len(feeds)}개 활성 피드, 신규 {len(collected)}건")
    return collected


# ==========================================================
# 3. 해외·글로벌 외신 1~3계층 병렬 수집 + 프리필터 + Gemini 1회 번역
# ==========================================================
def _fetch_single_foreign_rss(feed_cfg, start_time: datetime, end_time: datetime):
    url = feed_cfg["url"]
    name = feed_cfg["name"]
    badge = feed_cfg.get("badge", name)
    lang = feed_cfg.get("lang", "en")
    domain_hint = feed_cfg.get("domain", "")
    tier_group = int(feed_cfg.get("tier_group", 2))
    max_n = int(feed_cfg.get("max", 20))
    items = []
    try:
        resp = requests.get(url, headers=HTTP_HEADERS, timeout=6)
        if resp.status_code != 200:
            return name, []
        feed = feedparser.parse(resp.content)
        for entry in feed.entries[:max_n]:
            link = (entry.get("link") or "").strip()
            title = clean_html(entry.get("title", ""))
            if not link or not title:
                continue
            pub_dt = _parse_entry_dt_kst_naive(entry)
            if pub_dt is not None:
                if pub_dt < start_time or pub_dt > end_time:
                    continue
            else:
                continue
            # GoogleRSS 특유의 끝부분 " - Reuters" 등 제거
            if "news.google.com" in url:
                title = re.sub(r"\s+-\s+[A-Za-z0-9 .&]{2,35}$", "", title).strip()
            desc = clean_html(entry.get("summary") or entry.get("description") or "")[:300]
            # GoogleRSS의 summary는 제목 복붙 HTML인 경우가 많아 중복 제거
            if "news.google.com" in url and len(desc) < len(title) + 25:
                desc = ""
            items.append({
                "title": title,
                "title_original": title,
                "desc": desc,
                "link": link,
                "originallink": f"https://{domain_hint}" if ("news.google.com" in link and domain_hint) else link,
                "domain_hint": domain_hint,
                "badge": badge,
                "lang": lang,
                "tier_group": tier_group,
                "pub_time": pub_dt.strftime("%Y-%m-%d %H:%M:%S"),
                "source_type": f"foreign:{badge}",
                "is_foreign": True,
            })
    except Exception:
        return name, []
    return name, items


def _translate_foreign_batch_gemini(en_items, gemini_api_key: str, gemini_model: str):
    """선별된 영문 외신(최대 60건)을 Gemini 1회 호출로 한국어 일괄 번역합니다."""
    if not en_items or not gemini_api_key:
        return en_items

    numbered = "\n".join(f"{i+1}. {it['title']}" for i, it in enumerate(en_items))
    prompt = f"""다음 영문 경제/주식 뉴스 제목 {len(en_items)}건을 한국 주식시장 시황 맥락에 맞는 자연스럽고 간결한 한국어로 번역하세요.
규칙:
- 회사명·기관명·인명은 한국 증시 통용 표기 사용 (NVIDIA→엔비디아, Fed→연준, TSMC→TSMC, Trump→트럼프, Musk→머스크, Lilly→일라이릴리 등).
- 오직 번호 순서대로 번역문만 한 줄씩 출력하고, 원문이나 부연설명은 절대 넣지 마세요.

{numbered}"""

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{gemini_model}:generateContent?key={gemini_api_key}"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.1, "maxOutputTokens": 4096},
    }
    for attempt in range(2):
        try:
            r = requests.post(url, json=payload, timeout=45)
            if r.status_code == 200:
                txt = r.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
                lines = [re.sub(r"^\d+[\.\)\s]+", "", ln).strip() for ln in txt.splitlines() if ln.strip()]
                translated_cnt = 0
                for i, it in enumerate(en_items):
                    if i < len(lines) and lines[i]:
                        it["title"] = lines[i]
                        translated_cnt += 1
                print(f"🔤 [외신 번역] {gemini_model} 1회 호출 완료 ({translated_cnt}/{len(en_items)}건)")
                return en_items
            print(f"⚠️ 외신 번역 HTTP {r.status_code} (시도 {attempt+1}/2)")
        except Exception as e:
            print(f"⚠️ 외신 번역 오류 (시도 {attempt+1}/2): {e}")
        time.sleep(2)
    return en_items


def collect_foreign_rss(
    feeds,
    prefilter_keywords,
    start_time: datetime,
    end_time: datetime,
    mode: str,
    gemini_api_key: str,
    gemini_model: str = "gemini-3.5-flash-lite",
    translate_max: int = 60,
):
    if not feeds:
        return []

    # 모드별 차등 가동: 장전/주말은 1~3계층 풀 가동, 장중/장후는 아시아·실시간 핵심 경량 가동
    if mode in ("장중", "장후"):
        active_feeds = [f for f in feeds if f.get("asia_live", False)]
    else:
        active_feeds = list(feeds)

    raw_en = []
    direct_ko = []
    seen_links = set()
    seen_titles = set()
    ok_feeds = 0

    print(f"🌐 [해외 외신 1~3계층] ({mode}) {len(active_feeds)}/{len(feeds)}개 피드 병렬 수집 중...")
    with ThreadPoolExecutor(max_workers=8) as ex:
        futures = [ex.submit(_fetch_single_foreign_rss, cfg, start_time, end_time) for cfg in active_feeds]
        for fut in as_completed(futures):
            _, items = fut.result()
            if items:
                ok_feeds += 1
            for it in items:
                link = it["link"]
                tkey = _norm_title_key(it["title"])
                if link in seen_links or (tkey and tkey in seen_titles):
                    continue
                seen_links.add(link)
                if tkey:
                    seen_titles.add(tkey)
                if it.get("lang") == "ko":
                    it["title"] = f"[외신·{it['badge']}] {it['title']}"
                    direct_ko.append(it)
                else:
                    raw_en.append(it)

    # 보도자료 피드(PRNewswire/BusinessWire) 홍보성·비영문 노이즈 차단 + 하드 촉매 검증
    pr_noise_pat = re.compile(
        r"(after-sales|customer satisfaction|small business|energy supplier|switching business|"
        r"best place to work|great place to work|awarded|honored|celebrates|named a leader|"
        r"market size|cagr|market report|researchandmarkets|reportlinker|"
        r"\bacquiert\b|\breconnaissance\b|\bmise en\b|\bpour les\b|\bavec\b|\bfür\b|\büber\b)",
        re.I,
    )
    pr_catalyst_pat = re.compile(
        r"(fda|clinical|phase\s*[123]|orphan\s*drug|ind\b|approval|breakthrough|clearance|"
        r"contract|order|partnership|collaboration|license|licensing|acquisition|merger|ipo|"
        r"billion|million|nvidia|tsmc|samsung|sk\s*hynix|amd|intel|broadcom|apple|tesla|"
        r"hbm|semiconductor|foundry|humanoid|robot|battery|solid-state|smr|nuclear|defense)",
        re.I,
    )

    # 영문 1차 프리필터 (촉매·티커 매칭 우선 → 상위 translate_max건만 번역)
    kw_lower = [k.lower() for k in (prefilter_keywords or [])]
    scored_en = []
    for it in raw_en:
        blob = (it["title"] + " " + it.get("desc", "")[:160]).lower()
        dom = (it.get("domain_hint") or "").lower()
        if dom in ("prnewswire.com", "businesswire.com"):
            if pr_noise_pat.search(blob) or not pr_catalyst_pat.search(it["title"]):
                continue
        hits = sum(1 for kw in kw_lower if kw in blob)
        if hits == 0 and it.get("tier_group", 2) > 1:
            continue
        # 1계층 + 촉매 히트 가산 + 최신순
        pri = hits * 3 + (2 if it.get("tier_group") == 1 else (1 if it.get("tier_group") == 2 else 0))
        if hits > 0 or len(raw_en) <= translate_max:
            scored_en.append((pri, it["pub_time"], it))

    scored_en.sort(key=lambda x: (x[0], x[1]), reverse=True)
    selected_en = [x[2] for x in scored_en[:translate_max]]

    print(
        f"📥 [해외 외신] 활성 {ok_feeds}/{len(active_feeds)}피드 | "
        f"무번역(KR) {len(direct_ko)}건 + 영문 {len(raw_en)}건 → 프리필터 {len(selected_en)}건 선별"
    )

    if selected_en:
        selected_en = _translate_foreign_batch_gemini(selected_en, gemini_api_key, gemini_model)
        for it in selected_en:
            # 번역문 앞 출처 배지 부여 (중복 방지)
            badge = it.get("badge", "외신")
            if not it["title"].startswith("[외신"):
                it["title"] = f"[외신·{badge}] {it['title']}"

    return direct_ko + selected_en


# ==========================================================
# 4. OpenDART 당일 핵심 공시 병합 (KOSPI/KOSDAQ 상장사)
# ==========================================================
def collect_dart_disclosures(dart_api_key: str, start_time: datetime, end_time: datetime, max_items: int = 8):
    """당일(또는 수집 구간 날짜) KOSPI/KOSDAQ 핵심 대형 공시를 OpenDART API에서 수집합니다."""
    if not dart_api_key:
        print("ℹ️ DART_API_KEY 미설정으로 DART 공시 병합을 건너뜁니다.")
        return []

    bgn_de = start_time.strftime("%Y%m%d")
    end_de = end_time.strftime("%Y%m%d")
    url = "https://opendart.fss.or.kr/api/list.json"
    candidates = []
    seen_key = set()

    print(f"🏛️ [DART 핵심 공시] {bgn_de} ~ {end_de} 수집 중...")
    for corp_cls in ("Y", "K"):  # 유가증권(KOSPI), 코스닥(KOSDAQ)만
        for page_no in (1, 2):
            try:
                r = requests.get(
                    url,
                    params={
                        "crtfc_key": dart_api_key,
                        "bgn_de": bgn_de,
                        "end_de": end_de,
                        "corp_cls": corp_cls,
                        "page_no": page_no,
                        "page_count": 100,
                    },
                    timeout=8,
                )
                if r.status_code != 200:
                    break
                data = r.json()
                if data.get("status") != "000":
                    break
                items = data.get("list", [])
                if not items:
                    break
                for row in items:
                    corp_name = (row.get("corp_name") or "").strip()
                    stock_code = (row.get("stock_code") or "").strip()
                    report_nm = (row.get("report_nm") or "").strip()
                    rcept_no = (row.get("rcept_no") or "").strip()
                    rcept_dt = (row.get("rcept_dt") or "").strip()
                    if not corp_name or not report_nm or not rcept_no:
                        continue
                    if DART_EXCLUDE_PAT.search(report_nm):
                        continue
                    matched_pri = 0
                    for pri, pat in DART_PRIORITY_PATTERNS:
                        if pat.search(report_nm):
                            matched_pri = pri
                            break
                    if matched_pri == 0:
                        continue

                    clean_nm = re.sub(r"주요사항보고서\(([^)]+)\)", r"\1", report_nm)
                    clean_nm = clean_nm.replace("[기재정정]", "(정정) ").strip()
                    dedup_k = (corp_name, re.sub(r"\s+", "", clean_nm)[:16])
                    if dedup_k in seen_key:
                        continue
                    seen_key.add(dedup_k)

                    # KOSPI 기본 가점 (소형 코스닥 담보/단발 공시가 상단을 독점하지 않도록 보정)
                    base_score = matched_pri + (2 if corp_cls == "Y" else 0)
                    link = f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={rcept_no}"
                    candidates.append((
                        base_score,
                        rcept_dt,
                        rcept_no,
                        {
                            "title": f"[DART공시] {corp_name}, {clean_nm}",
                            "desc": f"{corp_name}({ 'KOSPI' if corp_cls=='Y' else 'KOSDAQ' }) {report_nm} 공시 접수 ({rcept_dt})",
                            "link": link,
                            "originallink": link,
                            "pub_time": f"{rcept_dt[:4]}-{rcept_dt[4:6]}-{rcept_dt[6:8]} 18:00:00" if len(rcept_dt) == 8 else end_time.strftime("%Y-%m-%d %H:%M:%S"),
                            "source_type": "dart_api",
                            "is_foreign": False,
                            "is_dart": True,
                            "force_sector": "M&A / 주요 공시",
                            "corp_name": corp_name,
                            "stock_code": stock_code,
                            "corp_cls": corp_cls,
                            "corp_mcap_eok": 0,
                            "base_pri": matched_pri,
                        },
                    ))
                if len(items) < 100:
                    break
            except Exception:
                break

    # 상위 20개 후보만 시총 병렬 조회 (0.5~1s, API 키 불필요) → 삼전급 담보/소각/대형 수주 최상단 보장!
    candidates.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
    mcap_pool = candidates[:20]
    codes = {it[3].get("stock_code", "") for it in mcap_pool if it[3].get("stock_code")}
    mcap_map = {}
    if codes:
        with ThreadPoolExecutor(max_workers=6) as ex:
            futs = {ex.submit(_fetch_market_cap_eok, sc): sc for sc in codes}
            for fut in as_completed(futs):
                sc = futs[fut]
                mcap_map[sc] = fut.result()

    rescored = []
    for base_score, rcept_dt, rcept_no, item in candidates:
        mcap_eok = mcap_map.get(item.get("stock_code", ""), 0)
        item["corp_mcap_eok"] = mcap_eok
        mcap_lbl = _fmt_mcap_label(mcap_eok)
        if mcap_lbl:
            item["desc"] = f"{mcap_lbl} · {item['desc']}"
        # 시총 가산: 5조+(+10) > 1조+(+6) > 5,000억+(+3) > 소형주(+0)
        mcap_bonus = 10 if mcap_eok >= 50000 else (6 if mcap_eok >= 10000 else (3 if mcap_eok >= 5000 else 0))
        # 소형주(5,000억 미만) 단순 주식담보제공계약은 핵심 공시 선별 순위를 최하위로 유지
        rescored.append((base_score + mcap_bonus, rcept_dt, rcept_no, item))

    rescored.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
    selected = [x[3] for x in rescored[:max_items]]
    print(f"📥 [DART 핵심 공시] 후보 {len(candidates)}건 (시총 조회 {len(mcap_map)}종목) 중 상위 {len(selected)}건 선별")
    return selected
