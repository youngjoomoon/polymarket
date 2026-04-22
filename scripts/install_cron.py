"""Windows Task Scheduler에 일일 페이퍼 트레이딩 작업 등록/조회/해제.

사용:
  python scripts/install_cron.py install   # 09:00 daily 등록
  python scripts/install_cron.py status    # 등록 상태 조회
  python scripts/install_cron.py run       # 바로 한 번 실행 (테스트)
  python scripts/install_cron.py uninstall # 해제

한글 경로를 포함해서 Python이 native Windows API 호출을 경유해 등록하므로
cp949 인코딩 문제 없음.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

TASK_NAME = "PolymarketPaperDaily"
SCHEDULE_TIME = "09:00"


def batch_path() -> str:
    here = Path(__file__).resolve().parent
    return str(here / "daily_paper.bat")


def run_schtasks(args: list[str]) -> tuple[int, str, str]:
    proc = subprocess.run(
        ["schtasks", *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        encoding="cp949",  # schtasks 출력은 시스템 코드페이지
        errors="replace",
    )
    return proc.returncode, proc.stdout or "", proc.stderr or ""


def cmd_install():
    bat = batch_path()
    # /f 로 기존 작업 덮어쓰기, /sc daily /st 09:00, /rl limited (관리자 불필요)
    rc, out, err = run_schtasks([
        "/create",
        "/tn", TASK_NAME,
        "/tr", f'"{bat}"',
        "/sc", "daily",
        "/st", SCHEDULE_TIME,
        "/f",
    ])
    print("[stdout]", out.strip())
    if err.strip():
        print("[stderr]", err.strip())
    if rc == 0:
        print(f"[OK] 등록 완료: 매일 {SCHEDULE_TIME} '{TASK_NAME}' -> {bat}")
    else:
        print(f"[FAIL] 등록 실패 (rc={rc})")
    return rc


def cmd_status():
    rc, out, err = run_schtasks(["/query", "/tn", TASK_NAME, "/fo", "LIST", "/v"])
    if rc != 0:
        print(f"등록된 작업 없음 (이름: {TASK_NAME})")
        if err.strip():
            print(err.strip())
        return 1
    # 보기 편한 핵심 필드만 출력
    keep_keys = [
        "TaskName", "작업 이름",
        "Next Run Time", "다음 실행 시간",
        "Last Run Time", "마지막 실행 시간",
        "Last Result", "마지막 결과",
        "Status", "상태",
        "Task To Run", "실행할 작업",
        "Schedule Type", "일정 유형",
        "Start Time", "시작 시간",
    ]
    for line in out.splitlines():
        for k in keep_keys:
            if line.strip().startswith(k + ":") or line.strip().startswith(k + " "):
                print(" " + line.strip())
                break
    return 0


def cmd_run():
    rc, out, err = run_schtasks(["/run", "/tn", TASK_NAME])
    print("[stdout]", out.strip())
    if err.strip():
        print("[stderr]", err.strip())
    return rc


def cmd_uninstall():
    rc, out, err = run_schtasks(["/delete", "/tn", TASK_NAME, "/f"])
    print("[stdout]", out.strip())
    if err.strip():
        print("[stderr]", err.strip())
    if rc == 0:
        print(f"[OK] 해제 완료: {TASK_NAME}")
    return rc


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    cmd = sys.argv[1]
    if cmd == "install":
        sys.exit(cmd_install())
    elif cmd == "status":
        sys.exit(cmd_status())
    elif cmd == "run":
        sys.exit(cmd_run())
    elif cmd == "uninstall":
        sys.exit(cmd_uninstall())
    else:
        print(f"unknown command: {cmd}")
        print(__doc__)
        sys.exit(1)


if __name__ == "__main__":
    main()
