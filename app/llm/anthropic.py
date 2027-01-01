"""Claude qua Messages API, gọi HTTP trực tiếp (https://platform.claude.com/docs/en/api/messages)."""
import httpx

from .base import TIMEOUT, LLMError, LLMResult, request_json

BASE = "https://api.anthropic.com/v1"
MAX_CONTINUES = 5
# Bản cơ bản của tìm kiếm web, chạy được với cả model cũ trong danh sách.
SEARCH_TOOL = {"type": "web_search_20250305", "name": "web_search", "max_uses": 8}
# Model có bộ lọc an toàn có thể từ chối; "fallbacks" để API tự chuyển sang model khác.
FALLBACK_MODELS = ("claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-6", "claude-opus-5-5",
                   "claude-opus-5", "claude-sonnet-5-6", "claude-sonnet-5-5")
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class Claude:
    def __init__(self, api_key, transport=None, backoff=2):
        self.client = httpx.AsyncClient(timeout=TIMEOUT, transport=transport,
                                        headers={"x-api-key": api_key, "anthropic-version": "2023-06-01"})
        self.backoff = backoff

    async def close(self):
        await self.client.aclose()

    async def models(self):
        names, after = [], None
        while True:
            params = {"limit": 1000, **({"after_id": after} if after else {})}
            data = await request_json(self.client, "GET", f"{BASE}/models", params=params, backoff=self.backoff)
            names += [m["id"] for m in data.get("data") or []]
            if not data.get("has_more") or not data.get("last_id"):
                return names
            after = data["last_id"]

    async def generate(self, system, user, *, model, web_search=False, max_tokens=16000):
        messages = [{"role": "user", "content": user}]
        body = {"model": model, "max_tokens": max_tokens, "system": system, "messages": messages}
        headers = {}
        if web_search:
            body["tools"] = [SEARCH_TOOL]
        if model in FALLBACK_MODELS:
            body["fallbacks"] = "default"
            headers["anthropic-beta"] = FALLBACK_BETA
        blocks, sources, tokens_in, tokens_out = [], {}, 0, 0
        for _ in range(MAX_CONTINUES + 1):
            data = await request_json(self.client, "POST", f"{BASE}/messages", json=body, headers=headers,
                                      backoff=self.backoff)
            u = data.get("usage") or {}
            tokens_in += sum(u.get(k) or 0 for k in
                             ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
            tokens_out += u.get("output_tokens") or 0
            blocks += data.get("content") or []
            stop = data.get("stop_reason")
            if stop != "pause_turn":
                break
            # Gửi lại nguyên phần trả lời để API chạy tiếp.
            if messages[-1]["role"] == "assistant":
                messages.pop()
            messages.append({"role": "assistant", "content": list(blocks)})
        else:
            raise LLMError("Claude vẫn chưa xong sau nhiều lần chạy tiếp (pause_turn)")
        if stop == "refusal":
            raise LLMError("Claude từ chối yêu cầu này (stop_reason=refusal). Thử chỉnh yêu cầu hoặc đổi model.")

        last_tool = max((i for i, b in enumerate(blocks)
                         if b.get("type") in ("server_tool_use", "web_search_tool_result")), default=-1)
        texts = []
        for i, b in enumerate(blocks):
            if b.get("type") == "web_search_tool_result" and isinstance(b.get("content"), list):
                for hit in b["content"]:
                    if hit.get("url"):
                        sources[hit["url"]] = {"url": hit["url"], "title": hit.get("title", "")}
            if b.get("type") != "text":
                continue
            for c in b.get("citations") or []:
                if c.get("url"):
                    sources[c["url"]] = {"url": c["url"], "title": c.get("title", "")}
            if i > last_tool:     # bỏ lời dẫn trước khi tìm kiếm
                texts.append(b.get("text", ""))
        truncated = stop in ("max_tokens", "model_context_window_exceeded")
        if not texts and not truncated:
            raise LLMError("Claude không trả nội dung nào")
        return LLMResult("".join(texts), list(sources.values()), tokens_in, tokens_out, truncated)
