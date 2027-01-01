"""AI giả: trả lời theo tiêu đề prompt của từng bước."""
import json

import app  # noqa: F401
import job as J
from app.llm.base import LLMResult

BODY = ("<h2>Khi nào doanh nghiệp nên học</h2><p>" + "Nội dung giải thích chi tiết cho người đọc mới. " * 30 +
        'Chương trình đào tạo SEO kéo dài <span data-claim="C1">12 tuần</span>.</p>')


def scores(total=92):
    items, cut = {}, 100 - total
    for k, cap in J.CRITERIA.items():
        c = min(cut, cap)
        items[k] = {"points": cap - c, "evidence": "đoạn 1"}
        cut -= c
    return {"items": items, "exclusions": []}


class FakeLLM:
    def __init__(self, **over):
        self.calls = []
        self.replies = {
            "# Nghiên cứu": {"research": {"keywords": []}, "intent": {"primary": "commercial"}},
            "# Thu thập": {"claims": [{"claim": "khóa kéo dài 12 tuần", "source": "https://nguon.vn/a",
                                       "quote": "chương trình kéo dài 12 tuần"}]},
            "# Content brief": {"h1": "Đào tạo SEO", "outline": [{"h": "H2", "text": "Khi nào", "purpose": "x"}],
                                "slug": "dao-tao-seo", "conflicts": [], "target_length": 800},
            "# Viết bài": BODY,
            "# Viết MỘT": BODY,
            "# Metadata": {"h1": "Đào tạo SEO cho doanh nghiệp", "title": "Đào tạo SEO", "slug": "dao-tao-seo",
                           "meta_description": "Mô tả " * 20},
            "# Schema": {"schema": [{"@context": "https://schema.org", "@type": "Article", "headline": "SEO"}]},
            "# Biên tập": BODY,
            "# Sửa lỗi": BODY,
            "# Chấm điểm": scores(),
        }
        self.replies.update(over)

    async def generate(self, system, user, *, model, web_search=False, max_tokens=16000):
        key = next(k for k in self.replies if user.startswith(k))
        self.calls.append((key, web_search, user))
        reply = self.replies[key]
        if isinstance(reply, list):
            reply = reply.pop(0) if len(reply) > 1 else reply[0]
        if isinstance(reply, LLMResult):
            return reply
        if isinstance(reply, Exception):
            raise reply
        return LLMResult(reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False),
                         input_tokens=10, output_tokens=5)

    def count(self, key):
        return sum(c[0] == key for c in self.calls)
