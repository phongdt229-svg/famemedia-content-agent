import pytest

import app  # noqa: F401  (đưa core/ vào sys.path)
import wp_publish as P
from app.wp_session import LoginError, WPSession, normalize_url
from fake_wp import FakeWP


@pytest.fixture
def wp():
    f = FakeWP()
    yield f
    f.stop()


def session(wp, password=None, **kw):
    return WPSession(wp.url, wp.user, wp.password if password is None else password, backoff=0, **kw)


def test_password_login_sends_password_once(wp):
    me = session(wp).connect()
    assert me == {"name": "Biên Tập", "roles": ["author"], "publish_posts": True, "unfiltered_html": False}
    assert len(wp.pwd_posts) == 1


def test_special_characters(wp):
    wp.password = "a b#c&d+e mật khẩu tiếng Việt %20="
    session(wp).connect()
    assert wp.pwd_posts == [wp.password]


def test_app_password_uses_basic(wp):
    s = session(wp, " ".join(wp.app_password[i:i + 4] for i in range(0, 24, 4)))
    s.connect()
    assert s.mode == "basic" and not wp.pwd_posts


def test_24_chars_normal_password_falls_back(wp):
    wp.password = "x" * 24
    s = session(wp)
    s.connect()
    assert s.mode == "cookie"


@pytest.mark.parametrize("status,page,text", [
    (200, "<form></form>", "Sai tên"), (200, '<input name="authcode">', "2 lớp"),
    (200, '<div class="g-recaptcha">', "CAPTCHA"), (403, "", "Tường lửa"), (429, "", "Tường lửa")])
def test_login_errors_send_once(wp, status, page, text):
    wp.login_status, wp.login_page = status, page
    with pytest.raises(LoginError, match=text):
        session(wp, "sai").connect()
    assert len(wp.pwd_posts) == 1


def test_changed_login_path(wp):
    wp.login_path = "/dang-nhap"
    with pytest.raises(LoginError, match="đổi đường dẫn"):
        session(wp).connect()
    assert not wp.pwd_posts
    session(wp, login_path="dang-nhap").connect()


def test_rest_route_fallback(wp):
    wp.pretty = False
    s = session(wp)
    s.connect()
    assert s.rest_route and s.get("posts", slug="x") == []


def test_other_domain_and_http_rejected(wp):
    wp.home = "https://site-khac.vn"
    with pytest.raises(LoginError, match="tên miền khác"):
        session(wp).connect()
    assert not wp.pwd_posts
    with pytest.raises(LoginError, match="https"):
        WPSession("http://site.vn", "u", "p")
    assert normalize_url("site.vn/blog/wp-admin/post.php") == "https://site.vn/blog"


def test_expired_nonce_then_session(wp):
    s = session(wp)
    s.connect()
    wp.nonce_n += 1
    assert s.get("posts", slug="x") == []
    assert len(wp.pwd_posts) == 1
    wp.sessions += 1  # phiên hết hạn
    assert s.get("posts", slug="x") == []
    assert len(wp.pwd_posts) == 2


def test_no_duplicate_after_500(wp):
    s = session(wp)
    s.connect()
    wp.fail_after = 1
    find = lambda: next(iter(s.get("posts", slug="a")), None)
    assert s.write("posts", {"slug": "a", "content": "x"}, find)["slug"] == "a"
    assert wp.creates == 1


def test_media_bytes_and_pagination(wp):
    s = session(wp)
    s.connect()
    s.write("media", b"\x00RIFF", lambda: None,
            {"Content-Type": "image/webp", "Content-Disposition": 'attachment; filename="a.webp"'})
    assert wp.uploads[500] == b"\x00RIFF"
    assert [c["id"] for c in s.get_all("categories")] == [1, 2]


def test_publish_uses_session(wp, tmp_path):
    from test_agent import FIELDS, INP, make

    site = "127.0.0.1"
    assert INP["website"] == site and FIELDS
    d = make(tmp_path)
    s = session(wp)
    s.connect()
    P.publish(d, s)
    P.publish(d, s)
    assert wp.creates == 1 and wp.posts[100]["status"] == "draft"
    assert "data-claim" not in wp.posts[100]["content"]["raw"]

    wp.posts.clear()
    wp.posts[7] = {"id": 7, "slug": "dao-tao-seo", "status": "publish", "link": "x", "content": {"raw": "khác"}}
    with pytest.raises(P.J.JobError, match="bài khác"):
        P.publish(make(tmp_path), s)
    assert wp.posts[7]["content"]["raw"] == "khác"
