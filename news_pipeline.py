#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
통합 데일리 뉴스 파이프라인 (news_pipeline.py)
- 4종 스크립트(장전/장중/장후/주말) 단일화 엔진
- 멀티 소스: 네이버 API(originallink 보존) + 국내 검증 RSS 20피드 + 해외 외신 1~3계층(27피드) + OpenDART 핵심 공시
- 25섹터 v5.1 키워드 + P3+ 5계층 가치점수 + 1차 임베딩 디듀프(0.60/0.64) + 2차 Gemini 3.5 Flash-Lite 1회 호출
- 직전 리포트 직접 대조로 기반영(재탕) 판별 + 파이썬 안전장치 3줄 + TODAY ISSUE 5줄
- 종료 시 1회 keyword_analytics.csv 일괄 저장 (best_sector 기준)
"""

import os
import sys
import re
import json
import time
import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
import pandas as pd
import requests

try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent / ".env")
except ImportError:
    pass

from sentence_transformers import SentenceTransformer

from news_sources import (
    collect_naver_news,
    collect_domestic_rss,
    collect_foreign_rss,
    collect_dart_disclosures,
    _norm_title_key,
)
from news_ranker import build_keyword_embeddings, route_and_rank
from today_issue_curator import load_previous_headlines, curate_and_dedup_with_llm

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "news_config.json"
REPORTS_DIR = BASE_DIR / "reports"
ANALYTICS_CSV_PATH = BASE_DIR / "schedule check" / "keyword_analytics.csv"
KST = timezone(timedelta(hours=9))

MODE_TITLES = {
    "장전": "# 미리보는 뉴스",
    "장중": "# 장중 주요 뉴스",
    "장후": "# 금일 부각된 뉴스",
    "주말": "# 주말 주요 뉴스",
}

MODE_ISSUE_HEADERS = {
    "장전": "## 🔥 TODAY ISSUE (오늘의 5대 핵심 줄기)",
    "장중": "## 🔥 장중 핵심 이슈 (실시간 5줄)",
    "장후": "## 🔥 장후 핵심 이슈 (내일 장 체크 5줄)",
    "주말": "## 🔥 주말 핵심 이슈 (월요일 장 체크 5줄)",
}

MODE_TELEGRAM_ISSUE_HEADERS = {
    "장전": "🔥 TODAY ISSUE",
    "장중": "🔥 장중 핵심 이슈",
    "장후": "🔥 장후 핵심 이슈 (내일 장 체크)",
    "주말": "🔥 주말 핵심 이슈 (월요일 장 체크)",
}


def load_config(path: Path = CONFIG_PATH) -> dict:
    if not path.exists():
        raise FileNotFoundError(f"설정 파일이 없습니다: {path}")
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def resolve_time_window(mode: str, extra_args: list, start_opt: str = None, end_opt: str = None):
    """CLI 인자 또는 모드별 기본 KST 수집 시간창을 산출합니다."""
    now = datetime.now(KST)

    # 명시적 --start / --end
    if start_opt and end_opt:
        st = datetime.strptime(start_opt, "%Y-%m-%d %H:%M")
        et = datetime.strptime(end_opt, "%Y-%m-%d %H:%M")
        return st, et

    # 기존 래퍼 호환 위치 인자: 4개 (YYYY-MM-DD HH:MM YYYY-MM-DD HH:MM)
    if len(extra_args) == 4:
        st = datetime.strptime(f"{extra_args[0]} {extra_args[1]}", "%Y-%m-%d %H:%M")
        et = datetime.strptime(f"{extra_args[2]} {extra_args[3]}", "%Y-%m-%d %H:%M")
        return st, et

    # 기존 래퍼 호환 위치 인자: 1개 (YYYY-MM-DD)
    if len(extra_args) == 1:
        target = datetime.strptime(extra_args[0], "%Y-%m-%d")
        if mode == "장전":
            if target.weekday() == 0:  # 월요일 새벽 장전 -> 일요일 17:00 ~ 월요일 04:30
                st = (target - timedelta(days=1)).replace(hour=17, minute=0, second=0)
            else:
                st = (target - timedelta(days=1)).replace(hour=21, minute=30, second=0)
            et = target.replace(hour=4, minute=30, second=0)
        elif mode == "장중":
            st = target.replace(hour=8, minute=0, second=0)
            et = target.replace(hour=15, minute=30, second=0)
        elif mode == "장후":
            st = target.replace(hour=15, minute=30, second=0)
            et = target.replace(hour=21, minute=30, second=0)
        else:  # 주말
            st = (target - timedelta(days=2)).replace(hour=17, minute=0, second=0)
            et = target.replace(hour=17, minute=0, second=0)
        return st, et

    # 기본 자동 시간창 (KST)
    if mode == "장전":
        if now.hour < 10:
            yesterday = now - timedelta(days=1)
            if now.weekday() == 0:  # 월요일 새벽 04:50 장전 (일요일 17:00 주말 종료 직후 연결)
                st = yesterday.replace(hour=17, minute=0, second=0, microsecond=0)
            else:
                st = yesterday.replace(hour=21, minute=30, second=0, microsecond=0)
            et = now.replace(hour=4, minute=30, second=0, microsecond=0)
        else:
            st = now.replace(hour=21, minute=30, second=0, microsecond=0)
            et = (now + timedelta(days=1)).replace(hour=4, minute=30, second=0, microsecond=0)
    elif mode == "장중":
        st = now.replace(hour=8, minute=0, second=0, microsecond=0)
        cap = now.replace(hour=15, minute=30, second=0, microsecond=0)
        et = now if now < cap else cap
    elif mode == "장후":
        st = now.replace(hour=15, minute=30, second=0, microsecond=0)
        cap = now.replace(hour=21, minute=30, second=0, microsecond=0)
        et = now if now < cap else cap
    else:  # 주말
        if now.weekday() == 6:
            st = (now - timedelta(days=2)).replace(hour=17, minute=0, second=0, microsecond=0)
            et = now.replace(hour=17, minute=0, second=0, microsecond=0)
        elif now.weekday() == 0:
            st = (now - timedelta(days=3)).replace(hour=17, minute=0, second=0, microsecond=0)
            et = (now - timedelta(days=1)).replace(hour=17, minute=0, second=0, microsecond=0)
        else:
            days_to_fri = (now.weekday() - 4) % 7
            fri = now - timedelta(days=days_to_fri)
            st = fri.replace(hour=17, minute=0, second=0, microsecond=0)
            et = (st + timedelta(days=2)).replace(hour=17, minute=0, second=0, microsecond=0)

    return st.replace(tzinfo=None), et.replace(tzinfo=None)


def flush_keyword_analytics(keyword_hits, today_str: str):
    """수집 종료 후 1회만 keyword_analytics.csv에 best_sector 기준으로 일괄 반영합니다."""
    if not keyword_hits:
        return
    try:
        if ANALYTICS_CSV_PATH.exists():
            df = pd.read_csv(ANALYTICS_CSV_PATH)
        else:
            ANALYTICS_CSV_PATH.parent.mkdir(parents=True, exist_ok=True)
            df = pd.DataFrame(columns=["sector", "keyword", "last_hit_date", "total_hit_count", "avg_similarity_score"])

        # (sector, keyword) -> index 맵 구축
        idx_map = {}
        for idx, row in df.iterrows():
            idx_map[(str(row["sector"]), str(row["keyword"]))] = idx

        # 이번 실행 히트 집계
        grouped = {}
        for sec, kw, sc in keyword_hits:
            k = (str(sec), str(kw))
            g = grouped.setdefault(k, [0, 0.0])
            g[0] += 1
            g[1] += float(sc)

        new_rows = []
        for (sec, kw), (cnt, sc_sum) in grouped.items():
            mean_sc = sc_sum / cnt
            if (sec, kw) in idx_map:
                idx = idx_map[(sec, kw)]
                old_cnt = int(df.loc[idx, "total_hit_count"]) if pd.notna(df.loc[idx, "total_hit_count"]) else 0
                old_sc = float(df.loc[idx, "avg_similarity_score"]) if pd.notna(df.loc[idx, "avg_similarity_score"]) else 0.0
                df.loc[idx, "last_hit_date"] = today_str
                df.loc[idx, "total_hit_count"] = old_cnt + cnt
                df.loc[idx, "avg_similarity_score"] = round(((old_sc * old_cnt) + sc_sum) / max(old_cnt + cnt, 1), 2)
            else:
                new_rows.append({
                    "sector": sec,
                    "keyword": kw,
                    "last_hit_date": today_str,
                    "total_hit_count": cnt,
                    "avg_similarity_score": round(mean_sc, 2),
                })

        if new_rows:
            df = pd.concat([df, pd.DataFrame(new_rows)], ignore_index=True)

        df.to_csv(ANALYTICS_CSV_PATH, index=False, encoding="utf-8-sig")
        print(f"📊 [analytics 일괄 저장] {len(grouped)}개 활성 키워드 갱신 완료")
    except Exception as e:
        print(f"⚠️ keyword_analytics.csv 저장 경고: {e}")


def render_markdown_report(
    mode: str,
    start_time: datetime,
    end_time: datetime,
    final_items: list,
    today_issues: list,
    sector_order: list,
) -> str:
    """마크다운 시황 리포트를 생성합니다 (연구1 파서 호환 포맷 유지)."""
    lines = [
        MODE_TITLES.get(mode, "# 미리보는 뉴스"),
        f"> 수집 시간: {start_time.strftime('%Y-%m-%d %H:%M')} ~ {end_time.strftime('%Y-%m-%d %H:%M')}",
        "",
    ]

    # 상단 모드별 핵심 5줄 (연구1 scan_news_hidden_catalysts.py의 ^[\*\-]\s+\[ 2중 스캔 회피를 위해 ↳ 사용)
    if today_issues:
        lines.append(MODE_ISSUE_HEADERS.get(mode, "## 🔥 TODAY ISSUE (오늘의 5대 핵심 줄기)"))
        for ti in today_issues:
            clean_t = re.sub(r"[\r\n\t]+", " ", ti["title"]).strip().replace("[", "［").replace("]", "］")
            clean_s = re.sub(r"[\r\n\t]+", " ", ti["summary"]).strip()
            lines.append(f"- **{ti['hashtag']}** — {clean_s}  ")
            lines.append(f"  ↳ [{clean_t}]({ti['link']})")
        lines.append("")
        lines.append("---")
        lines.append("")

    # 섹터별 기사 (신규 기사 우선, 기반영 기사는 섹터 하단 + 🔁 [기반영] 배지)
    by_sec = {sec: [] for sec in sector_order}
    for it in final_items:
        by_sec.setdefault(it["sector"], []).append(it)

    for sec in sector_order:
        sitems = by_sec.get(sec, [])
        if not sitems:
            continue
        sitems.sort(key=lambda x: (1 if x.get("novelty") == "priced_in" else 0, -x.get("rank_score", 0.0)))
        lines.append(f"### {sec}")
        for it in sitems:
            clean_t = re.sub(r"[\r\n\t]+", " ", it["title"]).strip().replace("[", "［").replace("]", "］")
            if it.get("novelty") == "priced_in":
                clean_t = f"🔁 ［기반영］ {clean_t}"
            lines.append(f"*   [{clean_t}]({it['link']})")
        lines.append("")

    return "\n".join(lines).strip() + "\n"


DEFAULT_TELEGRAM_CHANNEL_ID = "-1004406319941"


def send_telegram_alert(report_md: str, today_issues: list, report_date: str, mode: str):
    """환경변수(TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, TELEGRAM_GROUP_ID) 기반 알림 전송.
    TELEGRAM_GROUP_ID 미설정 시 기본 채널(-1004406319941) 자동 포함 ('none'/'off'로 비활성 가능).
    """
    bot_token = (os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
    raw_chat = (os.environ.get("TELEGRAM_CHAT_ID") or "").strip()
    raw_group = (os.environ.get("TELEGRAM_GROUP_ID") or "").strip()

    if not raw_group:
        raw_group = DEFAULT_TELEGRAM_CHANNEL_ID
    elif raw_group.lower() in ("none", "off", "false", "0"):
        raw_group = ""

    chat_ids = []
    for raw in (raw_chat, raw_group):
        for cid in raw.split(","):
            cid = cid.strip()
            if cid and cid not in chat_ids:
                chat_ids.append(cid)

    if not bot_token or not chat_ids:
        print("ℹ️ 텔레그램 환경변수 미설정으로 알림 전송을 건너뜁니다.")
        return

    github_user = os.environ.get("GITHUB_ACTOR", "adkan8927-a11y")
    github_repo = os.environ.get("GITHUB_REPOSITORY", "adkanbot").split("/")[-1]
    report_url = f"https://{github_user}.github.io/{github_repo}/reports/{report_date}_{mode}.html"

    msg_lines = [
        f"🔔 [데일리뉴스 ({mode}) 발행 완료]",
        f"📅 기준일: {report_date}",
        f"🔗 웹 리포트: {report_url}",
        "",
    ]
    if today_issues:
        msg_lines.append(MODE_TELEGRAM_ISSUE_HEADERS.get(mode, "🔥 TODAY ISSUE"))
        for idx, ti in enumerate(today_issues[:5], 1):
            msg_lines.append(f"{idx}. {ti['hashtag']} — {ti['summary']}")
    else:
        msg_lines.append("📝 주요 시황 요약:")
        msg_lines.append(report_md[:700] + "\n...")

    message = "\n".join(msg_lines)[:3900]
    api_url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    for idx, cid in enumerate(chat_ids):
        if idx > 0:
            time.sleep(0.4)
        for attempt in range(1, 4):
            try:
                r = requests.post(
                    api_url,
                    json={"chat_id": cid, "text": message, "disable_web_page_preview": True},
                    timeout=15,
                )
                if r.status_code == 200:
                    print(f"✅ 텔레그램 알림 전송 성공 ({cid})" + (f" [재시도 {attempt}/3]" if attempt > 1 else ""))
                    break
                body_snip = (r.text or "").replace(bot_token, "***")[:180]
                if r.status_code == 429 or r.status_code >= 500:
                    wait_sec = 1.5 * attempt
                    if r.status_code == 429:
                        try:
                            wait_sec = max(wait_sec, float(r.json().get("parameters", {}).get("retry_after", wait_sec)))
                        except Exception:
                            pass
                    print(f"⚠️ 텔레그램 일시 오류 ({cid}, HTTP {r.status_code}, 시도 {attempt}/3): {body_snip}")
                    if attempt < 3:
                        time.sleep(min(wait_sec, 10.0))
                        continue
                else:
                    print(f"❌ 텔레그램 전송 실패 ({cid}): HTTP {r.status_code} | {body_snip}")
                    break
            except Exception as e:
                err_msg = str(e).replace(bot_token, "***")
                print(f"⚠️ 텔레그램 전송 오류 ({cid}, 시도 {attempt}/3): {err_msg}")
                if attempt < 3:
                    time.sleep(1.5 * attempt)


def run_pipeline(
    mode: str = "장전",
    extra_args: list = None,
    start_opt: str = None,
    end_opt: str = None,
    dry_run: bool = False,
    no_telegram: bool = False,
    output_override: str = None,
):
    t0 = time.time()
    cfg = load_config()
    extra_args = extra_args or []

    start_time, end_time = resolve_time_window(mode, extra_args, start_opt, end_opt)
    target_date_str = end_time.strftime("%Y-%m-%d")

    print("=" * 60)
    print(f"📰 통합 데일리뉴스 파이프라인 시작 | 모드={mode} | 구간={start_time.strftime('%Y-%m-%d %H:%M')} ~ {end_time.strftime('%Y-%m-%d %H:%M')}")
    if dry_run:
        print("🧪 [DRY-RUN] reports/ 원본 미수정 · analytics 미수정 · 텔레그램 미전송")
    print("=" * 60)

    naver_id = os.environ.get("NAVER_CLIENT_ID", "")
    naver_secret = os.environ.get("NAVER_CLIENT_SECRET", "")
    gemini_key = os.environ.get("GEMINI_API_KEY", "")
    dart_key = os.environ.get("DART_API_KEY", "")
    gemini_model = cfg.get("gemini_model", "gemini-3.5-flash-lite")

    # 1. 검색 쿼리 수집 (25섹터 전용 쿼리)
    queries = []
    seen_q = set()
    for sec in cfg["sector_order"]:
        for q in cfg["sectors"].get(sec, {}).get("search_queries", []):
            if q not in seen_q:
                seen_q.add(q)
                queries.append(q)

    # 2. 멀티 소스 수집
    max_pages = 2 if mode in ("장후", "주말") else 1
    max_per_q = 12 if mode in ("장후", "주말") else 10
    naver_items = collect_naver_news(
        queries, start_time, end_time, naver_id, naver_secret,
        max_news_per_query=max_per_q, max_pages=max_pages, sleep_sec=0.06,
    )
    existing_links = {x["link"] for x in naver_items}
    existing_titles = {_norm_title_key(x["title"]) for x in naver_items}

    dom_rss_items = collect_domestic_rss(
        cfg.get("domestic_rss_feeds", []), start_time, end_time,
        existing_links=existing_links, existing_titles=existing_titles,
    )
    all_domestic = naver_items + dom_rss_items

    foreign_items = collect_foreign_rss(
        cfg.get("foreign_rss_feeds", []),
        cfg.get("foreign_prefilter_keywords", []),
        start_time,
        end_time,
        mode=mode,
        gemini_api_key=gemini_key,
        gemini_model=gemini_model,
        translate_max=int(cfg["thresholds"].get("foreign_translate_max", 60)),
    )

    dart_items = collect_dart_disclosures(
        dart_key, start_time, end_time,
        max_items=int(cfg["thresholds"].get("dart_max_items", 8)),
    )

    if not all_domestic and not foreign_items and not dart_items:
        print("ℹ️ 수집된 뉴스가 0건입니다. 빈 리포트 덮어쓰기를 방지하고 종료합니다.")
        return None

    # 3. 임베딩 모델 로딩 + 1차 라우팅/랭킹/디듀프
    print(f"🧠 임베딩 모델 로딩 중 ({cfg['embedding_model']})...")
    embed_model = SentenceTransformer(cfg["embedding_model"])
    kw_db = build_keyword_embeddings(embed_model, cfg)

    stage1_items, s1_stats, keyword_hits = route_and_rank(
        all_domestic, foreign_items, dart_items, embed_model, kw_db, cfg, mode=mode
    )
    if not stage1_items:
        print("ℹ️ 1차 필터 통과 기사가 0건입니다. 기존 파일을 유지하고 종료합니다.")
        return None

    # 4. 직전 리포트 직접 대조 + 2차 LLM 문맥 중복 제거 + TODAY ISSUE 5줄
    prev_headlines, prev_urls, prev_name = load_previous_headlines(REPORTS_DIR, mode, target_date_str)
    if prev_headlines:
        print(f"🔎 [기반영 대조] 직전 리포트 '{prev_name}' 헤드라인 {len(prev_headlines)}건 로드 완료")

    final_items, today_issues, llm_meta = curate_and_dedup_with_llm(
        stage1_items, prev_headlines, prev_name, mode, gemini_key, gemini_model,
        embed_model=embed_model, prev_urls=prev_urls,
    )
    if not final_items:
        print("⚠️ 최종 선별 기사가 0건입니다. 1차 결과로 폴백합니다.")
        final_items = stage1_items

    # 5. 마크다운 렌더링 & 저장
    report_md = render_markdown_report(
        mode, start_time, end_time, final_items, today_issues, cfg["sector_order"]
    )

    tc = Counter(x["tier"] for x in final_items)
    n_tot = len(final_items)
    hi_pct = (tc["T1"] + tc["S"] + tc["T2"]) / max(n_tot, 1) * 100
    elapsed = time.time() - t0
    print(
        f"✨ 최종 리포트 완성: {n_tot}건 | T1={tc['T1']}, S={tc['S']}, T2={tc['T2']} "
        f"(T1+2+S {hi_pct:.1f}%), T3={tc['T3']}, T4={tc['T4']} | "
        f"외신={sum(1 for x in final_items if x.get('is_foreign'))}건, DART={sum(1 for x in final_items if x.get('is_dart'))}건 | "
        f"소요={elapsed:.1f}s"
    )

    if output_override:
        out_path = Path(output_override)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(report_md, encoding="utf-8")
        print(f"💾 지정 경로 저장 완료: {out_path}")
    elif not dry_run:
        out_path = REPORTS_DIR / f"{target_date_str}_{mode}.md"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(report_md, encoding="utf-8")
        print(f"💾 최종 보고서 저장 완료: {out_path}")

        # 종료 시 1회 analytics 일괄 반영
        flush_keyword_analytics(keyword_hits, target_date_str)

        if not no_telegram:
            send_telegram_alert(report_md, today_issues, target_date_str, mode)
    else:
        print("🧪 [DRY-RUN 완료] 실제 파일 저장 및 텔레그램 전송을 생략했습니다.")

    return {
        "mode": mode,
        "date": target_date_str,
        "total": n_tot,
        "hi_pct": round(hi_pct, 1),
        "tier_counts": dict(tc),
        "s1_stats": s1_stats,
        "llm_meta": llm_meta,
        "elapsed_sec": round(elapsed, 1),
        "report_md": report_md,
    }


def main(default_mode: str = "장전", argv=None):
    parser = argparse.ArgumentParser(description="통합 데일리 뉴스 파이프라인 (news_pipeline.py)")
    parser.add_argument("--mode", choices=["장전", "장중", "장후", "주말"], default=default_mode)
    parser.add_argument("--start", default=None, help="시작 시각 (YYYY-MM-DD HH:MM)")
    parser.add_argument("--end", default=None, help="종료 시각 (YYYY-MM-DD HH:MM)")
    parser.add_argument("--dry-run", action="store_true", help="reports/ 미수정 · 텔레그램 미전송")
    parser.add_argument("--no-telegram", action="store_true", help="텔레그램 전송 생략")
    parser.add_argument("--output", default=None, help="결과 마크다운 별도 저장 경로")
    args, extra = parser.parse_known_args(argv)

    run_pipeline(
        mode=args.mode,
        extra_args=extra,
        start_opt=args.start,
        end_opt=args.end,
        dry_run=args.dry_run,
        no_telegram=args.no_telegram,
        output_override=args.output,
    )


if __name__ == "__main__":
    main()
