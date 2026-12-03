"""동서대 LearningX 강의 녹취·요약 도구.

사용법:
  python main.py              대화형 메뉴
  python main.py login        브라우저를 띄워 직접 로그인(세션 저장)
  python main.py courses      수강 과목 목록
  python main.py lectures     과목 선택 → 주차별 강의 영상 목록
  python main.py test         강의 1개만 시험 처리
  python main.py run          선택한 과목의 여러 강의 일괄 처리(테스트 성공 후)
  python main.py exam         과목 기말 총정리(주차 요약본만 사용, API 1회)
  python main.py probe        구조 분석용 원본 데이터 덤프(debug/)
옵션: --course N  --select "1,3,5-8"  --no-summary  --refresh  --force
"""
import argparse
import sys

from lx import discover, pipeline
from lx.common import DATA, die, load_config, log, parse_selection, read_json, write_json
from lx.session import AuthError, Session, interactive_login

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass


def pick(prompt, n, arg=None, single=False):
    if arg:
        sel = parse_selection(arg, n)
    else:
        sel = parse_selection(input(prompt), n)
    if single:
        if not sel:
            die("선택이 올바르지 않습니다.")
        return sel[0]
    return sel


def choose_course(s, args):
    courses = discover.list_courses(s)
    if not courses:
        die("수강 과목을 찾지 못했습니다.")
    log("\n수강 과목:")
    for i, c in enumerate(courses, 1):
        term = (c.get("term") or {}).get("name") or ""
        log(f"  {i:2d}. {c['name']}  {('(' + term + ')') if term else ''}")
    i = pick("과목 번호: ", len(courses), args.course, single=True)
    return courses[i]


def show_lectures(lectures):
    log(f"\n강의 영상 {len(lectures)}개:")
    for i, l in enumerate(lectures, 1):
        dur = f" ({int(float(l['duration']) // 60)}분)" if str(l.get("duration") or "").replace(".", "").isdigit() else ""
        log(f"  {i:3d}. [{l['week'] or '?':>2}주차] {l['title']}{dur}  <{l['content_type'] or l['source']}>")


def get_lectures(s, course, args):
    lectures = discover.list_lectures(s, course, refresh=args.refresh)
    if not lectures:
        log("\n강의 영상을 찾지 못했습니다. 'python main.py probe' 로 구조를 덤프해 확인해 주세요.")
        sys.exit(1)
    return lectures


def summarize_counts(results):
    from collections import Counter
    c = Counter(results)
    log(f"\n완료: 성공 {c['ok']} / 접근·녹화 제한 {c['restricted']} / 미지원 {c['unsupported']} / 오류 {c['error']}")
    if c["restricted"] or c["unsupported"]:
        log("제한·미지원 목록은 output/<과목>/_접근제한_보고.txt 에 기록했습니다(우회 시도 없음).")


def cmd_test(s, cfg, args):
    course = choose_course(s, args)
    lectures = get_lectures(s, course, args)
    show_lectures(lectures)
    i = pick("\n테스트할 강의 번호 1개 (짧은 강의 추천): ", len(lectures), args.select, single=True)
    if cfg.get("use_batch_api"):
        log("(테스트는 즉시 결과 확인을 위해 일반 API 로 요약합니다)")
    cfg = dict(cfg, use_batch_api=False)
    r = pipeline.process(s, cfg, lectures[i], do_summary=not args.no_summary)
    if r == "ok":
        write_json(DATA / "test_passed.json", {"course": course["name"], "lecture": lectures[i]["title"]})
        log("\n✅ 테스트 성공! 결과 파일을 열어 품질을 확인한 뒤 'run' 으로 일괄 처리하세요.")
    else:
        log("\n❌ 테스트 실패. 위 메시지를 확인하세요. (다른 강의로 다시 test 가능)")
    summarize_counts([r])


def cmd_run(s, cfg, args):
    if not read_json(DATA / "test_passed.json") and not args.force:
        die("아직 테스트를 통과하지 않았습니다. 먼저 'python main.py test' 로 강의 1개를 확인하세요.\n"
            "(그래도 진행하려면 --force)")
    course = choose_course(s, args)
    lectures = get_lectures(s, course, args)
    show_lectures(lectures)
    sel = pick("\n처리할 강의 (예: all / 1-5 / 2,4,7): ", len(lectures), args.select)
    targets = [lectures[i] for i in sel]
    log(f"\n{len(targets)}개 강의를 순서대로 처리합니다. 중단(Ctrl+C) 후 다시 실행하면 완료된 강의는 건너뜁니다.")
    results = [pipeline.process(s, cfg, l, do_summary=not args.no_summary) for l in targets]
    if cfg.get("use_batch_api") and cfg.get("summarize") and not args.no_summary:
        pipeline.batch_summaries(cfg, targets)
    summarize_counts(results)
    if not args.no_summary and input("\n이 과목 기말 총정리본도 만들까요? (API 1회) [y/N]: ").strip().lower() == "y":
        pipeline.course_exam_summary(cfg, course["name"])


def main():
    ap = argparse.ArgumentParser(description="LearningX 강의 녹취·요약")
    ap.add_argument("cmd", nargs="?", default="menu",
                    choices=["menu", "login", "courses", "lectures", "test", "run", "exam", "probe"])
    ap.add_argument("--course", help="과목 번호")
    ap.add_argument("--select", help="강의 번호 선택 (all, 1-5, 2,4)")
    ap.add_argument("--no-summary", action="store_true", help="녹취록만 생성(Claude 호출 안 함)")
    ap.add_argument("--refresh", action="store_true", help="강의 목록 새로 가져오기")
    ap.add_argument("--force", action="store_true", help="테스트 없이 일괄 처리")
    args = ap.parse_args()
    cfg = load_config()

    cmd = args.cmd
    if cmd == "menu":
        log("=== LearningX 강의 녹취·요약 ===\n 1) 로그인\n 2) 과목/강의 목록 보기\n"
            " 3) 강의 1개 테스트\n 4) 일괄 처리\n 5) 과목 기말 총정리\n 0) 종료")
        cmd = {"1": "login", "2": "lectures", "3": "test", "4": "run", "5": "exam"}.get(input("선택: ").strip())
        if not cmd:
            return

    if cmd == "login":
        interactive_login(cfg)
        return
    try:
        s = Session(cfg)
        s.api("/api/v1/users/self")
    except AuthError as e:
        die(f"{e}\n→ 'python main.py login' 으로 다시 로그인하세요.")

    try:
        if cmd == "courses":
            for i, c in enumerate(discover.list_courses(s), 1):
                log(f"  {i:2d}. {c['name']}")
        elif cmd == "lectures":
            show_lectures(get_lectures(s, choose_course(s, args), args))
        elif cmd == "test":
            cmd_test(s, cfg, args)
        elif cmd == "run":
            cmd_run(s, cfg, args)
        elif cmd == "exam":
            pipeline.course_exam_summary(cfg, choose_course(s, args)["name"])
        elif cmd == "probe":
            d = discover.dump_debug(s, choose_course(s, args))
            log(f"덤프 저장: {d}  (개인정보가 포함될 수 있으니 공유 전 확인)")
    except AuthError as e:
        die(f"{e}")
    except KeyboardInterrupt:
        log("\n중단했습니다. 다시 실행하면 완료된 강의는 건너뜁니다.")


if __name__ == "__main__":
    main()
