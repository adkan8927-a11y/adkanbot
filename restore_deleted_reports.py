#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
삭제된 보고서·차트 복원 및 대시보드 재배포 자동화 스크립트 (restore_deleted_reports.py)

개선 사항:
1. git -c core.quotePath=false 적용으로 한글 파일명 누락 버그 해결
2. 일반 히스토리(--all)뿐만 아니라 브랜치에서 유실된 고아 커밋(git reflog: -g)까지 전수 탐색
3. git_sync_helper.py를 통한 무충돌 병합 + index.html 재빌드 + GitHub Pages 배포

사용법:
  python3 restore_deleted_reports.py 2026-12-17     # 특정 날짜 보고서/차트 복원
  python3 restore_deleted_reports.py --all-missing  # HEAD에서 유실된 모든 과거 날짜 일괄 복원
  python3 restore_deleted_reports.py                # 오늘 날짜 지정
"""

import argparse
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))

from git_sync_helper import git_lock, ensure_on_main, sync_and_push


def run_cmd(cmd, check=False):
    """쉘/리스트 명령어를 실행하고 결과를 반환합니다."""
    is_shell = isinstance(cmd, str)
    res = subprocess.run(cmd, cwd=str(BASE_DIR), shell=is_shell, capture_output=True, text=True)
    if check and res.returncode != 0:
        print(f"❌ 명령어 실행 실패 (코드 {res.returncode}): {res.stderr.strip()}")
    return res


def _search_files_in_history(patterns):
    """--all(도달 가능 커밋)과 -g(reflog 고아 커밋) 모두에서 한글 깨짐 없이 파일 경로를 수집합니다."""
    found = set()
    quoted_patterns = " ".join(f'"{p}"' for p in patterns)
    for scope_flag in ("--all --full-history", "-g"):
        cmd = f'git -c core.quotePath=false log {scope_flag} --diff-filter=AMR --name-only --pretty="" -- {quoted_patterns}'
        res = run_cmd(cmd)
        for line in res.stdout.splitlines():
            p = line.strip()
            if p and (p.startswith("reports/") or p.startswith("charts/")):
                found.add(p)
    return sorted(found)


def get_latest_commit_for_file(filepath):
    """--all과 reflog(-g) 전체에서 해당 파일이 실제로 존재하는 가장 최신 커밋 해시를 반환합니다."""
    candidates = []
    for scope_flag in ("--all --full-history", "-g"):
        res = run_cmd(
            ["git", "-c", "core.quotePath=false", "log", *scope_flag.split(), "--diff-filter=AMR", "--pretty=format:%ct %H", "--", filepath]
        )
        for line in res.stdout.splitlines():
            parts = line.strip().split()
            if len(parts) == 2 and parts[0].isdigit():
                candidates.append((int(parts[0]), parts[1]))

    # 최신 커밋 순으로 실제 blob 존재 여부 검증
    for _, sha in sorted(candidates, key=lambda x: x[0], reverse=True):
        chk = run_cmd(["git", "cat-file", "-e", f"{sha}:{filepath}"])
        if chk.returncode == 0:
            return sha
    return None


def _get_head_files(prefix):
    res = run_cmd(["git", "-c", "core.quotePath=false", "ls-tree", "-r", "--name-only", "HEAD", "--", prefix])
    return set(line.strip() for line in res.stdout.splitlines() if line.strip())


def restore_files(target_files, label):
    """대상 파일 목록 중 현재 HEAD 또는 디스크에 없는 파일을 히스토리에서 복원합니다."""
    in_head = _get_head_files("reports/") | _get_head_files("charts/")
    restored_count = 0

    for filepath in target_files:
        # 보고서/차트가 이미 HEAD와 디스크에 모두 존재하면 건너뜀 (최신 상태 유지)
        if filepath in in_head and (BASE_DIR / filepath).exists():
            continue

        commit = get_latest_commit_for_file(filepath)
        if commit:
            checkout_res = run_cmd(["git", "checkout", commit, "--", filepath])
            if checkout_res.returncode == 0:
                kind = "차트" if filepath.startswith("charts/") else "보고서"
                print(f"✅ 복원 완료 ({kind} | {commit[:8]}): {filepath}")
                restored_count += 1
            else:
                print(f"⚠️ 체크아웃 실패 ({filepath}): {checkout_res.stderr.strip()}")
    return restored_count


def restore_reports_for_date(date_str, push=True):
    print(f"\n==========================================")
    print(f"🔄 [{date_str}] 삭제된 보고서/차트 복원 및 배포 자동화")
    print(f"==========================================\n")

    with git_lock():
        ensure_on_main(cwd=BASE_DIR)

    compact_date = date_str.replace("-", "")
    chart_files = _search_files_in_history([f"charts/*{compact_date}*", f"charts/*{date_str}*"])
    report_files = _search_files_in_history([f"reports/{date_str}*", f"reports/*/{date_str}*"])

    # 월별 폴더 HTML은 generate_index.py가 생성하므로 원본(.md/.html/_targets.json) 우선 복원
    primary_reports = [f for f in report_files if f.count("/") == 1]
    sub_reports = [f for f in report_files if f.count("/") > 1]

    restored_count = restore_files(chart_files + primary_reports + sub_reports, date_str)

    if restored_count == 0:
        print(f"⚠️ [{date_str}] 날짜에 해당하는 누락 보고서/차트가 이미 최신 상태이거나 깃/reflog 히스토리에 없습니다.")
    else:
        print(f"\n🎉 총 {restored_count}개 유실 파일 복원 완료!")

    if push:
        print("\n🚀 메인 대시보드(index.html) 재빌드 및 GitHub Pages 무충돌 배포 중...")
        ok = sync_and_push(
            commit_msg=f"docs: Restore {date_str} reports & rebuild index.html dashboard",
            rebuild_index=True,
            cwd=BASE_DIR,
        )
        if ok:
            print("\n✨ [성공] 삭제된 보고서 복원, 대시보드 갱신 및 GitHub Pages 배포가 완료되었습니다!")
        else:
            print("\n⚠️ Push 실패: 최신 깃 상태 확인 필요")
    return restored_count


def restore_all_missing(push=True):
    print(f"\n==========================================")
    print("🔄 [전체 일괄 복원] 깃 히스토리/reflog에서 유실된 모든 보고서·차트 탐색 중...")
    print(f"==========================================\n")

    with git_lock():
        ensure_on_main(cwd=BASE_DIR)

    in_head_reports = _get_head_files("reports/")
    in_head_basenames = {os.path.basename(p) for p in in_head_reports}
    all_hist_reports = _search_files_in_history(["reports/202*", "reports/202*-*/202*"])
    missing_reports = [
        f for f in all_hist_reports
        if f not in in_head_reports
        and os.path.basename(f) not in in_head_basenames
        and re.search(r"reports/(?:\d{4}-\d{2}/)?\d{4}-\d{2}-\d{2}_", f)
    ]

    missing_dates = sorted(set(re.search(r"(\d{4}-\d{2}-\d{2})", f).group(1) for f in missing_reports))
    if not missing_dates:
        print("✅ HEAD에서 유실된 과거 일자 보고서가 없습니다.")
        return 0

    print(f"🔎 유실 보고서가 발견된 날짜 ({len(missing_dates)}일): {', '.join(missing_dates)}")
    target_files = list(missing_reports)
    for d in missing_dates:
        compact = d.replace("-", "")
        target_files.extend(_search_files_in_history([f"charts/*{compact}*", f"charts/*{d}*"]))

    # 중복 제거
    target_files = sorted(set(target_files))
    restored_count = restore_files(target_files, "ALL_MISSING")
    print(f"\n🎉 총 {restored_count}개 유실 파일 일괄 복원 완료!")

    if push and restored_count > 0:
        print("\n🚀 메인 대시보드(index.html) 재빌드 및 GitHub Pages 무충돌 배포 중...")
        ok = sync_and_push(
            commit_msg=f"docs: Restore missing reports ({', '.join(missing_dates)}) & rebuild index.html",
            rebuild_index=True,
            cwd=BASE_DIR,
        )
        if ok:
            print("\n✨ [성공] 전체 유실 보고서 복원, 대시보드 갱신 및 GitHub Pages 배포 완료!")
        else:
            print("\n⚠️ Push 실패: 최신 깃 상태 확인 필요")
    return restored_count


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="삭제된 보고서·차트 복원 및 대시보드 재배포")
    parser.add_argument("date", nargs="?", help="복원할 날짜 (YYYY-MM-DD)")
    parser.add_argument("--all-missing", action="store_true", help="HEAD에서 누락된 모든 과거 날짜 일괄 복원")
    parser.add_argument("--no-push", action="store_true", help="복원만 수행하고 GitHub Push 생략")
    args = parser.parse_args()

    if args.all_missing:
        restore_all_missing(push=not args.no_push)
    else:
        target_date = args.date.strip() if args.date else datetime.now().strftime("%Y-%m-%d")
        if not args.date:
            print(f"💡 날짜 인자가 입력되지 않아 오늘 날짜({target_date})로 지정합니다. (전체 유실분 복원은 --all-missing 사용)")
        restore_reports_for_date(target_date, push=not args.no_push)
