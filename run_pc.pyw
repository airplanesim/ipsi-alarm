# 집 PC용: 작업 스케줄러가 10분마다 창 없이 실행. GitHub에서 막히는 곳(kr)과 진학어플라이 경쟁률만 감시.
import os, subprocess, sys, runpy, traceback, datetime
ROOT = os.path.dirname(os.path.abspath(__file__))
os.chdir(ROOT)
os.environ["RUNNER"] = "pc"
log = open(os.path.join(ROOT, "pc.log"), "a", encoding="utf-8")
sys.stdout = sys.stderr = log
print("=====", datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), flush=True)
try:
    subprocess.run(["git", "pull", "-q", "--ff-only"], cwd=ROOT, capture_output=True, timeout=60,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
except Exception as e:
    print("git pull 실패:", e)
# GitHub의 자동 실행(schedule)이 돌지 않아서 PC가 10분마다 GitHub 감시도 실행시킴(이 PC의 gh 로그인 사용)
try:
    r = subprocess.run([r"C:\Program Files\GitHub CLI\gh.exe", "workflow", "run", "watch.yml", "-R", "airplanesim/ipsi-alarm", "-f", "mode=normal"],
                       cwd=ROOT, capture_output=True, timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    print("GitHub 감시 실행:", "됨" if r.returncode == 0 else r.stderr.decode("utf-8", "replace")[:200], flush=True)
except Exception as e:
    print("GitHub 감시 실행 실패:", e, flush=True)
try:
    runpy.run_path(os.path.join(ROOT, "watch.py"), run_name="__main__")
except SystemExit:
    pass
except Exception:
    traceback.print_exc()
# 로그가 너무 커지지 않게 마지막 2000줄만 남김
log.close()
p = os.path.join(ROOT, "pc.log")
with open(p, encoding="utf-8", errors="replace") as f:
    lines = f.readlines()
if len(lines) > 3000:
    with open(p, "w", encoding="utf-8") as f:
        f.writelines(lines[-2000:])
