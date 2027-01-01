"""Máy chủ WordPress giả: wp-login, nonce, REST posts/media."""
import base64
import json
import threading
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

COOKIE = "wordpress_logged_in_abc"
CAPS = {"publish_posts": True, "unfiltered_html": False}


class FakeWP:
    def __init__(self, user="bien-tap", password="mat khau", app_password="abcdEFGH1234ijklMNOP5678"):
        self.user, self.password, self.app_password = user, password, app_password
        self.posts, self.media, self.uploads = {}, {}, {}
        self.pwd_posts, self.creates, self.nonce_n, self.sessions = [], 0, 1, 0
        self.fail_after = 0
        self.login_status, self.login_page = 200, "<form id='loginform'></form>"
        self.login_path = "/wp-login.php"
        self.home = None
        self.pretty = True
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def out(self, code, body=b"", headers=()):
                if not isinstance(body, bytes):
                    body = json.dumps(body).encode()
                self.send_response(code)
                for k, v in headers:
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def cookies(self):
                return SimpleCookie(self.headers.get("Cookie", ""))

            def logged_in(self):
                c = self.cookies()
                return COOKIE in c and c[COOKIE].value == f"s{fake.sessions}"

            def route(self):
                u = urlsplit(self.path)
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                if "rest_route" in q:
                    return q.pop("rest_route"), q
                if u.path.startswith("/wp-json"):
                    return (u.path[len("/wp-json"):] or "/") if fake.pretty else None, q
                return u.path, q

            def authed(self):
                auth = self.headers.get("Authorization")
                if auth:
                    u, _, p = base64.b64decode(auth.split()[1]).decode().partition(":")
                    if u == fake.user and p.replace(" ", "") == fake.app_password:
                        return True
                    self.out(401, {"code": "incorrect_password"})
                elif not self.logged_in():
                    self.out(401, {"code": "rest_not_logged_in"})
                elif self.headers.get("X-WP-Nonce") != fake.nonce:
                    self.out(403, {"code": "rest_cookie_invalid_nonce"})
                else:
                    return True
                return False

            def do_GET(self):
                path, q = self.route()
                if path is None:
                    return self.out(404, b"not found")
                if path == "/":
                    return self.out(200, {"url": fake.url, "home": fake.home or fake.url})
                if path == fake.login_path:
                    return self.out(200, b"<form>", [("Set-Cookie", "wordpress_test_cookie=WP; Path=/")])
                if path == "/wp-admin/admin-ajax.php":
                    return self.out(200, fake.nonce.encode()) if self.logged_in() else self.out(400, b"0")
                if not path.startswith("/wp/v2/"):
                    return self.out(404, b"not found")
                if not self.authed():
                    return
                parts = path[len("/wp/v2/"):].split("/")
                if parts == ["users", "me"]:
                    return self.out(200, {"name": "Biên Tập", "roles": ["author"], "capabilities": CAPS})
                if parts[0] == "categories":
                    page = int(q.get("page", 1))
                    return self.out(200, [{"id": page, "name": f"c{page}"}], [("X-WP-TotalPages", "2")])
                store = fake.media if parts[0] == "media" else fake.posts
                if len(parts) > 1:
                    return self.out(200, store[int(parts[1])])
                self.out(200, [p for p in store.values() if p["slug"] == q.get("slug")])

            def do_POST(self):
                data = self.rfile.read(int(self.headers["Content-Length"]))
                path, _ = self.route()
                if path == fake.login_path:
                    form = {k: v[0] for k, v in parse_qs(data.decode()).items()}
                    fake.pwd_posts.append(form.get("pwd"))
                    if fake.login_status != 200:
                        return self.out(fake.login_status, b"blocked")
                    if form.get("log") == fake.user and form.get("pwd") == fake.password:
                        fake.sessions += 1
                        return self.out(302, b"", [("Location", fake.url + "/wp-admin/"),
                                                   ("Set-Cookie", f"{COOKIE}=s{fake.sessions}; Path=/")])
                    return self.out(200, fake.login_page.encode())
                if not path or not path.startswith("/wp/v2/"):
                    return self.out(404, b"not found")
                if not self.authed():
                    return
                parts = path[len("/wp/v2/"):].split("/")
                if parts[0] == "media":
                    if len(parts) > 1:
                        return self.out(200, fake.media[int(parts[1])])
                    name = self.headers["Content-Disposition"].split('"')[1]
                    i = 500 + len(fake.media)
                    fake.media[i] = {"id": i, "slug": name.rsplit(".", 1)[0], "source_url": f"{fake.url}/up/{name}"}
                    fake.uploads[i] = data
                    return self.out(201, fake.media[i])
                b = json.loads(data)
                if len(parts) > 1:
                    p = fake.posts[int(parts[1])]
                else:
                    fake.creates += 1
                    i = 100 + len(fake.posts)
                    p = fake.posts[i] = {"id": i, "link": f"{fake.url}/{b['slug']}/"}
                p.update({k: v for k, v in b.items() if k != "content"})
                if "content" in b:
                    p["content"] = {"raw": b["content"]}
                if fake.fail_after:
                    fake.fail_after -= 1
                    return self.out(500, {})
                self.out(201, p)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_port}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    @property
    def nonce(self):
        return f"{self.nonce_n:010x}"

    def stop(self):
        self.srv.shutdown()
