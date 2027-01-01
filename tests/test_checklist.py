import app  # noqa: F401
import job as J
from app import checklist, profiles, report

META = {"h1": "Đào tạo SEO cho doanh nghiệp", "title": "Đào tạo SEO", "slug": "dao-tao-seo",
        "meta_description": "Đào tạo SEO " + "mô tả " * 15}
BODY = ('<h2>Vì sao</h2><p>Fame Media đào tạo SEO cho đội nội bộ, gồm SEO nội bộ. '
        + "Nội dung giải thích cho người đọc. " * 20 + '<a href="/lo-trinh/">lộ trình</a></p>')


def make(tmp_path, **inp):
    d, job, _ = J.init({"website": "site.vn", "brand": "Fame Media", "primary_keyword": "đào tạo SEO",
                        "secondary_keywords": ["SEO nội bộ"], "language": "vi-VN", "market": "VN", "audience": "a",
                        "objective": "b", "content_type": "Bài viết", "mode": "new", **inp}, str(tmp_path))
    job["seo_meta"], job["media"] = dict(META), [{"src": "a.webp"}]
    return job


def statuses(job, body=BODY):
    return {i["label"]: i["status"] for i in checklist.requirements(job, body)}


def test_all_met(tmp_path):
    result = statuses(make(tmp_path, target_length=160))
    assert {s for s in result.values()} == {"pass", "manual"}, result


def test_each_miss_is_reported(tmp_path):
    job = make(tmp_path, target_length=3000, secondary_keywords=["từ khóa vắng"])
    job["seo_meta"] = {"h1": "Khác", "title": "x" * 70, "meta_description": "ngắn", "slug": "khac"}
    job["media"] = []
    result = statuses(job, "<p>" + "đào tạo SEO " * 5 + "</p>")
    for label, status in (("Từ khóa chính có trong tiêu đề bài (H1)", "fail"),
                          ("Từ khóa chính có trong title SEO", "fail"), ("Từ khóa chính có trong slug", "warn"),
                          ("Từ khóa phụ “từ khóa vắng” có trong bài", "fail"),
                          ("Mật độ “đào tạo SEO” không quá 3%", "fail"), ("Độ dài gần 3000 tiếng (±20%)", "warn"),
                          ("Title SEO tối đa 65 ký tự", "warn"), ("Meta description 70-165 ký tự", "warn"),
                          ("Thương hiệu được nhắc trong bài", "warn"), ("Có ảnh", "warn"), ("Có link nội bộ", "warn")):
        assert result[label] == status, label


def test_groups_and_sop(tmp_path):
    job = make(tmp_path)
    job["steps"] = {"1": {"status": "done", "note": "n"}, "5": {"status": "skipped", "note": "không lập"}}
    req, gate, sop = checklist.build(job, "", [], ["cảnh báo recitation"])
    assert req["items"] == [] and gate["items"][0]["status"] == "pending"
    assert any(i["label"] == "cảnh báo recitation" for i in gate["items"])
    assert len(sop["items"]) == 21
    assert [sop["items"][i]["status"] for i in (0, 1, 4, 19)] == ["pass", "pending", "skip", "pending"]
    gate = checklist.build(job, BODY, ["điểm 80/100, cần từ 90"])[1]
    assert gate["items"][0] == {"label": "điểm 80/100, cần từ 90", "status": "fail", "detail": ""}


def test_report_escapes(tmp_path):
    job = make(tmp_path, brand="<script>alert(1)</script>")
    job["publication"]["url"] = "javascript:alert(2)"
    page = report.render(job, checklist.build(job, BODY))
    assert "<script" not in page and "href=" not in page and "&lt;script&gt;" in page


def test_profiles_keep_only_allowed_fields(tmp_path):
    path = str(tmp_path / "profiles.json")
    profiles.save(path, {"brand": "A", "audience": "x", "password": "bi-mat", "api_key": "k", "primary_keyword": "kw"})
    profiles.save(path, {"brand": "B"})
    profiles.save(path, {"brand": "A", "audience": "y"})
    assert [p["brand"] for p in profiles.load(path)] == ["A", "B"]
    assert profiles.load(path)[0]["audience"] == "y"
    with open(path, encoding="utf-8") as f:
        text = f.read()
    assert "bi-mat" not in text and "primary_keyword" not in text
    profiles.delete(path, "A")
    assert [p["brand"] for p in profiles.load(path)] == ["B"]
