"""일괄 MP3 추출: 제한된 병렬 처리, 이어하기(이미 있는 mp3 는 건너뜀), 진행률 표시."""
import shutil
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

from . import media
from .common import fmt_ts, log, out_dir, safe_name


def assign_paths(cfg, lectures):
    """과목명/주차/강의명.mp3 — 전체 목록 기준으로 한 번 계산해야 동일 제목이 매번 같은 파일명을 받는다."""
    used, paths = {}, {}
    for l in lectures:
        wk = f"{l['week']:02d}주차" if l.get("week") else "주차미상"
        d = out_dir(cfg) / safe_name(l["course_name"], 40) / wk
        name = safe_name(l["title"], 80)
        p = d / f"{name}.mp3"
        used[p] = used.get(p, 0) + 1
        if used[p] > 1:
            p = d / f"{name} ({used[p]}).mp3"
        paths[l["key"]] = p
    return paths


class Progress:
    def __init__(self, total):
        self.total, self.ok, self.bad = total, 0, 0
        self.t0 = time.time()
        self.active = {}          # key -> [title, 현재초, 전체초]
        self.done_sec = 0.0       # 완료된 강의의 재생시간 합
        self.durs = []            # 길이를 아는 강의들(평균 계산용)
        self.lock = threading.Lock()

    # ---- 워커에서 호출
    def start(self, key, title):
        with self.lock:
            self.active[key] = [title, 0.0, None]

    def tick(self, key, cur, total):
        with self.lock:
            a = self.active.get(key)
            if a:
                if total and a[2] is None:
                    self.durs.append(total)
                a[1], a[2] = cur, total or a[2]

    def finish(self, key, ok, dur=0.0):
        with self.lock:
            self.active.pop(key, None)
            if ok:
                self.ok += 1
                self.done_sec += dur
            else:
                self.bad += 1

    def say(self, msg):
        with self.lock:
            print("\r" + " " * (shutil.get_terminal_size().columns - 1) + "\r" + msg, flush=True)

    # ---- 표시
    def status(self):
        with self.lock:
            fin = self.ok + self.bad
            elapsed = max(time.time() - self.t0, 1e-6)
            cur_sum = sum(a[1] for a in self.active.values())
            speed = (self.done_sec + cur_sum) / elapsed            # 재생시간 ÷ 실제시간
            parts = [f"{fin}/{self.total} 완료 · 남은 {self.total - fin}개"]
            if self.active:
                parts.append(" ".join(
                    f"[{a[0][:10]} {a[1] / a[2]:.0%}]" if a[2] else f"[{a[0][:10]} …]"
                    for a in self.active.values()))
            if elapsed > 3 and speed > 0:
                parts.append(f"속도 {speed:.1f}배속")
                avg = sum(self.durs) / len(self.durs) if self.durs else None
                if avg:
                    unstarted = self.total - fin - len(self.active)
                    rest = sum(max((a[2] or avg) - a[1], 0) for a in self.active.values()) + unstarted * avg
                    parts.append(f"남은 시간 약 {fmt_ts(rest / speed)}")
            return " · ".join(parts)

    def render(self):
        w = shutil.get_terminal_size().columns - 1
        print("\r" + self.status()[:w].ljust(w), end="", flush=True)


def _report(cfg, lec, reason):
    d = out_dir(cfg) / safe_name(lec["course_name"], 40)
    d.mkdir(parents=True, exist_ok=True)
    with (d / "_접근제한_보고.txt").open("a", encoding="utf-8") as f:
        f.write(f"{time.strftime('%Y-%m-%d %H:%M')}\t{lec['week'] or '?'}주차\t{lec['title']}\t{reason}\n")


def _work(s, cfg, lec, out, prog, stop):
    key, label = lec["key"], f"[{lec['week'] or '?'}주차] {lec['title']}"
    prog.start(key, lec["title"])
    status, dur = "error", 0.0
    try:
        res = media.resolve(s, lec)
        url = media.pick_source(s, res)
        for attempt in (1, 2):                    # 일시적 네트워크 오류는 1회 재시도
            try:
                dur = media.extract_mp3(s, url, res["referer"], out, lec["title"],
                                        lambda c, t: prog.tick(key, c, t), stop)
                break
            except (media.RestrictedError, media.Stopped):
                raise
            except Exception:
                if attempt == 2 or stop.is_set():
                    raise
        status = "ok"
        prog.say(f"  ✓ {label}  ({out.stat().st_size / 1e6:.1f}MB, {fmt_ts(dur)})")
    except media.Stopped:
        status = "stopped"
    except media.RestrictedError as e:
        status = "restricted"
        prog.say(f"  ⚠ {label}: 접근/녹화 제한 — {e} (우회하지 않고 건너뜀)")
        _report(cfg, lec, f"제한: {e}")
    except media.UnsupportedError as e:
        status = "unsupported"
        prog.say(f"  - {label}: 처리 불가 — {e}")
        _report(cfg, lec, f"미지원: {e}")
    except Exception as e:
        prog.say(f"  ✗ {label}: {e}")
    prog.finish(key, status == "ok", dur)
    return status


def run_batch(s, cfg, targets, paths, workers):
    """반환: {key: status}. 이미 mp3 가 있는 강의는 건너뜀."""
    todo = [l for l in targets if not paths[l["key"]].exists()]
    if len(targets) - len(todo):
        log(f"이미 추출된 {len(targets) - len(todo)}개는 건너뜁니다.")
    if not todo:
        log("새로 처리할 강의가 없습니다.")
        return {}
    workers = max(1, min(int(workers), 4, len(todo)))
    log(f"{len(todo)}개 강의 처리 시작 (동시 {workers}개). 중단: Ctrl+C → 다시 실행하면 이어서 진행\n")
    prog, stop, results = Progress(len(todo)), threading.Event(), {}
    ex = ThreadPoolExecutor(max_workers=workers)
    futs = {ex.submit(_work, s, cfg, l, paths[l["key"]], prog, stop): l for l in todo}
    pending = set(futs)
    try:
        while pending:
            done, pending = wait(pending, timeout=0.5, return_when=FIRST_COMPLETED)
            for f in done:
                results[futs[f]["key"]] = f.result()
            prog.render()
    except KeyboardInterrupt:
        stop.set()
        media.kill_all()
        ex.shutdown(wait=True, cancel_futures=True)
        prog.say("중단했습니다. 완료된 강의는 보존되며, 다시 실행하면 나머지부터 이어서 처리합니다.")
        return results
    ex.shutdown()
    prog.say(prog.status())
    el = time.time() - prog.t0
    c = {k: list(results.values()).count(k) for k in set(results.values())}
    log(f"\n완료: 성공 {c.get('ok', 0)} / 접근·녹화 제한 {c.get('restricted', 0)} / "
        f"처리 불가 {c.get('unsupported', 0)} / 오류 {c.get('error', 0)}"
        f" — 총 {fmt_ts(el)} 소요, 평균 {prog.done_sec / max(el, 1e-6):.1f}배속")
    if c.get("restricted") or c.get("unsupported"):
        log("제한·처리 불가 목록: output/<과목>/_접근제한_보고.txt")
    if c.get("error"):
        log("오류 난 강의는 같은 명령을 다시 실행하면 그 강의만 재시도합니다.")
    return results
