"""공통 설정/경로/유틸리티."""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
PROFILE_DIR = ROOT / "browser_profile"
COOKIE_FILE = DATA / "cookies.json"
STATE_FILE = DATA / "state.json"
DEBUG_DIR = ROOT / "debug"

DEFAULTS = {
    "base_url": "https://canvas.dongseo.ac.kr",
    "output_dir": "output",
    "browser_channel": "auto",      # auto | msedge | chrome | chromium
    "whisper_model": "small",       # tiny | base | small | medium (사양이 낮으면 base)
    "whisper_threads": 0,           # 0 = 자동
    "keep_audio": False,
    "summarize": True,
    "claude_model": "claude-opus-5-5",
    "claude_effort": "medium",      # low | medium | high
    "use_batch_api": False,         # True면 Message Batches API(50% 할인, 최대 24시간 대기)
}


def load_config():
    cfg = dict(DEFAULTS)
    p = ROOT / "config.json"
    if p.exists():
        cfg.update(json.loads(p.read_text(encoding="utf-8")))
    cfg["base_url"] = cfg["base_url"].rstrip("/")
    return cfg


def out_dir(cfg):
    p = Path(cfg["output_dir"])
    return p if p.is_absolute() else ROOT / p


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def safe_name(s, maxlen=60):
    s = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", str(s or "")).strip(" .")
    s = re.sub(r"\s+", " ", s)
    return (s[:maxlen].rstrip(" .") or "untitled")


def fmt_ts(sec):
    sec = int(sec or 0)
    h, r = divmod(sec, 3600)
    m, s = divmod(r, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def parse_selection(text, n):
    """'all', '1,3,5-7' 같은 입력을 0-based 인덱스 리스트로."""
    text = (text or "").strip().lower()
    if text in ("", "all", "a", "전체"):
        return list(range(n))
    out = []
    for part in re.split(r"[,\s]+", text):
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            out.extend(range(int(a) - 1, int(b)))
        else:
            out.append(int(part) - 1)
    return [i for i in dict.fromkeys(out) if 0 <= i < n]


class State:
    """처리 이력(재개용). data/state.json"""

    def __init__(self):
        self.d = read_json(STATE_FILE, {}) or {}

    def get(self, key):
        return self.d.get(key, {})

    def update(self, key, **kw):
        self.d.setdefault(key, {}).update(kw)
        write_json(STATE_FILE, self.d)


def log(msg):
    print(msg, flush=True)


def die(msg, code=1):
    print(f"\n[오류] {msg}", file=sys.stderr)
    sys.exit(code)
