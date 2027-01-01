"""Lọc HTML do AI hoặc người dùng đưa vào: chỉ giữ thẻ nội dung, thuộc tính và link an toàn."""
import html
import re
from html.parser import HTMLParser

ALLOWED = {"h1", "h2", "h3", "h4", "h5", "h6", "p", "ul", "ol", "li", "table", "thead", "tbody", "tfoot", "tr",
           "th", "td", "caption", "figure", "figcaption", "img", "a", "strong", "em", "b", "i", "br", "hr",
           "blockquote", "span", "sup", "sub", "code", "pre"}
VOID = {"img", "br", "hr"}
# Bỏ cả nội dung bên trong.
DROP = {"script", "style", "iframe", "object", "noscript", "svg", "template", "textarea", "select", "title"}
ATTRS = {"a": {"href", "title", "rel", "target"}, "img": {"src", "alt", "width", "height", "title"},
         "td": {"colspan", "rowspan"}, "th": {"colspan", "rowspan", "scope"}}
COMMON = {"id", "data-claim"}


def safe_url(url, schemes):
    # Trình duyệt bỏ qua khoảng trắng, ký tự điều khiển trong scheme ("java\tscript:").
    compact = re.sub(r"[\x00-\x20]", "", url)
    m = re.match(r"([a-zA-Z][a-zA-Z0-9+.-]*):", compact)
    return not m or m[1].lower() in schemes


class _Cleaner(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.stack, self.skip = [], [], []

    def handle_starttag(self, tag, attrs):
        if self.skip:
            if tag == self.skip[-1]:
                self.skip.append(tag)
            return
        if tag in DROP:
            self.skip.append(tag)
            return
        if tag not in ALLOWED:
            return
        kept = []
        for k, v in attrs:
            v = v or ""
            if k not in COMMON | ATTRS.get(tag, set()):
                continue
            if k == "href" and not safe_url(v, {"http", "https", "mailto", "tel"}):
                continue
            if k == "src" and not safe_url(v, {"http", "https"}):
                continue
            kept.append(f' {k}="{html.escape(v)}"')
        self.out.append(f"<{tag}{''.join(kept)}>")
        if tag not in VOID:
            self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        if tag in DROP:
            return
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if self.skip:
            if tag == self.skip[-1]:
                self.skip.pop()
            return
        if tag in VOID or tag not in self.stack:
            return
        while True:
            t = self.stack.pop()
            self.out.append(f"</{t}>")
            if t == tag:
                return

    def handle_data(self, data):
        if not self.skip:
            self.out.append(html.escape(data, quote=False))


def sanitize(source):
    p = _Cleaner()
    p.feed(source)
    p.close()
    p.out += [f"</{t}>" for t in reversed(p.stack)]
    return "".join(p.out).strip()
