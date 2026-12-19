#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
월별 리포트 자동 아카이브 유틸리티 (archive_monthly_reports.py)

역할 (옵션 A: 당월만 루트 + 과거 월 자동 아카이브):
1. reports/ 루트에 있는 파일 중 현재 월(KST YYYY-MM)보다 이전인
   날짜 기반 파일(.md, .html, *_targets.json)을 reports/YYYY-MM/ 으로 이동
   - .md 중복 시 빈 템플릿 더미 유입을 막기 위해 파일 크기가 큰 정본을 보존
   - .html 중복 시 파일 크기가 큰 정본을 보존하고 하위 폴더 기준 상대경로 자동 보정
     (href="../index.html" -> href="../../index.html", src="charts/ -> src="../../charts/)
2. 과거 월 하위 폴더 내 기존 .html의 깨진 상대경로도 멱등(idempotent) 보정
3. 과거 백테스트 CSV 2종(backtest_*.csv)을 reports/archive/ 로 이동
4. 활성 파일(broker_upgrades.csv, latest_screening_snapshot.json, charts 심볼릭 링크)과
   당월(YYYY-MM) 리포트는 reports/ 루트에 그대로 유지
"""

import argparse
import re
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_REPORTS_DIR = BASE_DIR / "reports"
HISTORICAL_BACKTEST_CSVS = {
    "backtest_pattern_analysis.csv",
    "backtest_v2_with_typeD.csv",
}
DATE_FILE_RE = re.compile(r"^(\d{4}-\d{2})-\d{2}_.*\.(md|html|json)$")


def get_kst_current_month() -> str:
    kst = timezone(timedelta(hours=9))
    return datetime.now(kst).strftime("%Y-%m")


def fix_subdir_html_links(html_text: str, current_month: str = None) -> str:
    """reports/YYYY-MM/*.html 기준 상대경로를 보정합니다 (멱등)."""
    text = html_text
    # 홈 링크: ../index.html -> ../../index.html (이미 ../../index.html 인 경우는 건드리지 않음)
    text = text.replace('href="../index.html"', 'href="../../index.html"')
    text = text.replace("href='../index.html'", "href='../../index.html'")
    # 차트 이미지/링크: charts/ -> ../../charts/ (이미 ../../charts/ 또는 ../charts/ 인 경우는 건드리지 않음)
    text = re.sub(r'(src|href)=("|\')charts/', r'\1=\2../../charts/', text)
    # 월 경계 형제 리포트 링크: href="YYYY-MM-DD_xxx.html" -> 다른 월이면 href="../YYYY-MM/YYYY-MM-DD_xxx.html"
    if current_month:
        def _fix_cross_month(m):
            quote, fname, target_month = m.group(1), m.group(2), m.group(3)
            if target_month != current_month:
                return f"href={quote}../{target_month}/{fname}{quote}"
            return m.group(0)
        text = re.sub(
            r'href=("|\')((\d{4}-\d{2})-\d{2}_[^"\'/]+\.html)\1',
            _fix_cross_month,
            text,
        )
    return text


def _rewrite_html_links_file(html_path: Path, dry_run: bool = False) -> bool:
    raw = html_path.read_text(encoding="utf-8", errors="ignore")
    parent_month = html_path.parent.name if re.match(r"^\d{4}-\d{2}$", html_path.parent.name) else None
    fixed = fix_subdir_html_links(raw, current_month=parent_month)
    if fixed != raw:
        if not dry_run:
            html_path.write_text(fixed, encoding="utf-8")
        return True
    return False


def archive_old_months(
    reports_dir: Path = DEFAULT_REPORTS_DIR,
    current_month: str = None,
    dry_run: bool = False,
) -> dict:
    reports_dir = Path(reports_dir)
    if not reports_dir.exists():
        return {"moved_md": 0, "moved_html": 0, "moved_json": 0, "moved_csv": 0, "fixed_html": 0}

    cur_month = current_month or get_kst_current_month()
    stats = {
        "current_month": cur_month,
        "moved_md": 0,
        "dedup_md_kept_root": 0,
        "dedup_md_kept_sub": 0,
        "moved_html": 0,
        "moved_json": 0,
        "moved_csv": 0,
        "fixed_html": 0,
    }

    # 1. 루트 파일 스캔 및 과거 월 이동
    for entry in sorted(reports_dir.iterdir()):
        if not entry.is_file():
            continue

        # 과거 백테스트 CSV -> reports/archive/
        if entry.name in HISTORICAL_BACKTEST_CSVS:
            arch_dir = reports_dir / "archive"
            dst = arch_dir / entry.name
            if not dry_run:
                arch_dir.mkdir(parents=True, exist_ok=True)
                shutil.move(str(entry), str(dst))
            stats["moved_csv"] += 1
            continue

        m = DATE_FILE_RE.match(entry.name)
        if not m:
            continue

        file_month = m.group(1)
        ext = m.group(2)
        if file_month >= cur_month:
            continue

        month_dir = reports_dir / file_month
        dst = month_dir / entry.name
        if not dry_run:
            month_dir.mkdir(parents=True, exist_ok=True)

        if ext == "md":
            if dst.exists():
                if entry.stat().st_size >= dst.stat().st_size:
                    if not dry_run:
                        shutil.move(str(entry), str(dst))
                    stats["dedup_md_kept_root"] += 1
                else:
                    if not dry_run:
                        entry.unlink()
                    stats["dedup_md_kept_sub"] += 1
            else:
                if not dry_run:
                    shutil.move(str(entry), str(dst))
            stats["moved_md"] += 1

        elif ext == "html":
            if dst.exists():
                # 크기가 큰 정본 우선 유지 (단, 더미가 남지 않도록 보장)
                if entry.stat().st_size >= dst.stat().st_size:
                    if not dry_run:
                        shutil.move(str(entry), str(dst))
                else:
                    if not dry_run:
                        entry.unlink()
            else:
                if not dry_run:
                    shutil.move(str(entry), str(dst))
            stats["moved_html"] += 1

        elif ext == "json":
            if dst.exists():
                if entry.stat().st_size >= dst.stat().st_size:
                    if not dry_run:
                        shutil.move(str(entry), str(dst))
                else:
                    if not dry_run:
                        entry.unlink()
            else:
                if not dry_run:
                    shutil.move(str(entry), str(dst))
            stats["moved_json"] += 1

    # 2. 과거 월 하위 폴더 내 모든 .html 상대경로 멱등 보정
    for sub in sorted(reports_dir.iterdir()):
        if not sub.is_dir():
            continue
        if not re.match(r"^\d{4}-\d{2}$", sub.name):
            continue
        if sub.name >= cur_month:
            continue
        for html_file in sorted(sub.glob("*.html")):
            if _rewrite_html_links_file(html_file, dry_run=dry_run):
                stats["fixed_html"] += 1

    return stats


def main():
    parser = argparse.ArgumentParser(description="과거 월 리포트를 reports/YYYY-MM/ 으로 자동 아카이브합니다.")
    parser.add_argument("--current-month", default=None, help="루트에 유지할 기준 월(YYYY-MM), 기본값: KST 현재 월")
    parser.add_argument("--dry-run", action="store_true", help="실제 파일 이동 없이 계획만 출력")
    args = parser.parse_args()

    res = archive_old_months(current_month=args.current_month, dry_run=args.dry_run)
    prefix = "[DRY-RUN] " if args.dry_run else ""
    print(
        f"{prefix}📦 월별 리포트 아카이브 완료 (유지 기준 월: {res['current_month']}): "
        f"md={res['moved_md']}(루트정본 {res['dedup_md_kept_root']}/하위정본 {res['dedup_md_kept_sub']}), "
        f"html={res['moved_html']}, json={res['moved_json']}, csv={res['moved_csv']}, "
        f"경로보정 html={res['fixed_html']}"
    )


if __name__ == "__main__":
    main()
