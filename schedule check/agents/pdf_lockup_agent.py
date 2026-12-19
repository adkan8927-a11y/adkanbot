import os
import glob
import pdfplumber
from datetime import datetime

def get_pdf_lockup_schedules():
    print("🔐 [KSD 보호예수 에이전트] 로컬 PDF 정적 데이터 스캔 중...")
    
    # 1. schedule check 최상위 폴더 및 상위 폴더에서 의무보유등록 관련된 pdf 파일 찾기
    script_dir = os.path.dirname(os.path.abspath(__file__))
    parent_dir = os.path.dirname(script_dir)
    project_root = os.path.dirname(parent_dir)
    
    import unicodedata
    # KSD 보도자료 파일 패턴 검색 (Mac NFD 한글 파일명 대응)
    all_pdfs = glob.glob(os.path.join(project_root, "*.pdf")) + glob.glob(os.path.join(parent_dir, "*.pdf"))
    pdf_files = []
    for p in all_pdfs:
        norm_p = unicodedata.normalize("NFC", p)
        if "의무보유" in norm_p and "해제" in norm_p:
            pdf_files.append(p)

    if not pdf_files:
        print("  ℹ️ 보호예수 해제 안내 PDF 파일을 찾을 수 없습니다. (매월 말 수동 다운로드 필요)")
        return []
        
    # 가장 최근에 다운로드된 파일 선택 (수정 시간 기준)
    latest_pdf = max(pdf_files, key=os.path.getmtime)
    print(f"  ▶ 발견된 PDF 파일: {os.path.basename(unicodedata.normalize('NFC', latest_pdf))}")
    
    schedules = []
    norm_pdf_name = unicodedata.normalize("NFC", os.path.basename(latest_pdf))
    import re
    now_dt = datetime.today()
    ym_match = re.search(r'(20\d{2})[\s_+]*년[\s_+]*(\d{1,2})[\s_+]*월', norm_pdf_name)
    target_year = int(ym_match.group(1)) if ym_match else now_dt.year
    target_month = int(ym_match.group(2)) if ym_match else None
    last_company = ""
    
    try:
        with pdfplumber.open(latest_pdf) as pdf:
            # 파일명에 연월이 없으면 첫 페이지 본문에서 추출 시도
            if not ym_match and pdf.pages:
                first_txt = pdf.pages[0].extract_text() or ""
                body_ym = re.search(r'(20\d{2})\s*년\s*(\d{1,2})\s*월', first_txt)
                if body_ym:
                    target_year = int(body_ym.group(1))
                    target_month = int(body_ym.group(2))

            next_month = 1 if now_dt.month == 12 else now_dt.month + 1
            next_year = now_dt.year + 1 if now_dt.month == 12 else now_dt.year
            if now_dt.day >= 25 and (target_year, target_month) != (next_year, next_month):
                print(f"  ⚠️ [차월 PDF 미배치 경고] 현재 {now_dt.strftime('%Y-%m-%d')}이나 최신 PDF가 {target_year}년 {target_month or '?'}월분입니다. ({next_year}년 {next_month}월 PDF 확인 필요)")
            print(f"  ▶ 대상 연도 확정: {target_year}년" + (f" {target_month}월" if target_month else ""))

            for page in pdf.pages:
                tables = page.extract_tables()
                if not tables:
                    continue
                    
                for table in tables:
                    if not table:
                        continue
                        
                    # 데이터 행 파싱 (헤더행은 날짜 파싱 로직에서 걸러짐)
                    for row in table:
                        if not row or len(row) < 3:
                            continue
                            
                        raw_date = str(row[0]).strip()
                        raw_comp = str(row[1]).replace('\n', ' ').strip() if row[1] is not None else ""
                        if raw_comp and raw_comp != "None" and raw_comp != "종 목 명":
                            company = raw_comp
                            last_company = raw_comp
                        else:
                            company = last_company
                        qty = str(row[2]).replace('\n', '').strip()
                        ratio = str(row[3]).replace('\n', '').strip() if len(row) > 3 else "?"
                        
                        # 날짜 파싱 (예: "1.11." -> "2027-01-11", 연말·연초 경계 연도 자동 보정)
                        if raw_date and raw_date.count('.') >= 1:
                            parts = raw_date.split('.')
                            if len(parts) >= 2:
                                month = parts[0].strip()
                                day = parts[1].strip()
                                if month.isdigit() and day.isdigit():
                                    m_int = int(month)
                                    d_int = int(day)
                                    row_year = target_year
                                    if not ym_match and now_dt.month == 12 and m_int == 1:
                                        row_year = now_dt.year + 1
                                    date_str = f"{row_year}-{m_int:02d}-{d_int:02d}"
                                    
                                    # 이벤트 문자열 생성
                                    event_text = f"[보호예수] {company} 의무보유 해제 ({qty} 주, {ratio}%)"
                                    
                                    schedules.append({
                                        "date": date_str,
                                        "category": "보호예수 해제",
                                        "event": event_text,
                                        "source": "예탁결제원(PDF)"
                                    })
                                    
        print(f"  🎉 PDF 파싱 완료: 총 {len(schedules)}건의 보호예수 해제 일정 추출 성공!")
        return schedules
        
    except Exception as e:
        print(f"  ⚠️ PDF 파싱 중 오류 발생: {e}")
        return []

if __name__ == "__main__":
    res = get_pdf_lockup_schedules()
    for r in res:
        print(f"  - {r['date']} | {r['event']}")
