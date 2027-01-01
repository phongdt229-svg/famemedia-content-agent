"""14 kịch bản mục 14 SOP và các ca biên. Chạy: pytest tests"""
import json
import os
import re
import sys
import threading
import unicodedata
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "core"))
import job as J  # noqa: E402
import wp_publish as P  # noqa: E402
from keyword_density import DensityError, analyze  # noqa: E402


def doc(w, k, kw="seo"):
    n = len(kw.split())
    return "<p>" + " ".join([kw] * k + ["từ"] * (w - k * n)) + "</p>"


def item(html, kw, **a):
    return analyze(html, [kw], **a)["items"][0]


# ---- 1-9: mật độ
@pytest.mark.parametrize("w,k,ok,d", [(1000, 30, True, "3.00"), (1000, 31, False, "3.10"), (3333, 100, False, "3.00"),
                                      (4000, 121, False, "3.03"), (4000, 120, True, "3.00")])
def test_threshold(w, k, ok, d):
    r = item(doc(w, k), "seo")
    assert (r["pass"], r["density"], r["count"]) == (ok, d, k)


def test_empty():
    for args, code in [(("<p> </p>", ["seo"]), "EMPTY_CONTENT"), (("<p>a</p>", [" - "]), "INVALID_KEYWORD"),
                       (("<p>a</p>", []), "INVALID_KEYWORD")]:
        with pytest.raises(DensityError) as e:
            analyze(*args)
        assert e.value.code == code


def test_case_nfc_tone():
    assert item("<p>SEO seo Seo</p>", "sEo")["count"] == 3
    nfd = unicodedata.normalize("NFD", "Đào tạo SEO")
    assert item(f"<p>{nfd} và ĐÀO TẠO seo, dao tao seo</p>", "đào tạo SEO")["count"] == 2
    assert item("<p>tối ưu hoá, tối ưu hóa; quý khách</p>", "tối ưu hóa")["count"] == 2


def test_scope():
    h = ('<script type="application/ld+json">{"a":"đào tạo SEO"}</script><style>seo</style><nav>đào tạo SEO</nav>'
         '<p>Khóa <b>đào</b> tạo <a href="/dao-tao-seo" title="đào tạo SEO">SEO</a></p><img alt="đào tạo SEO" src="x"><p>hết</p>')
    r = analyze(h, ["đào tạo SEO"])
    assert r["items"][0]["count"] == 1 and r["total_tokens"] == 5


def test_boundaries():
    assert item("<p>khóa đào tạo</p><p>SEO hay</p>", "đào tạo SEO")["count"] == 0
    assert item("<table><tr><td>đào tạo</td><td>SEO</td></tr></table>", "đào tạo SEO")["count"] == 0


def test_nested_overlap_h1():
    r = analyze("<p>đào tạo SEO doanh nghiệp</p>", ["đào tạo SEO", "đào tạo SEO doanh nghiệp"])
    assert [i["count"] for i in r["items"]] == [1, 1]
    assert item("<p>a b a b a</p>", "a b a")["count"] == 1
    assert analyze("<p>x</p>", ["seo"], h1="SEO là gì")["total_tokens"] == 4
    assert analyze("<h1>SEO là gì</h1><p>x</p>", ["seo"], h1="SEO là gì")["total_tokens"] == 4


def test_limit():
    assert not item(doc(1000, 20), "seo", limit=1.5)["pass"]
    for bad in (3.1, 0, "x"):
        with pytest.raises(DensityError):
            item(doc(1000, 1), "seo", limit=bad)


# ---- job mẫu hoàn chỉnh
SITE = "127.0.0.1"
INP = {"website": SITE, "brand": "Fame Media", "primary_keyword": "đào tạo SEO", "secondary_keywords": ["SEO nội bộ"],
       "language": "vi-VN", "market": "Việt Nam", "audience": "Chủ doanh nghiệp", "objective": "lead",
       "content_type": "Bài viết", "mode": "new", "density_max": 3}
BODY = ('<h2>Khi nào nên học</h2><p>' + "Nội dung giải thích chi tiết cho người đọc mới. " * 30 +
        'Chương trình đào tạo SEO kéo dài <span data-claim="C1">12 tuần</span>, xem <a href="/lo-trinh/">lộ trình</a>.</p>'
        '<figure><img src="anh.webp" alt="Sơ đồ lộ trình"></figure>')
FIELDS = {
    "intent": {"primary": "commercial"},
    "url_inventory": [{"url": f"http://{SITE}/lo-trinh/", "status": 200}],
    "target_url": {"decision": "new", "url": f"http://{SITE}/dao-tao-seo/", "conflicts": []},
    "evidence": [{"claim_id": "C1", "claim": "12 tuần", "source": "Đề cương", "quote": "12 tuần",
                  "checked_at": "2099-01-01", "status": "verified"}],
    "brief": {"h1": "x"},
    "seo_meta": {"h1": "Đào tạo SEO cho doanh nghiệp", "title": "Đào tạo SEO", "slug": "dao-tao-seo",
                 "meta_description": "Mô tả " * 20},
    "media": [{"src": "anh.webp", "alt": "Sơ đồ lộ trình", "rights": "Fame Media", "featured": True}],
    "schema": [{"@context": "https://schema.org", "@type": "Article", "@id": "#a", "headline": "Đào tạo SEO"}],
}


def scores(total=92, exclusions=()):
    items, cut = {}, 100 - total
    for k, cap in J.CRITERIA.items():
        c = min(cut, cap)
        items[k] = {"points": cap - c, "evidence": "đoạn 1"}
        cut -= c
    return {"items": items, "exclusions": list(exclusions)}


def make(tmp, inp=None, body=BODY, to="REVIEW_PENDING", total=92, **over):
    d, _, problems = J.init({**INP, **(inp or {})}, str(tmp))
    assert not problems
    with open(os.path.join(d, "anh.webp"), "wb") as f:
        f.write(b"RIFF\0\0\0\0WEBPxxxx")
    for k, v in {**FIELDS, **over}.items():
        J.set_field(d, k, v)
    J.move(d, "RESEARCHING", "t", "")
    for i in range(1, 9):
        J.step(d, i, "ok")
    J.move(d, "BRIEF_READY", "t", "")
    J.move(d, "WRITING", "t", "")
    J.set_draft(d, body)
    for i in range(9, 20):
        J.step(d, i, "ok")
    J.move(d, "VALIDATING", "t", "")
    if to == "VALIDATING":
        return d
    job = J.validate(d)
    assert job["validation"]["pass"], job["validation"]["errors"]
    J.score(d, scores(total))
    J.move(d, "REVIEW_PENDING", "t", "")
    if to == "APPROVED":
        J.approve(d, "Người duyệt", job["version_id"])
    return d


def codes(d):
    return {e["code"] for e in J.validate(d)["validation"]["errors"]}


def with_ev(**k):
    return [{**FIELDS["evidence"][0], **k}]


# ---- 10: nguồn
@pytest.mark.parametrize("ev,code", [
    (with_ev(status="conflict"), "UNVERIFIED_CLAIM"), (with_ev(status="unreachable"), "UNVERIFIED_CLAIM"),
    ([], "UNKNOWN_CLAIM"), (with_ev(quote=""), "INCOMPLETE_EVIDENCE"),
    (with_ev(checked_at="2020-01-01", max_age_days=30), "EXPIRED_SOURCE")])
def test_evidence(tmp_path, ev, code):
    assert code in codes(make(tmp_path, to="VALIDATING", evidence=ev))


# ---- 11: URL trùng intent
def test_url_conflict(tmp_path):
    t = FIELDS["target_url"]
    assert "INTENT_CONFLICT" in codes(make(tmp_path, to="VALIDATING", target_url={**t, "conflicts": ["/cu/"]}))
    assert "URL_EXISTS" in codes(make(tmp_path, to="VALIDATING", target_url={**t, "url": f"http://{SITE}/lo-trinh"}))


@pytest.mark.parametrize("extra,code", [
    ('<script>1</script>', "UNSAFE_HTML"), ('<p onclick="x()">a</p>', "UNSAFE_HTML"), ('<div><p>a</div>', "MALFORMED_HTML"),
    ('<p style="display: none">ẩn</p>', "HIDDEN_TEXT"), ('<a href="/khong-co/">x</a>', "UNKNOWN_INTERNAL_URL"),
    ('<a href="#">x</a>', "INVALID_LINK"), ('<img src="la.webp" alt="a">', "UNREGISTERED_IMAGE"),
    ('<h1>Hai</h1><h1>Ba</h1>', "H1_COUNT"), ('<p>[cần bổ sung giá]</p>', "PLACEHOLDER")])
def test_html_errors(tmp_path, extra, code):
    assert code in codes(make(tmp_path, body=BODY + extra, to="VALIDATING"))


@pytest.mark.parametrize("s,code", [
    ({"@type": "Person", "name": "Chuyên gia A"}, "UNVERIFIED_AUTHOR"),
    ({"@type": "Product", "name": "a", "aggregateRating": {"@type": "AggregateRating", "ratingValue": 5}}, "UNVERIFIED_RATING"),
    ({"@type": "FAQPage", "mainEntity": [{"@type": "Question", "name": "Không có trong bài?"}]}, "FAQ_NOT_VISIBLE"),
    ({"@type": "Article"}, "SCHEMA_FIELD")])
def test_schema_errors(tmp_path, s, code):
    assert code in codes(make(tmp_path, to="VALIDATING", schema=[{"@context": "https://schema.org", **s}]))


def test_missing_input(tmp_path):
    d, job, problems = J.init({**INP, "audience": ""}, str(tmp_path))
    assert job["status"] == "NEED_INPUT" and problems
    with pytest.raises(J.JobError):
        J.move(d, "RESEARCHING", "t", "")


# ---- 13: điểm cao nhưng vượt mật độ
def test_high_score_over_density(tmp_path):
    d = make(tmp_path, body=BODY + "<p>" + "đào tạo SEO " * 12 + "</p>", to="VALIDATING")
    assert "DENSITY_EXCEEDED" in codes(d)
    J.score(d, scores(95))
    with pytest.raises(J.JobError, match="DENSITY_EXCEEDED"):
        J.move(d, "REVIEW_PENDING", "t", "")


def test_score_gates(tmp_path):
    d = make(tmp_path, to="VALIDATING")
    J.validate(d)
    assert J.score(d, scores(75))["quality_score"]["verdict"] == "PASS"
    assert not J.gate_problems(d, J.load(d))
    assert J.score(d, scores(74))["quality_score"]["verdict"] == "REWORK"
    assert any("cần từ 75" in x for x in J.gate_problems(d, J.load(d)))
    J.score(d, scores(100, ["sao chép"]))
    with pytest.raises(J.JobError, match="sao chép"):
        J.move(d, "REVIEW_PENDING", "t", "")


def test_two_rounds_then_human(tmp_path):
    bad = "<p>" + "đào tạo SEO " * 20 + "</p>"
    d = make(tmp_path, body=BODY + bad, to="VALIDATING")
    J.validate(d); J.validate(d)
    assert J.load(d)["status"] == "VALIDATING"      # chạy lại khi chưa sửa không tính vòng
    for i in range(2):
        J.set_draft(d, BODY + bad + f"<p>{i}</p>")
        J.validate(d)
    assert J.load(d)["status"] == "HUMAN_REVIEW"


def test_approval(tmp_path):
    d = make(tmp_path)
    with pytest.raises(J.JobError, match="WRONG_VERSION"):
        J.approve(d, "A", "v1")
    J.approve(d, "A", J.load(d)["version_id"])
    J.set_draft(d, BODY + "<p>thêm</p>")
    job = J.load(d)
    assert job["status"] == "REVISE" and not job["review"]


def test_protected(tmp_path):
    d = make(tmp_path)
    for f in ("status", "review", "validation", "quality_score", "publication"):
        with pytest.raises(J.JobError):
            J.set_field(d, f, {})
    with pytest.raises(J.JobError):
        J.step(d, 11, "x", skip=True)


# ---- 12, 14: WordPress giả lập
class FakeWP:
    def __init__(self):
        self.posts, self.media, self.fail_after, self.creates, self.fail_before = {}, {}, 0, 0, 0
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): pass

            def out(self, code, o):
                b = json.dumps(o).encode()
                self.send_response(code); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

            def do_GET(self):
                u = urlsplit(self.path); parts = u.path.split("/wp/v2/")[1].split("/"); q = parse_qs(u.query)
                store = fake.media if parts[0] == "media" else fake.posts
                if len(parts) > 1:
                    return self.out(200, store[int(parts[1])])
                self.out(200, [p for p in store.values() if p["slug"] == q["slug"][0]])

            def do_POST(self):
                data = self.rfile.read(int(self.headers["Content-Length"]))
                parts = self.path.split("/wp/v2/")[1].split("/")
                if parts[0] == "media":
                    if len(parts) > 1:
                        return self.out(200, fake.media[int(parts[1])])
                    name = re.search(r'filename="(.+?)"', self.headers["Content-Disposition"])[1]
                    i = 500 + len(fake.media)
                    fake.media[i] = {"id": i, "slug": name.rsplit(".", 1)[0], "source_url": f"http://{SITE}/up/{name}"}
                    return self.out(201, fake.media[i])
                if fake.fail_before:
                    fake.fail_before -= 1
                    return self.out(503, {})
                b = json.loads(data)
                if len(parts) > 1:
                    p = fake.posts[int(parts[1])]
                else:
                    fake.creates += 1
                    i = 100 + len(fake.posts)
                    p = fake.posts[i] = {"id": i, "link": f"http://{SITE}/{b['slug']}/"}
                p.update({k: v for k, v in b.items() if k != "content"}); p["content"] = {"raw": b["content"]}
                if fake.fail_after:
                    fake.fail_after -= 1
                    return self.out(500, {})
                self.out(201, p)

        self.srv = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.client = P.WP(f"http://127.0.0.1:{self.srv.server_port}", "u", "p", backoff=0)


@pytest.fixture
def wp():
    f = FakeWP()
    yield f
    f.srv.shutdown()


def test_draft_not_public_before_approval(tmp_path, wp):
    d = make(tmp_path)
    with pytest.raises(J.JobError, match="phê duyệt"):
        P.publish(d, wp.client, "publish")
    assert not wp.posts
    P.publish(d, wp.client)
    p = wp.posts[100]
    assert p["status"] == "draft" and J.load(d)["status"] == "REVIEW_PENDING"
    assert "data-claim" not in p["content"]["raw"] and "/up/anh-" in p["content"]["raw"] and p["featured_media"] == 500


@pytest.mark.parametrize("before,after", [(0, 1), (2, 0)])
def test_no_duplicate_after_error(tmp_path, wp, before, after):
    d = make(tmp_path)
    wp.fail_before, wp.fail_after = before, after
    P.publish(d, wp.client)
    P.publish(d, wp.client)
    assert wp.creates == 1 and len(wp.posts) == 1 and len(wp.media) == 1


def test_resume_after_total_failure(tmp_path, wp):
    d = make(tmp_path)
    wp.fail_before = 3
    with pytest.raises(P.WPError):
        P.publish(d, wp.client)
    P.publish(d, wp.client)
    assert len(wp.posts) == 1


def test_publish_and_monitor(tmp_path, wp):
    d = make(tmp_path, to="APPROVED")
    P.publish(d, wp.client)
    P.publish(d, wp.client, "publish")
    assert wp.posts[100]["status"] == "publish" and len(wp.posts) == 1 and J.load(d)["status"] == "PUBLISHED"
    J.move(d, "MONITORING", "t", "")


def test_never_overwrites_foreign_post(tmp_path, wp):
    wp.posts[7] = {"id": 7, "slug": "dao-tao-seo", "status": "publish", "link": "x", "content": {"raw": "bài khác"}}
    with pytest.raises(J.JobError, match="bài khác"):
        P.publish(make(tmp_path), wp.client)
    assert wp.posts[7]["content"]["raw"] == "bài khác"


def test_refresh_keeps_live_until_publish(tmp_path, wp):
    url = f"http://{SITE}/dao-tao-seo/"
    wp.posts[7] = {"id": 7, "slug": "dao-tao-seo", "status": "publish", "link": url, "content": {"raw": "cũ"}}
    d = make(tmp_path, inp={"mode": "refresh", "target_url": url}, to="APPROVED",
             target_url={"decision": "refresh", "url": url, "conflicts": []})
    P.publish(d, wp.client)
    assert wp.posts[7]["content"]["raw"] == "cũ" and len(wp.posts) == 2
    P.publish(d, wp.client, "publish")
    assert "12 tuần" in wp.posts[7]["content"]["raw"] and wp.posts[7]["slug"] == "dao-tao-seo"
    b = os.path.join(d, "versions", "wordpress-backup")
    assert json.load(open(os.path.join(b, os.listdir(b)[0])))["content"]["raw"] == "cũ"


def test_wrong_site_lock_https(tmp_path, wp):
    d = make(tmp_path, to="APPROVED")
    with pytest.raises(J.JobError, match="khác website"):
        P.publish(d, P.WP("https://site-khac.vn", "u", "p"))
    with pytest.raises(P.WPError):
        P.WP("http://site.vn", "u", "p")
    with J.lock(d), pytest.raises(J.JobError, match="JOB_LOCKED"):
        P.publish(d, wp.client)
