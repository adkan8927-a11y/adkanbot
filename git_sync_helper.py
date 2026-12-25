#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
무충돌 Git 동기화 및 배포 헬퍼 (git_sync_helper.py)

역할:
1. 프로세스 간 fcntl.flock 파일 락으로 .git 동시 접근/레이스 컨디션 방지
2. Detached HEAD / 미완료 Rebase / Merge 충돌 상태 안전 복구 (절대 git checkout -B main 미사용)
3. git pull --rebase 대신 git fetch + git merge 전략으로 보고서/커밋 유실 원천 차단
4. index.html / schedule.html 등 자동 생성 아티팩트 충돌 시 자동 재생성 해결 후 push
"""

import argparse
import fcntl
import os
import subprocess
import sys
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parent
LOCK_FILE = Path("/tmp/adkan2_git_sync.lock")

# 자동 생성되거나 로컬 단일 주체가 관리하는 파일 목록 (병합 충돌 시 --ours 선택 후 재생성)
AUTO_GENERATED_FILES = {
    "index.html",
    "schedule check/schedule.html",
    "schedule check/master_schedule_db.csv",
    "schedule check/vip_momentum_alerts.csv",
    "schedule check/keyword_analytics.csv",
    "reports/broker_upgrades.csv",
    "reports/latest_screening_snapshot.json",
}


def _run(cmd, cwd=REPO_DIR, check=False):
    """Run a shell or list command in REPO_DIR."""
    is_shell = isinstance(cmd, str)
    return subprocess.run(
        cmd,
        cwd=str(cwd),
        shell=is_shell,
        capture_output=True,
        text=True,
    )


@contextmanager
def git_lock(lock_path=LOCK_FILE):
    """Cross-process exclusive file lock for adkan연구2 git operations."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "w", encoding="utf-8") as fp:
        fcntl.flock(fp.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fp.fileno(), fcntl.LOCK_UN)


def ensure_on_main(cwd=REPO_DIR):
    """
    Rebase/Merge 잔재를 정리하고 데이터 손실 없이 main 브랜치에 위치시킵니다.
    주의: 절대 `git checkout -B main`으로 브랜치를 강제 리셋하지 않습니다.
    """
    git_dir = Path(cwd) / ".git"

    # 1. 현재 Detached HEAD에 쌓인 미병합 커밋이 있는지 확인
    branch_res = _run(["git", "symbolic-ref", "--short", "-q", "HEAD"], cwd=cwd)
    is_detached = branch_res.returncode != 0
    detached_sha = ""
    if is_detached:
        sha_res = _run(["git", "rev-parse", "HEAD"], cwd=cwd)
        detached_sha = sha_res.stdout.strip()

    # 2. 미완료 merge / rebase 정리
    if (git_dir / "MERGE_HEAD").exists():
        _run(["git", "merge", "--abort"], cwd=cwd)

    if (git_dir / "rebase-merge").exists() or (git_dir / "rebase-apply").exists():
        # 생성물 충돌로 abort가 막히지 않도록 unmerged index.html/schedule.html 정리 후 abort
        _run(["git", "checkout", "--", "index.html", "schedule check/schedule.html"], cwd=cwd)
        abort_res = _run(["git", "rebase", "--abort"], cwd=cwd)
        if abort_res.returncode != 0:
            _run("rm -rf .git/rebase-merge .git/rebase-apply", cwd=cwd)

    # 3. main 브랜치 체크아웃 (작업트리 변경사항이 있으면 임시 stash 후 복원)
    branch_res = _run(["git", "symbolic-ref", "--short", "-q", "HEAD"], cwd=cwd)
    if branch_res.returncode != 0 or branch_res.stdout.strip() != "main":
        stash_created = False
        status_res = _run(["git", "status", "--porcelain"], cwd=cwd)
        if status_res.stdout.strip():
            st = _run(["git", "stash", "push", "--include-untracked", "-m", "git_sync_helper-temp"], cwd=cwd)
            stash_created = st.returncode == 0 and "No local changes" not in st.stdout

        chk = _run(["git", "checkout", "main"], cwd=cwd)
        if chk.returncode != 0:
            # main 브랜치 자체가 아예 없을 때만 생성
            exists = _run(["git", "show-ref", "--verify", "--quiet", "refs/heads/main"], cwd=cwd)
            if exists.returncode != 0:
                _run(["git", "checkout", "-b", "main"], cwd=cwd)
            else:
                raise RuntimeError(f"main 브랜치 체크아웃 실패: {chk.stderr.strip()}")

        # 만약 직전 Detached HEAD에 main에 없는 커밋들이 있었다면 유실 방지를 위해 merge
        if detached_sha:
            ahead = _run(["git", "log", f"main..{detached_sha}", "--oneline"], cwd=cwd)
            if ahead.stdout.strip():
                print(f"🛟 [안전 복구] Detached HEAD({detached_sha[:8]}) 커밋을 main에 병합 보존합니다.")
                _merge_commit_ref(detached_sha, cwd=cwd)

        if stash_created:
            pop = _run(["git", "stash", "pop"], cwd=cwd)
            if pop.returncode != 0:
                # 생성물 충돌 시 작업트리 우선 반영
                _run(["git", "checkout", "--theirs", "--", "index.html", "schedule check/schedule.html"], cwd=cwd)
                _run(["git", "reset", "HEAD"], cwd=cwd)
                _run(["git", "stash", "drop"], cwd=cwd)


def _resolve_merge_conflicts(cwd=REPO_DIR, prefer_theirs_data: bool = False):
    """병합 충돌 시 생성물/로컬 정본 파일은 --ours로 수습하고, CI(--prefer-theirs-data)는 원격 데이터 파일(--theirs)을 보존합니다."""
    u_res = _run(["git", "-c", "core.quotePath=false", "diff", "--name-only", "--diff-filter=U"], cwd=cwd)
    conflicted = [line.strip() for line in u_res.stdout.splitlines() if line.strip()]
    if not conflicted:
        return True

    for path in conflicted:
        strategy = "--theirs" if (prefer_theirs_data and path in AUTO_GENERATED_FILES and path != "index.html") else "--ours"
        _run(["git", "checkout", strategy, "--", path], cwd=cwd)
        _run(["git", "add", "--", path], cwd=cwd)

    commit_res = _run(["git", "commit", "--no-edit"], cwd=cwd)
    return commit_res.returncode == 0


def _merge_commit_ref(target_ref, cwd=REPO_DIR, prefer_theirs_data: bool = False):
    """target_ref(예: origin/main)를 main으로 무손실 병합합니다."""
    m_res = _run(["git", "merge", "--no-edit", target_ref], cwd=cwd)
    if m_res.returncode == 0:
        return True
    print(f"⚠️ 병합 충돌 감지({target_ref}) ➔ 자동 생성물/정본 기준 안전 해결 중...")
    if _resolve_merge_conflicts(cwd=cwd, prefer_theirs_data=prefer_theirs_data):
        return True
    _run(["git", "merge", "--abort"], cwd=cwd)
    return False


def _stage_paths(paths=None, exclude=None, cwd=REPO_DIR):
    if paths:
        for p in paths:
            _run(["git", "add", "-A", "--", p], cwd=cwd)
    else:
        _run(["git", "add", "-A"], cwd=cwd)

    if exclude:
        for p in exclude:
            _run(["git", "restore", "--staged", "--", p], cwd=cwd)


def commit_local(commit_msg: str, paths=None, exclude=None, cwd=REPO_DIR) -> bool:
    """로컬 작업물을 락 보호 아래 main 브랜치에 안전하게 커밋만 수행합니다."""
    with git_lock():
        ensure_on_main(cwd=cwd)
        _stage_paths(paths=paths, exclude=exclude, cwd=cwd)
        diff_res = _run(["git", "diff", "--cached", "--quiet"], cwd=cwd)
        if diff_res.returncode == 0:
            return False
        c_res = _run(["git", "commit", "-m", commit_msg], cwd=cwd)
        if c_res.returncode != 0:
            raise RuntimeError(f"Git commit 실패: {c_res.stderr.strip()}")
        print(f"✅ 로컬 커밋 완료: {commit_msg}")
        return True


def sync_and_push(
    commit_msg: str,
    paths=None,
    rebuild_index: bool = True,
    max_retries: int = 3,
    prefer_theirs_data: bool = False,
    cwd=REPO_DIR,
) -> bool:
    """
    커밋 -> 원격(origin/main) 무손실 병합 -> 필요 시 index.html 재빌드 -> push를 원자적으로 수행합니다.
    """
    with git_lock():
        ensure_on_main(cwd=cwd)

        # 1. 로컬 미커밋 변경사항 선커밋 (clean working tree 확보)
        _stage_paths(paths=paths, cwd=cwd)
        if _run(["git", "diff", "--cached", "--quiet"], cwd=cwd).returncode != 0:
            c_res = _run(["git", "commit", "-m", commit_msg], cwd=cwd)
            if c_res.returncode != 0:
                print(f"⚠️ 초기 커밋 경고: {c_res.stderr.strip()}")

        for attempt in range(1, max_retries + 1):
            # 2. 원격 최신 커밋 수신 및 무손실 병합
            f_res = _run(["git", "fetch", "origin", "main"], cwd=cwd)
            if f_res.returncode != 0:
                print(f"⚠️ git fetch 실패 ({attempt}/{max_retries}): {f_res.stderr.strip()}")
            else:
                ahead_res = _run(["git", "rev-list", "--count", "main..origin/main"], cwd=cwd)
                ahead_cnt = int(ahead_res.stdout.strip() or "0") if ahead_res.returncode == 0 else 0
                if ahead_cnt > 0:
                    print(f"⬇️ 원격 신규 커밋 {ahead_cnt}건 병합 중...")
                    if not _merge_commit_ref("origin/main", cwd=cwd, prefer_theirs_data=prefer_theirs_data):
                        print("❌ 원격 병합 실패")
                        return False

            # 3. index.html 최신 재빌드 (원격과 로컬 리포트 모두 반영)
            if rebuild_index and (Path(cwd) / "generate_index.py").exists():
                b_res = _run([sys.executable, "generate_index.py"], cwd=cwd)
                if b_res.returncode != 0:
                    print(f"⚠️ generate_index.py 실행 경고: {b_res.stderr.strip()}")
                _run(["git", "add", "-A", "--", "index.html", "reports/"], cwd=cwd)
                if _run(["git", "diff", "--cached", "--quiet"], cwd=cwd).returncode != 0:
                    _run(["git", "commit", "-m", f"build: rebuild index.html ({datetime.now().strftime('%Y-%m-%d %H:%M')})"], cwd=cwd)

            # 4. 원격 푸시
            p_res = _run(["git", "push", "origin", "main"], cwd=cwd)
            if p_res.returncode == 0:
                print("🚀 GitHub 원격 저장소 푸시 완료!")
                return True

            print(f"🔄 git push 재시도 ({attempt}/{max_retries}): {p_res.stderr.strip()}")

        print("❌ 최대 재시도 후에도 git push 실패")
        return False


def main():
    parser = argparse.ArgumentParser(description="adkan연구2 무충돌 Git 동기화 헬퍼")
    parser.add_argument("action", choices=["commit", "sync"], help="commit: 로컬 커밋만, sync: 병합+빌드+푸시")
    parser.add_argument("-m", "--message", default=f"auto: sync update ({datetime.now().strftime('%Y-%m-%d %H:%M')})")
    parser.add_argument("--paths", nargs="*", help="스테이징할 특정 경로들")
    parser.add_argument("--exclude", nargs="*", help="스테이징 제외 경로들")
    parser.add_argument("--no-index", action="store_true", help="generate_index.py 재빌드 생략")
    parser.add_argument("--prefer-theirs-data", action="store_true", help="CI용: 충돌 시 원격 스케줄/리포트 CSV 보존")
    args = parser.parse_args()

    if args.action == "commit":
        commit_local(args.message, paths=args.paths, exclude=args.exclude)
    else:
        ok = sync_and_push(
            args.message,
            paths=args.paths,
            rebuild_index=not args.no_index,
            prefer_theirs_data=args.prefer_theirs_data,
        )
        if not ok:
            sys.exit(1)


if __name__ == "__main__":
    main()

