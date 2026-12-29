#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
뉴스 라우팅 · P3+ 5계층 가치점수 랭킹 · 1차 임베딩 디듀프 모듈 (news_ranker.py)
- 25섹터 (부동산 → 건설 / 인프라 통합)
- P3+ 5계층 티어 (T1 / S 전문지 / T2 / T3 / T4) + 콘텐츠 기반 무조건 하드컷
- Title 중심 섹터 보정 (full_text 섹터 납치 방지)
- 1차 2단계 임베딩 디듀프 (동일 섹터 0.60 / 본문보조 0.54+0.68, 전역 0.64) + 기획 시리즈 섹터당 1건
- 포화(T1+T2+S >= 2) 시 무촉매 T4만 제외 (보석 기사·단독·금액·공시 100% 보존)
"""

import re
import urllib.parse
from collections import Counter
import torch

# 콘텐츠 기반 무조건 차단 패턴 (언론사 티어 무관)
CONTENT_HARD_CUT_PAT = re.compile(
    r"(\[사설|［사설|\[칼럼|［칼럼|\[시론|［시론|\[기고|［기고|\[오피니언|［오피니언|"
    r"\[논설실|［논설실|\[논현광장|［논현광장|\[데스크|［데스크|\[기자수첩|［기자수첩|"
    r"데스크\s*칼럼|기자수첩|증시산책|마켓뷰|오피니언|"
    r"증시\s*프리즘|더페어\s*돋보기|심층분석|시사천국|바이오\s*브리프|더밸류\s*브리핑|'클릭'\s*증시|거래소\s*외국인|"
    r"오늘의\s*금값|금값시세|금시세|순금·?18k|18k·?백금|파킹통장|장학금|할인\s*행사|"
    r"\[포토\]|［포토］|카드뉴스|인사발령|\[부고\]|\[부음\]|\[동정\]|시정\s*소식|"
    r"소식\s*외$|소식\s*外$|유튜브\s*누적\s*조회수|"
    r"지방흡입|다이어트|체중\s*감량\s*후기|연예인\s*인증|"
    r"위클리오늘|사천시|창녕군|나주시|경남도|군청|구청)",
    re.I,
)

# 고가치 촉매·수치 패턴
CATALYST_PAT = re.compile(
    r"(\d+(?:,\d+)*(?:\.\d+)?\s*(?:조|억|만)?\s*(?:원|달러|弗|엔|유로)|\d+(?:\.\d+)?%|"
    r"단독|수주|공급계약|본계약|우선협상|FDA|임상\s*[123전]?상|품목허가|가속승인|IND|기술이전|"
    r"양산|시제품|증설|MOU|IPO|상장|자사주|유상증자|무상증자|공개매수|블록딜|합병|인수|"
    r"수출통제|고율\s*관세|기준금리|FOMC|CPI|PCE|PPI|역대\s*최대|최초\s*개발|최초\s*인도|DART공시)"
)

FINANCIAL_AMT_PAT = re.compile(r"\d+(?:,\d+)*(?:\.\d+)?\s*(?:조|억|만)?\s*(?:원|달러|弗|엔|유로)")
# 블랙스완 돌발 지정학 위기 직통 패스트트랙 (국가명 고정 없이 주요국·중동 산유국 위기 포착)
GEO_CRISIS_PAT = re.compile(
    r"(공습|폭격|침공|군사\s*작전|군사시설\s*파괴|선전포고|전쟁\s*발발|전면전|해상\s*봉쇄|송유관\s*피격|원유\s*시설\s*공격|유엔\s*안보리|외교관\s*추방|계엄)"
)
GEO_MAJOR_ACTOR_PAT = re.compile(
    r"(미국|美|미군|트럼프|(?<![가-힣])미(?=[,\s·\-])|중국|中|(?<![가-힣])중(?=[,\s·\-])|러시아|(?<![가-힣])러(?=[,\s·\-])|"
    r"대만|북한|중동|이란|이스라엘|사우디|UAE|카타르|이라크|예멘|후티|원유|유가|송유관|해협|호르무즈|홍해|OPEC|나토|NATO|유엔|안보리)"
)
TIER_RANK = {"T1": 1, "S": 2, "T2": 3, "T3": 4, "T4": 5}


def _geopolitics_bypass_sector(title: str) -> str:
    t = title or ""
    if not (GEO_CRISIS_PAT.search(t) and GEO_MAJOR_ACTOR_PAT.search(t)):
        return ""
    if any(k in t for k in ("원유", "유가", "송유관", "OPEC", "정유시설")):
        return "원자재"
    if any(k in t for k in ("우크라", "러시아")) and not any(k in t for k in ("쿠바", "중국", "中", "중동", "이란", "사우디")):
        return "국제 - 유럽"
    if any(k in t for k in ("대만 침공", "대만 해협", "남중국해")):
        return "미중패권전쟁"
    return "국제 - 그외"


def is_content_hard_cut(title: str) -> bool:
    return bool(CONTENT_HARD_CUT_PAT.search(title or ""))


def has_catalyst(title: str) -> bool:
    return bool(CATALYST_PAT.search(title or ""))


def has_financial_amount(title: str) -> bool:
    return bool(FINANCIAL_AMT_PAT.search(title or ""))


def extract_domains(link: str, orig_link: str = "", domain_hint: str = ""):
    doms = []
    if domain_hint:
        doms.append(domain_hint.lower())
    for u in (orig_link, link):
        if not u:
            continue
        try:
            p = urllib.parse.urlparse(u)
            netloc = (p.netloc or "").lower()
            if "news.naver.com" in netloc:
                m = re.search(r"/article/(\d{3})/", p.path)
                if m:
                    doms.append(f"naver:{m.group(1)}")
                continue
            host = re.sub(r"^(www|m|n|news|biz|kr|kor)\.", "", netloc)
            parts = host.split(".")
            if len(parts) >= 3 and parts[-2] in ("co", "or", "go", "ac", "ne"):
                doms.append(".".join(parts[-3:]))
            elif len(parts) >= 2:
                doms.append(".".join(parts[-2:]))
            elif host:
                doms.append(host)
        except Exception:
            pass
    return list(dict.fromkeys(doms))


def classify_publisher(link: str, orig_link: str, sector: str, pub_cfg: dict, domain_hint: str = ""):
    tier1 = set(pub_cfg.get("tier1", []))
    tier2 = set(pub_cfg.get("tier2", []))
    tier4 = set(pub_cfg.get("tier4", []))
    specialist = pub_cfg.get("specialist", {})

    doms = extract_domains(link, orig_link, domain_hint)
    for d in doms:
        if d in tier1:
            return "T1", d
    for d in doms:
        if d in specialist and sector in specialist[d]:
            return "S", d
    for d in doms:
        if d in tier2:
            return "T2", d
    for d in doms:
        if d in specialist:
            return "T3", d
    for d in doms:
        if d in tier4:
            return "T4", d
    return "T3", (doms[0] if doms else "unknown")


def series_prefix(title: str) -> str:
    """동일 기획 연재 접두사 추출 (예: [2026 현대차그룹 결산]③ -> '2026 현대차그룹 결산')"""
    # 외신 배지 [외신·CNBC] 는 시리즈 제한 대상 제외
    cleaned = re.sub(r"^\[외신·[^\]]+\]\s*", "", title or "")
    m = re.match(r"^\s*[\[［]([^\]］]{3,35})[\]］]", cleaned)
    if not m:
        return ""
    tag = re.sub(r"[①②③④⑤⑥⑦⑧⑨⑩\d상중하편부\-·\s]+$", "", m.group(1)).strip()
    if tag in (
        "단독", "속보", "종합", "뉴욕마감", "중국증시-마감", "도쿄증시-마감",
        "특징주", "외환", "외환-마감", "마켓", "DART공시", "기반영",
    ):
        return ""
    return tag if len(tag) >= 4 else ""


def adjust_sector_title_only(title: str, sector: str) -> str:
    """25섹터 Title 중심 정밀 보정 (full_text 본문 납치 방지, 부동산 → 건설 / 인프라 통합)."""
    t = (title or "").lower()

    if "[dart공시]" in t:
        return "M&A / 주요 공시"
    if any(k in t for k in ("코스피", "코스닥", "서킷브레이커", "마감시황", "증시 마감", "장마감")):
        return "경제 일반"
    if re.search(r"[\[［]\s*뉴욕\s*마감\s*[\]］]", t) or any(k in t for k in ("뉴욕증시", "s&p 500", "s&p500", "다우지수", "나스닥", "fomc", "연준", "미국 cpi", "미국 pce", "미국 ppi")):
        if not any(k in t for k in ("반도체만", "엔비디아", "필라델피아 반도체", "테슬라", "비트코인")):
            return "국제 - 미국"
    if any(k in t for k in ("자사주", "무상증자", "유상증자", "권리락", "공개매수", "경영권 분쟁", "블록딜", "공모주 청약", "전환사채")):
        if not any(k in t for k in ("미국", "연준", "fomc", "상법")):
            return "M&A / 주요 공시"
    if any(k in t for k in ("비트코인", "가상자산", "토큰증권", "sto", "이더리움", "리플", "스테이블코인", "cbdc", "업비트", "두나무")):
        return "코인 / STO"
    if any(k in t for k in ("스페이스x", "스타십", "스타링크", "누리호", "아르테미스", "우주항공청", "저궤도 위성", "우주데이터센터")):
        return "우주 / 항공"
    if any(k in t for k in ("휴머노이드", "협동로봇", "물류 로봇", "피지컬 ai", "피지컬ai", "오픈ai", "챗gpt", "앤트로픽", "딥시크", "로봇")):
        if not any(k in t for k in ("로보택시", "수술 로봇")):
            return "AI / 로봇"
    if any(k in t for k in ("반도체", "hbm", "dram", "d램", "낸드", "essd", "블랭크마스크", "euv", "엑시노스", "파운드리", "tsmc", "마이크론", "유리기판", "tc본더", "sk하이닉스")):
        if any(k in t for k in ("수출통제", "대중국", "대중 칩", "대중 제재")):
            return "미중패권전쟁"
        return "반도체"
    if any(k in t for k in ("배터리", "이차전지", "2차전지", "전고체", "양극재", "음극재", "lg에너지솔루션", "lg엔솔", "sk온", "삼성sdi", "lfp", "catl", "ess")):
        return "이차전지"
    if any(k in t for k in ("현대차", "기아", "완성차", "자율주행", "로보택시", "사이버캡", "fsd", "웨이모", "전기차")):
        return "자동차"
    if any(k in t for k in ("원전", "smr", "태양광", "해상풍력", "전력망", "변압기", "전력기기", "열병합", "가스복합")):
        return "전력 / 에너지"
    if any(k in t for k in ("조선", "해운", "lng선", "lng 운반선", "flng", "필리조선소", "함정 mro", "해운운임", "잠수함 수주", "kddx")):
        return "조선 / 해운"
    if any(k in t for k in ("방산", "k-방산", "k방산", "탄도미사일", "방사포", "k2 전차", "k9 자주포", "천궁", "천무", "방사청", "항공모함")):
        return "국방 / 방산"
    if any(k in t for k in ("유전자", "바이오", "신약", "임상", "치료제", "fda", "비만약", "위고비", "마운자로", "항암제", "바이오시밀러", "의료ai")):
        return "BIO / 의료AI"
    if any(k in t for k in ("호르무즈", "이란", "이스라엘", "헤즈볼라", "하마스", "닛케이", "일본은행", "boj")):
        if any(k in t for k in ("유가", "브렌트유", "wti", "원유", "금값")):
            return "원자재"
        return "국제 - 그외"
    if any(k in t for k in ("부동산", "아파트", "전세", "전월세", "주담대", "집값", "청약", "미분양", "토허제", "철도 지하화", "레미콘", "건설현장", "신공항", "네옴시티", "도시정비", "재건축")):
        return "건설 / 인프라"
    if any(k in t for k in ("양자컴", "양자암호", "광통신", "사이버보안", "개인정보 유출", "6g", "폴더블", "oled")):
        return "IT / 신기술"
    if any(k in t for k in ("미중", "대중 관세", "대중 칩", "대중 제재", "수출 통제", "수출통제", "희토류 통제", "트럼프 관세")):
        return "미중패권전쟁"
    return sector


def build_keyword_embeddings(embed_model, config: dict):
    kw_db = {}
    for sec in config["sector_order"]:
        phrases = config["sectors"].get(sec, {}).get("routing_phrases", [])
        if not phrases:
            kw_db[sec] = {"keywords": [], "embeddings": None}
            continue
        embs = embed_model.encode(phrases, convert_to_tensor=True, normalize_embeddings=True, show_progress_bar=False)
        kw_db[sec] = {"keywords": phrases, "embeddings": embs}
    return kw_db


def route_and_rank(
    domestic_items,
    foreign_items,
    dart_items,
    embed_model,
    kw_db: dict,
    config: dict,
    mode: str,
):
    """
    1단계 라우팅 + 2차 Title-Only 정합성 검증 + P3+ 5계층 랭킹 + 1차 임베딩 디듀프.
    반환: (stage1_items, stats_dict, keyword_hits)
    """
    th = config["thresholds"]
    sc_cfg = config["scoring"]
    pub_cfg = config["publishers"]
    sector_order = config["sector_order"]
    top_n = int(th.get("top_n_by_mode", {}).get(mode, 7))
    tier_weights = sc_cfg["tier_weights"]
    t4_cat_w = float(sc_cfg.get("t4_catalyst_weight", -0.04))
    cat_bonus = float(sc_cfg.get("catalyst_bonus", 0.06))
    max_series = int(th.get("max_series_per_sector", 1))
    sat_min_high = int(th.get("t4_saturation_min_high", 2))

    keyword_hits = []  # (best_sector, best_keyword, sim_score) — 원래 섹터 기준 1회 일괄 저장용
    content_cut_count = 0

    def _route_pool(items, threshold, skip_sectors):
        nonlocal content_cut_count
        routed = {sec: [] for sec in sector_order}
        valid = []
        for n in items:
            if is_content_hard_cut(n.get("title", "")):
                content_cut_count += 1
                continue
            valid.append(n)
        if not valid:
            return routed

        texts = [n["title"] + " " + n.get("desc", "")[:150] for n in valid]
        embs = embed_model.encode(texts, convert_to_tensor=True, normalize_embeddings=True, batch_size=64, show_progress_bar=False)

        for idx, n in enumerate(valid):
            emb = embs[idx]
            best_sec, best_kw, max_sc = None, None, 0.0
            for sec in sector_order:
                if sec in skip_sectors:
                    continue
                d = kw_db.get(sec)
                if not d or d["embeddings"] is None:
                    continue
                scores = torch.matmul(emb, d["embeddings"].T)
                top_val, top_i = torch.max(scores, dim=0)
                sc = float(top_val)
                if sc > max_sc:
                    max_sc = sc
                    best_sec = sec
                    best_kw = d["keywords"][int(top_i)]

            if best_sec and max_sc >= threshold:
                # 원래 키워드 소속 섹터(best_sec) 기준으로 히트 기록 (오염 방지)
                keyword_hits.append((best_sec, best_kw, max_sc))
                final_sec = adjust_sector_title_only(n["title"], best_sec)
                tier, dom = classify_publisher(
                    n.get("link", ""), n.get("originallink", ""), final_sec, pub_cfg, n.get("domain_hint", "")
                )
                cat_flag = has_catalyst(n["title"])
                tw = t4_cat_w if (tier == "T4" and cat_flag) else float(tier_weights.get(tier, 0.0))
                rank_score = max_sc + tw + (cat_bonus if cat_flag else 0.0)
                cp = dict(n)
                cp.update({
                    "orig_sector": best_sec,
                    "sector": final_sec,
                    "matched_keyword": best_kw,
                    "sim_score": max_sc,
                    "rank_score": rank_score,
                    "tier": tier,
                    "domain": dom,
                    "has_catalyst": cat_flag,
                })
                routed[final_sec].append(cp)
            else:
                # 블랙스완 지정학 위기 바이패스: 주요국(미·중·러)·중동 산유국 급변 사태는 T1/T2에 한해 임베딩 컷 통과
                geo_sec = _geopolitics_bypass_sector(n.get("title", ""))
                if geo_sec:
                    tier, dom = classify_publisher(
                        n.get("link", ""), n.get("originallink", ""), geo_sec, pub_cfg, n.get("domain_hint", "")
                    )
                    if tier in ("T1", "T2"):
                        tw = float(tier_weights.get(tier, 0.0))
                        eff_sc = max(max_sc, 0.66)
                        cp = dict(n)
                        cp.update({
                            "orig_sector": geo_sec,
                            "sector": geo_sec,
                            "matched_keyword": "지정학위기_직통",
                            "sim_score": max_sc,
                            "rank_score": eff_sc + tw + cat_bonus,
                            "tier": tier,
                            "domain": dom,
                            "has_catalyst": True,
                            "geo_bypass": True,
                        })
                        routed[geo_sec].append(cp)
        return routed

    r_dom = _route_pool(domestic_items, float(th["domestic_route"]), {"해외 이슈"})
    r_for = _route_pool(foreign_items, float(th["foreign_route"]), set())

    # 당일 DART 핵심 공시 병합 (M&A / 주요 공시 직통 — 시총 규모별 rank_score 차등!)
    for d_item in (dart_items or []):
        sec = d_item.get("force_sector", "M&A / 주요 공시")
        mcap_eok = int(d_item.get("corp_mcap_eok", 0) or 0)
        if mcap_eok >= 50000:      # 시총 5조원+ (삼전/하닉/현대차 등 대형주)
            d_rank = 1.18
        elif mcap_eok >= 10000:    # 시총 1조원+
            d_rank = 1.12
        elif mcap_eok >= 5000:     # 시총 5,000억원+
            d_rank = 1.06
        else:                      # 소형주/미확인 (본문 하단 보존, 상단 독점 방지)
            d_rank = 0.94
        cp = dict(d_item)
        cp.update({
            "orig_sector": sec,
            "sector": sec,
            "matched_keyword": "DART공시",
            "sim_score": 0.90,
            "title_sim": 0.90,
            "rank_score": d_rank,
            "tier": "T1",
            "domain": "dart.fss.or.kr",
            "has_catalyst": True,
            "is_dart": True,
        })
        r_dom.setdefault(sec, []).append(cp)

    # 2차 Title-Only 정합성 검증 + 포화 T4컷 + 기획 시리즈 1건 + 1차 2단계 임베딩 디듀프
    stage1_items = []
    global_links = set()
    global_t_embs = []
    emb_drops = 0
    t4_sat_drops = 0

    for sec in sector_order:
        merged = r_dom.get(sec, []) + r_for.get(sec, [])
        if not merged:
            continue
        t_embs = embed_model.encode(
            [x["title"] for x in merged],
            convert_to_tensor=True,
            normalize_embeddings=True,
            batch_size=64,
            show_progress_bar=False,
        )
        d_embs = embed_model.encode(
            [x["title"] + " " + x.get("desc", "")[:150] for x in merged],
            convert_to_tensor=True,
            normalize_embeddings=True,
            batch_size=64,
            show_progress_bar=False,
        )

        verified = []
        sec_kw_embs = kw_db.get(sec, {}).get("embeddings")
        for i, it in enumerate(merged):
            if it.get("is_dart"):
                it["title_sim"] = 0.90
            elif it.get("geo_bypass"):
                it["title_sim"] = max(it.get("sim_score", 0.0), 0.66)
            elif sec not in ("기타", "해외 이슈") and sec_kw_embs is not None:
                sc2 = float(torch.max(torch.matmul(t_embs[i], sec_kw_embs.T)))
                min_t2 = float(th["title_verify_rule"]) if it["sector"] != it["orig_sector"] else float(th["title_verify"])
                if sc2 < min_t2:
                    continue
                it["title_sim"] = sc2
            else:
                it["title_sim"] = it["sim_score"]
            it["_t_emb"] = t_embs[i]
            it["_d_emb"] = d_embs[i]
            verified.append(it)

        if not verified:
            continue

        verified.sort(key=lambda x: x["rank_score"], reverse=True)
        high_pool = sum(1 for x in verified if x["tier"] in ("T1", "T2", "S"))

        sec_kept = []
        used_series = Counter()
        dart_cap = 3 if mode == "장전" else 4
        dart_kept = 0
        for cand in verified:
            if cand["link"] in global_links:
                continue
            # DART 공시가 M&A / 주요 공시 슬롯을 독점하지 않도록 상한 제어 (일반 공시/M&A 기사 공존 보장)
            if cand.get("is_dart") and dart_kept >= dart_cap:
                continue
            # 포화 섹터(T1+T2+S >= 2)일 때만 무촉매 T4 제외
            if cand["tier"] == "T4" and (not cand["has_catalyst"]) and high_pool >= sat_min_high:
                t4_sat_drops += 1
                continue
            # 동일 기획 시리즈 섹터당 최대 1건
            sp = series_prefix(cand["title"])
            if sp and used_series[sp] >= max_series:
                continue

            # 1) 동일 섹터 Title-Only 디듀프 (0.60 / 본문 보조 0.54+0.68)
            is_dup = False
            for k_idx, kept in enumerate(sec_kept):
                # 서로 다른 DART 공시 기업은 절대 임베딩으로 합치지 않음
                if cand.get("is_dart") and kept.get("is_dart") and cand.get("corp_name") != kept.get("corp_name"):
                    continue
                tsim = float(torch.dot(cand["_t_emb"], kept["_t_emb"]))
                dsim = float(torch.dot(cand["_d_emb"], kept["_d_emb"]))
                if tsim >= float(th["dedup_sector_title"]) or (
                    tsim >= float(th["dedup_sector_title_assist"]) and dsim >= float(th["dedup_sector_desc"])
                ):
                    is_dup = True
                    emb_drops += 1
                    # 금액 명시 + 동급 이상 티어면 교체
                    if (
                        has_financial_amount(cand["title"])
                        and not has_financial_amount(kept["title"])
                        and TIER_RANK[cand["tier"]] <= TIER_RANK[kept["tier"]]
                    ):
                        sec_kept[k_idx] = cand
                    break
            if is_dup:
                continue

            # 2) 전역 Title-Only 디듀프 (0.64) — DART 공시는 타 섹터 뉴스와 별도 보존
            if (not cand.get("is_dart")) and global_t_embs:
                gmax = float(torch.max(torch.matmul(cand["_t_emb"], torch.stack(global_t_embs).T)))
                if gmax >= float(th["dedup_global_title"]):
                    emb_drops += 1
                    continue

            sec_kept.append(cand)
            if cand.get("is_dart"):
                dart_kept += 1
            if sp:
                used_series[sp] += 1
            global_links.add(cand["link"])
            global_t_embs.append(cand["_t_emb"])
            if len(sec_kept) >= top_n:
                break

        # 임베딩 텐서 제거(메모리/직렬화 깔끔화)
        for it in sec_kept:
            it.pop("_t_emb", None)
            it.pop("_d_emb", None)
        stage1_items.extend(sec_kept)

    stats = {
        "content_hard_cut": content_cut_count,
        "t4_sat_drops": t4_sat_drops,
        "emb_drops": emb_drops,
        "stage1_count": len(stage1_items),
    }
    print(
        f"🧹 [1차 라우팅·디듀프] 후보 {len(stage1_items)}건 "
        f"(콘텐츠컷 -{content_cut_count}, 포화T4컷 -{t4_sat_drops}, 임베딩중복 -{emb_drops})"
    )
    return stage1_items, stats, keyword_hits
