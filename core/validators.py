"""Kiểm tra xác định cho một job: HTML, metadata, URL, dữ kiện, ảnh, schema (SOP mục 8-10).

Mỗi hàm trả về danh sách lỗi {code, group, message}. Lỗi = loại trừ, chặn bài; cảnh báo = người xem xét.
"""
import datetime as dt
import json
import os
import re
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from keyword_density import (DensityError, VOID_TAGS, analyze, extract, tokenize, _find)

REQUIRED_INPUT = ["website", "brand", "primary_keyword", "language", "market",
                  "audience", "objective", "content_type", "mode"]
GROUPS = ["input", "density", "html", "meta", "url", "evidence", "media", "schema"]
MAX_IMAGE_BYTES = 1_000_000
SCHEMA_TYPES = {"Article", "BlogPosting", "NewsArticle", "Person", "Organization", "LocalBusiness",
                "ProfessionalService", "Service", "Product", "Offer", "BreadcrumbList", "FAQPage",
                "WebPage", "WebSite", "ImageObject", "HowTo", "Course"}
SCHEMA_REQUIRED = {"Article": ["headline"], "BlogPosting": ["headline"], "Service": ["name", "provider"],
                   "Product": ["name"], "Offer": ["price", "priceCurrency"], "FAQPage": ["mainEntity"],
                   "BreadcrumbList": ["itemListElement"], "Organization": ["name"], "Person": ["name"],
                   "LocalBusiness": ["name", "address"]}
PLACEHOLDER = re.compile(r"lorem ipsum|\bTODO\b|\bTBD\b|\bXXX\b|\{\{.*?\}\}|\[(?:cần|chèn|điền)[^\]]*\]|example\.com", re.I)


def host(url):
    h = (urlsplit(url if "//" in url else "//" + url).hostname or "").lower()
    return h[4:] if h.startswith("www.") else h


def norm_url(url, base=None):
    if base:
        url = urljoin(base if "//" in base else f"https://{base}/", url)
    p = urlsplit(url if "//" in url else "//" + url)
    return host(url) + (p.path.rstrip("/") or "/") + (f"?{p.query}" if p.query else "")


def keywords(inp):
    return [inp.get("primary_keyword", "")] + list(inp.get("secondary_keywords") or [])


class Doc(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links, self.images, self.ids, self.claims = [], [], set(), set()
        self.unsafe, self.unbalanced, self.headings = [], [], []
        self.loose_numbers = []
        self._stack, self._claim_depth = [], []
        self._raw = 0

    def handle_starttag(self, tag, attrs):
        d = {k: (v or "") for k, v in attrs}
        if d.get("id"):
            self.ids.add(d["id"])
        if tag in {"script", "iframe", "object", "embed", "form"}:
            self.unsafe.append(f"<{tag}>")
        self.unsafe += [f"<{tag} {k}>" for k in d if k.startswith("on")]
        if tag == "a":
            self.links.append(d.get("href", ""))
        if tag == "img":
            self.images.append(d)
        if re.fullmatch(r"h[1-6]", tag):
            self.headings.append(int(tag[1]))
        if "data-claim" in d:
            self.claims |= set(d["data-claim"].split())
        if tag in {"script", "style"}:
            self._raw += 1
        if tag not in VOID_TAGS:
            self._stack.append(tag)
            self._claim_depth.append("data-claim" in d)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID_TAGS:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if tag in VOID_TAGS:
            return
        if tag in {"script", "style"}:
            self._raw = max(0, self._raw - 1)
        if tag not in self._stack:
            self.unbalanced.append(f"</{tag}> thừa")
            return
        while True:
            t = self._stack.pop()
            self._claim_depth.pop()
            if t == tag:
                break
            self.unbalanced.append(f"<{t}> chưa đóng")

    def handle_data(self, data):
        if self._raw or any(self._claim_depth):
            return
        # Số từ 3 chữ số, %, tiền, năm: thường là dữ kiện cần nguồn.
        for m in re.finditer(r"\d[\d.,]*\s?(?:%|đồng|triệu|tỷ|VNĐ|USD)|\b\d{3,}\b|\d{1,3}(?:[.,]\d{3})+", data):
            self.loose_numbers.append(data[max(0, m.start() - 30):m.end() + 20].strip())

    def close(self):
        super().close()
        self.unbalanced += [f"<{t}> chưa đóng" for t in self._stack]


def check_input(inp):
    missing = [f for f in REQUIRED_INPUT if not str(inp.get(f) or "").strip()]
    out = [("MISSING_INPUT", f"thiếu trường bắt buộc: {f}") for f in missing]
    if inp.get("mode") not in (None, "", "new", "refresh"):
        out.append(("INVALID_INPUT", "mode phải là new hoặc refresh"))
    if inp.get("mode") == "refresh" and not inp.get("target_url"):
        out.append(("MISSING_INPUT", "mode refresh cần target_url"))
    if inp.get("target_url") and inp.get("website") and host(inp["target_url"]) != host(inp["website"]):
        out.append(("INVALID_INPUT", "target_url không thuộc website đã khai báo"))
    from keyword_density import parse_limit
    try:
        parse_limit(inp.get("density_max", 3))
    except DensityError as e:
        out.append((e.code, str(e)))
    return out


def _age_days(s):
    try:
        return (dt.date.today() - dt.date.fromisoformat(str(s)[:10])).days
    except ValueError:
        return None


def _nodes(x):
    if isinstance(x, dict):
        yield x
        for v in x.values():
            yield from _nodes(v)
    elif isinstance(x, list):
        for v in x:
            yield from _nodes(v)


def run(job, html, job_dir="."):
    """Trả về (keyword_report, errors, warnings)."""
    inp, meta = job["input"], job.get("seo_meta") or {}
    errors, warns = [], []
    E = lambda g, c, m: errors.append({"group": g, "code": c, "message": m})
    W = lambda g, c, m: warns.append({"group": g, "code": c, "message": m})

    for c, m in check_input(inp):
        E("input", c, m)

    # --- mật độ
    h1 = meta.get("h1") or meta.get("title")
    try:
        report = analyze(html, keywords(inp), h1, inp.get("density_max", 3))
        for i in report["items"]:
            if not i["pass"]:
                E("density", "DENSITY_EXCEEDED",
                  f"'{i['keyword']}' K={i['count']}, W={report['total_tokens']}, D={i['density']}%, tối đa {i['max_allowed']} lần")
        for w in report["warnings"]:
            W("density", w["code"], w["message"])
    except DensityError as e:
        report = None
        E("density", e.code, str(e))

    blocks = extract(html, h1)
    text = " ".join(b["text"] for b in blocks.blocks)
    doc = Doc()
    doc.feed(html)
    doc.close()

    # --- HTML
    for u in sorted(set(doc.unsafe)):
        E("html", "UNSAFE_HTML", f"không được có {u} trong nội dung bài")
    for u in doc.unbalanced[:10]:
        E("html", "MALFORMED_HTML", u)
    n_h1 = doc.headings.count(1) + (1 if h1 and 1 not in doc.headings else 0)
    if n_h1 != 1:
        E("html", "H1_COUNT", f"cần đúng một H1, hiện có {n_h1}")
    prev = 1
    for lv in doc.headings:
        if lv > prev + 1:
            W("html", "HEADING_SKIP", f"nhảy từ H{prev} xuống H{lv}")
        prev = lv
    if any(t == "hidden" for t, _ in blocks.skipped_text):
        E("html", "HIDDEN_TEXT", "có chữ bị ẩn với người đọc")
    for tag in sorted({t for t, _ in blocks.skipped_text} & {"aside", "nav", "footer"}):
        W("html", "UNCOUNTED_TEXT", f"chữ trong <{tag}> không được tính mật độ, kiểm tra lại có cần không")
    for m in {m.group(0) for m in PLACEHOLDER.finditer(text)}:
        E("html", "PLACEHOLDER", f"còn chữ giữ chỗ: {m}")

    # --- metadata
    for f in ("title", "meta_description", "slug"):
        if not meta.get(f):
            E("meta", "MISSING_META", f"thiếu seo_meta.{f}")
    if meta.get("slug") and not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", meta["slug"]):
        E("meta", "INVALID_SLUG", "slug chỉ gồm chữ thường không dấu, số và dấu gạch nối")
    if len(meta.get("title", "")) > 65:
        W("meta", "TITLE_LONG", f"title dài {len(meta['title'])} ký tự, dễ bị cắt")
    n = len(meta.get("meta_description", ""))
    if n and not 70 <= n <= 165:
        W("meta", "META_LENGTH", f"meta description dài {n} ký tự")
    for kw in keywords(inp):
        for f, cap in (("title", 1), ("meta_description", 2)):
            k = len(_find(tokenize(meta.get(f, "")), tokenize(kw))) if tokenize(kw) else 0
            if k > cap:
                W("meta", "META_STUFFING", f"'{kw}' lặp {k} lần trong {f}")

    # --- URL và liên kết
    site = inp.get("website", "")
    inv = {norm_url(u["url"], site): u for u in job.get("url_inventory") or []}
    tgt = job.get("target_url") or {}
    if tgt.get("decision") not in ("new", "refresh"):
        E("url", "NO_URL_DECISION", "chưa có quyết định viết mới hay cập nhật (bước 6)")
    elif tgt["decision"] != inp.get("mode"):
        E("url", "URL_DECISION_MISMATCH", f"quyết định '{tgt['decision']}' khác mode '{inp.get('mode')}' của yêu cầu")
    if tgt.get("decision") == "new" and tgt.get("url") and norm_url(tgt["url"], site) in inv:
        E("url", "URL_EXISTS", f"{tgt['url']} đã tồn tại, cần chuyển sang refresh")
    if tgt.get("conflicts") and not (tgt.get("resolution") and tgt.get("decided_by")):
        E("url", "INTENT_CONFLICT", "có URL trùng mục đích nhưng người quản trị chưa quyết định: " +
          ", ".join(map(str, tgt["conflicts"])))
    if not (job.get("intent") or {}).get("primary"):
        E("url", "NO_INTENT", "chưa xác định search intent chính (bước 4)")
    internal = 0
    for href in doc.links:
        h = href.strip()
        if not h or h == "#" or h.lower().startswith(("javascript:", "data:")):
            E("url", "INVALID_LINK", f"liên kết không hợp lệ: '{href}'")
        elif h.startswith("#"):
            if h[1:] not in doc.ids:
                E("url", "BROKEN_ANCHOR", f"không có phần tử id cho {h}")
        elif h.lower().startswith(("mailto:", "tel:")):
            continue
        elif urlsplit(h).scheme not in ("", "http", "https"):
            E("url", "INVALID_LINK", f"liên kết không hợp lệ: '{href}'")
        elif "//" not in h or host(h) == host(site):
            internal += 1
            rec = inv.get(norm_url(h, site))
            if not rec:
                E("url", "UNKNOWN_INTERNAL_URL", f"{h} không có trong danh mục URL đã thu thập")
            elif rec.get("status") not in (200, "200"):
                E("url", "UNCHECKED_INTERNAL_URL", f"{h} chưa xác nhận truy cập được (status={rec.get('status')})")
    if not internal:
        W("url", "NO_INTERNAL_LINK", "bài chưa có liên kết nội bộ")

    # --- dữ kiện
    ev, seen = {}, set()
    for c in job.get("evidence") or []:
        if c.get("claim_id") in seen:
            E("evidence", "DUPLICATE_CLAIM", f"claim_id trùng: {c.get('claim_id')}")
        seen.add(c.get("claim_id"))
        ev[c.get("claim_id")] = c
    for cid in sorted(doc.claims):
        c = ev.get(cid)
        if not c:
            E("evidence", "UNKNOWN_CLAIM", f"{cid} không có trong hồ sơ nguồn")
            continue
        if c.get("status") != "verified":
            E("evidence", "UNVERIFIED_CLAIM", f"{cid} trạng thái '{c.get('status')}', xác minh lại hoặc bỏ câu")
            continue
        lacks = [f for f in ("claim", "source", "quote", "checked_at") if not c.get(f)]
        if lacks:
            E("evidence", "INCOMPLETE_EVIDENCE", f"{cid} thiếu {', '.join(lacks)}")
        age = _age_days(c.get("checked_at"))
        if c.get("checked_at") and age is None:
            E("evidence", "INVALID_DATE", f"{cid} checked_at phải dạng YYYY-MM-DD")
        elif c.get("max_age_days") and age is not None and age > int(c["max_age_days"]):
            E("evidence", "EXPIRED_SOURCE", f"{cid} kiểm tra {age} ngày trước, hạn {c['max_age_days']} ngày")
    for s in list(dict.fromkeys(doc.loose_numbers))[:15]:
        W("evidence", "NUMBER_WITHOUT_CLAIM", f"số liệu chưa gắn nguồn: …{s}…")

    # --- ảnh
    media = {m.get("src"): m for m in job.get("media") or []}
    if not doc.images:
        W("media", "NO_IMAGE", "bài chưa có ảnh")
    for img in doc.images:
        src = img.get("src", "")
        if not img.get("alt", "").strip():
            E("media", "MISSING_ALT", f"ảnh thiếu alt: {src}")
        for kw in keywords(inp):
            if tokenize(kw) and len(_find(tokenize(img.get("alt", "")), tokenize(kw))) > 1:
                W("media", "ALT_STUFFING", f"alt của {src} lặp '{kw}'")
        m = media.get(src)
        if not m:
            E("media", "UNREGISTERED_IMAGE", f"ảnh chưa có hồ sơ media: {src}")
            continue
        if not m.get("rights"):
            E("media", "NO_IMAGE_RIGHTS", f"chưa ghi quyền sử dụng ảnh: {src}")
        size = m.get("bytes")
        if "//" not in src:
            path = os.path.join(job_dir, m.get("file") or src)
            if not os.path.isfile(path):
                E("media", "IMAGE_FILE_MISSING", f"không tìm thấy tệp ảnh: {src}")
                continue
            size = os.path.getsize(path)
            with open(path, "rb") as f:
                head = f.read(12)
            if not (head[:4] == b"RIFF" and head[8:12] == b"WEBP"):
                W("media", "NOT_WEBP", f"{src} không phải WebP")
        if size and int(size) >= MAX_IMAGE_BYTES:
            E("media", "IMAGE_TOO_LARGE", f"{src} nặng {size} byte, cần dưới 1 MB")

    # --- schema
    items = job.get("schema") or []
    items = items if isinstance(items, list) else [items]
    if not items:
        W("schema", "NO_SCHEMA", "chưa có JSON-LD")
    ids, norm_text = {}, " ".join(tokenize(text))
    for it in items:
        if not isinstance(it, dict):
            E("schema", "INVALID_SCHEMA", "mỗi schema phải là một object")
            continue
        if "schema.org" not in str(it.get("@context", "")):
            E("schema", "INVALID_SCHEMA", "thiếu @context schema.org")
        for s in re.findall(PLACEHOLDER, json.dumps(it, ensure_ascii=False)):
            E("schema", "PLACEHOLDER", f"schema còn chữ giữ chỗ: {s}")
        for nd in _nodes(it):
            types = nd.get("@type")
            types = types if isinstance(types, list) else [types] if types else []
            if nd is it and not types and "@graph" not in nd:
                E("schema", "INVALID_SCHEMA", "thiếu @type")
            ref_only = set(nd) <= {"@type", "@id"} and "@id" in nd
            for t in types:
                if nd is it and t not in SCHEMA_TYPES:
                    W("schema", "UNUSUAL_TYPE", f"@type {t} nằm ngoài danh sách của SOP")
                if not ref_only:
                    for f in SCHEMA_REQUIRED.get(t, []):
                        if not nd.get(f):
                            E("schema", "SCHEMA_FIELD", f"{t} thiếu {f}")
                if t == "Person" and not ref_only:
                    if not inp.get("author_verified") or nd.get("name") != inp.get("author"):
                        E("schema", "UNVERIFIED_AUTHOR", f"tác giả '{nd.get('name')}' chưa được xác minh")
                if t in ("AggregateRating", "Review", "Rating"):
                    if not any(c.get("type") == "rating" and c.get("status") == "verified" for c in ev.values()):
                        E("schema", "UNVERIFIED_RATING", f"{t} không có nguồn đánh giá thật")
                if t == "Question" and " ".join(tokenize(str(nd.get("name", "")))) not in norm_text:
                    E("schema", "FAQ_NOT_VISIBLE", f"câu hỏi không hiển thị trong bài: {nd.get('name')}")
            if "@id" in nd and types and not ref_only:
                if nd["@id"] in ids and ids[nd["@id"]] != nd:
                    E("schema", "DUPLICATE_ID", f"@id dùng cho hai đối tượng khác nhau: {nd['@id']}")
                ids[nd["@id"]] = nd
    return report, errors, warns
