"""영상 주소/자막 확인, 오디오 추출.

- 플레이어를 재생하지 않고 콘텐츠 메타데이터(content.php)만 읽는다 → 진도/출석 기록 변경 없음.
- 접근이 거부되거나(401/403), DRM·암호화 스트림이면 우회하지 않고 RestrictedError 로 보고.
"""
import html
import re
import subprocess
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path

from .common import DEBUG_DIR, log

MEDIA_EXT = (".mp4", ".m4a", ".mp3", ".m3u8", ".webm", ".mov", ".flv", ".aac", ".wav")
CAPTION_EXT = (".vtt", ".srt", ".smi", ".sami")
UNSUPPORTED = {"youtube": "유튜브 링크 콘텐츠(유튜브에서 직접 자막 확인 필요)",
               "zoom": "Zoom 녹화 링크", "link": "외부 링크"}


class RestrictedError(Exception):
    """접근/녹화 제한. 우회하지 않고 사용자에게 보고."""


class UnsupportedError(Exception):
    pass


# ------------------------------------------------------------------ resolve
def resolve(s, lec):
    """반환: {"media": [url...], "captions": [url...], "referer": url}"""
    if lec["source"] == "canvas_file":
        return _resolve_canvas_file(s, lec)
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
    DEBUG_DIR.mkdir(exist_ok=True)
    (DEBUG_DIR / f"content_{lec['content_id']}.xml").write_text(text, encoding="utf-8")
    res = parse_content_xml(text, origin)
    res["referer"] = view
    if not res["media"] and not res["captions"]:
        low = text.lower()
        if "drm" in low or "widevine" in low or "playready" in low:
            raise RestrictedError("DRM 보호 콘텐츠 — 녹음/추출하지 않음")
        raise UnsupportedError("영상 주소를 찾지 못함(debug/content_*.xml 확인)")
    return res


def _abs(u, origin):
    u = html.unescape(u.strip())
    if u.startswith("//"):
        return "https:" + u
    if u.startswith("/"):
        return origin + u
    return u


def parse_content_xml(text, origin):
    media, captions = [], []
    try:
        root = ET.fromstring(text.strip().encode("utf-8"))
        elems = list(root.iter())
    except ET.ParseError:
        elems = []

    templates, mains, others = [], [], []
    for e in elems:
        tag = e.tag.lower() if isinstance(e.tag, str) else ""
        val = (e.text or "").strip()
        if not val:
            continue
        if "[MEDIA_FILE]" in val:
            templates.append(val)
        elif tag in ("main_media", "media_file") and not val.startswith("http"):
            mains.append(val)
        elif any(k in tag for k in ("caption", "subtitle")) or val.lower().endswith(CAPTION_EXT):
            captions.append(val)
        elif val.startswith(("http", "/")) and urllib.parse.urlparse(val).path.lower().endswith(MEDIA_EXT):
            others.append(val)

    # 템플릿([MEDIA_FILE]) + 파일명 조합
    tpl = next((t for t in templates if "progressive" in t.lower()), templates[0] if templates else None)
    if tpl:
        for m in mains:
            media.append(_abs(tpl.replace("[MEDIA_FILE]", m), origin))
    media += [_abs(o, origin) for o in others]

    # XML 파싱이 안 되는 경우 대비: 정규식으로 URL 수집
    if not media:
        for u in re.findall(r"https?://[^\s\"'<>]+", text):
            if urllib.parse.urlparse(u).path.lower().endswith(MEDIA_EXT):
                media.append(html.unescape(u))
    caps = []
    for c in captions:
        if not c.lower().split("?")[0].endswith(CAPTION_EXT):
            continue
        if not c.startswith(("http", "/")) and tpl:
            c = tpl.replace("[MEDIA_FILE]", c)
        caps.append(_abs(c, origin))
    return {"media": list(dict.fromkeys(media)), "captions": list(dict.fromkeys(caps))}


def _resolve_canvas_file(s, lec):
    comp = lec.get("completion") or {}
    if comp and comp.get("completed") is False:
        # 파일 열람 자체가 모듈 '보기' 완료 처리를 일으킬 수 있으므로 건드리지 않음
        raise RestrictedError("모듈 완료 조건 미충족 상태 — 열람 시 진도가 바뀔 수 있어 건너뜀")
    caps = []
    if lec.get("media_entry_id"):
        try:
            tracks = s.api(f"/api/v1/media_objects/{lec['media_entry_id']}/media_tracks")
            for t in tracks or []:
                if t.get("url") and (t.get("locale") or "").startswith("ko"):
                    caps.insert(0, t["url"])
                elif t.get("url"):
                    caps.append(t["url"])
        except Exception:
            pass
    return {"media": [lec["file_url"]] if lec.get("file_url") else [], "captions": caps,
            "referer": s.base + "/"}


# ------------------------------------------------------------------ captions
_TS = re.compile(r"(\d{1,2}):(\d{2}):(\d{2})[.,](\d{1,3})|(\d{1,2}):(\d{2})[.,](\d{1,3})")


def _secs(m):
    if m.group(1):
        return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
    return int(m.group(5)) * 60 + int(m.group(6))


def parse_captions(text):
    """VTT/SRT/SMI → [(start_sec, text)]"""
    segs = []
    if "<sync" in text.lower():  # SAMI
        for m in re.finditer(r"<sync[^>]*start\s*=\s*\"?(\d+)[^>]*>(.*?)(?=<sync|</body|$)", text, re.I | re.S):
            t = re.sub(r"<br\s*/?>", " ", m.group(2), flags=re.I)
            t = html.unescape(re.sub(r"<[^>]+>", "", t)).replace("\xa0", " ").strip()
            if t:
                segs.append((int(m.group(1)) / 1000, t))
        return segs
    blocks = re.split(r"\r?\n\s*\r?\n", text)
    for b in blocks:
        lines = [l.strip() for l in b.strip().splitlines() if l.strip()]
        idx = next((i for i, l in enumerate(lines) if "-->" in l), None)
        if idx is None:
            continue
        m = _TS.search(lines[idx])
        t = " ".join(re.sub(r"<[^>]+>", "", l) for l in lines[idx + 1:]).strip()
        if m and t:
            segs.append((_secs(m), html.unescape(t)))
    return segs


def fetch_captions(s, urls, referer):
    for u in urls:
        st, _, body, _ = s.request(u, {"Referer": referer, "Accept": "*/*"})
        if st >= 400:
            continue
        for enc in ("utf-8-sig", "cp949", "euc-kr"):
            try:
                text = body.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        else:
            continue
        segs = parse_captions(text)
        if len(segs) >= 5:
            return segs, u
    return None, None


# ------------------------------------------------------------------ audio
def check_access(s, url, referer):
    """1KB만 요청해 접근 가능 여부와 DRM/암호화 여부 확인."""
    st, h, body, _ = s.request(url, {"Referer": referer, "Range": "bytes=0-1023", "Accept": "*/*"},
                               max_bytes=1024 if not url.lower().split("?")[0].endswith(".m3u8") else None)
    if st in (401, 403, 451):
        raise RestrictedError(f"영상 파일 접근 거부(HTTP {st}) — 우회하지 않음")
    if st >= 400:
        raise UnsupportedError(f"영상 파일 요청 실패 HTTP {st}")
    ctype = (h.get("Content-Type") or "").lower()
    if "text/html" in ctype:
        raise RestrictedError("영상 대신 HTML 페이지 반환(로그인/권한 필요) — 우회하지 않음")
    if url.lower().split("?")[0].endswith(".m3u8") or "mpegurl" in ctype:
        txt = body.decode("utf-8", "replace")
        if re.search(r"#EXT-X-(SESSION-)?KEY:(?!.*METHOD=NONE)", txt):
            raise RestrictedError("암호화(DRM/AES) 스트리밍 — 녹음/추출하지 않음")


def ffmpeg_exe():
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def extract_audio(s, url, referer, out_path: Path):
    """영상에서 음성만 16kHz 모노 저비트레이트로 추출(영상 디코딩 없음, 가벼움)."""
    hdr = (f"User-Agent: Mozilla/5.0\r\nReferer: {referer}\r\n"
           + (f"Cookie: {s.jar.header(url)}\r\n" if s.jar.header(url) else ""))
    tmp = out_path.with_suffix(".part.m4a")
    cmd = [ffmpeg_exe(), "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
           "-headers", hdr, "-i", url, "-vn", "-sn", "-dn",
           "-ac", "1", "-ar", "16000", "-c:a", "aac", "-b:a", "32k", str(tmp)]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0 or not tmp.exists() or tmp.stat().st_size < 10_000:
        err = (r.stderr or "").strip()[-500:]
        tmp.unlink(missing_ok=True)
        if re.search(r"40[13]|Forbidden|Unauthorized", err):
            raise RestrictedError(f"음성 추출 중 접근 거부 — 우회하지 않음 ({err[-120:]})")
        if re.search(r"drm|decrypt|encrypt", err, re.I):
            raise RestrictedError("암호화 콘텐츠 — 녹음/추출하지 않음")
        raise RuntimeError(f"ffmpeg 실패: {err}")
    tmp.replace(out_path)
    return out_path


def get_audio(s, res, out_path: Path):
    last = None
    for u in res["media"]:
        try:
            check_access(s, u, res["referer"])
            log("  음성 추출 중(영상은 받지 않고 음성만)...")
            return extract_audio(s, u, res["referer"], out_path)
        except RestrictedError:
            raise
        except Exception as e:
            last = e
    raise last or UnsupportedError("영상 주소 없음")
