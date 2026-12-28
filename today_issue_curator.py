#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
2차 LLM 문맥 중복 제거 + 신규/기반영 판별 + TODAY ISSUE 5줄 큐레이터 (today_issue_curator.py)
- Gemini 3.5 Flash-Lite 단일 1회 호출 (추가 호출 0회)
- 직전 리포트(reports/ + reports/YYYY-MM/ 폴백) 직접 대조로 기반영(재탕) 판별 (data_cache 비의존)
- 파이썬 후처리 안전장치 3줄:
  1) 공시/DART/자사주/유증/수주/임상/FDA 기업명·금액 불일치 거부
  2) 그룹 내 최고 티어(T1 > S > T2 > T3 > T4) 자동 승격
  3) 단독 환율·금리·정책분석 및 타 섹터 오병합 보호 + 장애 시 1차 결과 자동 폴백
"""

import os
import re
import json
import time
from pathlib import Path
import requests
import torch

from news_ranker import TIER_RANK, has_financial_amount

MODE_CURATION_GUIDES = {
    "장전": "오늘 장 개장 전 투자자가 반드시 봐야 할 **서로 다른 핵심 줄기 5개**를 선정하세요 (밤사이 미국장·외신·아침 단독/수주·정책 중심).",
    "장중": "장중 실시간으로 부각되어 당일 수급·변동성에 직결되는 **서로 다른 핵심 이슈 5개**를 선정하세요.",
    "장후": "오늘 장 마감 이후~저녁 구간에 부각되어 **내일 장 개장 시 체크해야 할 서로 다른 핵심 이슈 5개**를 선정하세요 (장 마감 후 DART 대형 공시·수주·시간외 재료·내일 장 영향 정책 중심).",
    "주말": "주말 사이(금 저녁~일요일)에 나온 이슈 중 **월요일 장 개장 시 체크해야 할 서로 다른 핵심 이슈 5개**를 선정하세요.",
}

CORPORATE_EVENT_PAT = re.compile(
    r"(DART공시|공시|자사주|소각|유상증자|무상증자|전환사채|수주|공급계약|본계약|임상|FDA|품목허가|기술이전|공개매수|블록딜|합병|인수)"
)
MACRO_STANDALONE_PAT = re.compile(
    r"(원·?달러|환율|달러화|FX스와프|국고채|채권금리|기준금리|금통위|위안화|엔화)"
)
AMOUNT_TOKEN_PAT = re.compile(r"\d+(?:,\d+)*(?:\.\d+)?\s*(?:조|억|만)\s*(?:원|달러|弗)?")


def _extract_leading_entity(title: str) -> str:
    """제목 앞쪽 핵심 기업/주체 명사 추출 (예: '[DART공시] 삼성전자, ...' -> '삼성전자')."""
    t = re.sub(r"^(\[[^\]]+\]|［[^］]+］)\s*", "", title or "").strip()
    t = re.sub(r"^['\"‘“]+", "", t)
    m = re.match(r"^([가-힣A-Za-z0-9&·]{2,14})(?:[,·\s의은는이가을를]|$)", t)
    return m.group(1).lower() if m else ""


def _extract_amount_tokens(title: str):
    return {re.sub(r"\s+", "", x) for x in AMOUNT_TOKEN_PAT.findall(title or "")}


def load_previous_headlines(reports_dir: Path, mode: str, target_date_str: str, max_items: int = 95):
    """
    Git에 커밋된 직전 리포트(reports/ 및 reports/YYYY-MM/ 폴백)에서 헤드라인·URL을 읽어옵니다.
    - 장전 실행 시: 직전 장후.md (월요일이면 직전 주말.md 우선 포함)
    - 장후 실행 시: 당일 장전.md
    반환: (headlines_list, urls_set, prev_filename)
    """
    reports_dir = Path(reports_dir)
    if not reports_dir.exists():
        return [], set(), ""

    if mode == "장전":
        wanted_types = ("장후", "주말")
    elif mode == "장후":
        wanted_types = ("장전",)
    elif mode == "장중":
        wanted_types = ("장전",)
    else:
        return [], set(), ""

    candidates = []
    for wt in wanted_types:
        for pat in (f"*_{wt}.md", f"202*-*/*_{wt}.md"):
            for p in reports_dir.glob(pat):
                m = re.match(r"^(\d{4}-\d{2}-\d{2})_(.+)\.md$", p.name)
                if not m:
                    continue
                fdate, ftype = m.group(1), m.group(2)
                # 장전은 target_date 이전(<= 전일) 리포트, 장후/장중은 당일(<= target_date) 장전
                if mode == "장전" and fdate >= target_date_str:
                    continue
                if mode in ("장후", "장중") and fdate > target_date_str:
                    continue
                candidates.append((fdate, 1 if ftype == "장후" else 0, p))

    if not candidates:
        return [], set(), ""

    candidates.sort(key=lambda x: (x[0], x[1]), reverse=True)
    chosen_path = candidates[0][2]

    headlines = []
    urls = set()
    try:
        text = chosen_path.read_text(encoding="utf-8", errors="ignore")
        cur_sec = ""
        for raw_ln in text.splitlines():
            ln = raw_ln.strip()
            if ln.startswith("### "):
                cur_sec = ln[4:].strip()
                continue
            m = re.match(r"^\*\s+\[(.+?)\]\((https?://[^\s)]+)\)", ln)
            if m:
                t = re.sub(r"^🔁\s*[\[［]기반영[\]］]\s*", "", m.group(1)).strip()
                u = m.group(2).strip()
                headlines.append(f"[{cur_sec}] {t}")
                urls.add(u)
                if len(headlines) >= max_items:
                    break
    except Exception:
        return [], set(), ""

    return headlines, urls, chosen_path.name


def _fallback_today_issues(items, max_n: int = 5):
    """LLM 장애 시 Value Score 상위(서로 다른 섹터 우선) 자동 폴백."""
    picked = []
    used_secs = set()
    ordered = sorted(items, key=lambda x: x.get("rank_score", 0.0), reverse=True)
    for it in ordered:
        if it.get("novelty") == "priced_in":
            continue
        if it["sector"] in used_secs and len(picked) < max_n:
            continue
        used_secs.add(it["sector"])
        picked.append({
            "hashtag": f"#{it['sector'].replace(' ', '').replace('/', ' #')}",
            "summary": it["title"],
            "title": it["title"],
            "link": it["link"],
            "tier": it["tier"],
            "domain": it["domain"],
        })
        if len(picked) >= max_n:
            break
    return picked


def curate_and_dedup_with_llm(
    stage1_items,
    prev_headlines,
    prev_report_name: str,
    mode: str,
    gemini_api_key: str,
    gemini_model: str = "gemini-3.5-flash-lite",
    embed_model=None,
    prev_urls=None,
):
    """
    단일 Gemini 호출 + 파이썬 안전장치 4줄을 적용해 최종 기사 리스트와 TODAY ISSUE 5줄을 반환합니다.
    """
    prev_urls = prev_urls or set()
    if not stage1_items:
        return [], [], {"llm_called": False, "dup_drops": 0, "noise_drops": 0, "priced_in": 0, "guard_rescues": 0}

    if not gemini_api_key:
        print("⚠️ GEMINI_API_KEY 미설정 → 1차 임베딩 결과 + Value Score 폴백 적용")
        return stage1_items, _fallback_today_issues(stage1_items), {
            "llm_called": False, "dup_drops": 0, "noise_drops": 0, "priced_in": 0, "guard_rescues": 0
        }

    # 후보 목록 포맷 (최대 110건으로 토큰 안전 제어)
    cand_lines = []
    for idx, it in enumerate(stage1_items, 1):
        src_tag = f"{'외신/' if it.get('is_foreign') else ''}{it['tier']}:{it['domain']}"
        desc_snip = re.sub(r"\s+", " ", it.get("desc", ""))[:85]
        cand_lines.append(f"[#{idx}] [{it['sector']}] ({src_tag}) {it['title']} | {desc_snip}")

    prev_block = ""
    if prev_headlines:
        prev_numbered = [f"[P{i}] {h}" for i, h in enumerate(prev_headlines, 1)]
        prev_block = f"""
[직전 리포트 ({prev_report_name}) 등재 기사 전체 목록 — 기반영 1:1 대조 전용]
{chr(10).join(prev_numbered)}
"""

    curation_guide = MODE_CURATION_GUIDES.get(
        mode,
        "투자자가 반드시 봐야 할 **서로 다른 핵심 이슈 5개**를 선정하세요.",
    )

    prompt = f"""당신은 한국 주식시장 수석 데스크 편집장입니다.
아래는 `{mode}` 1차 필터 통과 뉴스 후보 목록 전체({len(stage1_items)}건)입니다.
오직 **입력된 번호(#1~#{len(stage1_items)})만** 사용하여 아래 4가지 작업을 순수 JSON으로 한 번에 수행하세요.

[작업 1: dedup_groups — 문맥 기반 동일 사건 중복 제거]
- **같은 섹터 내**에서 제목 표현만 다르고 **동일한 단일 사건·발표·지수 마감·정책 결정**을 다루는 기사는 한 그룹으로 묶고 대표 1건(`keep_id`)만 남기세요.
- `keep_id` 우선순위: ① T1/S/T2 상위 티어 언론사 ② 구체적 금액·수치 포함 ③ 명확한 제목
- **절대 합치지 말 것**:
  1) 서로 다른 기업의 공시·자사주·유상증자·수주·임상·실적 기사
  2) **환율·달러·국고채·금리 단독 기사**와 증시 마감(`코스피 마감`, `뉴욕마감`) 기사
  3) 같은 테마라도 **세부 팩트·대상·관점이 다른 기사**(예: 시신 교환 vs 합의 위반, 메모리 고점 경고 vs 뉴욕 반도체 하락, 옵션만기 vs ETF 폐쇄)
  4) 서로 다른 섹터 기사(단, 동일한 뉴욕증시 마감 시황이 겹친 경우만 예외 허용)

[작업 2: noise_drops — 주식/거시/산업과 명백히 무관한 잡음 제거]
- 날씨, 단순 연예/스포츠/가십, 대학 경진대회, 지역 특산품, 단순 에세이·칼럼 등 명백한 잡음만 신중히 지정하세요. (`[DART공시]`는 절대 제거 금지)

[작업 3: priced_in_items — 직전 리포트와 1:1 동일 사건 기반영 판별 (엄격)]
- 오직 위 `[직전 리포트]` `[P1]~[P{len(prev_headlines)}]` 목록에 **구체적으로 동일한 기업·동일한 사건·동일한 수치**가 이미 등재된 경우에만 `priced_in_items`에 `{{"id": 후보번호, "prev_idx": P번호}}` 쌍으로 넣으세요.
- **절대 넣지 말 것**: 직전 리포트 목록에 대응하는 `[P번호]`가 없는 기사, 같은 업종이지만 다른 기업/다른 팩트인 기사, 해외 외신(`[외신·...]`), 밤사이 새로 나온 미국장 마감(`[뉴욕 마감]`)·환율·정책·수주 기사.
- 확실한 1:1 대응이 없으면 빈 배열 `[]`을 반환하세요. 추측으로 넣지 마세요.

[작업 4: today_issues — `{mode}` 핵심 5줄 요약]
- `drop_ids`, `noise_drops`, `priced_in_items`를 제외한 살아남은 **신규** 기사 중 {curation_guide}
- **반드시 서로 다른 섹터 5개**로 다양하게 구성하세요. (같은 섹터 중복 금지)
- **규모·파급력 우선순위 (장전·장후 공통)**:
  - **1순위 (대형 테마/섹터 파급)**: 정부 대형 정책·인프라(전력망/HVDC·반도체 클러스터 등), 글로벌 빅테크·삼성전자·SK하이닉스·현대차·방산 대형주 등 **여러 관련주가 동반 부각될 큰 줄기**
  - **2순위 (초대형 계약·대형주 공시)**: 수천억~조 단위 수주·공급계약·기술이전·법안 시행 및 **시총 1조원+ 초대형주 핵심 공시**(대형주 담보제공·소각·M&A 포함)
  - **3순위 (중소형 개별주·소형 공시)**: 중소형 개별주 단일 납품·시총 5,000억원 미만 단발 `[DART공시]`(단순 소각·담보 등)는 **1·2순위가 부족할 때만** 채우세요.
{prev_block}
[후보 기사 목록]
{chr(10).join(cand_lines)}

[출력 JSON 양식 — 부연설명 없이 순수 JSON만 반환]
{{
  "dedup_groups": [
    {{"keep_id": 1, "drop_ids": [2], "reason": "동일 사건 사유"}}
  ],
  "noise_drops": [
    {{"id": 10, "reason": "잡음 사유"}}
  ],
  "priced_in_items": [
    {{"id": 3, "prev_idx": 12}}
  ],
  "today_issues": [
    {{"id": 1, "hashtag": "#태그1 #태그2", "summary": "수치 포함 1줄 핵심 요약"}}
  ]
}}"""

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{gemini_model}:generateContent?key={gemini_api_key}"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.1,
            "maxOutputTokens": 8192,
            "responseMimeType": "application/json",
        },
    }

    llm_res = None
    t0 = time.time()
    for attempt in range(2):
        try:
            r = requests.post(url, json=payload, timeout=60)
            if r.status_code == 200:
                txt = r.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
                m = re.search(r"\{.*\}", txt, re.DOTALL)
                if m:
                    llm_res = json.loads(m.group(0))
                    break
            else:
                print(f"⚠️ LLM 큐레이션 HTTP {r.status_code} (시도 {attempt+1}/2)")
        except Exception as e:
            print(f"⚠️ LLM 큐레이션 오류 (시도 {attempt+1}/2): {e}")
        time.sleep(2)

    if not isinstance(llm_res, dict):
        print("⚠️ LLM 응답 파싱 실패 → 1차 임베딩 결과 + Value Score 폴백 적용")
        return stage1_items, _fallback_today_issues(stage1_items), {
            "llm_called": False, "dup_drops": 0, "noise_drops": 0, "priced_in": 0, "guard_rescues": 0
        }

    llm_sec = time.time() - t0
    valid_n = len(stage1_items)
    drop_ids = set()
    guard_rescues = 0
    dup_drops = 0
    noise_drops = 0

    # ==========================================================
    # ⚠️ 파이썬 후처리 안전장치 3줄
    # ==========================================================
    for grp in llm_res.get("dedup_groups", []):
        kid = grp.get("keep_id")
        raw_dids = grp.get("drop_ids", [])
        if not isinstance(kid, int) or not (1 <= kid <= valid_n):
            continue
        group_ids = [kid] + [d for d in raw_dids if isinstance(d, int) and 1 <= d <= valid_n and d != kid]
        group_ids = list(dict.fromkeys(group_ids))
        if len(group_ids) < 2:
            continue

        # [안전장치 2] 최고 티어 자동 승격 (T1 > S > T2 > T3 > T4, 동티어 시 금액명시·rank_score 우선)
        def _keep_key(idx_1based):
            it = stage1_items[idx_1based - 1]
            return (
                -TIER_RANK.get(it["tier"], 4),
                1 if has_financial_amount(it["title"]) else 0,
                it.get("rank_score", 0.0),
            )

        best_kid = max(group_ids, key=_keep_key)
        keep_item = stage1_items[best_kid - 1]
        keep_ent = _extract_leading_entity(keep_item["title"])
        keep_amts = _extract_amount_tokens(keep_item["title"])

        for did in group_ids:
            if did == best_kid or did in drop_ids:
                continue
            cand_item = stage1_items[did - 1]

            # [안전장치 1] 기업 공시/수주/자사주/유증/임상/FDA — 기업명 또는 금액 불일치 시 삭제 거부
            if cand_item.get("is_dart") or CORPORATE_EVENT_PAT.search(cand_item["title"]):
                cand_ent = _extract_leading_entity(cand_item["title"])
                cand_amts = _extract_amount_tokens(cand_item["title"])
                if cand_ent and keep_ent and cand_ent != keep_ent:
                    guard_rescues += 1
                    continue
                if cand_amts and keep_amts and not (cand_amts & keep_amts):
                    guard_rescues += 1
                    continue

            # [안전장치 3] 단독 환율·금리·국고채 기사 보호 & 타 섹터 오병합 거부
            if MACRO_STANDALONE_PAT.search(cand_item["title"]) and not MACRO_STANDALONE_PAT.search(keep_item["title"]):
                guard_rescues += 1
                continue
            if cand_item["sector"] != keep_item["sector"]:
                cross_allowed = {cand_item["sector"], keep_item["sector"]} == {"국제 - 미국", "미중패권전쟁"}
                if not cross_allowed:
                    guard_rescues += 1
                    continue

            drop_ids.add(did)
            dup_drops += 1

    # 잡음 제거 (DART 공시 및 T1/S 대형 촉매 기사 보호)
    for nd in llm_res.get("noise_drops", []):
        nid = nd.get("id")
        if not isinstance(nid, int) or not (1 <= nid <= valid_n) or nid in drop_ids:
            continue
        it = stage1_items[nid - 1]
        if it.get("is_dart") or (it["tier"] in ("T1", "S") and CORPORATE_EVENT_PAT.search(it["title"])):
            guard_rescues += 1
            continue
        drop_ids.add(nid)
        noise_drops += 1

    # [안전장치 4] 기반영 배지 검증 — URL 일치 자동 태깅 + LLM (id, prev_idx) 임베딩 실측 검증
    priced_in_set = set()
    # 4-a) 직전 리포트와 URL이 100% 동일한 기사는 확정 기반영
    for idx, it in enumerate(stage1_items, 1):
        if idx in drop_ids:
            continue
        if it.get("link") in prev_urls or it.get("originallink") in prev_urls:
            priced_in_set.add(idx)

    # 4-b) LLM 기반영 후보를 직전 리포트 원문과 코사인 유사도로 검증 (환각 기반영 원천 차단)
    raw_pi = llm_res.get("priced_in_items", [])
    if prev_headlines and raw_pi:
        prev_clean_titles = [re.sub(r"^\[[^\]]+\]\s*", "", h).strip() for h in prev_headlines]
        cand_embs = None
        prev_embs = None
        if embed_model is not None:
            cand_embs = embed_model.encode(
                [it["title"] for it in stage1_items],
                convert_to_tensor=True,
                normalize_embeddings=True,
                batch_size=64,
                show_progress_bar=False,
            )
            prev_embs = embed_model.encode(
                prev_clean_titles,
                convert_to_tensor=True,
                normalize_embeddings=True,
                batch_size=64,
                show_progress_bar=False,
            )

        for entry in raw_pi:
            if not isinstance(entry, dict):
                continue
            pid = entry.get("id")
            p_idx = entry.get("prev_idx")
            if not isinstance(pid, int) or not (1 <= pid <= valid_n) or pid in drop_ids:
                continue
            if not isinstance(p_idx, int) or not (1 <= p_idx <= len(prev_headlines)):
                guard_rescues += 1
                continue
            it = stage1_items[pid - 1]
            # 임베딩 유사도 검증 (외신은 0.68, 국내는 0.56 이상일 때만 확정)
            if cand_embs is not None and prev_embs is not None:
                sim = float(torch.dot(cand_embs[pid - 1], prev_embs[p_idx - 1]))
                min_sim = 0.68 if it.get("is_foreign") else 0.56
                if sim < min_sim:
                    guard_rescues += 1
                    continue
            priced_in_set.add(pid)

    final_items = []
    for idx, it in enumerate(stage1_items, 1):
        if idx in drop_ids:
            continue
        cp = dict(it)
        cp["novelty"] = "priced_in" if idx in priced_in_set else "new"
        final_items.append(cp)

    # TODAY ISSUE 검증 (실제 살아남은 신규 기사 URL만 100% 매칭; 기반영 제외 + 섹터당 최대 1건 강제)
    today_issues = []
    used_ti_ids = set()
    used_ti_secs = set()
    deferred_ti = []
    for ti in llm_res.get("today_issues", []):
        tid = ti.get("id")
        if not isinstance(tid, int) or not (1 <= tid <= valid_n):
            continue
        if tid in drop_ids or tid in used_ti_ids or tid in priced_in_set:
            continue
        it = stage1_items[tid - 1]
        used_ti_ids.add(tid)
        entry = {
            "hashtag": str(ti.get("hashtag", "")).strip() or f"#{it['sector'].replace(' ', '')}",
            "summary": str(ti.get("summary", "")).strip() or it["title"],
            "title": it["title"],
            "link": it["link"],
            "tier": it["tier"],
            "domain": it["domain"],
        }
        if it["sector"] in used_ti_secs:
            deferred_ti.append(entry)
            continue
        used_ti_secs.add(it["sector"])
        today_issues.append(entry)
        if len(today_issues) >= 5:
            break

    # 섹터 중복 제외 후 5줄 미만이면 남은 상위 신규 기사(다른 섹터 우선 → deferred)로 보충
    if len(today_issues) < 5 and final_items:
        used_links = {x["link"] for x in today_issues}
        for fb in _fallback_today_issues(final_items, max_n=8):
            if fb["link"] not in used_links:
                today_issues.append(fb)
                used_links.add(fb["link"])
                if len(today_issues) >= 5:
                    break
        if len(today_issues) < 5:
            for entry in deferred_ti:
                if entry["link"] not in used_links:
                    today_issues.append(entry)
                    used_links.add(entry["link"])
                    if len(today_issues) >= 5:
                        break

    meta = {
        "llm_called": True,
        "llm_sec": round(llm_sec, 1),
        "dup_drops": dup_drops,
        "noise_drops": noise_drops,
        "priced_in": sum(1 for x in final_items if x.get("novelty") == "priced_in"),
        "guard_rescues": guard_rescues,
    }
    print(
        f"🤖 [2차 LLM 정리 완료] ({llm_sec:.1f}s) 중복 -{dup_drops}, 잡음 -{noise_drops}, "
        f"안전장치 구제 {guard_rescues}건, 기반영 태깅 {meta['priced_in']}건 → 최종 {len(final_items)}건 / TODAY ISSUE {len(today_issues)}줄"
    )
    return final_items, today_issues, meta
