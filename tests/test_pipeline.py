import asyncio

import pytest

import app  # noqa: F401
import job as J
from app import fetcher, pipeline
from app.llm.base import LLMError, LLMResult
from app.pipeline import Pipeline, PipelineError, load_state
from app.sanitize import sanitize
from fake_llm import BODY, FakeLLM

INP = {"website": "site.vn", "brand": "Fame Media", "primary_keyword": "đào tạo SEO", "language": "vi-VN",
       "market": "Việt Nam", "audience": "Chủ doanh nghiệp", "objective": "lead", "content_type": "Bài viết",
       "mode": "new", "density_max": 3, "brand_info": "Fame Media đặt trụ sở tại Việt Nam"}
PAGE = "<html><body><nav>x</nav><p>Theo đề cương, chương trình <b>kéo dài</b> 12 tuần.</p></body></html>"


@pytest.fixture(autouse=True)
def page(monkeypatch):
    def fake_verify(claim, **kw):
        ok = "12 tuần" in claim["quote"]
        return {**claim, "status": "verified" if ok else "unverified", "checked_at": "2027-01-01"}

    monkeypatch.setattr(pipeline, "verify_claim", fake_verify)


def new(tmp_path, llm=None, **inp):
    d, _, problems = J.init({**INP, **inp}, str(tmp_path))
    assert not problems
    llm = llm or FakeLLM()
    return d, llm, Pipeline(d, llm, "m")


def full(p, who=""):
    asyncio.run(p.run_brief())
    assert p.job["status"] == "BRIEF_READY"
    asyncio.run(p.run_write(who))


def test_full_flow(tmp_path):
    d, llm, p = new(tmp_path)
    full(p)
    job = p.job
    assert job["status"] == "REVIEW_PENDING", job["validation"]["errors"]
    assert not J.gate_problems(d, job)
    assert [c[1] for c in llm.calls[:3]] == [True, True, False]
    assert job["usage"]["input_tokens"] == 10 * len(llm.calls)
    assert [c["claim_id"] for c in job["evidence"]] == ["C1", "C2"]


def test_resume_does_not_repeat_finished_steps(tmp_path):
    llm = FakeLLM()
    good = llm.replies["# Content brief"]
    llm.replies["# Content brief"] = [LLMError("mất mạng"), good]
    d, _, p = new(tmp_path, llm)
    with pytest.raises(LLMError):
        asyncio.run(p.run_brief())
    assert load_state(d)["stage"] == "brief"
    asyncio.run(Pipeline(d, llm, "m").run_brief())
    assert llm.count("# Nghiên cứu") == 1 and llm.count("# Thu thập") == 1


def test_bad_json_repaired_once(tmp_path):
    llm = FakeLLM()
    good = llm.replies["# Nghiên cứu"]
    llm.replies["# Nghiên cứu"] = ["không phải json", good]
    _, _, p = new(tmp_path, llm)
    asyncio.run(p.run_brief())
    assert llm.count("# Nghiên cứu") == 2
    _, _, p = new(tmp_path, FakeLLM(**{"# Nghiên cứu": "sai"}))
    with pytest.raises(PipelineError, match="sai định dạng"):
        asyncio.run(p.run_brief())


def test_density_two_fixes_then_human(tmp_path):
    bad = BODY + "<p>" + "đào tạo SEO " * 20 + "</p>"
    llm = FakeLLM(**{"# Viết bài": bad, "# Biên tập": bad,
                     "# Sửa lỗi": [bad + "<p>một</p>", bad + "<p>hai</p>"]})
    _, _, p = new(tmp_path, llm)
    full(p)
    assert p.job["status"] == "HUMAN_REVIEW" and llm.count("# Sửa lỗi") == 2
    # người dùng sửa tay rồi kiểm tra lại
    J.set_draft(p.d, BODY)
    asyncio.run(p.revalidate())
    assert p.job["status"] == "REVIEW_PENDING", p.job["validation"]["errors"]


def test_low_score_stays_blocked(tmp_path):
    from fake_llm import scores
    d, _, p = new(tmp_path, FakeLLM(**{"# Chấm điểm": scores(74)}))
    full(p)
    assert p.job["status"] == "VALIDATING"
    assert any("74/100" in x for x in J.gate_problems(d, p.job))


def test_truncated_article_written_by_section(tmp_path):
    llm = FakeLLM(**{"# Viết bài": LLMResult("<p>dở", truncated=True)})
    _, _, p = new(tmp_path, llm)
    full(p)
    assert llm.count("# Viết MỘT") == 1 and "dở" not in J.read_draft(p.d)


def test_conflict_needs_decision(tmp_path):
    llm = FakeLLM()
    llm.replies["# Content brief"]["conflicts"] = ["https://site.vn/cu/"]

    class WP:
        base = "https://site.vn"

        def get_all(self, kind, **kw):
            return [{"link": "https://site.vn/cu/", "title": {"rendered": "Cũ"}}] if kind == "posts" else []

    d, _, p = new(tmp_path, llm)
    p.wp = WP()
    asyncio.run(p.run_brief())
    with pytest.raises(PipelineError, match="trùng mục đích"):
        asyncio.run(p.run_write())
    asyncio.run(p.run_write("Phong"))
    assert p.job["target_url"]["decided_by"] == "Phong" and p.job["status"] == "REVIEW_PENDING"


def test_token_limit(tmp_path):
    d, llm, p = new(tmp_path)
    J.set_field(d, "usage", {"limit": 20})
    with pytest.raises(PipelineError, match="giới hạn"):
        asyncio.run(p.run_brief())
    assert len(llm.calls) == 2


def test_sanitize():
    dirty = ('<h2 onclick="x()" style="a">T</h2><script>alert(1)</script><iframe>x</iframe>'
             '<a href="java\tscript:alert(1)">a</a><a href="/b/">b</a><img src="data:x" onerror=1 alt="<\'">'
             '<div><p>c <span data-claim="C1">d</p></div>')
    assert sanitize(dirty) == ('<h2>T</h2><a>a</a><a href="/b/">b</a><img alt="&lt;&#x27;">'
                               '<p>c <span data-claim="C1">d</span></p>')


# --- fetcher (hàm verify thật)
def verify(monkeypatch, quote, handler, ip="93.184.216.34"):
    import httpx

    monkeypatch.setattr(fetcher, "resolve", lambda h, port: ["127.0.0.1"] if h == "noi.bo" else [ip])
    return fetcher.verify_claim({"claim": "c", "source": "https://nguon.vn/a", "quote": quote},
                                transport=httpx.MockTransport(handler))


def test_verify_quote(monkeypatch):
    import httpx

    ok = lambda req: httpx.Response(200, html=PAGE)
    assert verify(monkeypatch, "chương trình kéo dài 12 tuần", ok)["status"] == "verified"
    assert verify(monkeypatch, "chương trình kéo dài 24 tuần", ok)["status"] == "unverified"
    assert verify(monkeypatch, "12 tuần", ok)["status"] == "unverified"
    assert verify(monkeypatch, "a b c d", lambda r: httpx.Response(404))["status"] == "unreachable"


@pytest.mark.parametrize("ip", ["127.0.0.1", "10.0.0.5", "172.16.1.1", "192.168.1.1", "169.254.169.254", "::1",
                                "fc00::1", "::ffff:127.0.0.1"])
def test_blocks_internal(monkeypatch, ip):
    r = verify(monkeypatch, "a b c d", lambda req: pytest.fail("không được gửi"), ip=ip)
    assert r["status"] == "unreachable" and "nội bộ" in r["note"]


def test_redirect_to_internal_blocked(monkeypatch):
    import httpx

    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(302, headers={"location": "http://noi.bo/x"})

    assert "nội bộ" in verify(monkeypatch, "a b c d", handler)["note"]
    assert len(seen) == 1 and seen[0].url.host == "93.184.216.34" and seen[0].headers["host"] == "nguon.vn"


RECITATION = LLMError('dịch vụ AI trả 400: {"error":{"code":"recitation"}}')


def test_recitation_retried_once(tmp_path):
    llm = FakeLLM()
    llm.replies["# Thu thập"] = [RECITATION, llm.replies["# Thu thập"]]
    _, _, p = new(tmp_path, llm)
    asyncio.run(p.run_brief())
    assert llm.count("# Thu thập") == 2 and "LƯU Ý" in llm.calls[2][2]
    assert len(p.job["evidence"]) == 2 and not load_state(p.d).get("warnings")


def test_recitation_continues_with_brand_info_only(tmp_path):
    llm = FakeLLM(**{"# Thu thập": RECITATION})
    d, _, p = new(tmp_path, llm)
    full(p)
    assert llm.count("# Thu thập") == 2 and p.job["status"] == "REVIEW_PENDING"
    assert [c["source"] for c in p.job["evidence"]] == ["Người dùng cung cấp"]
    assert "recitation" in load_state(d)["warnings"][0]
