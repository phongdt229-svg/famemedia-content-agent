"""Điều phối các bước viết bài. Kết quả từng bước lưu ngay vào job nên chạy tiếp được khi bị ngắt.

Chạy thử bằng dòng lệnh (cần GEMINI_API_KEY):  python -m app.pipeline input.json --model <tên model>
(dòng lệnh chỉ dùng Gemini; giao diện web chọn được cả ba nhà cung cấp).
"""
import asyncio
import datetime as dt
import json
import os
import re
import unicodedata

import app  # noqa: F401
import job as J
import validators
from keyword_density import tokenize

from .fetcher import FetchError, fetch, verify_claim
from .llm.base import LLMError, parse_json, strip_fence
from .sanitize import sanitize

PROMPTS = os.path.join(os.path.dirname(__file__), "prompts")
DEFAULT_TOKEN_LIMIT = 1_000_000
SECTION_THRESHOLD = 2500
MAX_FIXES = 2
MAX_URLS = 50
MAX_CLAIMS = 12
USER_SOURCE = "Người dùng cung cấp"
# Một số dịch vụ AI chặn phản hồi chép lại nhiều văn bản có sẵn (lỗi "recitation").
RECITATION_HINT = ("\n\nLƯU Ý: phản hồi trước bị chặn vì chép nguyên văn văn bản có sẵn. Diễn đạt bằng lời của "
                   "bạn. Nếu phải trích dẫn thì mỗi đoạn trích chỉ 6-12 chữ.")


def is_recitation(error):
    return "recitation" in str(error).lower()


class PipelineError(Exception):
    pass


def prompt(name):
    with open(os.path.join(PROMPTS, name + ".md"), encoding="utf-8") as f:
        return f.read().strip()


def slugify(text):
    text = unicodedata.normalize("NFD", text.lower().replace("đ", "d"))
    return re.sub(r"[^a-z0-9]+", "-", "".join(c for c in text if not unicodedata.combining(c))).strip("-")


# --- trạng thái riêng của tool (không thuộc job.json của core)
def load_state(d):
    try:
        with open(os.path.join(d, "pipeline.json"), encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {"done": [], "stage": None, "error": None}


def save_state(d, state):
    tmp = os.path.join(d, ".pipeline.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.replace(tmp, os.path.join(d, "pipeline.json"))


class Pipeline:
    def __init__(self, job_dir, llm, model, wp=None, fetch_kw=None):
        self.d, self.llm, self.model, self.wp = job_dir, llm, model, wp
        self.fetch_kw = fetch_kw or {}

    # --- tiện ích
    @property
    def job(self):
        return J.load(self.d)

    def set(self, field, value):
        J.set_field(self.d, field, value)

    def step(self, n, note, skip=False):
        J.step(self.d, n, note, skip, actor="tool")

    def move(self, to, reason):
        if self.job["status"] != to:
            J.move(self.d, to, "tool", reason)

    def warn(self, text):
        state = load_state(self.d)
        save_state(self.d, {**state, "warnings": [*state.get("warnings", []), text]})

    async def stage(self, name, fn):
        state = load_state(self.d)
        if name in state["done"]:
            return
        save_state(self.d, {**state, "stage": name, "error": None})
        await fn()
        state = load_state(self.d)
        state["done"].append(name)
        save_state(self.d, {**state, "stage": None})

    def site_hosts(self):
        return (validators.host(self.job["input"]["website"]),)

    # --- gọi AI
    async def generate(self, name, data, web_search=False):
        usage = self.job.get("usage") or {}
        used = usage.get("input_tokens", 0) + usage.get("output_tokens", 0)
        limit = usage.get("limit", DEFAULT_TOKEN_LIMIT)
        if used >= limit:
            raise PipelineError(f"Đã dùng {used} token, chạm giới hạn {limit}. Tăng giới hạn để chạy tiếp.")
        text = prompt(name) if isinstance(name, str) else "\n\n".join(prompt(n) for n in name)
        blocks = [f"### {k}\n{v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)}" for k, v in data.items()]
        message = text + "\n\n## DỮ LIỆU\n" + "\n\n".join(blocks)
        try:
            r = await self.llm.generate(prompt("system"), message, model=self.model, web_search=web_search)
        except LLMError as e:
            if not is_recitation(e):
                raise
            r = await self.llm.generate(prompt("system"), message + RECITATION_HINT, model=self.model,
                                        web_search=web_search)
        self.set("usage", {**usage, "limit": limit,
                           "input_tokens": usage.get("input_tokens", 0) + r.input_tokens,
                           "output_tokens": usage.get("output_tokens", 0) + r.output_tokens})
        return r

    async def ask_json(self, name, data, check, web_search=False):
        """check(obj) trả về giá trị đã kiểm tra hoặc ném lỗi; sai thì cho AI sửa một lần."""
        for attempt in (1, 2):
            r = await self.generate(name, data, web_search=web_search and attempt == 1)
            if r.truncated:
                raise PipelineError("Phản hồi của AI bị cắt giữa chừng, hãy chạy lại bước.")
            try:
                obj = parse_json(r.text)
                return check(obj), r
            except (ValueError, KeyError, TypeError, AttributeError, J.JobError) as e:
                if attempt == 2:
                    raise PipelineError(f"AI trả sai định dạng ở bước {name}: {e}")
                data = {**data, "PHẢN HỒI TRƯỚC (sai)": r.text, "LỖI CẦN SỬA": f"{type(e).__name__}: {e}"}

    async def ask_html(self, name, data):
        r = await self.generate(name, data)
        if r.truncated:
            return None
        html = sanitize(strip_fence(r.text))
        if not html:
            raise PipelineError("AI trả bài rỗng.")
        return html

    def context(self):
        inp = self.job["input"]
        keys = ("brand", "primary_keyword", "secondary_keywords", "language", "market", "audience", "objective",
                "content_type", "target_length", "brand_info", "author", "author_verified")
        return {k: inp.get(k) for k in keys if inp.get(k) not in (None, "", [])}

    def verified(self):
        keys = ("claim_id", "claim", "source", "quote")
        return [{k: c.get(k) for k in keys} for c in self.job["evidence"] if c.get("status") == "verified"]

    def relevant_urls(self):
        inp = self.job["input"]
        want = {t for kw in validators.keywords(inp) for t in tokenize(kw)}
        inv = sorted(self.job["url_inventory"], key=lambda u: -len(want & set(tokenize(u.get("title", "")))))
        return [{"url": u["url"], "title": u.get("title", "")} for u in inv[:MAX_URLS]]

    # --- giai đoạn 1: nghiên cứu và brief
    async def run_brief(self):
        status = self.job["status"]
        if status in ("NEW", "NEED_INPUT"):
            self.move("RESEARCHING", "bắt đầu nghiên cứu")
        elif status not in ("RESEARCHING", "BRIEF_READY"):
            raise PipelineError(f"Không lập brief được khi job đang {status}.")
        await self.stage("research", self._research)
        await self.stage("evidence", self._evidence)
        await self.stage("inventory", self._inventory)
        await self.stage("brief", self._brief)
        self.move("BRIEF_READY", "chờ người dùng duyệt brief")

    async def _research(self):
        def check(o):
            if not o["intent"]["primary"] or not isinstance(o["research"], dict):
                raise ValueError("thiếu intent.primary hoặc research")
            return o

        o, r = await self.ask_json("research", {"YÊU CẦU": self.context()}, check, web_search=True)
        self.set("research", {**o["research"], "sources": r.sources})
        self.set("intent", o["intent"])
        self.step(1, "Nhận yêu cầu từ giao diện")
        self.step(2, "AI nghiên cứu từ khóa bằng tìm kiếm web; không có số liệu volume")
        self.step(3, "AI đọc kết quả tìm kiếm; vị trí địa lý có thể không chính xác")
        self.step(4, f"Ý định chính: {o['intent']['primary']}")
        self.step(5, "Bản đầu không lập topical map", skip=True)

    async def _evidence(self):
        def check(o):
            return [{"claim": str(c["claim"]), "source": str(c["source"]), "quote": str(c["quote"]),
                     **({"max_age_days": int(c["max_age_days"])} if c.get("max_age_days") else {})}
                    for c in o["claims"]][:MAX_CLAIMS]

        job = self.job
        try:
            found, _ = await self.ask_json("evidence", {
                "YÊU CẦU": self.context(), "Ý ĐỊNH": job["intent"],
                "NGUỒN GỢI Ý": job["research"].get("sources", [])}, check, web_search=True)
        except LLMError as e:
            if not is_recitation(e):
                raise
            found = []
            self.warn("Không thu thập được dữ kiện từ web vì AI chặn trích dẫn (recitation). "
                      "Bài chỉ dùng Thông tin thương hiệu, hãy kiểm tra kỹ độ sâu và nguồn.")
        checked = await asyncio.gather(*(asyncio.to_thread(verify_claim, c, **self.fetch_kw) for c in found))
        today = dt.date.today().isoformat()
        own = [{"claim": line, "source": USER_SOURCE, "quote": line, "checked_at": today, "status": "verified"}
               for line in (l.strip(" -•\t") for l in str(job["input"].get("brand_info") or "").splitlines()) if line]
        claims = [{"claim_id": f"C{i}", **c} for i, c in enumerate(own + list(checked), 1)]
        self.set("evidence", claims)
        ok = sum(c["status"] == "verified" for c in claims)
        self.step(7, f"{ok}/{len(claims)} dữ kiện xác minh được (mã đối chiếu trích dẫn với trang nguồn)")

    async def _inventory(self):
        items = []
        if self.wp:
            def load():
                return [{"url": p["link"], "title": re.sub(r"<[^>]+>", "", p.get("title", {}).get("rendered", "")),
                         "status": None}
                        for kind in ("posts", "pages")
                        for p in self.wp.get_all(kind, status="publish", _fields="link,title")]
            items = await asyncio.to_thread(load)
        self.set("url_inventory", items)

    async def _brief(self):
        def check(o):
            if not o["h1"] or not o["outline"] or not all(s["text"] for s in o["outline"]):
                raise ValueError("thiếu h1 hoặc outline")
            return o

        job = self.job
        brief, _ = await self.ask_json("brief", {
            "YÊU CẦU": self.context(), "Ý ĐỊNH": job["intent"], "NGHIÊN CỨU": job["research"],
            "EVIDENCE": self.verified(), "DANH SÁCH URL": self.relevant_urls()}, check)
        known = {u["url"] for u in job["url_inventory"]}
        brief["internal_links"] = [l for l in brief.get("internal_links") or [] if l.get("url") in known]
        conflicts = [u for u in brief.pop("conflicts", None) or [] if u in known]
        slug = slugify(brief.pop("slug", "") or job["input"]["primary_keyword"])
        self.set("brief", brief)
        self.set("target_url", {"decision": "new", "url": self.url_for(slug), "conflicts": conflicts})
        self.step(6, f"Viết bài mới tại slug '{slug}'" + (f"; {len(conflicts)} URL trùng mục đích" if conflicts else ""))
        self.step(8, "AI lập brief, chờ người dùng duyệt")

    def url_for(self, slug):
        base = self.wp.base if self.wp else "https://" + self.job["input"]["website"]
        return f"{base}/{slug}/"

    # --- giai đoạn 2: viết, kiểm tra, chấm
    async def run_write(self, decided_by=""):
        job = self.job
        tgt = job["target_url"]
        if job["status"] == "BRIEF_READY":
            if tgt.get("conflicts") and not tgt.get("resolution"):
                if not decided_by.strip():
                    raise PipelineError("Có bài trùng mục đích tìm kiếm. Xác nhận vẫn viết mới và ghi tên người quyết định.")
                self.set("target_url", {**tgt, "resolution": "vẫn viết bài mới", "decided_by": decided_by.strip()})
            self.move("WRITING", "người dùng duyệt brief")
        elif job["status"] not in ("WRITING", "VALIDATING", "REVISE"):
            raise PipelineError(f"Không viết được khi job đang {job['status']}.")
        await self.stage("draft", self._draft)
        await self.stage("meta", self._meta)
        await self.stage("schema", self._schema)
        await self.stage("edit", self._edit)
        await self.stage("links", self._check_links)
        await self.stage("steps", self._record_steps)
        await self.stage("check", self._check_and_score)

    async def _draft(self):
        job = self.job
        brief = job["brief"]
        data = {"YÊU CẦU": self.context(), "BRIEF": brief, "EVIDENCE": self.verified()}
        html = None
        if int(job["input"].get("target_length") or brief.get("target_length") or 0) <= SECTION_THRESHOLD:
            html = await self.ask_html("write", data)
        if html is None:      # bài dài hoặc bị cắt: viết theo từng H2
            groups = []
            for s in brief["outline"]:
                if str(s.get("h", "H2")).upper() == "H2" or not groups:
                    groups.append([])
                groups[-1].append(s)
            parts = []
            for i, section in enumerate(groups):
                part = await self.ask_html(["section", "write"], {**data, "SECTION": section, "THỨ TỰ PHẦN": i + 1})
                if part is None:
                    raise PipelineError(f"Phần {i + 1} vẫn bị cắt, không lưu bản chưa hoàn chỉnh. Hãy giảm số từ.")
                parts.append(part)
            html = "\n".join(parts)
        J.set_draft(self.d, html)

    async def _meta(self, errors=None):
        def check(o):
            meta = {k: str(o[k]).strip() for k in ("h1", "title", "meta_description", "slug")}
            meta["slug"] = slugify(meta["slug"])
            if not all(meta.values()):
                raise ValueError("có trường rỗng")
            return meta

        data = {"YÊU CẦU": self.context(), "BRIEF": self.job["brief"], "BÀI": J.read_draft(self.d)}
        if errors:
            data["ERRORS"] = errors
        meta, _ = await self.ask_json("meta", data, check)
        self.set("seo_meta", meta)
        self.set("target_url", {**self.job["target_url"], "url": self.url_for(meta["slug"])})

    async def _schema(self, errors=None):
        def check(o):
            items = o["schema"]
            if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
                raise ValueError("schema phải là danh sách object")
            return items

        data = {"YÊU CẦU": self.context(), "METADATA": self.job["seo_meta"], "BÀI": J.read_draft(self.d)}
        if errors:
            data["ERRORS"] = errors
        items, _ = await self.ask_json("schema", data, check)
        self.set("schema", items)

    async def _edit(self):
        draft = J.read_draft(self.d)
        html = await self.ask_html("edit", {"BÀI": draft})
        claims = re.compile(r'data-claim="([^"]*)"')
        # Bản biên tập bị cắt hoặc làm mất nguồn thì giữ bản trước.
        if html and set(claims.findall(draft)) <= set(claims.findall(html)):
            J.set_draft(self.d, html, actor="editor")

    async def _check_links(self):
        """Mở những URL nội bộ mà bài thật sự liên kết tới rồi ghi status."""
        job = self.job
        site = job["input"]["website"]
        links = {validators.norm_url(h, site): h for h in re.findall(r'<a [^>]*href="([^"#][^"]*)"', J.read_draft(self.d))
                 if not h.startswith(("mailto:", "tel:"))}
        inv = [dict(u) for u in job["url_inventory"]]
        for u in inv:
            if validators.norm_url(u["url"], site) in links:
                try:
                    _, u["status"], _, _ = await asyncio.to_thread(
                        fetch, u["url"], allow_hosts=self.site_hosts())
                except FetchError:
                    u["status"] = None
                u["checked_at"] = dt.date.today().isoformat()
        self.set("url_inventory", inv)

    async def _record_steps(self):
        media = self.job["media"]
        self.step(9, "AI viết bài theo brief đã duyệt")
        self.step(10, "Mật độ đo bằng keyword_density.py trong bước kiểm tra")
        self.step(11, "Mã đối chiếu trích dẫn; người duyệt cần đọc danh sách nguồn để kiểm tra diễn giải")
        self.step(12, "Chấm E-E-A-T trong bước QC bằng lần gọi AI riêng")
        self.step(13, "AI tạo title, meta description, slug")
        self.step(14, "Yêu cầu đoạn trả lời đứng riêng được trong prompt viết bài")
        self.step(15, "Chỉ dùng URL trong danh mục; tool mở từng link được dùng")
        self.step(16, "AI biên tập bỏ câu sáo, câu lặp")
        if media:
            self.step(17, "Dùng ảnh người dùng tải lên; tool không tạo ảnh")
        else:
            self.step(17, "Bản đầu không tạo ảnh, người dùng chưa tải ảnh", skip=True)
        self.step(18, "AI sinh JSON-LD, validator kiểm tra")

    async def _fix(self):
        job = self.job
        errors = job["validation"]["errors"]
        groups = {e["group"] for e in errors}
        if groups - {"meta", "schema", "input", "media"}:
            positions = [{"keyword": i["keyword"], "positions": i["positions"]}
                         for i in job["keyword_report"].get("items", []) if not i["pass"]]
            html = await self.ask_html("fix", {
                "ERRORS": errors, "POSITIONS": positions, "EVIDENCE": self.verified(),
                "ALLOWED_URLS": self.relevant_urls(), "BÀI": J.read_draft(self.d)})
            if html:
                J.set_draft(self.d, html, actor="fixer")
                await self._check_links()
        if "meta" in groups or any(e["code"] == "URL_EXISTS" for e in errors):
            await self._meta(errors)
        if "schema" in groups:
            await self._schema(errors)

    async def _score(self):
        job = self.job
        inp = self.context()
        data = {"YÊU CẦU": inp, "Ý ĐỊNH": job["intent"], "METADATA": job["seo_meta"], "EVIDENCE": self.verified(),
                "KẾT QUẢ ĐO": job["keyword_report"], "CẢNH BÁO": job["validation"]["warnings"],
                "BÀI": J.read_draft(self.d)}

        def check(o):
            J.score(self.d, o)       # ném JobError nếu thiếu tiêu chí hoặc căn cứ

        await self.ask_json("score", data, check)

    async def _check_and_score(self):
        """Kiểm tra, tự sửa tối đa 2 vòng, chấm điểm, chuyển REVIEW_PENDING nếu đạt."""
        fixes = 0
        while True:
            self.move("VALIDATING", "kiểm tra")
            job = J.validate(self.d)
            if job["validation"]["pass"] or job["status"] == "HUMAN_REVIEW":
                break
            if fixes >= MAX_FIXES:
                self.move("HUMAN_REVIEW", f"đã sửa {MAX_FIXES} vòng vẫn lỗi")
                break
            fixes += 1
            self.move("REVISE", "tự sửa lỗi")
            await self._fix()
        await self._finish_scoring()

    async def _finish_scoring(self):
        await self._score()
        if "19" not in self.job["steps"]:
            self.step(19, "Lần gọi AI riêng chấm điểm, không kèm lịch sử viết")
        if self.job["status"] == "VALIDATING" and not J.gate_problems(self.d, self.job):
            self.move("REVIEW_PENDING", "đạt kiểm tra, chờ người duyệt")

    # --- người dùng sửa bài rồi kiểm tra lại
    async def revalidate(self):
        status = self.job["status"]
        if "steps" not in load_state(self.d)["done"]:
            raise PipelineError("Bài chưa viết xong, chạy tiếp bước viết trước.")
        if status == "PUBLISHED":
            raise PipelineError("Bài đã đăng công khai, bản đầu không hỗ trợ sửa bài cũ.")
        if status == "HUMAN_REVIEW":
            self.move("REVISE", "người dùng đã xem và sửa")
        await self._check_links()
        if self.job["status"] in ("REVISE", "WRITING"):
            self.move("VALIDATING", "kiểm tra lại")
        J.validate(self.d)
        await self._finish_scoring()
        state = load_state(self.d)
        if "check" not in state["done"]:
            state["done"].append("check")
        save_state(self.d, {**state, "stage": None, "error": None})


def main():
    import argparse

    from .llm.gemini import Gemini

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input")
    ap.add_argument("--model", required=True)
    ap.add_argument("--root", default="jobs")
    a = ap.parse_args()
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise SystemExit("Thiếu biến môi trường GEMINI_API_KEY")
    d, job, problems = J.init(J.read_json(a.input), a.root)
    if problems:
        raise SystemExit("; ".join(m for _, m in problems))

    async def run():
        llm = Gemini(key)
        p = Pipeline(d, llm, a.model)
        try:
            await p.run_brief()
            print(json.dumps(p.job["brief"], ensure_ascii=False, indent=2))
            who = input("Duyệt brief? Nhập tên người duyệt để viết bài (bỏ trống để dừng): ").strip()
            if who:
                await p.run_write(who)
                J.show(d, p.job)
        finally:
            await llm.close()

    try:
        asyncio.run(run())
    except (PipelineError, LLMError, J.JobError) as e:
        raise SystemExit(str(e))
    print(d)


if __name__ == "__main__":
    main()
