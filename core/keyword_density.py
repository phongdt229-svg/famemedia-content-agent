#!/usr/bin/env python3
"""Bộ đếm mật độ từ khóa xác định (SOP mục 6-7). Chỉ dùng thư viện chuẩn.

CLI:  python keyword_density.py bai.html -k "đào tạo SEO" -k "SEO nội bộ" [--h1 "..."] [--limit 3]
Mã thoát: 0 = PASS, 1 = FAIL, 2 = lỗi cấu hình/đầu vào.
"""
import argparse
import json
import re
import sys
import unicodedata
from fractions import Fraction
from html.parser import HTMLParser

HARD_LIMIT = Fraction(3)

SKIP_TAGS = {"script", "style", "code", "pre", "nav", "footer", "aside", "template",
             "noscript", "svg", "head", "iframe", "textarea", "select"}
VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link",
             "meta", "source", "track", "wbr"}
INLINE_TAGS = {"a", "abbr", "b", "bdi", "bdo", "cite", "data", "del", "dfn", "em", "font", "i",
               "ins", "kbd", "label", "mark", "q", "s", "samp", "small", "span", "strong",
               "sub", "sup", "time", "u", "var", "wbr", "br", "img"}
TOKEN_RE = re.compile(r"(?:[^\W_][\u0300-\u036f]*)+")


class DensityError(ValueError):
    def __init__(self, code, message):
        super().__init__(f"{code}: {message}")
        self.code = code


# "hoá" và "hóa" là cùng một âm tiết nhưng khác mã Unicode kể cả sau NFC,
# nên quy về một kiểu đặt dấu để không đếm sót.
_TONES = [("oà", "òa"), ("oá", "óa"), ("oả", "ỏa"), ("oã", "õa"), ("oạ", "ọa"),
          ("oè", "òe"), ("oé", "óe"), ("oẻ", "ỏe"), ("oẽ", "õe"), ("oẹ", "ọe"),
          ("uỳ", "ùy"), ("uý", "úy"), ("uỷ", "ủy"), ("uỹ", "ũy"), ("uỵ", "ụy")]


def _tone_style(tok):
    for new, old in _TONES:
        if tok.endswith(new) and not (new[0] == "u" and tok[:-2].endswith("q")):
            return tok[:-2] + old
    return tok


def tokenize(text):
    norm = unicodedata.normalize("NFC", unicodedata.normalize("NFC", text).casefold())
    return [_tone_style(t) for t in TOKEN_RE.findall(norm)]


def _hidden(attrs):
    d = dict(attrs)
    style = re.sub(r"\s", "", (d.get("style") or "").lower())
    return "hidden" in d or "display:none" in style or "visibility:hidden" in style


class BlockExtractor(HTMLParser):
    """Tách HTML thành các khối chữ hiển thị. Thẻ inline không cắt khối; thẻ khối thì có."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks = []        # [{tag, text}]
        self.anchors = []       # chữ hiển thị của từng liên kết
        self.skipped_text = []  # [(tag, text)] chữ nằm trong vùng không được đếm
        self._buf, self._stack, self._skip, self._anchor = [], [], [], None

    def _flush(self):
        text = re.sub(r"\s+", " ", "".join(self._buf)).strip()
        self._buf = []
        if text:
            tag = next((t for t in reversed(self._stack) if t not in INLINE_TAGS), "body")
            self.blocks.append({"tag": tag, "text": text})

    def handle_starttag(self, tag, attrs):
        if self._skip:
            if tag == self._skip[-1]:
                self._skip.append(tag)
            return
        if tag in VOID_TAGS:
            if tag == "br":
                self._buf.append(" ")
            elif tag not in INLINE_TAGS:
                self._flush()
            return
        if tag in SKIP_TAGS or _hidden(attrs):
            if tag not in INLINE_TAGS:
                self._flush()
            self._skip.append(tag)
            self._skip_label = tag if tag in SKIP_TAGS else "hidden"
            return
        if tag not in INLINE_TAGS:
            self._flush()
        self._stack.append(tag)
        if tag == "a":
            self._anchor = []

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if self._skip:
            if tag == self._skip[-1]:
                self._skip.pop()
            return
        if tag not in INLINE_TAGS:
            self._flush()
        if tag in self._stack:
            while self._stack.pop() != tag:
                pass
        if tag == "a" and self._anchor is not None:
            self.anchors.append(" ".join("".join(self._anchor).split()))
            self._anchor = None

    def handle_data(self, data):
        if self._skip:
            if data.strip():
                self.skipped_text.append((self._skip_label, data.strip()))
            return
        self._buf.append(data)
        if self._anchor is not None:
            self._anchor.append(data)

    def close(self):
        super().close()
        self._flush()


def extract(html, h1=None):
    p = BlockExtractor()
    p.feed(html)
    p.close()
    if h1 and not any(b["tag"] == "h1" for b in p.blocks):
        p.blocks.insert(0, {"tag": "h1", "text": h1})
    return p


def _find(tokens, kw):
    """Khớp trái sang phải, không chồng lấn."""
    hits, i, n = [], 0, len(kw)
    while i + n <= len(tokens):
        if tokens[i:i + n] == kw:
            hits.append(i)
            i += n
        else:
            i += 1
    return hits


def density_2dp(k, w):
    """Phần trăm, hai chữ số thập phân, làm tròn nửa lên, chỉ dùng số nguyên."""
    h = (20000 * k + w) // (2 * w)
    return f"{h // 100}.{h % 100:02d}"


def parse_limit(limit):
    try:
        f = Fraction(str(limit))
    except (ValueError, ZeroDivisionError):
        raise DensityError("INVALID_LIMIT", f"density_max không hợp lệ: {limit!r}")
    if not 0 < f <= HARD_LIMIT:
        raise DensityError("INVALID_LIMIT", "density_max phải lớn hơn 0 và không vượt quá 3")
    return f


def analyze(html, keywords, h1=None, limit=3):
    lim = parse_limit(limit)
    if not keywords:
        raise DensityError("INVALID_KEYWORD", "chưa có từ khóa mục tiêu")
    warnings, seen, kws = [], {}, []
    for kw in keywords:
        toks = tokenize(kw or "")
        if not toks:
            raise DensityError("INVALID_KEYWORD", f"từ khóa rỗng: {kw!r}")
        key = tuple(toks)
        if key in seen:
            warnings.append({"code": "DUPLICATE_KEYWORD",
                             "message": f"'{kw}' trùng '{seen[key]}' sau chuẩn hóa, đã bỏ"})
            continue
        seen[key] = kw
        kws.append((kw, toks))

    doc = extract(html, h1)
    blocks = [(b, tokenize(b["text"])) for b in doc.blocks]
    blocks = [(b, t) for b, t in blocks if t]
    total = sum(len(t) for _, t in blocks)
    if total == 0:
        raise DensityError("EMPTY_CONTENT", "không có nội dung để đếm")

    headings = [(b, t) for b, t in blocks if re.fullmatch(r"h[1-6]", b["tag"])]
    items = []
    for kw, toks in kws:
        positions, count, hit_blocks = [], 0, []
        for idx, (b, t) in enumerate(blocks):
            hits = _find(t, toks)
            if hits:
                count += len(hits)
                hit_blocks.append(idx)
                positions.append({"block": idx, "tag": b["tag"], "count": len(hits),
                                  "excerpt": b["text"][:120]})
        ok = count * 100 * lim.denominator <= total * lim.numerator
        items.append({"keyword": kw, "count": count, "density": density_2dp(count, total),
                      "limit": str(limit), "pass": ok,
                      "max_allowed": total * lim.numerator // (100 * lim.denominator),
                      "positions": positions})
        # Cảnh báo lặp: máy chỉ gợi ý vị trí, người biên tập quyết định.
        in_head = sum(1 for _, t in headings if _find(t, toks))
        if len(headings) >= 4 and in_head * 2 > len(headings):
            warnings.append({"code": "REPEAT_IN_HEADINGS",
                             "message": f"'{kw}' nằm trong {in_head}/{len(headings)} heading"})
        run = best = 0
        prev = None
        for i in hit_blocks:
            run = run + 1 if prev is not None and i == prev + 1 else 1
            best, prev = max(best, run), i
        if best >= 4:
            warnings.append({"code": "REPEAT_CONSECUTIVE",
                             "message": f"'{kw}' lặp trong {best} khối liên tiếp"})
        dense = [p for p in positions if p["count"] >= 3]
        for p in dense:
            warnings.append({"code": "REPEAT_IN_BLOCK",
                             "message": f"'{kw}' xuất hiện {p['count']} lần trong khối {p['block']}"})
        n_anchor = sum(1 for a in doc.anchors if tokenize(a) == toks)
        if n_anchor >= 3:
            warnings.append({"code": "REPEAT_ANCHOR",
                             "message": f"{n_anchor} liên kết dùng nguyên anchor '{kw}'"})
    dup = {}
    for b, t in blocks:
        if len(t) >= 12:
            dup.setdefault(tuple(t), []).append(b["text"][:80])
    for texts in dup.values():
        if len(texts) > 1:
            warnings.append({"code": "DUPLICATE_BLOCK",
                             "message": f"đoạn lặp nguyên văn {len(texts)} lần: {texts[0]}"})
    return {"total_tokens": total, "limit": str(limit), "pass": all(i["pass"] for i in items),
            "items": items, "warnings": warnings}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("html")
    ap.add_argument("-k", "--keyword", action="append", required=True)
    ap.add_argument("--h1", help="H1 nằm ngoài body (tiêu đề bài trong WordPress)")
    ap.add_argument("--limit", default="3")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    try:
        with open(a.html, encoding="utf-8") as f:
            r = analyze(f.read(), a.keyword, a.h1, a.limit)
    except DensityError as e:
        print(e, file=sys.stderr)
        return 2
    if a.json:
        print(json.dumps(r, ensure_ascii=False, indent=2))
    else:
        print_report(r)
    return 0 if r["pass"] else 1


def print_report(r):
    print(f"W = {r['total_tokens']} token, giới hạn {r['limit']}%")
    for i in r["items"]:
        print(f"  {'PASS' if i['pass'] else 'FAIL'}  K={i['count']:<4} D={i['density']}%  "
              f"(tối đa {i['max_allowed']})  {i['keyword']}")
        if not i["pass"]:
            for p in sorted(i["positions"], key=lambda p: -p["count"])[:8]:
                print(f"        khối {p['block']} <{p['tag']}> x{p['count']}: {p['excerpt']}")
    for w in r["warnings"]:
        print(f"  CẢNH BÁO {w['code']}: {w['message']}")


if __name__ == "__main__":
    sys.exit(main())
