"""Hồ sơ một bài viết dưới dạng HTML tự chứa. Mọi dữ liệu đều được escape."""
import html

MARK = {"pass": "✅ Đạt", "fail": "❌ Chưa đạt", "warn": "⚠️ Cần xem", "manual": "👁 Tự kiểm",
        "skip": "➖ Bỏ qua", "pending": "⏳ Chưa làm"}
LABELS = {"primary_keyword": "Từ khóa chính", "secondary_keywords": "Từ khóa phụ", "brand": "Thương hiệu",
          "website": "Website", "audience": "Đối tượng đọc", "objective": "Mục tiêu", "content_type": "Loại bài",
          "language": "Ngôn ngữ", "market": "Thị trường", "target_length": "Số từ dự kiến",
          "density_max": "Mật độ tối đa (%)", "brand_info": "Thông tin thương hiệu", "author": "Tác giả"}


def e(value):
    if isinstance(value, (list, tuple)):
        value = ", ".join(map(str, value))
    return html.escape(str("" if value is None else value))


def table(head, rows):
    if not rows:
        return "<p>Chưa có.</p>"
    cells = lambda tag, r: "".join(f"<{tag}>{e(c)}</{tag}>" for c in r)
    return f"<table><tr>{cells('th', head)}</tr>" + "".join(f"<tr>{cells('td', r)}</tr>" for r in rows) + "</table>"


def render(job, groups):
    inp, meta, brief = job["input"], job.get("seo_meta") or {}, job.get("brief") or {}
    score, pub, usage = job.get("quality_score") or {}, job.get("publication") or {}, job.get("usage") or {}
    url = str(pub.get("url") or "")
    link = f'<a href="{e(url)}">{e(url)}</a>' if url.startswith(("http://", "https://")) else "chưa đăng"
    parts = [
        f"<h1>Hồ sơ bài: {e(inp.get('primary_keyword'))}</h1>",
        f"<p>{e(job['job_id'])} · phiên bản {e(job['version_id'])} · trạng thái {e(job['status'])}<br>"
        f"WordPress: {link} {e(pub.get('status'))}<br>"
        f"Token: {e(usage.get('input_tokens', 0))} vào, {e(usage.get('output_tokens', 0))} ra</p>",
        "<h2>Checklist</h2>",
        *[f"<h3>{e(g['title'])}: {e(g['summary'])}</h3>" +
          table(["Kết quả", "Nội dung", "Chi tiết"],
                [[MARK[i["status"]], i["label"], i["detail"]] for i in g["items"]]) for g in groups],
        "<h2>Yêu cầu đã nhập</h2>",
        table(["Mục", "Giá trị"], [[label, ", ".join(inp[k]) if isinstance(inp[k], list) else inp[k]]
                                    for k, label in LABELS.items() if inp.get(k) not in (None, "", [])]),
        "<h2>Brief</h2>",
        table(["Mục", "Giá trị"], [[n, brief.get(k)] for k, n in (("h1", "H1"), ("core_question", "Câu hỏi chính"),
                                                                  ("unique_value", "Điểm riêng"), ("cta", "CTA"))
                                    if brief.get(k)]),
        table(["Cấp", "Đề mục", "Mục đích"],
              [[s.get("h"), s.get("text"), s.get("purpose")] for s in brief.get("outline") or []]),
        "<h2>Metadata</h2>",
        table(["Trường", "Giá trị"], [[k, v] for k, v in meta.items()]),
        f"<h2>Điểm {e(score.get('total', '—'))}/100</h2>",
        table(["Tiêu chí", "Điểm", "Căn cứ"],
              [[k, f"{v['points']}/{v['max']}", v["evidence"]] for k, v in (score.get("items") or {}).items()]),
        "<h2>Nguồn</h2>",
        table(["ID", "Dữ kiện", "Trạng thái", "Nguồn", "Trích dẫn"],
              [[c.get(k) for k in ("claim_id", "claim", "status", "source", "quote")]
               for c in job.get("evidence") or []]),
        "<h2>Lịch sử</h2>",
        table(["Thời điểm", "Người thực hiện", "Phiên bản", "Sự kiện", "Ghi chú"],
              [[h.get(k) for k in ("at", "actor", "version_id", "event", "reason")] for h in job.get("history") or []]),
    ]
    return ('<!DOCTYPE html><html lang="vi"><head><meta charset="utf-8">'
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">'
            f"<title>Hồ sơ bài {e(job['job_id'])}</title><style>body{{max-width:960px;margin:0 auto;padding:16px;"
            "font:14px/1.5 system-ui,sans-serif;color:#1d2430;background:#fff}table{border-collapse:collapse;"
            "width:100%;margin:8px 0}td,th{border:1px solid #ccd2dc;padding:5px 8px;text-align:left;"
            "vertical-align:top;overflow-wrap:anywhere}</style></head><body>" + "".join(parts) + "</body></html>")
