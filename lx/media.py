"""영상 주소 확인 + 음성만 MP3 로 추출.

- 플레이어를 열거나 재생하지 않고 콘텐츠 정보(content.php)만 읽는다 → 출석/진도 기록 변경 없음.
- ffmpeg 가 원격 영상에서 음성만 읽어 곧바로 MP3 로 저장(영상 파일은 디스크에 저장하지 않음).
  재생 시간만큼 기다리지 않고 네트워크/CPU 가 허용하는 최대 속도로 처리한다.
- 접근 거부(401/403)·DRM/암호화 스트림은 우회하지 않고 RestrictedError 로 보고.
"""
import html
import os
import re
import subprocess
import sys
import threading
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path

from .common import DEBUG_DIR

MEDIA_EXT = (".mp4", ".m4a", ".mp3", ".m3u8", ".webm", ".mov", ".flv", ".aac", ".wav")
UNSUPPORTED = {"youtube": "유튜브 링크 콘텐츠", "zoom": "Zoom 녹화 링크", "link": "외부 링크"}


class RestrictedError(Exception):
    """접근/녹화 제한. 우회하지 않고 사용자에게 보고."""


class UnsupportedError(Exception):
    pass


class Stopped(Exception):
    pass


# ------------------------------------------------------------------ resolve
def resolve(s, lec):
    """반환: {"media": [url...], "referer": url}"""
    if lec["source"] == "canvas_file":
        comp = lec.get("completion") or {}
        if comp and comp.get("completed") is False:
            # 파일 열람 자체가 모듈 '보기' 완료 처리를 일으킬 수 있으므로 건드리지 않음
            raise RestrictedError("모듈 완료 조건 미충족 상태 — 열람 시 진도가 바뀔 수 있어 건너뜀")
        if not lec.get("file_url"):
            raise UnsupportedError("파일 주소 없음")
        return {"media": [lec["file_url"]], "referer": s.base + "/"}

    for k, why in UNSUPPORTED.items():
        if k in (lec.get("content_type") or ""):
            raise UnsupportedError(why)
    if not lec.get("content_id"):
        raise UnsupportedError("content_id 없음(Commons 콘텐츠가 아님)")
    view = lec.get("view_url") or ""
    host = urllib.parse.urlparse(view)
    if not host.netloc:
        raise UnsupportedError("콘텐츠 서버 주소(view_url)를 찾지 못함")
    origin = f"{host.scheme}://{host.netloc}"
    url = (f"{origin}/viewer/ssplayer/uniplayer_support/content.php?"
           f"content_id={urllib.parse.quote(str(lec['content_id']))}")
    st, _, body, _ = s.request(url, {"Referer": view, "Accept": "*/*"})
    if st in (401, 403):
        raise RestrictedError(f"콘텐츠 정보 접근 거부(HTTP {st}) — 학습기간 종료 또는 권한 제한")
    if st >= 400:
        raise UnsupportedError(f"콘텐츠 정보 요청 실패 HTTP {st}")
    text = body.decode("utf-8", "replace")
    urls = parse_content_xml(text, origin)
    if not urls:
        DEBUG_DIR.mkdir(exist_ok=True)
        (DEBUG_DIR / f"content_{lec['content_id']}.xml").write_text(text, encoding="utf-8")
        if re.search(r"drm|widevine|playready", text, re.I):
            raise RestrictedError("DRM 보호 콘텐츠 — 추출하지 않음")
        raise UnsupportedError("영상 주소를 찾지 못함(debug/content_*.xml 확인)")
    return {"media": urls, "referer": view}


def _abs(u, origin):
    u = html.unescape(u.strip())
    if u.startswith("//"):
        return "https:" + u
    if u.startswith("/"):
        return origin + u
    return u


def parse_content_xml(text, origin):
    templates, mains, others = [], [], []
    try:
        elems = list(ET.fromstring(text.strip().encode("utf-8")).iter())
    except ET.ParseError:
        elems = []
    for e in elems:
        tag = e.tag.lower() if isinstance(e.tag, str) else ""
        val = (e.text or "").strip()
        if not val:
            continue
        if "[MEDIA_FILE]" in val:
            templates.append(val)
        elif tag in ("main_media", "media_file") and not val.startswith("http"):
            mains.append(val)
        elif val.startswith(("http", "/")) and urllib.parse.urlparse(val).path.lower().endswith(MEDIA_EXT):
            others.append(val)
    media = []
    tpl = next((t for t in templates if "progressive" in t.lower()), templates[0] if templates else None)
    if tpl:
        media += [_abs(tpl.replace("[MEDIA_FILE]", m), origin) for m in mains]
    media += [_abs(o, origin) for o in others]
    if not media:  # XML 파싱 실패 대비
        for u in re.findall(r"https?://[^\s\"'<>]+", text):
            if urllib.parse.urlparse(u).path.lower().endswith(MEDIA_EXT):
                media.append(html.unescape(u))
    return list(dict.fromkeys(media))


# ------------------------------------------------------------------ access check
def check_access(s, url, referer):
    """1KB 만 요청해 접근 가능 여부와 DRM/암호화 여부 확인."""
    is_m3u8 = urllib.parse.urlparse(url).path.lower().endswith(".m3u8")
    st, h, body, _ = s.request(url, {"Referer": referer, "Range": "bytes=0-1023", "Accept": "*/*"},
                               max_bytes=None if is_m3u8 else 1024)
    if st in (401, 403, 451):
        raise RestrictedError(f"영상 파일 접근 거부(HTTP {st}) — 우회하지 않음")
    if st >= 400:
        raise UnsupportedError(f"영상 파일 요청 실패 HTTP {st}")
    ctype = (h.get("Content-Type") or "").lower()
    if "text/html" in ctype:
        raise RestrictedError("영상 대신 HTML 페이지 반환(로그인/권한 필요) — 우회하지 않음")
    if is_m3u8 or "mpegurl" in ctype:
        if re.search(r"#EXT-X-(SESSION-)?KEY:(?!.*METHOD=NONE)", body.decode("utf-8", "replace")):
            raise RestrictedError("암호화(DRM/AES) 스트리밍 — 추출하지 않음")


def pick_source(s, res):
    last = None
    for u in res["media"]:
        try:
            check_access(s, u, res["referer"])
            return u
        except RestrictedError:
            raise
        except Exception as e:
            last = e
    raise last or UnsupportedError("영상 주소 없음")


# ------------------------------------------------------------------ ffmpeg
_procs, _lock = set(), threading.Lock()
_DUR = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_OUT = re.compile(r"out_time_(?:us|ms)=(\d+)")


def ffmpeg_exe():
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def kill_all():
    with _lock:
        for p in list(_procs):
            try:
                p.kill()
            except Exception:
                pass


def extract_mp3(s, url, referer, out: Path, title, on_progress, stop):
    """음성만 모노 64kbps MP3 로 저장. on_progress(현재초, 전체초|None) 호출. 반환: 길이(초)."""
    out.parent.mkdir(parents=True, exist_ok=True)
    part = out.parent / (out.name + ".part")
    cmd = [ffmpeg_exe(), "-nostdin", "-hide_banner", "-loglevel", "info", "-nostats",
           "-progress", "pipe:2", "-y"]
    if url.startswith("http"):
        hdr = f"User-Agent: Mozilla/5.0\r\nReferer: {referer}\r\n"
        ck = s.jar.header(url)
        if ck:
            hdr += f"Cookie: {ck}\r\n"
        cmd += ["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5",
                "-headers", hdr]
    cmd += ["-i", url, "-vn", "-sn", "-dn",
            "-ac", "1", "-ar", "22050", "-c:a", "libmp3lame", "-b:a", "64k",
            "-metadata", f"title={title}", "-f", "mp3", str(part)]

    kw = {}
    if sys.platform == "win32":
        kw["creationflags"] = 0x00004000          # BELOW_NORMAL: PC 가 버벅이지 않게
    else:
        kw["preexec_fn"] = lambda: os.nice(10)
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
                            encoding="utf-8", errors="replace", **kw)
    with _lock:
        _procs.add(proc)
    total, cur, tail = None, 0.0, []
    try:
        for line in proc.stderr:
            if stop.is_set():
                proc.kill()
                break
            m = _DUR.search(line)
            if m and total is None:
                total = int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3])
            m = _OUT.match(line.strip())
            if m:
                cur = int(m[1]) / 1e6
                on_progress(cur, total)
            elif "=" not in line[:20]:
                tail = (tail + [line.strip()])[-12:]
        rc = proc.wait()
    finally:
        with _lock:
            _procs.discard(proc)
    if stop.is_set():
        part.unlink(missing_ok=True)
        raise Stopped()
    err = " ".join(tail)
    if rc != 0 or not part.exists() or part.stat().st_size < 5_000:
        part.unlink(missing_ok=True)
        if re.search(r"\b40[13]\b|Forbidden|Unauthorized", err):
            raise RestrictedError("음성 추출 중 접근 거부 — 우회하지 않음")
        if re.search(r"drm|decrypt|encrypt", err, re.I):
            raise RestrictedError("암호화 콘텐츠 — 추출하지 않음")
        raise RuntimeError(f"ffmpeg 실패: {err[-300:]}")
    if total and cur < total * 0.9:
        part.unlink(missing_ok=True)
        raise RuntimeError(f"중간에 끊김({cur / total:.0%}) — 네트워크 확인 후 다시 실행")
    part.replace(out)
    return total or cur
