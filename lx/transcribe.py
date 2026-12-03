"""로컬 Whisper(faster-whisper, CPU int8) 음성 인식 — 저사양 PC용 설정."""
import os

from .common import fmt_ts, log

_model = None


def get_model(cfg):
    global _model
    if _model is None:
        from faster_whisper import WhisperModel
        threads = cfg.get("whisper_threads") or max(1, (os.cpu_count() or 2) - 1)
        log(f"  Whisper 모델 로드: {cfg['whisper_model']} (CPU int8, {threads}스레드)"
            " — 최초 1회 모델 다운로드가 있을 수 있음")
        _model = WhisperModel(cfg["whisper_model"], device="cpu", compute_type="int8",
                              cpu_threads=threads)
    return _model


def transcribe(cfg, audio_path, hint=""):
    """반환: [(start_sec, text)]"""
    model = get_model(cfg)
    segments, info = model.transcribe(
        str(audio_path), language="ko", beam_size=1, vad_filter=True,
        condition_on_previous_text=False,       # 반복 환각 방지
        initial_prompt=(f"대학 강의 녹취. 과목: {hint}." if hint else None),
    )
    total = info.duration or 1
    out, last_pct = [], -10
    for seg in segments:
        t = seg.text.strip()
        if t:
            out.append((seg.start, t))
        pct = int(seg.end / total * 100)
        if pct >= last_pct + 10:
            log(f"    인식 진행 {pct}% ({fmt_ts(seg.end)}/{fmt_ts(total)})")
            last_pct = pct
    return out
