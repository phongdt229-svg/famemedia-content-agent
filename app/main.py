"""API nội bộ (mục 7 của đặc tả). Mật khẩu, cookie, nonce, API key chỉ giữ trong bộ nhớ."""
import asyncio
import base64
import binascii
import io
import json
import os
import re
import secrets
import zipfile

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel

import app as _core  # noqa: F401
import job as J
import validators
import wp_publish as P

from . import checklist, profiles, report
from .llm.anthropic import Claude
from .llm.base import LLMError
from .llm.gemini import Gemini
from .llm.openai import OpenAI
from .pipeline import Pipeline, PipelineError, load_state, save_state, slugify
from .sanitize import sanitize
from .wp_session import WPSession, normalize_url

PROVIDERS = {"gemini": (Gemini, "GEMINI_API_KEY"), "anthropic": (Claude, "ANTHROPIC_API_KEY"),
             "openai": (OpenAI, "OPENAI_API_KEY")}
STATIC = os.path.join(os.path.dirname(__file__), "static", "index.html")
JOB_ID = re.compile(r"fm-\d{8}-[0-9a-f]{6}")
MAX_IMAGE = validators.MAX_IMAGE_BYTES
ERRORS = (J.JobError, P.WPError, PipelineError, LLMError)


class Connect(BaseModel):
    url: str = ""
    user: str = ""
    password: str = ""
    login_path: str = "/wp-login.php"


class Models(BaseModel):
    provider: str
    key: str = ""


class Image(BaseModel):
    name: str
    data: str            # base64
    alt: str
    rights: str


class NewJob(BaseModel):
    primary_keyword: str
    brand: str
    audience: str
    objective: str
    content_type: str
    language: str = "vi-VN"
    market: str = "Việt Nam"
    secondary_keywords: list[str] = []
    target_length: int | None = None
    density_max: float = 3
    brand_info: str = ""
    author: str = ""
    author_verified: bool = False
    categories: list[int] = []
    image: Image | None = None


class Run(BaseModel):
    model: str
    token_limit: int | None = None
    decided_by: str = ""


class Draft(BaseModel):
    html: str
    h1: str
    title: str
    meta_description: str
    slug: str


class Approve(BaseModel):
    reviewer: str
    version_id: str


class Publish(BaseModel):
    mode: str
    version_id: str


class State:
    wp = llm = None
    secrets: list

    def __init__(self):
        self.secrets, self.tasks = [], {}

    def redact(self, text):
        for s in self.secrets:
            if s:
                text = text.replace(s, "***")
        return text


def create_app(root="jobs", port=8765, token=None, providers=None):
    token = token or secrets.token_urlsafe(32)
    providers = providers or PROVIDERS
    api = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    st = State()
    profile_path = os.path.join(root, "profiles.json")
    api.state.tool, api.state.token = st, token
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    @api.middleware("http")
    async def guard(request: Request, call_next):
        deny = lambda m: JSONResponse({"detail": m}, 403)
        if request.headers.get("host") not in hosts:
            return deny("Host không hợp lệ")
        origin = request.headers.get("origin")
        if origin and origin not in {"http://" + h for h in hosts}:
            return deny("Origin không hợp lệ")
        if request.url.path.startswith("/api") and not secrets.compare_digest(
                request.headers.get("x-tool-token", "").encode(), token.encode()):
            return deny("Thiếu hoặc sai token, hãy tải lại trang")
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @api.exception_handler(RequestValidationError)
    async def invalid(request, exc):   # mặc định FastAPI trả lại cả dữ liệu gửi lên, kể cả mật khẩu
        fields = ", ".join(str(e["loc"][-1]) for e in exc.errors())
        return JSONResponse({"detail": f"Dữ liệu thiếu hoặc sai: {fields}"}, 422)

    async def known_error(request, exc):
        return JSONResponse({"detail": st.redact(str(exc))}, 400)

    for e in ERRORS:
        api.add_exception_handler(e, known_error)

    def job_dir(job_id):
        d = os.path.join(root, job_id)
        if not JOB_ID.fullmatch(job_id) or not os.path.isfile(os.path.join(d, "job.json")):
            raise HTTPException(404, "Không tìm thấy job")
        return d

    def idle(job_id):
        d = job_dir(job_id)
        task = st.tasks.get(job_id)
        if task and not task.done():
            raise HTTPException(409, "Job đang chạy, chờ xong rồi thử lại")
        return d

    def build_checklist(d, job, state):
        draft = J.read_draft(d)
        problems = J.gate_problems(d, job) if draft else []
        return checklist.build(job, draft, problems, state.get("warnings", []))

    def build_report(d):
        job = J.load(d)
        return report.render(job, build_checklist(d, job, load_state(d)))

    def need_wp(job):
        if not st.wp:
            raise HTTPException(400, "Chưa kết nối WordPress")
        if validators.host(st.wp.base) != validators.host(job["input"]["website"]):
            raise HTTPException(400, f"Job thuộc website {job['input']['website']}, đang kết nối website khác")

    def start(job_id, d, run):
        """Chạy nền; lỗi ghi vào pipeline.json để giao diện đọc."""
        save_state(d, {**load_state(d), "error": None})

        async def wrapper():
            try:
                await run()
            except Exception as e:  # noqa: BLE001 - mọi lỗi phải hiện lên giao diện
                msg = str(e) if isinstance(e, ERRORS) else f"Lỗi không mong đợi: {type(e).__name__}: {e}"
                save_state(d, {**load_state(d), "error": st.redact(msg)})

        st.tasks[job_id] = asyncio.create_task(wrapper())
        return {"started": True}

    def pipeline(d, body):
        if not st.llm:
            raise HTTPException(400, "Chưa nhập API key AI")
        job = J.load(d)
        need_wp(job)
        if body.token_limit:
            J.set_field(d, "usage", {**job["usage"], "limit": body.token_limit})
        return Pipeline(d, st.llm, body.model, wp=st.wp)

    @api.get("/")
    async def index():
        with open(STATIC, encoding="utf-8") as f:
            page = f.read()
        return HTMLResponse(page.replace("__TOKEN__", token), headers={
            "Content-Security-Policy": "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                                       "img-src 'self' data: https: http:; frame-ancestors 'none'",
            "Referrer-Policy": "no-referrer"})

    @api.get("/api/config")
    async def config():
        env = os.environ.get
        return {"wp_url": env("WP_URL", ""), "wp_user": env("WP_USER", ""), "has_wp_password": bool(env("WP_PASSWORD")),
                "providers": [{"id": k, "has_key": bool(env(v[1]))} for k, v in providers.items()]}

    @api.get("/api/profiles")
    async def list_profiles():
        return profiles.load(profile_path)

    @api.delete("/api/profiles")
    async def delete_profile(brand: str):
        profiles.delete(profile_path, brand)
        return {"ok": True}

    @api.post("/api/wp/connect")
    async def connect(body: Connect):
        password = body.password
        env_url = os.environ.get("WP_URL")
        # Chỉ dùng mật khẩu trong .env cho đúng website và tài khoản ghi trong .env.
        if not password and env_url and normalize_url(body.url) == normalize_url(env_url) \
                and body.user == os.environ.get("WP_USER"):
            password = os.environ.get("WP_PASSWORD", "")
        if not body.user or not password:
            raise HTTPException(400, "Nhập tên đăng nhập và mật khẩu")
        st.secrets.append(password)
        wp = WPSession(body.url, body.user, password, body.login_path)

        def login():
            me = wp.connect()
            cats = [{"id": c["id"], "name": c["name"]} for c in wp.get_all("categories")]
            return {**me, "site": wp.base, "categories": cats}

        st.wp = None
        info = await asyncio.to_thread(login)
        st.wp = wp
        return info

    @api.post("/api/llm/models")
    async def models(body: Models):
        if body.provider not in providers:
            raise HTTPException(400, "Nhà cung cấp chưa được hỗ trợ")
        cls, env = providers[body.provider]
        key = body.key.strip() or os.environ.get(env, "")
        if not key:
            raise HTTPException(400, "Nhập API key")
        st.secrets.append(key)
        llm = cls(key)
        names = await llm.models()
        st.llm = llm
        return {"models": names}

    @api.post("/api/jobs")
    async def create(body: NewJob):
        if not st.wp:
            raise HTTPException(400, "Kết nối WordPress trước khi tạo bài")
        inp = body.model_dump(exclude={"image"}, exclude_none=True)
        inp["secondary_keywords"] = [k.strip() for k in inp["secondary_keywords"] if k.strip()]
        inp.update(website=validators.host(st.wp.base), mode="new", wp_type="posts",
                   author_verified=bool(body.author.strip()) and body.author_verified)
        problems = validators.check_input(inp)
        if problems:
            raise HTTPException(400, "; ".join(m for _, m in problems))
        image = data = None
        if body.image:
            image = body.image
            stem, ext = os.path.splitext(image.name)
            ext = ext.lower()
            try:
                data = base64.b64decode(image.data, validate=True)
            except binascii.Error:
                raise HTTPException(400, "Ảnh không đọc được")
            if ext not in (".webp", ".jpg", ".jpeg", ".png") or not data:
                raise HTTPException(400, "Ảnh phải là webp, jpg hoặc png")
            if len(data) >= MAX_IMAGE:
                raise HTTPException(400, "Ảnh phải dưới 1 MB")
            if not image.alt.strip() or not image.rights.strip():
                raise HTTPException(400, "Ảnh cần mô tả (alt) và quyền sử dụng")
        os.makedirs(root, exist_ok=True)
        d, job, _ = J.init(inp, root)
        if image:
            name = (slugify(stem) or "anh") + ext
            with open(os.path.join(d, name), "wb") as f:
                f.write(data)
            J.set_field(d, "media", [{"src": name, "file": name, "alt": image.alt.strip(),
                                      "rights": image.rights.strip(), "featured": True}])
        profiles.save(profile_path, {**inp, "wp_url": st.wp.base, "wp_user": st.wp.user})
        return {"job_id": job["job_id"]}

    @api.get("/api/jobs")
    async def jobs():
        out = []
        for name in sorted(os.listdir(root) if os.path.isdir(root) else [], reverse=True):
            if JOB_ID.fullmatch(name) and os.path.isfile(os.path.join(root, name, "job.json")):
                j = J.load(os.path.join(root, name))
                out.append({"job_id": name, "status": j["status"], "keyword": j["input"].get("primary_keyword"),
                            "website": j["input"].get("website")})
        return out

    @api.get("/api/jobs/{job_id}")
    async def detail(job_id: str):
        d = job_dir(job_id)
        job, state = J.load(d), load_state(d)
        task = st.tasks.get(job_id)
        running = bool(task and not task.done())
        draft_block, publish_block = [], []
        if not running:
            gate = J.gate_problems(d, job)
            if job["status"] not in ("REVIEW_PENDING", "APPROVED"):
                why = [f"trạng thái {job['status']}"]
                draft_block, publish_block = gate + why, gate + why
            else:
                draft_block, publish_block = gate, list(gate)
            if not st.wp or validators.host(st.wp.base) != validators.host(job["input"]["website"]):
                draft_block.append(f"chưa kết nối website {job['input']['website']}")
                publish_block.append(f"chưa kết nối website {job['input']['website']}")
        return {"job": job, "draft": J.read_draft(d), "running": running, "stage": state["stage"],
                "done": state["done"], "error": state["error"], "warnings": state.get("warnings", []),
                "checklist": build_checklist(d, job, state),
                "draft_block": draft_block, "publish_block": publish_block}

    @api.post("/api/jobs/{job_id}/brief")
    async def brief(job_id: str, body: Run):
        d = idle(job_id)
        p = pipeline(d, body)
        return start(job_id, d, p.run_brief)

    @api.post("/api/jobs/{job_id}/write")
    async def write(job_id: str, body: Run):
        d = idle(job_id)
        p = pipeline(d, body)
        return start(job_id, d, lambda: p.run_write(body.decided_by))

    @api.post("/api/jobs/{job_id}/validate")
    async def validate(job_id: str, body: Run):
        d = idle(job_id)
        p = pipeline(d, body)
        return start(job_id, d, p.revalidate)

    @api.put("/api/jobs/{job_id}/draft")
    async def save_draft(job_id: str, body: Draft):
        d = idle(job_id)
        job = J.load(d)
        if job["status"] == "PUBLISHED":
            raise HTTPException(409, "Bài đã đăng công khai, bản đầu không hỗ trợ sửa bài cũ")
        html = sanitize(body.html)
        if not html:
            raise HTTPException(400, "Bài rỗng")
        J.set_draft(d, html, actor="user")
        meta = {"h1": body.h1.strip(), "title": body.title.strip(),
                "meta_description": body.meta_description.strip(), "slug": slugify(body.slug)}
        J.set_field(d, "seo_meta", meta, actor="user")
        target = job["target_url"]
        if meta["slug"] and target:
            base = target["url"].rstrip("/").rsplit("/", 1)[0]
            J.set_field(d, "target_url", {**target, "url": f"{base}/{meta['slug']}/"}, actor="user")
        return {"version_id": J.load(d)["version_id"]}

    @api.post("/api/jobs/{job_id}/approve")
    async def approve(job_id: str, body: Approve):
        return {"status": J.approve(idle(job_id), body.reviewer, body.version_id)["status"]}

    @api.post("/api/jobs/{job_id}/publish")
    async def publish(job_id: str, body: Publish):
        d = idle(job_id)
        if body.mode not in ("draft", "publish"):
            raise HTTPException(400, "mode phải là draft hoặc publish")
        job = J.load(d)
        need_wp(job)
        if body.version_id != job["version_id"]:
            raise HTTPException(409, "Bài đã đổi phiên bản, tải lại trang và xem lại")
        wp = st.wp

        def send():
            pub = P.publish(d, wp, body.mode)["publication"]
            warning = None
            cats = job["input"].get("categories")
            if cats:
                try:
                    wp.write(f"posts/{pub['post_id']}", {"categories": cats}, lambda: None)
                except P.WPError as e:
                    warning = f"Đã đăng nhưng chưa gán được chuyên mục: {e}"
            return {**pub, "warning": warning}

        return await asyncio.to_thread(send)

    @api.get("/api/jobs/{job_id}/report")
    async def job_report(job_id: str):
        return HTMLResponse(build_report(job_dir(job_id)), headers={
            "Content-Disposition": f'attachment; filename="ho-so-{job_id}.html"'})

    @api.get("/api/jobs/{job_id}/export")
    async def export(job_id: str):
        d = idle(job_id)
        out = J.export(d)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for name in os.listdir(out):
                z.write(os.path.join(out, name), name)
            z.writestr("ho-so-bai.html", build_report(d))
        return Response(buf.getvalue(), media_type="application/zip")

    return api
