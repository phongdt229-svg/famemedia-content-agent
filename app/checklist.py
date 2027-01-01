"""Checklist cho người dùng: bài có đáp ứng yêu cầu không. Chỉ để thông báo; khóa đăng vẫn do core.

Trạng thái: pass (đạt), fail (chưa đạt), warn (cần xem), manual (người duyệt tự kiểm), skip, pending.
"""
import app  # noqa: F401
import job as J
import validators
from keyword_density import DensityError, analyze, extract, tokenize

from .pipeline import slugify

INTRO_TOKENS = 100
COUNTED = ("pass", "fail", "warn")


def item(label, status, detail=""):
    return {"label": label, "status": status, "detail": str(detail)}


def check(label, ok, detail="", miss="fail"):
    return item(label, "pass" if ok else miss, detail)


def contains(text, keyword):
    kw = tokenize(keyword)
    return bool(kw) and bool(validators._find(tokenize(text or ""), kw))


def requirements(job, draft):
    inp, meta = job["input"], job.get("seo_meta") or {}
    if not draft:
        return []
    primary = inp.get("primary_keyword", "")
    h1 = meta.get("h1") or meta.get("title") or ""
    body = [b for b in extract(draft).blocks if b["tag"] != "h1"]
    text = " ".join(b["text"] for b in body)
    intro = " ".join(tokenize(" ".join(b["text"] for b in body if not b["tag"].startswith("h")))[:INTRO_TOKENS])
    out = [
        check("Từ khóa chính có trong tiêu đề bài (H1)", contains(h1, primary), h1),
        check(f"Từ khóa chính có trong {INTRO_TOKENS} tiếng đầu", contains(intro, primary), miss="warn"),
        check("Từ khóa chính có trong title SEO", contains(meta.get("title"), primary), meta.get("title", "")),
        check("Từ khóa chính có trong meta description", contains(meta.get("meta_description"), primary), miss="warn"),
        check("Từ khóa chính có trong slug", slugify(primary) in meta.get("slug", ""), meta.get("slug", ""), "warn"),
    ]
    out += [check(f"Từ khóa phụ “{kw}” có trong bài", contains(f"{h1} {text}", kw))
            for kw in inp.get("secondary_keywords") or []]
    try:
        report = analyze(draft, validators.keywords(inp), h1, inp.get("density_max", 3))
        total = report["total_tokens"]
        out += [check(f"Mật độ “{i['keyword']}” không quá {float(i['limit']):g}%", i["pass"],
                      f"{i['count']} lần, {i['density']}%") for i in report["items"]]
    except DensityError as e:
        total = 0
        out.append(item("Mật độ từ khóa", "fail", e))
    target = inp.get("target_length") or (job.get("brief") or {}).get("target_length")
    if str(target or "").isdigit() and int(target):
        target = int(target)
        out.append(check(f"Độ dài gần {target} tiếng (±20%)", abs(total - target) <= target * 0.2,
                         f"hiện {total} tiếng", "warn"))
    title, desc = meta.get("title", ""), meta.get("meta_description", "")
    out.append(check("Title SEO tối đa 65 ký tự", 0 < len(title) <= 65, f"{len(title)} ký tự", "warn"))
    out.append(check("Meta description 70-165 ký tự", 70 <= len(desc) <= 165, f"{len(desc)} ký tự", "warn"))
    out.append(check("Thương hiệu được nhắc trong bài", contains(f"{h1} {text}", inp.get("brand", "")),
                     inp.get("brand", ""), "warn"))
    out.append(check("Có ảnh", bool(job.get("media")), "", "warn"))
    doc = validators.Doc()
    doc.feed(draft)
    site = inp.get("website", "")
    internal = [h for h in doc.links if h and not h.startswith(("#", "mailto:", "tel:"))
                and ("//" not in h or validators.host(h) == validators.host(site))]
    out.append(check("Có link nội bộ", bool(internal), f"{len(internal)} link", "warn"))

    scores = (job.get("quality_score") or {}).get("items") or {}
    for label, value, key in (("Đúng loại bài", inp.get("content_type"), "search_intent"),
                              ("Đúng đối tượng đọc", inp.get("audience"), "search_intent"),
                              ("Phục vụ mục tiêu", inp.get("objective"), "conversion"),
                              ("Có lời kêu gọi hành động phù hợp", (job.get("brief") or {}).get("cta"), "conversion")):
        note = scores.get(key)
        ai = f" — AI chấm {note['points']}/{note['max']}: {note['evidence']}" if note else ""
        out.append(item(label, "manual", f"{value or ''}{ai}"))
    return out


def gates(job, draft, problems, warnings):
    """problems: kết quả job.gate_problems() của core."""
    if not draft:
        out = [item("Có bản thảo", "pending")]
    elif problems:
        out = [item(p, "fail") for p in problems]
    else:
        out = [item(f"Qua kiểm tra tự động, đủ {J.PASS_SCORE} điểm và đủ bước", "pass",
                    f"{(job.get('quality_score') or {}).get('total', '—')}/100")]
    ok = sum(c.get("status") == "verified" for c in job.get("evidence") or [])
    out.append(check("Có nguồn đã xác minh", ok > 0, f"{ok}/{len(job.get('evidence') or [])} dữ kiện", "warn"))
    review = job.get("review") or {}
    out.append(check("Người có thẩm quyền đã duyệt", review.get("decision") == "approved",
                     review.get("reviewer", "chưa duyệt"), "warn"))
    return out + [item(w, "warn") for w in warnings]


def sop(job):
    out = []
    for n, name in enumerate(J.STEPS, 1):
        label = f"{n}. {name}"
        done = job.get("steps", {}).get(str(n))
        if n == 20:
            p = job.get("publication") or {}
            out.append(item(label, "pass", f"{p.get('status')} {p.get('url', '')}") if p.get("post_id")
                       else item(label, "pending", "chưa đăng lên WordPress"))
        elif n == 21:
            out.append(item(label, "pass" if job.get("monitoring") else "pending",
                            "" if job.get("monitoring") else "theo dõi sau khi đăng, tool chưa làm"))
        elif done:
            out.append(item(label, "pass" if done["status"] == "done" else "skip", done["note"]))
        else:
            out.append(item(label, "pending"))
    return out


def build(job, draft, problems=(), warnings=()):
    groups = []
    for key, title, items in (("requirements", "Yêu cầu bạn nhập", requirements(job, draft)),
                              ("gates", "Điều kiện được đăng", gates(job, draft, list(problems), list(warnings))),
                              ("sop", "Quy trình SOP 21 bước", sop(job))):
        count = {s: sum(i["status"] == s for i in items) for s in ("pass", "fail", "warn", "manual", "skip", "pending")}
        total = sum(count[s] for s in COUNTED)
        parts = [f"đạt {count['pass']}/{total}"] if total else []
        parts += [f"{count[s]} {name}" for s, name in (("fail", "chưa đạt"), ("warn", "cần xem"), ("manual", "tự kiểm"),
                                                       ("skip", "bỏ qua"), ("pending", "chưa làm")) if count[s]]
        groups.append({"key": key, "title": title, "summary": ", ".join(parts) or "chưa có dữ liệu",
                       "count": count, "items": items})
    return groups
