"""Tải trang nguồn (chặn địa chỉ nội bộ) và kiểm chứng trích dẫn bằng mã."""
import datetime as dt
import ipaddress
import socket
import time
from urllib.parse import urljoin, urlsplit

import httpx

import app  # noqa: F401
from keyword_density import extract, tokenize
from validators import _find, host

TIMEOUT = 15
MAX_BYTES = 3 * 1024 * 1024
MAX_REDIRECTS = 5
MIN_QUOTE_TOKENS = 4      # trích dẫn quá ngắn (một con số) khớp được gần như mọi trang


class FetchError(Exception):
    pass


def resolve(hostname, port):
    return [i[4][0] for i in socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)]


def public_ip(ip):
    a = ipaddress.ip_address(ip.split("%")[0])
    a = getattr(a, "ipv4_mapped", None) or a
    return a.is_global and not a.is_multicast


def fetch(url, allow_hosts=(), transport=None):
    """Trả (url cuối, status, content-type, bytes). allow_hosts: website của chính người dùng."""
    deadline = time.monotonic() + TIMEOUT
    with httpx.Client(timeout=TIMEOUT, transport=transport, follow_redirects=False, trust_env=False) as client:
        for _ in range(MAX_REDIRECTS + 1):
            p = urlsplit(url)
            if p.scheme not in ("http", "https") or not p.hostname:
                raise FetchError(f"URL không hợp lệ: {url}")
            try:
                ips = resolve(p.hostname, p.port or (443 if p.scheme == "https" else 80))
            except (OSError, UnicodeError, ValueError) as e:
                raise FetchError(f"không phân giải được {p.hostname}: {e}")
            if host(url) not in allow_hosts and not all(public_ip(i) for i in ips):
                raise FetchError(f"chặn địa chỉ nội bộ: {p.hostname}")
            # Kết nối đúng IP vừa kiểm tra để DNS không đổi được giữa chừng; SNI và Host giữ tên miền.
            ip = f"[{ips[0]}]" if ":" in ips[0] else ips[0]
            netloc = ip + (f":{p.port}" if p.port else "")
            req = client.build_request("GET", p._replace(netloc=netloc, fragment="").geturl(),
                                       headers={"Host": p.netloc.rsplit("@", 1)[-1],
                                                "User-Agent": "Mozilla/5.0 (compatible; ContentChecker/1.0)"},
                                       extensions={"sni_hostname": p.hostname})
            try:
                r = client.send(req, stream=True)
                try:
                    if r.is_redirect:
                        url = urljoin(url, r.headers.get("location", ""))
                        continue
                    data = bytearray()
                    for chunk in r.iter_bytes():
                        data += chunk
                        if len(data) > MAX_BYTES or time.monotonic() > deadline:
                            raise FetchError("trang quá lớn hoặc tải quá lâu")
                    return url, r.status_code, r.headers.get("content-type", ""), bytes(data)
                finally:
                    r.close()
            except httpx.HTTPError as e:
                raise FetchError(f"không tải được: {type(e).__name__}")
        raise FetchError("chuyển hướng quá nhiều lần")


def page_tokens(data, content_type):
    charset = "utf-8"
    if "charset=" in content_type:
        charset = content_type.split("charset=")[1].split(";")[0].strip(" \"'") or charset
    try:
        text = data.decode(charset, "replace")
    except LookupError:
        text = data.decode("utf-8", "replace")
    if "html" not in content_type:
        return tokenize(text)
    return [t for b in extract(text).blocks for t in tokenize(b["text"])]


def verify_claim(claim, **kw):
    """AI chỉ đề xuất; trạng thái do hàm này quyết định."""
    c = {**claim, "status": "unverified"}
    c.pop("checked_at", None)
    try:
        url, status, ctype, data = fetch(str(c.get("source") or ""), **kw)
        if status != 200 or not (ctype.startswith("text/") or "html" in ctype):
            raise FetchError(f"HTTP {status} {ctype}")
    except FetchError as e:
        c.update(status="unreachable", note=str(e))
        return c
    quote = tokenize(str(c.get("quote") or ""))
    if len(quote) >= MIN_QUOTE_TOKENS and _find(page_tokens(data, ctype), quote):
        c.update(status="verified", source=url, checked_at=dt.date.today().isoformat())
    return c
