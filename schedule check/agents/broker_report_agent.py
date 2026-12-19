import os
import re
import json
import requests
import pandas as pd
from bs4 import BeautifulSoup
from datetime import datetime, timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent.parent
REPORTS_DIR = BASE_DIR / "reports"
REPORTS_DIR.mkdir(parents=True, exist_ok=True)
CSV_FILE = REPORTS_DIR / "broker_upgrades.csv"

class BrokerReportAgent:
    def __init__(self):
        self.naver_url = "https://finance.naver.com/research/company_list.naver"
        self.wise_url = "https://comp.wisereport.co.kr/earnings/e1020001.aspx?cmp_cd=005930&cn="
        self.headers = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"}

    def _convert_date_format(self, date_str: str) -> str:
        """YYYY-MM-DD -> YY/MM/DD (WiseReport format)"""
        try:
            dt = datetime.strptime(date_str, "%Y-%m-%d")
            return dt.strftime("%y/%m/%d")
        except:
            return ""
            
    def _convert_naver_date(self, date_str: str) -> str:
        """YYYY-MM-DD -> YY.MM.DD (Naver format)"""
        try:
            dt = datetime.strptime(date_str, "%Y-%m-%d")
            return dt.strftime("%y.%m.%d")
        except:
            return ""

    def run_collection(self, target_date_str: str = None):
        """와이즈리포트 상향 데이터 및 네이버 PDF 링크 수집 -> CSV 저장 (최근 30일치 갱신)"""
        print(f"📡 [BrokerReportAgent] 데이터 수집 시작 (전체 기간 스캔)")
        
        # 1. 와이즈리포트 파싱
        wise_data = []
        try:
            res = requests.get(self.wise_url, headers=self.headers, timeout=5)
            # 모든 날짜 패턴 추출
            pattern = r'\["\d{2}/\d{2}/\d{2}".*?\]'
            matches = re.finditer(pattern, res.text)
            
            for match in matches:
                try:
                    row = json.loads(match.group(0))
                    # row: ["26/08/07", "282330|BGF리테일", "박종대", "하나", "172,000", "165,000", "153,100", "4.24"]
                    date_yy_mm_dd = row[0]
                    parsed_date = datetime.strptime(date_yy_mm_dd, "%y/%m/%d").strftime("%Y-%m-%d")
                    
                    code_name = row[1].split('|')
                    code = code_name[0]
                    name = code_name[1]
                    broker = row[3]
                    change_rate = float(row[7])
                    
                    if change_rate >= 0.0:
                        wise_data.append({
                            "일자": parsed_date,
                            "종목코드": code,
                            "종목명": name,
                            "증권사": broker,
                            "목표가상승률(%)": change_rate,
                            "리포트제목": "",
                            "PDF링크": ""
                        })
                except Exception as e:
                    pass
            print(f"✅ 와이즈리포트 상향 리포트 {len(wise_data)}건 포착")
        except Exception as e:
            print(f"⚠️ 와이즈리포트 크롤링 에러: {e}")

        def _norm_stock(s: str) -> str:
            return str(s).replace("＆", "&").replace(" ", "").strip()

        def _norm_broker(s: str) -> str:
            return str(s).replace("증권", "").replace("투자", "").replace("금융", "").replace(" ", "").strip()

        # 2. 네이버 증권 신규 JSON API 스캔 (최근 5페이지, 페이지당 60건 = 300건 넉넉히 스캔)
        naver_reports = {}
        try:
            for page in range(1, 6):
                url = f"https://m.stock.naver.com/api/research/company?page={page}&pageSize=60"
                res = requests.get(url, headers=self.headers, timeout=5)
                data = res.json()
                if not data:
                    break
                
                for item in data:
                    date_str = item.get("writeDate", "")
                    stock = item.get("itemName", "")
                    broker = item.get("brokerName", "")
                    title = item.get("title", "")
                    link = item.get("endUrl", "")
                    
                    if date_str and stock and broker:
                        naver_reports[(date_str, _norm_stock(stock), _norm_broker(broker))] = {"title": title, "link": link}
                        
            print(f"✅ 네이버 증권 JSON API 스캔 완료 (총 {len(naver_reports)}건)")
        except Exception as e:
            print(f"⚠️ 네이버 리서치 API 크롤링 에러: {e}")

        # 3. 융합 (Cross-matching: 전각문자/증권사명 정규화 + ±1일 근접 매칭 폴백)
        for item in wise_data:
            item_date = item["일자"]
            stock_n = _norm_stock(item["종목명"])
            b_simple = _norm_broker(item["증권사"])
            
            match = naver_reports.get((item_date, stock_n, b_simple))
            if not match:
                for (n_date, n_stock, n_broker), data in naver_reports.items():
                    if stock_n == n_stock and (b_simple in n_broker or n_broker in b_simple):
                        try:
                            diff_d = abs((datetime.strptime(item_date, "%Y-%m-%d") - datetime.strptime(n_date, "%Y-%m-%d")).days)
                            if diff_d <= 1:
                                match = data
                                break
                        except Exception:
                            if item_date == n_date:
                                match = data
                                break
            
            if match:
                item["리포트제목"] = match["title"]
                item["PDF링크"] = match["link"]
                
        # 4. CSV 저장 (기존 파일과 병합하여 기매칭 리포트제목/PDF링크 보존, 최근 30일 유지)
        df_new = pd.DataFrame(wise_data)
        if not df_new.empty:
            if CSV_FILE.exists():
                try:
                    df_old = pd.read_csv(CSV_FILE)
                    if not df_old.empty:
                        df_new = pd.concat([df_old, df_new], ignore_index=True)
                except Exception:
                    pass
            df_new["_has_title"] = (
                df_new["리포트제목"].notna()
                & (df_new["리포트제목"].astype(str).str.strip() != "")
                & (df_new["리포트제목"].astype(str).str.strip() != "nan")
            ).astype(int)
            df_new = df_new.sort_values(
                by=["일자", "_has_title", "목표가상승률(%)"],
                ascending=[False, False, False],
            ).drop_duplicates(subset=["일자", "종목명", "증권사"], keep="first")
            df_new = df_new.drop(columns=["_has_title"])
            
            cutoff_date = (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d")
            df_new = df_new[df_new["일자"] >= cutoff_date]
            
            df_new.to_csv(CSV_FILE, index=False, encoding="utf-8-sig")
            print(f"💾 {CSV_FILE} 에 {len(df_new)}건 (기존 병합·최근 30일) 저장 완료!")
        else:
            print(f"ℹ️ 와이즈리포트 매칭 건수가 없습니다.")


    # ==========================================
    # 📊 대시보드 포맷팅 함수들
    # ==========================================
    
    @staticmethod
    def format_standard_dashboard(target_date_str: str = None) -> str:
        """대시보드쪽 3컬럼 규격: 종목 / 증권사 / 상승률"""
        if not CSV_FILE.exists(): return ""
        df = pd.read_csv(CSV_FILE)
        if df.empty: return ""
        
        target_df = df[df["일자"] == target_date_str] if target_date_str else pd.DataFrame()
        if target_df.empty:
            latest_date = df["일자"].max()
            target_df = df[df["일자"] == latest_date]

        # 1. 제목이 없는 항목 제외 ("제목이 없으면 빼자")
        target_df = target_df[
            target_df['리포트제목'].notna() & 
            (target_df['리포트제목'].astype(str).str.strip() != '') & 
            (target_df['리포트제목'].astype(str).str.strip() != 'nan')
        ]
        if target_df.empty: return ""

        # 2. 상승률 > 0.0% 필터 + 동일 종목 중복 제거 (목표가상승률 최상위 1건 유지)
        target_df = target_df[pd.to_numeric(target_df["목표가상승률(%)"], errors="coerce").fillna(0.0) > 0.0]
        if target_df.empty: return ""
        target_df = target_df.sort_values(by="목표가상승률(%)", ascending=False).drop_duplicates(subset=['종목명'], keep='first')
        
        md = "| 종목 | 증권사 | 상승률(%) |\n"
        md += "| :--- | :--- | :---: |\n"
        for _, row in target_df.iterrows():
            md += f"| **{row['종목명']}** | {row['증권사']} | +{row['목표가상승률(%)']:.2f}% |\n"
        return md

    @staticmethod
    def format_global_dashboard(target_date_str: str = None) -> str:
        """글로벌투자대시보드쪽: 종목 / 증권사 / 상승률 / 링크달린제목"""
        if not CSV_FILE.exists(): return ""
        df = pd.read_csv(CSV_FILE)
        if df.empty: return ""
        
        target_df = df[df["일자"] == target_date_str] if target_date_str else pd.DataFrame()
        if target_df.empty:
            latest_date = df["일자"].max()
            target_df = df[df["일자"] == latest_date]

        # 1. 제목이 없는 항목 제외 ("제목이 없으면 빼자")
        target_df = target_df[
            target_df['리포트제목'].notna() & 
            (target_df['리포트제목'].astype(str).str.strip() != '') & 
            (target_df['리포트제목'].astype(str).str.strip() != 'nan')
        ]
        if target_df.empty: return ""

        # 2. 상승률 > 0.0% 필터 + 동일 종목 중복 제거 (목표가상승률 최상위 1건 유지)
        target_df = target_df[pd.to_numeric(target_df["목표가상승률(%)"], errors="coerce").fillna(0.0) > 0.0]
        if target_df.empty: return ""
        target_df = target_df.sort_values(by="목표가상승률(%)", ascending=False).drop_duplicates(subset=['종목명'], keep='first')
        
        md = "| 종목 | 증권사 | 상승률(%) | 리포트 |\n"
        md += "| :--- | :--- | :---: | :--- |\n"
        for _, row in target_df.iterrows():
            title = str(row['리포트제목']).strip()
            link = str(row['PDF링크']).strip() if pd.notna(row['PDF링크']) else ""
            if link and link != "nan":
                title_fmt = f"[{title}]({link})"
            else:
                title_fmt = title
                
            md += f"| **{row['종목명']}** | {row['증권사']} | +{row['목표가상승률(%)']:.2f}% | {title_fmt} |\n"
        return md

    def get_report_scores(self, target_date_str: str, pages_to_scan: int = 3) -> dict:
        """최근 리포트 데이터를 불러와서 종목별 가산점 스코어를 계산하는 함수"""
        if not CSV_FILE.exists():
            # 파일이 없으면 우선 한 번 수집 시도
            self.run_collection(target_date_str)
            if not CSV_FILE.exists():
                return {}
                
        df = pd.read_csv(CSV_FILE)
        if df.empty:
            return {}
            
        # target_date_str 기준 최근 3일치 데이터만 필터링
        try:
            target_dt = datetime.strptime(target_date_str, "%Y-%m-%d")
            start_dt = target_dt - timedelta(days=pages_to_scan)
            start_str = start_dt.strftime("%Y-%m-%d")
            
            df = df[(df["일자"] >= start_str) & (df["일자"] <= target_date_str)]
        except Exception:
            pass
            
        scores = {}
        for _, row in df.iterrows():
            stock = str(row["종목명"]).strip()
            broker = str(row["증권사"]).strip()
            rate = float(row["목표가상승률(%)"]) if pd.notna(row["목표가상승률(%)"]) else 0.0
            
            if stock not in scores:
                scores[stock] = {"score": 0.0, "reports": []}
                
            # 리포트당 기본 1점 + 상승률 5% 단위당 0.5점 추가 가산
            add_score = 1.0 + (rate // 5) * 0.5
            scores[stock]["score"] += round(add_score, 1)
            scores[stock]["reports"].append(f"{broker}(+{rate:.1f}%)")
            
        return scores

def get_broker_report_schedules():
    """
    일정 오케스트레이터 연동용 진입점
    데이터만 수집하여 CSV에 저장하며, 반환되는 일정 리스트는 없음(대시보드에서 직접 CSV 렌더링)
    """
    try:
        agent = BrokerReportAgent()
        target = datetime.now().strftime("%Y-%m-%d")
        agent.run_collection(target)
    except Exception as e:
        print(f"⚠️ 목표가 상향 리포트 에이전트 구동 에러: {e}")
    return []

if __name__ == "__main__":
    agent = BrokerReportAgent()
    target = datetime.now().strftime("%Y-%m-%d")
    
    # 임시 테스트용
    import sys
    if len(sys.argv) > 1:
        target = sys.argv[1]
        
    agent.run_collection(target)
    
    print("\n[일반 대시보드 미리보기]")
    print(BrokerReportAgent.format_standard_dashboard(target))
    
    print("\n[글로벌투자대시보드 미리보기]")
    print(BrokerReportAgent.format_global_dashboard(target))
