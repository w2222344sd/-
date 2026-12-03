"""과목/주차별 강의 영상 목록 파악.

1순위: LearningX 강의콘텐츠 목록(allcomponents_db). LearningX 탭을 headless 브라우저로 한 번 열어
       페이지가 스스로 호출하는 API 응답을 그대로 가로채어 사용한다(추측 X). 토큰/URL은 캐시.
2순위: Canvas 모듈의 동영상 파일.

동영상 플레이어는 열지 않는다 → 출석/진도 기록에 영향 없음.
"""
import re
import time
import urllib.parse
from datetime import datetime

from .common import DATA, DEBUG_DIR, log, read_json, write_json
from .session import HttpError, launch_browser, save_cookies

DOC_TYPES = {"pdf", "file", "text", "html", "wiki_page", "assignment", "quiz", "discussion",
             "attendance_item", "document", "ppt", "hwp", "doc", "image", "link", "url"}
VIDEO_HINTS = {"movie", "video", "mp4", "everlec", "screenlecture", "vod", "media", "youtube",
               "zoom", "flv", "wmv", "mov", "m3u8"}
TAB_KEYWORDS = ["강의콘텐츠", "강의 콘텐츠", "콘텐츠", "LearningX", "학습", "주차", "강의"]
WEEK_RE = re.compile(r"(\d{1,2})\s*주\s*차|week\s*(\d{1,2})|(\d{1,2})\s*주\b", re.I)


# ------------------------------------------------------------------ courses
def list_courses(s):
    courses = s.api("/api/v1/courses", {"per_page": 100, "include[]": ["term"],
                                          "state[]": ["available", "completed"]})
    out = [c for c in courses if c.get("name") and not c.get("access_restricted_by_date")]
    out.sort(key=lambda c: (str((c.get("term") or {}).get("start_at") or ""), c["name"]), reverse=True)
    return out


def week_from_text(text):
    m = WEEK_RE.search(text or "")
    if m:
        return int(next(g for g in m.groups() if g))
    return None


# ------------------------------------------------------------------ modules
def module_index(s, course_id):
    """모듈(주차) 구조: 아이템 제목 → 모듈 이름, 그리고 동영상 파일 목록."""
    try:
        mods = s.api(f"/api/v1/courses/{course_id}/modules", {"include[]": ["items"], "per_page": 100})
    except HttpError:
        return {}, []
    title_to_week, files = {}, []
    for pos, m in enumerate(mods, 1):
        wk = week_from_text(m.get("name")) or pos
        items = m.get("items")
        if items is None:  # 아이템이 많으면 별도 호출 필요
            try:
                items = s.api(f"/api/v1/courses/{course_id}/modules/{m['id']}/items", {"per_page": 100})
            except HttpError:
                items = []
        for it in items:
            t = (it.get("title") or "").strip()
            if t:
                title_to_week.setdefault(t, (wk, m.get("name")))
            if it.get("type") == "File":
                files.append((wk, m.get("name"), it))
    return title_to_week, files


# ------------------------------------------------------------------ LearningX
def _cache_path(course_id):
    return DATA / "learningx" / f"{course_id}.json"


def _fetch_components_direct(s, course_id):
    """캐시된 토큰/URL 로 직접 호출(브라우저 불필요)."""
    info = read_json(DATA / "learningx_auth.json", {}) or {}
    tmpl, token = info.get("url_template"), info.get("token")
    if not tmpl:
        return None
    url = tmpl.replace("{course_id}", str(course_id))
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        data, _ = s.get_json(url, headers)
        return data
    except Exception:
        return None


def _capture_components_with_browser(s, course_id):
    """LearningX 탭을 headless 로 열어 페이지가 호출하는 목록 API 응답을 가로챈다."""
    from playwright.sync_api import sync_playwright
    tabs = s.api(f"/api/v1/courses/{course_id}/tabs") or []
    ext = [t for t in tabs if "external_tools" in (t.get("html_url") or "")]

    def score(t):
        lbl = t.get("label") or ""
        return min([i for i, k in enumerate(TAB_KEYWORDS) if k.lower() in lbl.lower()] or [99])
    ext.sort(key=score)
    urls = [s.base + t["html_url"] for t in ext[:4]]
    if not urls:
        return None

    got = {}

    def on_response(resp):
        u = resp.url
        if "/learningx/api/" in u and "components" in u and "data" not in got:
            try:
                got["data"] = resp.json()
                got["url"] = u
                got["auth"] = resp.request.headers.get("authorization")
            except Exception:
                pass

    with sync_playwright() as p:
        ctx = launch_browser(p, s.cfg, headless=True)
        ctx.add_cookies(s.jar.cookies)
        ctx.on("response", on_response)
        page = ctx.new_page()
        for u in urls:
            try:
                page.goto(u, wait_until="domcontentloaded", timeout=45000)
            except Exception:
                continue
            for _ in range(30):  # 최대 15초 대기
                if "data" in got:
                    break
                page.wait_for_timeout(500)
            if "data" in got:
                break
        save_cookies(ctx)
        ctx.close()
    s.reload_cookies()
    if "data" not in got:
        return None
    token = None
    if got.get("auth", "").lower().startswith("bearer "):
        token = got["auth"].split(" ", 1)[1]
    token = token or s.jar.value("xn_api_token")
    tmpl = re.sub(r"/courses/\d+/", "/courses/{course_id}/", got["url"])
    write_json(DATA / "learningx_auth.json", {"url_template": tmpl, "token": token,
                                              "saved_at": datetime.now().isoformat()})
    return got["data"]


def learningx_components(s, course_id, refresh=False):
    data = None if refresh else _fetch_components_direct(s, course_id)
    if data is None:
        log("  LearningX 목록을 가져오는 중(브라우저 백그라운드 실행, 10~30초)...")
        data = _capture_components_with_browser(s, course_id)
    if data is not None:
        write_json(_cache_path(course_id), data)
    return data


def _iter_components(raw):
    if isinstance(raw, dict):
        for k in ("components", "data", "items", "list", "result"):
            if isinstance(raw.get(k), list):
                return raw[k]
        return []
    return raw or []


def _parse_dt(v):
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except Exception:
        return None


def parse_learningx(raw, course, title_to_week):
    lectures = []
    start = _parse_dt(course.get("start_at") or (course.get("term") or {}).get("start_at"))
    for c in _iter_components(raw):
        cc = c.get("commons_content") or {}
        ctype = str(cc.get("content_type") or c.get("type") or "").lower()
        title = (c.get("title") or cc.get("title") or "").strip()
        if not title or ctype in DOC_TYPES:
            continue
        is_video = bool(cc.get("content_id")) or any(h in ctype for h in VIDEO_HINTS)
        if not is_video:
            continue
        # 주차 결정: 컴포넌트 필드 → 모듈 매칭 → 제목 → 공개일 기준
        week, wname = None, None
        for k in ("week_position", "week", "section_position", "lesson_position", "position_week"):
            if isinstance(c.get(k), int) and c[k] > 0:
                week = c[k]
                break
        for k in ("section_title", "week_title", "module_name"):
            if not week and c.get(k):
                week, wname = week_from_text(c[k]), c[k]
        if not week and title in title_to_week:
            week, wname = title_to_week[title]
        if not week:
            week = week_from_text(title)
        if not week and start:
            ua = _parse_dt(c.get("unlock_at") or c.get("start_at"))
            if ua:
                week = max(1, (ua - start).days // 7 + 1)
        lectures.append({
            "key": f"lx-{course['id']}-{c.get('component_id') or c.get('id') or cc.get('content_id')}",
            "source": "learningx",
            "course_id": course["id"],
            "course_name": course["name"],
            "week": week or 0,
            "week_name": wname or "",
            "title": title,
            "content_type": ctype,
            "content_id": cc.get("content_id"),
            "view_url": cc.get("view_url") or c.get("view_url") or "",
            "duration": cc.get("duration") or c.get("duration"),
            "unlock_at": c.get("unlock_at"),
        })
    return lectures


# ------------------------------------------------------------------ main entry
def list_lectures(s, course, refresh=False):
    title_to_week, mod_files = module_index(s, course["id"])
    lectures = []
    raw = learningx_components(s, course["id"], refresh=refresh)
    if raw is not None:
        lectures = parse_learningx(raw, course, title_to_week)

    # Canvas 모듈의 동영상 파일 (LearningX 와 중복 제목 제외)
    seen = {l["title"] for l in lectures}
    for wk, wname, it in mod_files:
        if it.get("title") in seen or not it.get("content_id"):
            continue
        try:
            f = s.api(f"/api/v1/courses/{course['id']}/files/{it['content_id']}")
        except Exception:
            continue
        ctype = (f.get("content-type") or f.get("mime_class") or "").lower()
        if not (ctype.startswith("video") or ctype.startswith("audio") or f.get("mime_class") in ("video", "audio")):
            continue
        lectures.append({
            "key": f"cf-{course['id']}-{f['id']}",
            "source": "canvas_file",
            "course_id": course["id"], "course_name": course["name"],
            "week": wk, "week_name": wname or "", "title": it.get("title") or f.get("display_name"),
            "content_type": ctype, "file_id": f["id"], "file_url": f.get("url"),
            "media_entry_id": f.get("media_entry_id"),
            "completion": (it.get("completion_requirement") or {}),
        })

    lectures.sort(key=lambda l: (l["week"] or 99, l["title"]))
    return lectures


def dump_debug(s, course):
    """구조가 예상과 다를 때 분석용 원본 덤프(개인정보 포함 가능 → 공유 시 주의)."""
    d = DEBUG_DIR / str(course["id"])
    d.mkdir(parents=True, exist_ok=True)
    write_json(d / "course.json", course)
    for name, path in [("tabs", f"/api/v1/courses/{course['id']}/tabs"),
                       ("modules", f"/api/v1/courses/{course['id']}/modules?include[]=items&per_page=100")]:
        try:
            write_json(d / f"{name}.json", s.api(path))
        except Exception as e:
            write_json(d / f"{name}.json", {"error": str(e)})
    raw = learningx_components(s, course["id"], refresh=True)
    write_json(d / "learningx_components.json", raw)
    return d
