"""로그인 세션 관리.

- 최초 로그인: 브라우저 창을 띄워 사용자가 직접 로그인 → 쿠키를 data/cookies.json 에 저장.
- 이후 모든 API 호출은 브라우저 없이 저장된 쿠키로 urllib 요청(가벼움).
- 브라우저는 LearningX 토큰이 필요할 때만 headless 로 잠깐 띄움.
"""
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from .common import COOKIE_FILE, PROFILE_DIR, log, read_json, write_json

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")


class AuthError(Exception):
    pass


class HttpError(Exception):
    def __init__(self, status, url):
        super().__init__(f"HTTP {status}: {url}")
        self.status = status
        self.url = url


# ---------------------------------------------------------------- browser
def launch_browser(p, cfg, headless):
    """설치된 Edge/Chrome 을 우선 사용(추가 다운로드 불필요), 실패 시 Playwright chromium."""
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    ch = cfg.get("browser_channel", "auto")
    if ch == "auto":
        channels = ["msedge", "chrome", None] if sys.platform == "win32" else ["chrome", "msedge", None]
    elif ch == "chromium":
        channels = [None]
    else:
        channels = [ch, None]
    last = None
    for c in channels:
        try:
            kw = {"user_data_dir": str(PROFILE_DIR), "headless": headless,
                  "args": ["--mute-audio"]}
            if cfg.get("browser_path"):
                kw["executable_path"] = cfg["browser_path"]
            elif c:
                kw["channel"] = c
            if not headless:
                kw["no_viewport"] = True
            return p.chromium.launch_persistent_context(**kw)
        except Exception as e:  # 해당 브라우저 없음
            last = e
    raise RuntimeError(
        "브라우저를 실행할 수 없습니다. Edge/Chrome 이 없다면 다음을 실행하세요:\n"
        "  python -m playwright install chromium\n" f"(원인: {last})")


def save_cookies(ctx):
    write_json(COOKIE_FILE, ctx.cookies())


def interactive_login(cfg):
    from playwright.sync_api import sync_playwright
    base = cfg["base_url"]
    with sync_playwright() as p:
        ctx = launch_browser(p, cfg, headless=False)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(base + "/", wait_until="domcontentloaded")
        log("\n브라우저 창에서 직접 로그인하세요 (학번/비밀번호는 이 프로그램이 저장하지 않습니다).")
        input("로그인이 끝나 대시보드가 보이면 이 창에서 Enter 를 누르세요... ")
        save_cookies(ctx)
        ctx.close()
    s = Session(cfg)
    me = s.api("/api/v1/users/self")
    log(f"로그인 확인: {me.get('name')} (Canvas user id {me.get('id')})")
    return me


# ---------------------------------------------------------------- cookies
class CookieJar:
    def __init__(self, cookies):
        self.cookies = cookies or []

    def header(self, url):
        u = urllib.parse.urlparse(url)
        host, path, now = u.hostname or "", u.path or "/", time.time()
        out = []
        for c in self.cookies:
            d = c.get("domain", "").lstrip(".")
            if not (host == d or host.endswith("." + d)):
                continue
            if not path.startswith(c.get("path", "/")):
                continue
            exp = c.get("expires", -1)
            if exp and exp > 0 and exp < now:
                continue
            if c.get("secure") and u.scheme != "https":
                continue
            out.append(f"{c['name']}={c['value']}")
        return "; ".join(out)

    def value(self, name):
        for c in self.cookies:
            if c.get("name") == name:
                return c.get("value")
        return None


# ---------------------------------------------------------------- session
class Session:
    def __init__(self, cfg):
        self.cfg = cfg
        self.base = cfg["base_url"]
        cookies = read_json(COOKIE_FILE)
        if not cookies:
            raise AuthError("저장된 로그인 세션이 없습니다. 먼저 'login' 을 실행하세요.")
        self.jar = CookieJar(cookies)

    def reload_cookies(self):
        self.jar = CookieJar(read_json(COOKIE_FILE))

    def request(self, url, headers=None, max_bytes=None, timeout=60, method="GET"):
        h = {"User-Agent": UA, "Accept": "application/json, text/plain, */*"}
        ck = self.jar.header(url)
        if ck:
            h["Cookie"] = ck
        h.update(headers or {})
        req = urllib.request.Request(url, headers=h, method=method)
        try:
            resp = urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            try:
                body = e.read(4000)
            except Exception:
                body = b""
            return e.code, e.headers, body, url
        with resp:
            body = resp.read(max_bytes) if max_bytes else resp.read()
            return resp.status, resp.headers, body, resp.geturl()

    def get_json(self, url, headers=None):
        st, h, body, final = self.request(url, headers)
        if st in (401, 403):
            raise AuthError(f"인증 실패(HTTP {st}). 로그인 세션이 만료되었을 수 있습니다 → 'login' 재실행.\n{url}")
        if st >= 400:
            raise HttpError(st, url)
        text = body.decode("utf-8", "replace").lstrip()
        if text.startswith("while(1);"):
            text = text[len("while(1);"):]
        try:
            return json.loads(text), h
        except json.JSONDecodeError:
            raise AuthError("JSON 대신 HTML 이 반환되었습니다(로그인 페이지로 이동된 것으로 보임). "
                            "'login' 을 다시 실행하세요.")

    def api(self, path, params=None):
        """Canvas REST API (GET 전용, 페이지네이션 자동)."""
        url = path if path.startswith("http") else self.base + path
        if params:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params, doseq=True)
        acc = None
        while url:
            data, h = self.get_json(url)
            if not isinstance(data, list):
                return data
            acc = (acc or []) + data
            url = _next_link(h.get("Link", ""))
        return acc or []


def _next_link(link):
    for part in link.split(","):
        if 'rel="next"' in part:
            return part[part.find("<") + 1:part.find(">")]
    return None
