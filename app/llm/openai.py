"""OpenAI qua Responses API (https://developers.openai.com/api/reference/resources/responses)."""
import re

import httpx

from .base import TIMEOUT, LLMError, LLMResult, request_json

BASE = "https://api.openai.com/v1"
TEXT_MODEL = re.compile(r"(gpt-|o\d)")
EXCLUDED = ("audio", "realtime", "tts", "transcribe", "image", "embedding", "moderation", "search", "instruct")


class OpenAI:
    def __init__(self, api_key, transport=None, backoff=2):
        self.client = httpx.AsyncClient(timeout=TIMEOUT, transport=transport,
                                        headers={"Authorization": f"Bearer {api_key}"})
        self.backoff = backoff

    async def close(self):
        await self.client.aclose()

    async def models(self):
        data = await request_json(self.client, "GET", f"{BASE}/models", backoff=self.backoff)
        return sorted((m["id"] for m in data.get("data") or []
                       if TEXT_MODEL.match(m["id"]) and not any(x in m["id"] for x in EXCLUDED)), reverse=True)

    async def generate(self, system, user, *, model, web_search=False, max_tokens=16000):
        body = {"model": model, "instructions": system, "input": user, "max_output_tokens": max_tokens,
                "store": False}
        if web_search:
            body["tools"] = [{"type": "web_search"}]
        data = await request_json(self.client, "POST", f"{BASE}/responses", json=body, backoff=self.backoff)
        status = data.get("status", "completed")
        truncated = status == "incomplete" and \
            (data.get("incomplete_details") or {}).get("reason") == "max_output_tokens"
        if status != "completed" and not truncated:
            detail = data.get("error") or data.get("incomplete_details")
            raise LLMError(f"OpenAI không hoàn tất (status={status}): {str(detail)[:300]}")
        texts, sources = [], {}
        for item in data.get("output") or []:
            if item.get("type") != "message":
                continue
            for c in item.get("content") or []:
                if c.get("type") == "refusal":
                    raise LLMError(f"OpenAI từ chối yêu cầu: {c.get('refusal', '')[:300]}")
                if c.get("type") != "output_text":
                    continue
                texts.append(c.get("text", ""))
                for a in c.get("annotations") or []:
                    if a.get("type") == "url_citation" and a.get("url"):
                        sources[a["url"]] = {"url": a["url"], "title": a.get("title", "")}
        if not texts and not truncated:
            raise LLMError("OpenAI không trả nội dung nào")
        u = data.get("usage") or {}
        return LLMResult("".join(texts), list(sources.values()), u.get("input_tokens", 0),
                         u.get("output_tokens", 0), truncated)
