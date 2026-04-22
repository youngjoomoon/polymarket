"""daily_paper.py - schtasks가 호출하는 일일 작업.

동작:
  1. polymarket/ 루트로 cd
  2. `python run_paper.py resolve` 실행
  3. `python run_paper.py stats` 실행
  4. 출력 전체를 paper/logs/YYYY-MM-DD_HHMM.log 로 기록
  5. 에러가 발생해도 exit 0 (schtasks가 빨간 X 찍지 않도록)

크론 등록 예:
  schtasks /create /tn "PolymarketPaperDaily" ^
    /tr "python.exe ... scripts/daily_paper.py" ^
    /sc daily /st 09:00 /f
"""

from __future__ import annotations

import io
import subprocess
import sys
import traceback
from datetime import datetime
from pathlib import Path


def run_subcommand(python_exe: str, project: Path, subcmd: str) -> tuple[int, str]:
    """run_paper.py의 subcommand 실행 → (returncode, combined output)."""
    proc = subprocess.run(
        [python_exe, "run_paper.py", subcmd],
        cwd=str(project),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
    )
    return proc.returncode, proc.stdout or ""


def main():
    project = Path(__file__).resolve().parent.parent
    log_dir = project / "paper" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)

    now = datetime.now()
    log_path = log_dir / f"{now:%Y-%m-%d_%H%M}.log"

    python_exe = sys.executable  # schtasks에 등록한 그 python

    buf = io.StringIO()
    buf.write("=" * 72 + "\n")
    buf.write(f"  [{now:%Y-%m-%d %H:%M:%S}] Polymarket Paper Daily\n")
    buf.write(f"  project: {project}\n")
    buf.write(f"  python:  {python_exe}\n")
    buf.write("=" * 72 + "\n\n")

    overall_rc = 0
    for cmd in ("resolve", "stats"):
        buf.write(f"--- {cmd} ---\n")
        try:
            rc, out = run_subcommand(python_exe, project, cmd)
            buf.write(out)
            if not out.endswith("\n"):
                buf.write("\n")
            buf.write(f"[{cmd} returncode={rc}]\n\n")
            if rc != 0:
                overall_rc = rc
        except Exception as e:
            buf.write(f"[ERROR] {e}\n")
            buf.write(traceback.format_exc())
            buf.write("\n")
            overall_rc = 1

    buf.write("[done]\n")

    log_path.write_text(buf.getvalue(), encoding="utf-8")

    # schtasks UI를 위해선 정상 종료가 편하지만, 실패 추적용으로 rc 보존.
    # 수동 디버깅 시 파일 뿐 아니라 콘솔에도 요약 출력.
    print(f"log saved: {log_path} (rc={overall_rc})")
    sys.exit(0)


if __name__ == "__main__":
    main()
