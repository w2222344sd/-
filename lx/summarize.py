"""Claude API 요약 — 호출 수/토큰 최소화.

- 강의 1개당 API 1회. 녹취록은 로컬에서 군말·반복 제거 + 1분 단위 문단으로 압축 후 전송.
- 시험 관련 키워드 문장은 로컬에서 미리 추출(무료) → 요약 파일 맨 아래 첨부.
- use_batch_api=true 면 Message Batches API 로 일괄 제출(비용 50% 절감, 결과 대기 필요).
- 이미 요약된 강의는 다시 호출하지 않음.
"""
import re
import time

from .common import DATA, fmt_ts, log, read_json, write_json

FILLERS = re.compile(r"(?<!\S)(어+|음+|으+음|에+|아+|그그+)(?=[\s,.]|$)[,.]?")
EXAM_KW = re.compile(r"시험|출제|기말|중간|문제로|문제 나|중요|꼭|반드시|외우|암기|기억해|"
                     r"범위|페이지|쪽|p\.\s*\d|교재|챕터|chapter|정리해|강조", re.I)

SYSTEM = """너는 대학생의 기말고사 복습을 돕는 조교다. 입력은 온라인 강의의 자동 녹취록(또는 자막)이며 음성 인식 오류가 섞여 있다.
규칙:
- 녹취록에 있는 내용만 사용한다. 추측으로 내용을 지어내지 않는다. 언급이 없으면 "언급 없음"이라고 쓴다.
- 문맥상 명백한 음성 인식 오류(전문용어 오인식 등)는 바로잡아 쓰되, 확실하지 않으면 원문 옆에 (인식 불확실)이라고 표시한다.
- [mm:ss] 표시는 강의 내 대략적인 시점이다. 시험 관련 언급·강조에는 시점을 함께 적는다.
- 한국어 Markdown 으로, 군더더기 없이 작성한다."""

TEMPLATE = """과목: {course}
강의: {week}주차 - {title}

아래 녹취록을 다음 형식으로 정리해 줘.

## 1. 강의 전체 내용
주제 흐름에 따라 소제목을 나누고, 각 소제목마다 핵심 개념·정의·논리를 빠짐없이 정리(교수님 설명 순서 유지).

## 2. 시험 출제 관련 직접 언급
"시험에 나온다/중요하다/꼭 알아라" 등 직접 언급을 원문에 가깝게 인용 + 시점. 없으면 "언급 없음".

## 3. 반복적으로 강조한 개념
개념 | 강조 방식(반복 횟수·표현) | 핵심 설명 — 표로.

## 4. 교재 페이지 및 시험 범위
언급된 교재 페이지·챕터·시험 범위·과제 정보를 그대로. 없으면 "언급 없음".

## 5. 교수님이 든 구체적 사례
사례 | 설명하려던 개념 | 요점.

## 6. 예상 문제
- 객관식 5문항(보기 4개, 정답·짧은 해설)
- 단답형 5문항(정답)
- 서술형 3문항(모범답안 핵심 요지)
2~3번에서 강조된 내용을 우선 출제.

<녹취록>
{transcript}
</녹취록>"""

EXAM_TEMPLATE = """과목: {course}
아래는 이 과목 각 주차 강의 요약본이다. 이를 바탕으로 기말고사 대비 총정리본을 만들어 줘.

## 1. 시험 범위·출제 관련 언급 총정리 (주차 표시)
## 2. 여러 주차에 걸쳐 반복 강조된 핵심 개념 TOP 15
## 3. 주차별 한눈에 보기 (주차 | 핵심 주제 | 꼭 외울 것)
## 4. 최종 예상 문제 (객관식 10, 단답형 10, 서술형 5 — 정답/모범답안 포함)

<주차별 요약>
{summaries}
</주차별 요약>"""


# ------------------------------------------------------------------ local preprocessing
def compress(segs, para_sec=60):
    """[(sec, text)] → '[mm:ss] 문단' 형태. 군말/연속 중복 제거로 토큰 절감."""
    out, buf, start, prev = [], [], None, None
    for sec, t in segs:
        t = FILLERS.sub("", t)
        t = re.sub(r"\s+", " ", t).strip(" ,")
        if len(t) < 2 or t == prev:      # 빈 문장 / Whisper 반복 환각
            continue
        prev = t
        if start is None:
            start = sec
        buf.append(t)
        if sec - start >= para_sec:
            out.append(f"[{fmt_ts(start)}] " + " ".join(buf))
            buf, start = [], None
    if buf:
        out.append(f"[{fmt_ts(start)}] " + " ".join(buf))
    return "\n".join(out)


def exam_highlights(segs):
    """시험 관련 키워드가 들어간 문장(앞뒤 문맥 포함) — API 없이 로컬 추출."""
    hits = []
    for i, (sec, t) in enumerate(segs):
        if EXAM_KW.search(t):
            ctx = " ".join(x[1] for x in segs[max(0, i - 1):i + 2])
            hits.append(f"- [{fmt_ts(sec)}] {ctx}")
    return list(dict.fromkeys(hits))


# ------------------------------------------------------------------ API
_client = None


def client():
    global _client
    if _client is None:
        import anthropic
        _client = anthropic.Anthropic()
    return _client


FALLBACK_MODELS = ("claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-2", "claude-opus-5")


def _params(cfg, user_text):
    p = {"model": cfg["claude_model"], "max_tokens": 16000, "system": SYSTEM,
         "messages": [{"role": "user", "content": user_text}]}
    if cfg.get("claude_effort"):
        p["output_config"] = {"effort": cfg["claude_effort"]}
    return p


def _log_usage(cfg, usage, label):
    rec = read_json(DATA / "usage.json", []) or []
    rec.append({"time": time.strftime("%Y-%m-%d %H:%M"), "label": label, "model": cfg["claude_model"],
                "input": usage.input_tokens, "output": usage.output_tokens})
    write_json(DATA / "usage.json", rec)
    log(f"  Claude 사용량: 입력 {usage.input_tokens:,} / 출력 {usage.output_tokens:,} 토큰")


def call(cfg, user_text, label):
    p = _params(cfg, user_text)
    c = client()
    if cfg["claude_model"] in FALLBACK_MODELS:
        # 안전 분류기 거절 시 서버 측에서 자동으로 다른 모델로 이어서 처리
        with c.beta.messages.stream(**p, betas=["server-side-fallback-2026-07-01"],
                                    fallbacks="default") as st:
            msg = st.get_final_message()
    else:
        with c.messages.stream(**p) as st:
            msg = st.get_final_message()
    if msg.stop_reason == "refusal":
        raise RuntimeError("Claude 가 요청을 거절했습니다(refusal).")
    _log_usage(cfg, msg.usage, label)
    text = "".join(b.text for b in msg.content if b.type == "text").strip()
    if msg.stop_reason == "max_tokens":
        text += "\n\n> (출력 길이 제한으로 일부 잘림)"
    return text


def lecture_prompt(lec, transcript_text):
    return TEMPLATE.format(course=lec["course_name"], week=lec["week"] or "?",
                           title=lec["title"], transcript=transcript_text)


def summarize_lecture(cfg, lec, compressed):
    return call(cfg, lecture_prompt(lec, compressed), lec["title"])


def summarize_course(cfg, course_name, summaries_text):
    return call(cfg, EXAM_TEMPLATE.format(course=course_name, summaries=summaries_text),
                f"{course_name} 총정리")


# ------------------------------------------------------------------ Batch API
def batch_summarize(cfg, jobs):
    """jobs: [(custom_id, user_text)] → {custom_id: text}. 50% 할인, 완료까지 대기."""
    from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
    from anthropic.types.messages.batch_create_params import Request
    c = client()
    pending = read_json(DATA / "pending_batch.json")
    if pending:
        bid = pending["id"]
        log(f"이전에 제출한 배치 {bid} 결과를 이어서 기다립니다.")
    else:
        reqs = [Request(custom_id=cid, params=MessageCreateParamsNonStreaming(**_params(cfg, txt)))
                for cid, txt in jobs]
        b = c.messages.batches.create(requests=reqs)
        bid = b.id
        write_json(DATA / "pending_batch.json", {"id": bid, "ids": [j[0] for j in jobs]})
        log(f"배치 제출 완료({len(reqs)}건, ID {bid}). 보통 1시간 이내, 최대 24시간 걸립니다.")
        log("중간에 프로그램을 꺼도 다음 실행 때 이어서 받습니다.")
    while True:
        b = c.messages.batches.retrieve(bid)
        if b.processing_status == "ended":
            break
        log(f"  배치 처리 중... 남은 {b.request_counts.processing}건 (60초 후 재확인)")
        time.sleep(60)
    out = {}
    for r in c.messages.batches.results(bid):
        if r.result.type == "succeeded":
            m = r.result.message
            _log_usage(cfg, m.usage, f"batch:{r.custom_id}")
            out[r.custom_id] = "".join(x.text for x in m.content if x.type == "text").strip()
        else:
            log(f"  [{r.custom_id}] 실패: {r.result.type}")
    (DATA / "pending_batch.json").unlink(missing_ok=True)
    return out
