"""Giao diện chung cho các nhà cung cấp AI, thử lại khi lỗi tạm thời, đọc JSON."""
import asyncio
import json
import re
from dataclasses import dataclass, field
from typing import Protocol

import httpx

TIMEOUT = 600
RETRIES = 3


class LLMError(Exception):
    pass


@dataclass
class LLMResult:
    text: str
    sources: list = field(default_factory=list)   # [{"url": ..., "title": ...}]
    input_tokens: int = 0
    output_tokens: int = 0
    truncated: bool = False


class LLM(Protocol):
    async def models(self) -> list[str]: ...
    async def generate(self, system: str, user: str, *, model: str,
                       web_search: bool = False, max_tokens: int = 16000) -> LLMResult: ...


def _delay(response, attempt, backoff):
    try:
        return min(float(response.headers["Retry-After"]), 120)
    except (AttributeError, KeyError, ValueError):
        return backoff * 2 ** attempt


async def request_json(client, method, url, *, backoff=2, **kw):
    """429 và 5xx: thử lại tối đa 3 lần. Lỗi khác, kể cả 401 và 403: dừng ngay."""
    for attempt in range(RETRIES + 1):
        r = None
        try:
            r = await client.request(method, url, **kw)
        except httpx.ConnectError as e:
            if attempt == RETRIES:
                raise LLMError(f"không kết nối được dịch vụ AI: {e}")
        except httpx.HTTPError as e:
            raise LLMError(f"lỗi mạng khi gọi AI: {type(e).__name__}")
        if r is not None:
            if r.status_code < 400:
                try:
                    return r.json()
                except ValueError:
                    raise LLMError("dịch vụ AI trả dữ liệu không phải JSON")
            if not (r.status_code == 429 or r.status_code >= 500) or attempt == RETRIES:
                raise LLMError(f"dịch vụ AI trả {r.status_code}: {r.text[:400]}")
        await asyncio.sleep(_delay(r, attempt, backoff))


def parse_json(text):
    text = text.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if m:
        text = m[1].strip()
    try:
        return json.loads(text)
    except ValueError:
        # Một số model chèn lời dẫn quanh object dù đã yêu cầu chỉ trả JSON.
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end < start:
            raise
        return json.loads(text[start:end + 1])


def strip_fence(text):
    m = re.fullmatch(r"\s*```(?:html)?\s*(.*?)\s*```\s*", text, re.S)
    return m[1] if m else text.strip()
