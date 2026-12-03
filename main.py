"""동서대 LearningX 강의 → MP3 일괄 추출 (NotebookLM 등에 올려 복습용).

  python main.py            메뉴
  python main.py login      브라우저에서 직접 로그인(세션 저장) — 만료되면 자동으로 다시 요청
  python main.py test       강의 1개만 시험 추출
  python main.py run        과목 선택 → 강의 선택 → 일괄 추출 (test 성공 후)
  python main.py probe      목록이 안 나올 때 구조 분석용 덤프(debug/)
옵션: --course N  --select "all|1,3|5-8"  --workers N  --refresh  --force
"""
import argparse
import sys

from lx import batch, discover
from lx.common import TEST_OK_FILE, die, fmt_ts, load_config, log, parse_selection, read_json, write_json
from lx.session import AuthError, Session, interactive_login

if sys.platform == "win32":
    for st in (sys.stdout, sys.stderr):
        try:
            st.reconfigure(encoding="utf-8")
        except Exception:
            pass


def open_session(cfg):
    for attempt in (0, 1):
        try:
            s = Session(cfg)
            s.api("/api/v1/users/self")
            return s
        except AuthError as e:
            if attempt:
                die(str(e))
            log("로그인이 필요합니다. 열리는 브라우저 창에서 직접 로그인하세요.")
            try:
                interactive_login(cfg)
            except AuthError as e2:
                die(str(e2))


def ask(prompt, n, arg=None, single=False):
    sel = parse_selection(arg if arg else input(prompt), n)
    if single:
        if not sel:
            die("선택이 올바르지 않습니다.")
        return sel[0]
    return sel


def choose_lectures(s, cfg, args):
    courses = discover.list_courses(s)
    if not courses:
        die("수강 과목을 찾지 못했습니다.")
    log("\n수강 과목:")
    for i, c in enumerate(courses, 1):
        term = (c.get("term") or {}).get("name") or ""
        log(f"  {i:2d}. {c['name']}  {('(' + term + ')') if term else ''}")
    course = courses[ask("과목 번호: ", len(courses), args.course, single=True)]

    lectures = discover.list_lectures(s, course, refresh=args.refresh)
    if not lectures:
        die("강의 영상을 찾지 못했습니다. 'python main.py probe' 로 구조를 덤프해 확인해 주세요.")
    paths = batch.assign_paths(cfg, lectures)
    log(f"\n강의 영상 {len(lectures)}개 (✓ = 이미 추출됨):")
    for i, l in enumerate(lectures, 1):
        mark = "✓" if paths[l["key"]].exists() else " "
        log(f"  {i:3d}. {mark} [{l['week'] or '?':>2}주차] {l['title']}")
    return lectures, paths


def cmd_test(s, cfg, args):
    lectures, paths = choose_lectures(s, cfg, args)
    i = ask("\n테스트할 강의 번호 1개 (짧은 강의 추천): ", len(lectures), args.select, single=True)
    lec = lectures[i]
    res = batch.run_batch(s, cfg, [lec], paths, 1)
    out = paths[lec["key"]]
    if out.exists():
        write_json(TEST_OK_FILE, {"lecture": lec["title"]})
        log(f"\n✅ 테스트 성공: {out}\n   재생해서 음질을 확인한 뒤 'python main.py run' 으로 일괄 추출하세요.")
    elif not res:
        log("\n(이미 추출된 강의입니다. 다른 강의를 테스트하거나 파일을 지우고 다시 시도하세요.)")
    else:
        log("\n❌ 테스트 실패. 위 메시지를 확인하세요. 다른 강의로 다시 test 해볼 수 있습니다.")


def cmd_run(s, cfg, args):
    if not read_json(TEST_OK_FILE) and not args.force:
        die("아직 테스트를 통과하지 않았습니다. 먼저 'python main.py test' 로 강의 1개를 확인하세요. "
            "(건너뛰려면 --force)")
    lectures, paths = choose_lectures(s, cfg, args)
    sel = ask("\n추출할 강의 (all / 1-5 / 2,4,7): ", len(lectures), args.select)
    batch.run_batch(s, cfg, [lectures[i] for i in sel], paths, args.workers or cfg["workers"])


def main():
    ap = argparse.ArgumentParser(description="LearningX 강의 MP3 추출")
    ap.add_argument("cmd", nargs="?", default="menu", choices=["menu", "login", "test", "run", "probe"])
    ap.add_argument("--course")
    ap.add_argument("--select")
    ap.add_argument("--workers", type=int)
    ap.add_argument("--refresh", action="store_true", help="강의 목록 새로 가져오기")
    ap.add_argument("--force", action="store_true", help="테스트 없이 일괄 처리")
    args = ap.parse_args()
    cfg = load_config()

    cmd = args.cmd
    if cmd == "menu":
        log("=== LearningX 강의 → MP3 ===\n 1) 로그인\n 2) 강의 1개 테스트\n 3) 일괄 추출\n 0) 종료")
        cmd = {"1": "login", "2": "test", "3": "run"}.get(input("선택: ").strip())
        if not cmd:
            return
    if cmd == "login":
        interactive_login(cfg)
        return

    s = open_session(cfg)
    try:
        if cmd == "test":
            cmd_test(s, cfg, args)
        elif cmd == "run":
            cmd_run(s, cfg, args)
        elif cmd == "probe":
            courses = discover.list_courses(s)
            for i, c in enumerate(courses, 1):
                log(f"  {i:2d}. {c['name']}")
            c = courses[ask("과목 번호: ", len(courses), args.course, single=True)]
            log(f"덤프 저장: {discover.dump_debug(s, c)}  (개인정보가 포함될 수 있으니 공유 전 확인)")
    except AuthError as e:
        die(str(e))
    except KeyboardInterrupt:
        log("\n중단했습니다.")


if __name__ == "__main__":
    main()
