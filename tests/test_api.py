import base64
import glob
import io
import os
import time
import zipfile

import pytest
from fastapi.testclient import TestClient

import app  # noqa: F401
from app import pipeline
from app.main import create_app
from fake_llm import FakeLLM
from fake_wp import FakeWP

PASSWORD, KEY = "mật khẩu #bí& mật+", "KEY-khong-duoc-luu"
WEBP = base64.b64encode(b"RIFF\0\0\0\0WEBPxxxx").decode()


class LLM(FakeLLM):
    def __init__(self, key):
        super().__init__()

    async def models(self):
        return ["m"]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "verify_claim",
                        lambda c, **kw: {**c, "status": "verified", "checked_at": "2027-01-01"})
    wp = FakeWP(password=PASSWORD)
    api = create_app(str(tmp_path), 8765, token="tok", providers={"gemini": (LLM, "X_KEY")})
    with TestClient(api, base_url="http://127.0.0.1:8765", headers={"X-Tool-Token": "tok"}) as c:
        yield c, wp, tmp_path
    wp.stop()


def wait(c, job_id):
    for _ in range(200):
        d = c.get(f"/api/jobs/{job_id}").json()
        if not d["running"]:
            return d
        time.sleep(0.05)
    raise AssertionError("chạy quá lâu")


def setup(c, wp):
    r = c.post("/api/wp/connect", json={"url": wp.url, "user": wp.user, "password": PASSWORD})
    assert r.status_code == 200, r.text
    assert c.post("/api/llm/models", json={"provider": "gemini", "key": KEY}).json() == {"models": ["m"]}


def job_body(**over):
    return {"primary_keyword": "đào tạo SEO", "brand": "Fame Media", "audience": "a", "objective": "b",
            "content_type": "Bài viết", "categories": [1],
            "image": {"name": "Ảnh bìa.webp", "data": WEBP, "alt": "Bìa", "rights": "công ty"}, **over}


def test_guard(env):
    c, wp, _ = env
    assert c.get("/api/jobs", headers={"X-Tool-Token": "sai"}).status_code == 403
    assert c.get("/api/jobs", headers={"Host": "evil.vn"}).status_code == 403
    assert c.get("/api/jobs", headers={"Origin": "http://evil.vn"}).status_code == 403
    assert "tok" in c.get("/").text
    r = c.post("/api/wp/connect", json={"url": 1, "password": "bi-mat"})
    assert r.status_code == 422 and "bi-mat" not in r.text
    assert c.get("/api/jobs/..%2F..").status_code == 404


def test_env_password_only_for_env_site(env, monkeypatch):
    c, wp, _ = env
    monkeypatch.setenv("WP_URL", "https://khac.vn")
    monkeypatch.setenv("WP_USER", wp.user)
    monkeypatch.setenv("WP_PASSWORD", PASSWORD)
    assert c.post("/api/wp/connect", json={"url": wp.url, "user": wp.user}).status_code == 400
    assert not wp.pwd_posts
    monkeypatch.setenv("WP_URL", wp.url)
    assert c.post("/api/wp/connect", json={"url": wp.url, "user": wp.user}).status_code == 200


def test_input_rejected(env):
    c, wp, tmp = env
    setup(c, wp)
    assert c.post("/api/jobs", json=job_body(density_max=4)).status_code == 400
    assert c.post("/api/jobs", json=job_body(image={"name": "a.svg", "data": WEBP, "alt": "a", "rights": "r"})).status_code == 400
    assert not os.listdir(tmp)


def test_whole_flow_and_no_secrets_on_disk(env):
    c, wp, tmp = env
    setup(c, wp)
    job_id = c.post("/api/jobs", json=job_body()).json()["job_id"]
    run = {"model": "m"}
    assert c.post(f"/api/jobs/{job_id}/brief", json=run).status_code == 200
    d = wait(c, job_id)
    assert d["job"]["status"] == "BRIEF_READY", d["error"]
    c.post(f"/api/jobs/{job_id}/write", json=run)
    d = wait(c, job_id)
    assert d["job"]["status"] == "REVIEW_PENDING", (d["error"], d["job"]["validation"])
    assert d["draft_block"] == [] == d["publish_block"]
    version = d["job"]["version_id"]

    send = lambda mode, v=version: c.post(f"/api/jobs/{job_id}/publish", json={"mode": mode, "version_id": v})
    assert send("publish").status_code == 400                       # chưa duyệt
    assert send("draft").status_code == 200
    assert send("draft").status_code == 200
    assert wp.creates == 1 and wp.posts[100]["status"] == "draft" and wp.posts[100]["categories"] == [1]
    assert wp.posts[100]["featured_media"] == 500

    assert c.post(f"/api/jobs/{job_id}/approve", json={"reviewer": "P", "version_id": version}).status_code == 200
    # sửa sau khi duyệt: phê duyệt mất hiệu lực
    meta = d["job"]["seo_meta"]
    edit = {**meta, "html": d["draft"] + "<p>Thêm.</p><script>x</script>"}
    assert c.put(f"/api/jobs/{job_id}/draft", json=edit).status_code == 200
    d = c.get(f"/api/jobs/{job_id}").json()
    assert d["job"]["status"] == "REVISE" and d["publish_block"] and "script" not in d["draft"]
    assert send("publish", d["job"]["version_id"]).status_code == 400

    c.post(f"/api/jobs/{job_id}/validate", json=run)
    d = wait(c, job_id)
    assert d["job"]["status"] == "REVIEW_PENDING", d["error"]
    version = d["job"]["version_id"]
    c.post(f"/api/jobs/{job_id}/approve", json={"reviewer": "P", "version_id": version})
    assert send("publish", version).json()["status"] == "publish"
    assert wp.posts[100]["status"] == "publish" and len(wp.posts) == 1
    assert c.get(f"/api/jobs/{job_id}").json()["publish_block"]            # đã đăng thì khóa nút
    assert "data-claim" not in wp.posts[100]["content"]["raw"]

    names = zipfile.ZipFile(io.BytesIO(c.get(f"/api/jobs/{job_id}/export").content)).namelist()
    assert "noi-dung-wordpress.html" in names and "ho-so-bai.html" in names
    d = c.get(f"/api/jobs/{job_id}").json()
    assert [g["key"] for g in d["checklist"]] == ["requirements", "gates", "sop"]
    assert "Hồ sơ bài" in c.get(f"/api/jobs/{job_id}/report").text
    saved = c.get("/api/profiles").json()
    assert saved[0]["brand"] == "Fame Media" and saved[0]["wp_user"] == wp.user
    c.delete("/api/profiles", params={"brand": "Fame Media"})
    assert c.get("/api/profiles").json() == []
    for path in glob.glob(str(tmp) + "/**/*", recursive=True):
        if os.path.isfile(path):
            with open(path, "rb") as f:
                data = f.read()
            for secret in (PASSWORD, KEY, "wordpress_logged_in", wp.nonce):
                assert secret.encode() not in data, (secret, path)
