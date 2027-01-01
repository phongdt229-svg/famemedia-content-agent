#!/usr/bin/env python3
"""Đưa job lên WordPress qua REST API (SOP bước 20). Mặc định chỉ tạo bản nháp.

  export WP_URL=https://ten-mien.vn WP_USER=... WP_APP_PASSWORD=...   (không ghi vào job hay prompt)
  python wp_publish.py JOB                          tạo/cập nhật bản nháp
  python wp_publish.py JOB --publish                đăng công khai, chỉ khi APPROVED đúng phiên bản
  python wp_publish.py JOB --schedule 2027-01-10T08:00:00

Refresh bài cũ: bản nháp là một bài xem trước riêng, bài đang chạy chỉ đổi khi --publish và luôn được sao lưu trước.
"""
import argparse
import base64
import hashlib
import json
import mimetypes
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import job as J  # noqa: E402
from validators import host, norm_url  # noqa: E402

RETRIES = 3


class WPError(Exception):
    def __init__(self, msg, transient=False):
        super().__init__(msg)
        self.transient = transient


class WP:
    def __init__(self, url, user, password, timeout=30, backoff=2):
        p = urllib.parse.urlsplit(url)
        if p.scheme != "https" and p.hostname not in ("127.0.0.1", "localhost"):
            raise WPError("WP_URL phải dùng https để không lộ mật khẩu ứng dụng")
        self.base, self.timeout, self.backoff = url.rstrip("/"), timeout, backoff
        self.auth = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()

    def call(self, method, path, data=None, params=None, headers=None):
        url = f"{self.base}/wp-json/wp/v2/{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        h = {"Authorization": self.auth, "Accept": "application/json", "User-Agent": "FameMediaContentAgent/1.0"}
        if data is not None and not isinstance(data, bytes):
            data, h["Content-Type"] = json.dumps(data).encode(), "application/json"
        h.update(headers or {})
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data, h, method=method), timeout=self.timeout) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            raise WPError(f"WordPress trả {e.code}: {e.read(300).decode('utf-8', 'replace')}",
                          e.code >= 500 or e.code == 429)
        except (urllib.error.URLError, TimeoutError, ConnectionError, json.JSONDecodeError) as e:
            raise WPError(f"không kết nối được WordPress: {e}", True)

    def get(self, path, **params):
        for i in range(RETRIES):
            try:
                return self.call("GET", path, params=params)
            except WPError as e:
                if not e.transient or i == RETRIES - 1:
                    raise
                time.sleep(self.backoff * 2 ** i)

    def write(self, path, data, find, headers=None):
        """POST có chống trùng: sau mỗi lỗi tạm thời, tìm xem lần trước đã ghi thành công chưa rồi mới thử lại."""
        for i in range(RETRIES):
            try:
                return self.call("POST", path, data, headers=headers)
            except WPError as e:
                if not e.transient:
                    raise
                time.sleep(self.backoff * 2 ** i)
                found = find()
                if found:
                    return found
                if i == RETRIES - 1:
                    raise


def marker(job):
    return f"<!-- famemedia-job:{job['job_id']} -->"


def raw(post):
    c = post.get("content") or {}
    return c.get("raw") or c.get("rendered") or ""


def build_content(d, job, media_urls, inject_schema):
    html = J.clean_html(J.read_draft(d))
    for src, url in media_urls.items():
        html = re.sub(r"(src=)([\"'])" + re.escape(src) + r"\2", lambda m: f'{m[1]}"{url}"', html)
    if inject_schema:
        for s in job["schema"]:
            js = json.dumps(s, ensure_ascii=False).replace("</", "<\\/")
            html += f'\n<script type="application/ld+json">{js}</script>'
    return f"{html}\n{marker(job)}"


def find_mine(wp, kind, slug, job):
    """Trả về (bài của job này, bài của người khác đang giữ slug)."""
    mine = other = None
    for p in wp.get(kind, slug=slug, status="any", context="edit", per_page=20):
        if marker(job) in raw(p):
            mine = mine or p
        else:
            other = other or p
    return mine, other


def publish(d, wp, action="draft", date=None, inject_schema=False):
    job = J.load(d)
    site = job["input"]["website"]
    if host(wp.base) != host(site):
        raise J.JobError(f"WP_URL ({host(wp.base)}) khác website của job ({host(site)})")
    if action == "draft":
        bad = J.gate_problems(d, job)
        if job["status"] not in ("REVIEW_PENDING", "APPROVED"):
            bad.append(f"trạng thái {job['status']}, cần REVIEW_PENDING hoặc APPROVED")
    else:
        bad = J.approval_problems(d, job)
        if action == "schedule" and not date:
            bad.append("thiếu thời gian hẹn đăng")
    if bad:
        raise J.JobError("CHẶN đăng:\n  - " + "\n  - ".join(bad))

    with J.lock(d):
        job = J.load(d)
        pub, meta = job["publication"], job["seo_meta"]
        kind = job["input"].get("wp_type", "posts")
        if kind not in ("posts", "pages"):
            raise J.JobError("wp_type phải là posts hoặc pages")
        refresh = job["target_url"]["decision"] == "refresh"
        try:
            urls = upload_media(d, wp, job)
            body = {"title": meta.get("h1") or meta["title"], "excerpt": meta["meta_description"],
                    "content": build_content(d, job, urls, inject_schema)}
            featured = next((m["src"] for m in job["media"] if m.get("featured")), None)
            if featured in pub.get("media", {}):
                body["featured_media"] = pub["media"][featured]["id"]

            if refresh and action != "draft":
                if action == "schedule":
                    raise J.JobError("WordPress không hẹn giờ thay nội dung bài đang chạy; chạy --publish đúng thời điểm")
                url = job["target_url"]["url"]
                slug = norm_url(url, site).split("?")[0].rstrip("/").rsplit("/", 1)[-1]
                cand = [p for p in wp.get(kind, slug=slug, status="any", context="edit")
                        if norm_url(p["link"]) == norm_url(url, site)]
                if len(cand) != 1:
                    raise J.JobError(f"không tìm thấy đúng một bài cho {url}, không ghi đè")
                old = cand[0]
                bdir = os.path.join(d, "versions", "wordpress-backup")
                os.makedirs(bdir, exist_ok=True)
                with open(os.path.join(bdir, f"{old['id']}-{int(time.time())}.json"), "w", encoding="utf-8") as f:
                    json.dump(old, f, ensure_ascii=False, indent=2)
                # Cập nhật theo ID là thao tác lặp lại được nên chỉ cần thử lại.
                post = wp.write(f"{kind}/{old['id']}", body, lambda: None)
            else:
                slug = meta["slug"] + ("-xem-truoc" if refresh else "")
                body |= {"slug": slug, "status": {"draft": "draft", "publish": "publish", "schedule": "future"}[action]}
                if date:
                    body["date"] = date
                if pub.get("draft_id"):
                    mine, other = wp.get(f"{kind}/{pub['draft_id']}", context="edit"), None
                else:
                    mine, other = find_mine(wp, kind, slug, job)
                if other and not mine:
                    raise J.JobError(f"slug '{slug}' đang thuộc bài khác (ID {other['id']}), không ghi đè")
                if mine and mine.get("status") == "publish" and action == "draft":
                    raise J.JobError("bài của job này đã công khai; lưu nháp sẽ gỡ bài khỏi trang")
                if mine:
                    post = wp.write(f"{kind}/{mine['id']}", body, lambda: None)
                else:
                    # Vừa kiểm tra slug còn trống, nên bài xuất hiện ở slug này sau khi gọi lỗi chính là bài vừa tạo.
                    post = wp.write(kind, body, lambda: next(filter(None, find_mine(wp, kind, slug, job)), None))
                pub["draft_id"] = post["id"]
        except WPError as e:
            J.log(job, "publisher", "publish_error", str(e))
            J.save(d, job)
            raise
        pub.update({"mode": action, "status": post.get("status"), "post_id": post["id"], "url": post.get("link"),
                    "version_id": job["version_id"], "at": J.now()})
        J.log(job, "publisher", f"wordpress {action}", f"post {post['id']}")
        if action == "publish":
            if post.get("status") != "publish":
                J.save(d, job)
                raise J.JobError(f"WordPress để trạng thái '{post.get('status')}', tài khoản có thể thiếu quyền đăng")
            job["status"] = "PUBLISHED"
            J.log(job, "publisher", "APPROVED → PUBLISHED", post.get("link") or "")
        J.save(d, job)
        return job


def upload_media(d, wp, job):
    done = job["publication"].setdefault("media", {})
    for m in job["media"]:
        src = m["src"]
        path = os.path.join(d, m.get("file") or src)
        if "//" in src or not os.path.isfile(path):
            continue
        with open(path, "rb") as f:
            data = f.read()
        sig = hashlib.sha256(data).hexdigest()
        if done.get(src, {}).get("sha256") == sig:
            continue
        stem, ext = os.path.splitext(os.path.basename(path))
        name = f"{re.sub(r'[^a-zA-Z0-9]+', '-', stem).strip('-').lower() or 'anh'}-{sig[:8]}{ext.lower()}"
        slug = os.path.splitext(name)[0]
        find = lambda: next(iter(wp.get("media", slug=slug)), None)
        r = find() or wp.write("media", data, find, {
            "Content-Type": mimetypes.guess_type(name)[0] or "image/webp",
            "Content-Disposition": f'attachment; filename="{name}"'})
        wp.write(f"media/{r['id']}", {"alt_text": m.get("alt", ""), "caption": m.get("caption", "")}, lambda: None)
        done[src] = {"id": r["id"], "url": r["source_url"], "sha256": sig}
        J.save(d, job)
    return {s: v["url"] for s, v in done.items()}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("job")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--publish", action="store_true")
    g.add_argument("--schedule", metavar="YYYY-MM-DDTHH:MM:SS", help="theo múi giờ của website")
    ap.add_argument("--inject-schema", action="store_true",
                    help="chèn JSON-LD vào thân bài (tài khoản cần quyền unfiltered_html; không dùng nếu plugin SEO đã sinh schema)")
    a = ap.parse_args()
    miss = [k for k in ("WP_URL", "WP_USER", "WP_APP_PASSWORD") if not os.environ.get(k)]
    if miss:
        print("Thiếu biến môi trường:", ", ".join(miss), file=sys.stderr)
        return 2
    action = "publish" if a.publish else "schedule" if a.schedule else "draft"
    try:
        wp = WP(os.environ["WP_URL"], os.environ["WP_USER"], os.environ["WP_APP_PASSWORD"])
        p = publish(a.job, wp, action, a.schedule, a.inject_schema)["publication"]
        print(f"{p['status']}  ID {p['post_id']}  {p['url']}")
        return 0
    except (J.JobError, WPError) as e:
        print(e, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
