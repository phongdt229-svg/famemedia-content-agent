"""Gemini qua Interactions API (https://ai.google.dev/api/interactions-api)."""
import httpx

from .base import TIMEOUT, LLMError, LLMResult, request_json

BASE = "https://generativelanguage.googleapis.com/v1beta"
# Model không dùng để viết bài.
EXCLUDED = ("embedding", "tts", "image", "audio", "live", "veo", "imagen")


class Gemini:
    def __init__(self, api_key, transport=None, backoff=2):
        self.client = httpx.AsyncClient(timeout=TIMEOUT, transport=transport,
                                        headers={"x-goog-api-key": api_key})
        self.backoff = backoff

    async def close(self):
        await self.client.aclose()

    async def models(self):
        names, token = [], None
        while True:
            params = {"pageSize": 1000, **({"pageToken": token} if token else {})}
            data = await request_json(self.client, "GET", f"{BASE}/models", params=params, backoff=self.backoff)
            for m in data.get("models") or []:
                name = m.get("name", "").removeprefix("models/")
                if name.startswith("gemini") and not any(x in name for x in EXCLUDED) \
                        and "generateContent" in (m.get("supportedGenerationMethods") or []):
                    names.append(name)
            token = data.get("nextPageToken")
            if not token:
                return sorted(names, reverse=True)

    async def generate(self, system, user, *, model, web_search=False, max_tokens=16000):
        body = {"model": model, "system_instruction": system, "input": user, "store": False,
                "generation_config": {"max_output_tokens": max_tokens}}
        if web_search:
            body["tools"] = [{"type": "google_search"}]
        data = await request_json(self.client, "POST", f"{BASE}/interactions", json=body, backoff=self.backoff)
        status = data.get("status", "completed")
        if status in ("failed", "cancelled", "requires_action", "in_progress"):
            raise LLMError(f"Gemini không hoàn tất (status={status}): {str(data.get('errors'))[:300]}")
        texts, sources = [], {}
        for step in data.get("steps") or []:
            if step.get("type") != "model_output":
                continue
            for c in step.get("content") or []:
                if c.get("type") != "text":
                    continue
                texts.append(c.get("text", ""))
                for a in c.get("annotations") or []:
                    if a.get("type") == "url_citation" and a.get("url"):
                        sources[a["url"]] = {"url": a["url"], "title": a.get("title", "")}
        u = data.get("usage") or {}
        truncated = status != "completed"
        if not texts and not truncated:
            raise LLMError("Gemini không trả nội dung nào")
        return LLMResult(
            text="".join(texts), sources=list(sources.values()),
            input_tokens=u.get("total_input_tokens", 0) + u.get("total_tool_use_tokens", 0),
            output_tokens=u.get("total_output_tokens", 0) + u.get("total_thought_tokens", 0),
            truncated=truncated)
