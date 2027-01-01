import asyncio
import json

import httpx
import pytest

from app.llm.anthropic import Claude
from app.llm.base import LLMError, parse_json, strip_fence
from app.llm.gemini import Gemini
from app.llm.openai import OpenAI

OK = {"status": "completed",
      "steps": [{"type": "thought"}, {"type": "google_search_call"},
                {"type": "model_output", "content": [
                    {"type": "text", "text": "Xin ", "annotations": [
                        {"type": "url_citation", "url": "https://a.vn", "title": "A"}]},
                    {"type": "text", "text": "chào"}]}],
      "usage": {"total_input_tokens": 7, "total_output_tokens": 23, "total_thought_tokens": 49}}


def run(responses, **kw):
    seen = []

    def handler(req):
        seen.append(req)
        status, body = responses[min(len(seen), len(responses)) - 1]
        return httpx.Response(status, json=body, headers={"Retry-After": "0"})

    g = Gemini("KEY", transport=httpx.MockTransport(handler), backoff=0)
    return asyncio.run(g.generate("s", "u", model="m", **kw)), seen


def test_request_and_response():
    r, seen = run([(200, OK)], web_search=True, max_tokens=100)
    body = json.loads(seen[0].content)
    assert seen[0].headers["x-goog-api-key"] == "KEY" and "KEY" not in str(seen[0].url)
    assert body["store"] is False and body["tools"] == [{"type": "google_search"}]
    assert body["generation_config"] == {"max_output_tokens": 100}
    assert (r.text, r.input_tokens, r.output_tokens, r.truncated) == ("Xin chào", 7, 72, False)
    assert r.sources == [{"url": "https://a.vn", "title": "A"}]


def test_no_tools_without_search_and_truncated():
    r, seen = run([(200, {**OK, "status": "incomplete"})])
    assert "tools" not in json.loads(seen[0].content) and r.truncated


def test_retry_then_ok():
    _, seen = run([(429, {}), (503, {}), (200, OK)])
    assert len(seen) == 3


@pytest.mark.parametrize("status,calls", [(401, 1), (403, 1), (500, 4)])
def test_errors(status, calls):
    seen = []

    def handler(req):
        seen.append(1)
        return httpx.Response(status, json={})

    g = Gemini("K", transport=httpx.MockTransport(handler), backoff=0)
    with pytest.raises(LLMError, match=str(status)):
        asyncio.run(g.generate("s", "u", model="m"))
    assert len(seen) == calls


def test_models_paginate():
    def handler(req):
        m = lambda n: {"name": "models/" + n, "supportedGenerationMethods": ["generateContent"]}
        if "pageToken" in str(req.url):
            return httpx.Response(200, json={"models": [m("gemini-b")]})
        return httpx.Response(200, json={"models": [m("gemini-a"), m("gemini-a-tts"), m("other")],
                                         "nextPageToken": "t"})

    g = Gemini("K", transport=httpx.MockTransport(handler))
    assert asyncio.run(g.models()) == ["gemini-b", "gemini-a"]


def test_parsers():
    assert parse_json('Đây:\n```json\n{"a": 1}\n```') == {"a": 1}
    assert strip_fence("```html\n<p>x</p>\n```") == "<p>x</p>"


def call(cls, responses, model="m", **kw):
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(200, json=responses[min(len(seen), len(responses)) - 1])

    llm = cls("KEY", transport=httpx.MockTransport(handler), backoff=0)
    return asyncio.run(llm.generate("s", "u", model=model, **kw)), seen


def test_claude_pause_turn_citations_usage():
    first = {"stop_reason": "pause_turn", "usage": {"input_tokens": 5, "output_tokens": 2},
             "content": [{"type": "text", "text": "Để tôi tìm."}, {"type": "server_tool_use", "name": "web_search"},
                         {"type": "web_search_tool_result", "content": [{"url": "https://a.vn", "title": "A"}]}]}
    last = {"stop_reason": "end_turn", "usage": {"input_tokens": 7, "cache_read_input_tokens": 1, "output_tokens": 3},
            "content": [{"type": "thinking", "thinking": ""},
                        {"type": "text", "text": '{"a": 1}', "citations": [{"url": "https://b.vn", "title": "B"}]}]}
    r, seen = call(Claude, [first, last], web_search=True)
    assert (r.text, r.input_tokens, r.output_tokens, r.truncated) == ('{"a": 1}', 13, 5, False)
    assert [s["url"] for s in r.sources] == ["https://a.vn", "https://b.vn"]
    body = json.loads(seen[1].content)
    assert body["messages"][1] == {"role": "assistant", "content": first["content"]}
    assert body["tools"][0]["type"] == "web_search_20250305" and "fallbacks" not in body


def test_claude_truncated_refusal_fallbacks():
    text = [{"type": "text", "text": "x"}]
    r, seen = call(Claude, [{"stop_reason": "max_tokens", "content": text}], model="claude-opus-5-6")
    assert r.truncated and json.loads(seen[0].content)["fallbacks"] == "default"
    assert seen[0].headers["anthropic-beta"].startswith("server-side-fallback")
    with pytest.raises(LLMError, match="từ chối"):
        call(Claude, [{"stop_reason": "refusal", "content": []}])
    with pytest.raises(LLMError, match="pause_turn"):
        call(Claude, [{"stop_reason": "pause_turn", "content": text}])


def test_openai():
    ok = {"status": "completed", "usage": {"input_tokens": 4, "output_tokens": 6},
          "output": [{"type": "web_search_call"}, {"type": "message", "content": [
              {"type": "output_text", "text": "chào",
               "annotations": [{"type": "url_citation", "url": "https://a.vn", "title": "A"}]}]}]}
    r, seen = call(OpenAI, [ok], web_search=True)
    assert (r.text, r.input_tokens, r.output_tokens, r.truncated) == ("chào", 4, 6, False)
    body = json.loads(seen[0].content)
    assert body["store"] is False and body["tools"] == [{"type": "web_search"}]
    cut = {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}, "output": []}
    assert call(OpenAI, [cut])[0].truncated
    with pytest.raises(LLMError, match="status=failed"):
        call(OpenAI, [{"status": "failed"}])


def test_model_lists():
    def claude(req):
        if "after_id" in str(req.url):
            return httpx.Response(200, json={"data": [{"id": "claude-b"}], "has_more": False})
        return httpx.Response(200, json={"data": [{"id": "claude-a"}], "has_more": True, "last_id": "claude-a"})

    c = Claude("K", transport=httpx.MockTransport(claude))
    assert asyncio.run(c.models()) == ["claude-a", "claude-b"]
    ids = ["gpt-x", "o9", "gpt-x-audio", "text-embedding-1", "dall-e"]
    o = OpenAI("K", transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json={"data": [{"id": i} for i in ids]})))
    assert asyncio.run(o.models()) == ["o9", "gpt-x"]


def test_parse_json_with_preamble():
    assert parse_json('Kết quả: {"a": {"b": 2}} hết.') == {"a": {"b": 2}}
