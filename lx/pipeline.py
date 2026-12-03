"""강의 1개 / 여러 개 처리 파이프라인. 과목/주차별 폴더에 저장."""
import time
from pathlib import Path

from . import media, summarize
from .common import State, fmt_ts, log, out_dir, read_json, safe_name

state = None


def _state():
    global state
    if state is None:
        state = State()
    return state


def lecture_paths(cfg, lec):
    wk = f"{lec['week']:02d}주차" if lec.get("week") else "주차미상"
    d = out_dir(cfg) / safe_name(lec["course_name"], 40) / wk
    base = safe_name(lec["title"])
    return d, d / f"{base}.녹취록.txt", d / f"{base}.요약.md"


def write_transcript(path: Path, lec, segs, how):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        f.write(f"# {lec['course_name']} / {lec['week'] or '?'}주차 / {lec['title']}\n")
        f.write(f"# 출처: {how} / 생성: {time.strftime('%Y-%m-%d %H:%M')}\n\n")
        for sec, t in segs:
            f.write(f"[{fmt_ts(sec)}] {t}\n")


def read_transcript(path: Path):
    segs = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("[") and "] " in line:
            ts, t = line[1:].split("] ", 1)
            parts = [int(x) for x in ts.split(":")]
            sec = sum(v * 60 ** i for i, v in enumerate(reversed(parts)))
            segs.append((sec, t))
    return segs


def report_restriction(cfg, lec, reason):
    d = out_dir(cfg) / safe_name(lec["course_name"], 40)
    d.mkdir(parents=True, exist_ok=True)
    with (d / "_접근제한_보고.txt").open("a", encoding="utf-8") as f:
        f.write(f"{time.strftime('%Y-%m-%d %H:%M')}\t{lec['week'] or '?'}주차\t{lec['title']}\t{reason}\n")


def make_transcript(s, cfg, lec):
    """자막 우선 → 없으면 음성 추출 + Whisper. 반환 (segs, how)"""
    _, tpath, _ = lecture_paths(cfg, lec)
    if tpath.exists():
        log("  기존 녹취록 사용(재처리 안 함)")
        return read_transcript(tpath), "기존 파일"
    res = media.resolve(s, lec)
    if res["captions"]:
        segs, u = media.fetch_captions(s, res["captions"], res["referer"])
        if segs:
            log(f"  제공 자막 사용 ({len(segs)}문장) — Whisper 생략")
            write_transcript(tpath, lec, segs, "제공 자막")
            return segs, "제공 자막"
    if not res["media"]:
        raise media.UnsupportedError("자막도 영상 주소도 없음")
    tpath.parent.mkdir(parents=True, exist_ok=True)
    audio = tpath.with_suffix(".m4a")
    t0 = time.time()
    media.get_audio(s, res, audio)
    log(f"  음성 추출 완료 ({audio.stat().st_size / 1e6:.1f}MB, {time.time() - t0:.0f}초). Whisper 변환 시작")
    from .transcribe import transcribe
    t0 = time.time()
    segs = transcribe(cfg, audio, hint=lec["course_name"])
    log(f"  변환 완료 ({len(segs)}문장, {(time.time() - t0) / 60:.1f}분 소요)")
    if not segs:
        raise RuntimeError("음성 인식 결과가 비어 있음(무음 영상?)")
    write_transcript(tpath, lec, segs, f"Whisper({cfg['whisper_model']})")
    if not cfg.get("keep_audio"):
        audio.unlink(missing_ok=True)
    return segs, "Whisper"


def write_summary(spath: Path, lec, body, segs):
    hl = summarize.exam_highlights(segs)
    with spath.open("w", encoding="utf-8") as f:
        f.write(f"# {lec['course_name']} — {lec['week'] or '?'}주차: {lec['title']}\n\n")
        f.write(body.strip() + "\n")
        if hl:
            f.write("\n---\n## 부록: 녹취록 속 시험/강조 키워드 원문 (자동 추출)\n")
            f.write("\n".join(hl[:60]) + "\n")


def process(s, cfg, lec, do_summary=True):
    """반환: 'ok' | 'restricted' | 'unsupported' | 'error'"""
    st = _state()
    d, tpath, spath = lecture_paths(cfg, lec)
    log(f"\n▶ [{lec['week'] or '?'}주차] {lec['title']}")
    try:
        segs, how = make_transcript(s, cfg, lec)
        st.update(lec["key"], title=lec["title"], transcript=str(tpath), how=how)
    except media.RestrictedError as e:
        log(f"  ⚠ 접근/녹화 제한: {e}  → 우회하지 않고 건너뜀")
        report_restriction(cfg, lec, f"제한: {e}")
        st.update(lec["key"], title=lec["title"], status="restricted", reason=str(e))
        return "restricted"
    except media.UnsupportedError as e:
        log(f"  - 처리 불가: {e}")
        report_restriction(cfg, lec, f"미지원: {e}")
        st.update(lec["key"], title=lec["title"], status="unsupported", reason=str(e))
        return "unsupported"
    except Exception as e:
        log(f"  ✗ 오류: {e}")
        st.update(lec["key"], title=lec["title"], status="error", reason=str(e))
        return "error"

    if do_summary and cfg.get("summarize") and not cfg.get("use_batch_api"):
        if spath.exists():
            log("  기존 요약 있음(API 호출 생략)")
        else:
            try:
                log("  Claude 요약 중...")
                body = summarize.summarize_lecture(cfg, lec, summarize.compress(segs))
                write_summary(spath, lec, body, segs)
            except Exception as e:
                log(f"  ✗ 요약 실패(녹취록은 저장됨): {e}")
                st.update(lec["key"], status="transcribed")
                return "error"
    st.update(lec["key"], status="done")
    log(f"  ✓ 저장: {d}")
    return "ok"


def batch_summaries(cfg, lectures):
    """use_batch_api=true 일 때: 녹취록이 있고 요약이 없는 강의를 한 번에 제출(50% 할인)."""
    from .common import DATA, write_json
    meta_file = DATA / "pending_batch_meta.json"
    meta = read_json(meta_file, {}) or {}
    jobs = []
    if not meta:
        for i, lec in enumerate(lectures):
            _, tpath, spath = lecture_paths(cfg, lec)
            if tpath.exists() and not spath.exists():
                cid = f"lec{i:04d}"
                jobs.append((cid, summarize.lecture_prompt(lec, summarize.compress(read_transcript(tpath)))))
                meta[cid] = {"lec": lec, "tpath": str(tpath), "spath": str(spath)}
        if not jobs:
            log("요약할 새 녹취록이 없습니다.")
            return
        write_json(meta_file, meta)
    results = summarize.batch_summarize(cfg, jobs)
    for cid, text in results.items():
        m = meta.get(cid)
        if m:
            write_summary(Path(m["spath"]), m["lec"], text, read_transcript(Path(m["tpath"])))
            log(f"  ✓ 요약 저장: {m['spath']}")
    meta_file.unlink(missing_ok=True)


def course_exam_summary(cfg, course_name):
    """주차별 요약본(녹취록 X)만 모아 총정리 1회 호출 → 입력 토큰 최소."""
    root = out_dir(cfg) / safe_name(course_name, 40)
    files = sorted(root.glob("*/*.요약.md"))
    if not files:
        log("요약본이 없습니다. 먼저 강의 요약을 만드세요.")
        return None
    parts = []
    for f in files:
        txt = f.read_text(encoding="utf-8").split("\n## 6.")[0]   # 예상문제/부록 제외해 토큰 절감
        txt = txt.split("\n---\n## 부록")[0]
        parts.append(f"### {f.parent.name} / {f.stem.replace('.요약', '')}\n{txt}")
    body = summarize.summarize_course(cfg, course_name, "\n\n".join(parts))
    out = root / "00_기말고사_총정리.md"
    out.write_text(f"# {course_name} 기말고사 총정리\n\n{body}\n", encoding="utf-8")
    log(f"✓ 저장: {out}")
    return out
