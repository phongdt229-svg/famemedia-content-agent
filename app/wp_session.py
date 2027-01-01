"""Đăng nhập WordPress bằng tên và mật khẩu, thay lớp WP của core/wp_publish.py.

Kế thừa WP để giữ nguyên get() (thử lại) và write() (chống đăng trùng); chỉ thay cách đăng nhập và call().
Mật khẩu, cookie, nonce chỉ nằm trong bộ nhớ.
"""
import base64
import json
import re
from urllib.parse import urlsplit

import httpx

from validators import host
from wp_publish import WP, WPError

LOCAL_HOSTS = ("127.0.0.1", "localhost")
USER_AGENT = "FameMediaContentAgent/1.0"
APP_PASSWORD_HINT = ("Hãy dùng mật khẩu ứng dụng: trong WordPress vào Người dùng → Hồ sơ → "
                     "Mật khẩu ứng dụng.")
# Dấu hiệu trang đăng nhập đòi thêm mã xác thực hoặc CAPTCHA.
EXTRA_CHECK = re.compile(r"g-recaptcha|h-captcha|cf-turnstile|captcha|name=[\"'](?:authcode|two[-_]factor[^\"']*|"
                         r"otp|2fa[^\"']*|googleotp|wfls-token)[\"']|two-factor|validate_2fa", re.I)
NONCE_ERRORS = ("rest_cookie_invalid_nonce", "rest_not_logged_in")


class LoginError(WPError):
    """Không đăng nhập được; message là hướng dẫn cho người dùng."""


def normalize_url(url):
    url = (url or "").strip()
    if not url:
        raise LoginError("Chưa nhập URL website.")
    if "//" not in url:
        url = "https://" + url
    p = urlsplit(url)
    if p.scheme not in ("http", "https") or not p.hostname or p.username or p.password:
        raise LoginError("URL website không hợp lệ.")
    path = re.sub(r"/(?:wp-admin(?:/.*)?|wp-login\.php|wp-json(?:/.*)?)/?$", "", p.path).rstrip("/")
    return f"{p.scheme}://{p.netloc}{path}"


def require_secure(url):
    p = urlsplit(url)
    if p.scheme != "https" and p.hostname not in LOCAL_HOSTS:
        raise LoginError("Website phải dùng https để không lộ mật khẩu.")


class WPSession(WP):
    def __init__(self, url, user, password, login_path="/wp-login.php", timeout=30, backoff=2):
        self.input_url = normalize_url(url)
        require_secure(self.input_url)
        self.user, self._password = user, password
        self.login_path = "/" + (login_path or "wp-login.php").strip().lstrip("/")
        self.timeout, self.backoff = timeout, backoff
        self.base = self.site = None          # base: địa chỉ REST (home); site: nơi có wp-login (siteurl)
        self.rest_route = False
        self.mode = self.nonce = None         # mode: "basic" hoặc "cookie"
        self.client = self._new_client()

    def __repr__(self):
        return f"<WPSession {self.base or self.input_url} mode={self.mode}>"

    def _new_client(self):
        # Không tự chuyển hướng: lệnh kèm mật khẩu, cookie, nonce không được đi sang nơi khác.
        return httpx.Client(timeout=self.timeout, follow_redirects=False, headers={"User-Agent": USER_AGENT})

    def close(self):
        self.client.close()
        self._password = self.nonce = None

    # --- xác định website
    def discover(self):
        info = None
        with httpx.Client(timeout=self.timeout, follow_redirects=True, headers={"User-Agent": USER_AGENT}) as c:
            for rest_route in (False, True):
                url = self.input_url + ("/?rest_route=/" if rest_route else "/wp-json/")
                try:
                    r = c.get(url)
                except httpx.HTTPError as e:
                    raise LoginError(f"Không kết nối được website: {e}", True)
                if r.status_code in (403, 429):
                    raise LoginError(f"Tường lửa hoặc plugin bảo mật đang chặn (HTTP {r.status_code}).")
                try:
                    data = r.json()
                except ValueError:
                    continue
                if r.status_code == 200 and isinstance(data, dict) and data.get("url") and data.get("home"):
                    info, self.rest_route = data, rest_route
                    final = str(r.url)
                    break
        if not info:
            raise LoginError("Không tìm thấy REST API của WordPress tại địa chỉ này.")
        wanted = host(self.input_url)
        for u in (final, info["url"], info["home"]):
            if host(u) != wanted:
                raise LoginError(f"Website chuyển sang tên miền khác ({host(u)}), đã dừng. "
                                 "Nhập đúng tên miền rồi thử lại.")
        self.base, self.site = info["home"].rstrip("/"), info["url"].rstrip("/")
        require_secure(self.base)
        require_secure(self.site)

    # --- đăng nhập
    def connect(self):
        """Đăng nhập và trả thông tin tài khoản. Mỗi lần gọi chỉ gửi mật khẩu thường một lần."""
        self.discover()
        self.client.close()
        self.client, self.mode, self.nonce = self._new_client(), None, None
        if re.fullmatch(r"[A-Za-z0-9]{24}", re.sub(r"\s", "", self._password)):
            self.mode = "basic"
            r = self._send("GET", "users/me", params={"context": "edit"})
            if r.status_code == 200:
                return self._account(self._json(r))
            self.mode = None
        self._cookie_login()
        return self.me()

    def me(self):
        return self._account(self.call("GET", "users/me", params={"context": "edit"}))

    @staticmethod
    def _account(me):
        caps = me.get("capabilities") or {}
        return {"name": me.get("name"), "roles": me.get("roles") or [],
                "publish_posts": bool(caps.get("publish_posts")),
                "unfiltered_html": bool(caps.get("unfiltered_html"))}

    def _cookie_login(self):
        url = self.site + self.login_path
        self.client.cookies.clear()
        try:
            self._check_login_status(self.client.get(url))
            r = self.client.post(url, data={"log": self.user, "pwd": self._password, "testcookie": "1",
                                            "redirect_to": self.site + "/wp-admin/", "wp-submit": "Log In"})
        except httpx.HTTPError as e:
            raise LoginError(f"Không kết nối được trang đăng nhập: {e}", True)
        logged_in = any(c.name.startswith("wordpress_logged_in_") for c in self.client.cookies.jar)
        if r.status_code in (302, 303) and logged_in:
            self.mode = "cookie"
            self._refresh_nonce()
            return
        self._check_login_status(r, allow_redirect=True)
        if EXTRA_CHECK.search(r.text):
            raise LoginError("Website bật xác thực 2 lớp hoặc CAPTCHA. " + APP_PASSWORD_HINT)
        raise LoginError("Sai tên đăng nhập hoặc mật khẩu, hoặc website yêu cầu xác minh thêm. "
                         + APP_PASSWORD_HINT)

    def _check_login_status(self, r, allow_redirect=False):
        if r.status_code in (403, 429):
            raise LoginError(f"Tường lửa hoặc plugin bảo mật đang chặn (HTTP {r.status_code}). "
                             + APP_PASSWORD_HINT)
        if r.status_code == 404 or (r.is_redirect and not allow_redirect):
            raise LoginError("Website đã đổi đường dẫn đăng nhập. Nhập đường dẫn đúng ở mục nâng cao.")
        if r.status_code >= 500:
            raise LoginError(f"Trang đăng nhập đang lỗi (HTTP {r.status_code}).", True)

    def _refresh_nonce(self):
        try:
            r = self.client.get(self.site + "/wp-admin/admin-ajax.php", params={"action": "rest-nonce"})
        except httpx.HTTPError as e:
            raise WPError(f"không kết nối được WordPress: {e}", True)
        nonce = r.text.strip()
        if r.status_code != 200 or not re.fullmatch(r"[0-9a-f]{8,16}", nonce):
            self.nonce = None
            raise LoginError("Đăng nhập xong nhưng không lấy được nonce (phiên bị từ chối). " + APP_PASSWORD_HINT)
        self.nonce = nonce

    # --- gọi REST
    def _send(self, method, path, data=None, params=None, headers=None):
        params = dict(params or {})
        if self.rest_route:
            url, params = self.base + "/", {"rest_route": f"/wp/v2/{path}", **params}
        else:
            url = f"{self.base}/wp-json/wp/v2/{path}"
        h = {"Accept": "application/json"}
        if self.mode == "basic":
            h["Authorization"] = "Basic " + base64.b64encode(f"{self.user}:{self._password}".encode()).decode()
        elif self.mode == "cookie":
            h["X-WP-Nonce"] = self.nonce or ""
        if data is not None and not isinstance(data, bytes):
            data, h["Content-Type"] = json.dumps(data).encode(), "application/json"
        h.update(headers or {})
        try:
            return self.client.request(method, url, params=params or None, content=data, headers=h)
        except httpx.HTTPError as e:
            raise WPError(f"không kết nối được WordPress: {e}", True)

    @staticmethod
    def _error_code(r):
        try:
            return r.json().get("code")
        except (ValueError, AttributeError):
            return None

    def _json(self, r):
        if r.is_redirect:
            raise WPError(f"website chuyển hướng ({r.status_code} → {r.headers.get('location')}), đã dừng")
        if r.status_code >= 400:
            raise WPError(f"WordPress trả {r.status_code}: {r.text[:300]}",
                          r.status_code >= 500 or r.status_code == 429)
        try:
            return r.json()
        except ValueError as e:
            raise WPError(f"WordPress trả dữ liệu không phải JSON: {e}", True)

    def _request(self, method, path, data=None, params=None, headers=None):
        if not self.mode:
            raise WPError("chưa đăng nhập WordPress")
        r = self._send(method, path, data, params, headers)
        # Nonce hoặc phiên hết hạn: lấy nonce mới một lần, vẫn lỗi thì đăng nhập lại một lần.
        if self.mode == "cookie":
            for relogin in (False, True):
                if r.status_code not in (401, 403) or self._error_code(r) not in NONCE_ERRORS:
                    break
                if relogin:
                    self._cookie_login()
                else:
                    try:
                        self._refresh_nonce()
                    except LoginError:
                        continue
                r = self._send(method, path, data, params, headers)
        return r

    def call(self, method, path, data=None, params=None, headers=None):
        return self._json(self._request(method, path, data, params, headers))

    def get_all(self, path, **params):
        """Đọc hết các trang theo header X-WP-TotalPages."""
        out, page, pages = [], 1, 1
        while page <= pages:
            r = self._request("GET", path, params={**params, "per_page": 100, "page": page})
            out += self._json(r)
            pages = int(r.headers.get("X-WP-TotalPages") or 1)
            page += 1
        return out
