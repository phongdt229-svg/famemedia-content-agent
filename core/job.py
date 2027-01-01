#!/usr/bin/env python3
"""Điều phối job nội dung (SOP mục 2, 10, 11, 13). Mỗi job là một thư mục: job.json + draft.html.

  job.py init input.json [--root jobs]         tạo job, báo trường còn thiếu
  job.py show JOB                              trạng thái và việc tiếp theo
  job.py step JOB N --note "..." [--skip]      ghi nhận bước 1-19 đã xong (hoặc bỏ qua có lý do)
  job.py set JOB FIELD file.json               ghi dữ liệu một trường
  job.py draft JOB file.html                   lưu bản thảo, tăng version, lưu diff
  job.py validate JOB [--only density]         chạy bộ kiểm tra xác định
  job.py score JOB score.json                  ghi điểm QC (bước 19)
  job.py move JOB STATUS --actor A --reason R  chuyển trạng thái
  job.py approve JOB --reviewer "Tên" --version vN
  job.py export JOB                            xuất bộ bàn giao: xem trước, HTML sạch, metadata, schema, QC
  job.py published JOB --url URL --actor A     ghi nhận bài đã được người đăng thủ công
"""
import argparse
import base64
import contextlib
import datetime as dt
import difflib
import hashlib
import html as H
import json
import os
import re
import secrets
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import validators  # noqa: E402
from keyword_density import print_report  # noqa: E402

STEPS = ["Tiếp nhận yêu cầu", "Keyword Research", "SERP Analysis", "Search Intent", "Topical Map",
         "Keyword Mapping", "Research", "Content Brief", "Content Writing", "Keyword Density Control",
         "Fact Checking", "E-E-A-T Review", "Onpage SEO", "GEO Optimization", "Internal Linking",
         "Humanize", "Image Generation", "Schema Generation", "Quality Control", "Publishing", "Monitoring"]
NO_SKIP = {1, 4, 6, 7, 8, 9, 10, 11, 19}
CRITERIA = {"search_intent": 15, "accuracy": 15, "depth": 15, "eeat": 15, "onpage": 10, "geo": 10,
            "density": 5, "style": 5, "internal_link": 5, "conversion": 5}
FLOW = {
    "NEW": {"RESEARCHING", "NEED_INPUT"},
    "NEED_INPUT": {"NEW", "RESEARCHING"},
    "RESEARCHING": {"BRIEF_READY", "NEED_INPUT", "HUMAN_REVIEW"},
    "BRIEF_READY": {"WRITING", "RESEARCHING", "NEED_INPUT"},
    "WRITING": {"VALIDATING", "NEED_INPUT"},
    "VALIDATING": {"REVIEW_PENDING", "REVISE", "REWORK", "HUMAN_REVIEW"},
    "REVISE": {"VALIDATING", "WRITING", "RESEARCHING", "HUMAN_REVIEW"},
    "REWORK": {"RESEARCHING", "WRITING", "HUMAN_REVIEW"},
    "HUMAN_REVIEW": {"RESEARCHING", "WRITING", "REVISE", "REJECTED"},
    "REVIEW_PENDING": {"APPROVED", "REVISE", "REWORK", "REJECTED"},
    "APPROVED": {"PUBLISHED", "REVISE", "REVIEW_PENDING"},
    "PUBLISHED": {"MONITORING"},
    "MONITORING": {"RESEARCHING", "REVISE"},
    "FAILED": {"NEW", "RESEARCHING", "WRITING", "VALIDATING", "APPROVED"},
    "REJECTED": set(),
}
SETTABLE = {"input", "research", "intent", "topical_map", "target_url", "url_inventory", "evidence",
            "brief", "seo_meta", "media", "schema", "usage", "monitoring"}
# Các trường quyết định nội dung sẽ đăng. Đổi bất kỳ trường nào là mất kết quả QC và phê duyệt cũ.
CONTENT = ["input", "intent", "target_url", "url_inventory", "evidence", "seo_meta", "media", "schema"]
MAX_ROUNDS = 2
PASS_SCORE = 75  # điểm QC tối thiểu để lưu nháp, duyệt và đăng


class JobError(Exception):
    pass


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def load(d):
    try:
        with open(os.path.join(d, "job.json"), encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        raise JobError(f"không tìm thấy job tại {d}")


def save(d, job):
    tmp = os.path.join(d, f".job.{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(job, f, ensure_ascii=False, indent=2)
    os.replace(tmp, os.path.join(d, "job.json"))


@contextlib.contextmanager
def lock(d):
    path = os.path.join(d, ".lock")
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        raise JobError(f"JOB_LOCKED: job đang được xử lý. Nếu chắc chắn không còn tiến trình nào, xóa {path}")
    except FileNotFoundError:
        raise JobError(f"không tìm thấy job tại {d}")
    try:
        os.close(fd)
        yield
    finally:
        os.unlink(path)


def read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        raise JobError(f"không đọc được {path}: {e}")


def read_draft(d):
    p = os.path.join(d, "draft.html")
    if not os.path.isfile(p):
        return ""
    with open(p, encoding="utf-8") as f:
        return f.read()


def content_hash(d, job):
    h = hashlib.sha256(json.dumps({k: job.get(k) for k in CONTENT}, ensure_ascii=False, sort_keys=True).encode())
    h.update(read_draft(d).encode())
    for m in job.get("media") or []:
        p = os.path.join(d, m.get("file") or m.get("src") or "")
        if os.path.isfile(p):
            with open(p, "rb") as f:
                h.update(hashlib.sha256(f.read()).digest())
    return h.hexdigest()


def log(job, actor, event, reason="", **extra):
    job["history"].append({"at": now(), "actor": actor, "version_id": job["version_id"],
                           "event": event, "reason": reason, **extra})


def bump(d, job, actor, why):
    n = int(job["version_id"][1:]) + 1
    job["version_id"] = f"v{n}"
    vd = os.path.join(d, "versions", job["version_id"])
    os.makedirs(vd, exist_ok=True)
    with open(os.path.join(vd, "draft.html"), "w", encoding="utf-8") as f:
        f.write(read_draft(d))
    with open(os.path.join(vd, "content.json"), "w", encoding="utf-8") as f:
        json.dump({k: job.get(k) for k in CONTENT + ["brief"]}, f, ensure_ascii=False, indent=2)
    log(job, actor, "version", why)
    if job["status"] in ("REVIEW_PENDING", "APPROVED"):
        old, job["status"] = job["status"], "REVISE"
        job["review"] = {}
        log(job, "system", f"{old} → REVISE", "nội dung đã đổi, phê duyệt cũ hết hiệu lực")


def init(inp, root="jobs"):
    jid = f"fm-{dt.date.today():%Y%m%d}-{secrets.token_hex(3)}"
    d = os.path.join(root, jid)
    os.makedirs(d)
    job = {"job_id": jid, "version_id": "v0", "status": "NEW", "input": inp, "steps": {}, "research": {},
           "intent": {}, "topical_map": {}, "target_url": {}, "url_inventory": [], "brief": {}, "evidence": [],
           "seo_meta": {}, "media": [], "schema": [], "keyword_report": {}, "validation": {},
           "quality_score": {}, "review": {}, "publication": {"mode": "draft", "status": None},
           "monitoring": [], "usage": {}, "revision_rounds": {}, "history": []}
    log(job, "orchestrator", "NEW", "tạo job")
    problems = validators.check_input(inp)
    if problems:
        job["status"] = "NEED_INPUT"
        log(job, "orchestrator", "NEW → NEED_INPUT", "; ".join(m for _, m in problems))
    save(d, job)
    return d, job, problems


def set_field(d, field, value, actor="agent"):
    if field not in SETTABLE:
        raise JobError(f"không ghi trực tiếp '{field}'. Các trường ghi được: {', '.join(sorted(SETTABLE))}")
    with lock(d):
        job = load(d)
        want = type(job.get(field))
        if field == "schema" and isinstance(value, dict):
            value = [value]
        if not isinstance(value, want):
            raise JobError(f"'{field}' phải là {'danh sách' if want is list else 'object'}")
        changed = job.get(field) != value
        job[field] = value
        if changed and (field in CONTENT or field == "brief"):
            bump(d, job, actor, f"cập nhật {field}")
        save(d, job)
        return job


def set_draft(d, html, actor="writer"):
    with lock(d):
        job = load(d)
        old = read_draft(d)
        if old == html:
            return job
        with open(os.path.join(d, "draft.html"), "w", encoding="utf-8") as f:
            f.write(html)
        bump(d, job, actor, "bản thảo mới")
        diff = difflib.unified_diff(old.splitlines(), html.splitlines(), "trước", "sau", lineterm="")
        with open(os.path.join(d, "versions", job["version_id"], "draft.diff"), "w", encoding="utf-8") as f:
            f.write("\n".join(diff))
        save(d, job)
        return job


def step(d, n, note, skip=False, actor="agent"):
    if not 1 <= n <= 19:
        raise JobError("chỉ ghi bước 1-19; bước 20 do wp_publish.py hoặc lệnh published, bước 21 ghi vào monitoring")
    if not (note or "").strip():
        raise JobError("cần --note mô tả kết quả hoặc lý do bỏ qua")
    if skip and n in NO_SKIP:
        raise JobError(f"bước {n} ({STEPS[n-1]}) là bắt buộc, không được bỏ qua")
    with lock(d):
        job = load(d)
        missing = [i for i in range(1, n) if str(i) not in job["steps"]]
        if n >= 8 and missing:
            raise JobError(f"chưa xong các bước trước: {missing}")
        job["steps"][str(n)] = {"name": STEPS[n-1], "status": "skipped" if skip else "done",
                                "note": note, "version_id": job["version_id"], "at": now()}
        log(job, actor, f"bước {n} {'bỏ qua' if skip else 'xong'}", note)
        save(d, job)
        return job


def validate(d, only=None):
    with lock(d):
        job = load(d)
        h = content_hash(d, job)
        report, errors, warns = validators.run(job, read_draft(d), d)
        if only:
            errors = [e for e in errors if e["group"] == only]
            warns = [w for w in warns if w["group"] == only]
        rounds = job["revision_rounds"]
        # Lần lỗi đầu là phát hiện; mỗi lần lỗi lại sau khi nội dung đã đổi là một vòng sửa không đạt.
        groups = {e["group"] for e in errors}
        for g in ([only] if only else validators.GROUPS):
            r = rounds.get(g)
            if g in groups:
                if r is None:
                    rounds[g] = {"failed_fixes": 0, "hash": h}
                elif r["hash"] != h:
                    rounds[g] = {"failed_fixes": r["failed_fixes"] + 1, "hash": h}
            else:
                rounds.pop(g, None)
        stuck = sorted(g for g in groups if rounds[g]["failed_fixes"] >= MAX_ROUNDS)
        job["keyword_report"] = report or {}
        job["validation"] = {"at": now(), "version_id": job["version_id"], "content_hash": h, "scope": only or "all",
                             "pass": not errors, "errors": errors, "warnings": warns, "needs_human": stuck}
        log(job, "validator", "validate " + (only or "all"), f"{len(errors)} lỗi, {len(warns)} cảnh báo")
        if stuck and "HUMAN_REVIEW" in FLOW[job["status"]]:
            old, job["status"] = job["status"], "HUMAN_REVIEW"
            log(job, "system", f"{old} → HUMAN_REVIEW", f"đã sửa {MAX_ROUNDS} vòng vẫn lỗi: {', '.join(stuck)}")
        save(d, job)
        return job


def score(d, data, actor="reviewer-agent"):
    comp, items = data.get("items") or {}, {}
    if set(comp) != set(CRITERIA):
        raise JobError(f"cần đủ tiêu chí: {', '.join(CRITERIA)}")
    for k, cap in CRITERIA.items():
        v = comp[k]
        p = v.get("points")
        if isinstance(p, bool) or not isinstance(p, (int, float)) or not 0 <= p <= cap:
            raise JobError(f"{k}: điểm phải từ 0 đến {cap}")
        if not str(v.get("evidence") or "").strip():
            raise JobError(f"{k}: cần evidence nêu căn cứ hoặc lý do trừ điểm")
        items[k] = {"points": p, "max": cap, "evidence": v["evidence"]}
    with lock(d):
        job = load(d)
        total = sum(i["points"] for i in items.values())
        excl = list(data.get("exclusions") or [])
        job["quality_score"] = {"at": now(), "version_id": job["version_id"], "content_hash": content_hash(d, job),
                                "items": items, "total": total, "exclusions": excl,
                                "verdict": "REWORK" if total < PASS_SCORE else "REVISE" if excl else "PASS"}
        log(job, actor, "score", f"{total}/100, {len(excl)} lỗi loại trừ")
        save(d, job)
        return job


def gate_problems(d, job):
    """Điều kiện để vào REVIEW_PENDING, APPROVED và để đăng."""
    h, out = content_hash(d, job), []
    v, q = job["validation"], job["quality_score"]
    if not v or v.get("scope") != "all" or v.get("content_hash") != h:
        out.append("chưa chạy 'validate' đầy đủ trên đúng phiên bản hiện tại")
    elif not v["pass"]:
        out += [f"{e['code']}: {e['message']}" for e in v["errors"]]
    if not q or q.get("content_hash") != h:
        out.append("chưa chấm điểm QC trên đúng phiên bản hiện tại")
    else:
        if q["total"] < PASS_SCORE:
            out.append(f"điểm {q['total']}/100, cần từ {PASS_SCORE}")
        out += [f"lỗi loại trừ: {x}" for x in q["exclusions"]]
    miss = [i for i in range(1, 20) if str(i) not in job["steps"]]
    if miss:
        out.append(f"chưa ghi nhận các bước: {miss}")
    return out


def approval_problems(d, job):
    r, out = job["review"], gate_problems(d, job)
    if job["status"] not in ("APPROVED",) or r.get("decision") != "approved":
        out.append("bài chưa được người có thẩm quyền phê duyệt")
    elif r.get("version_id") != job["version_id"] or r.get("content_hash") != content_hash(d, job):
        out.append("phê duyệt thuộc phiên bản khác với nội dung hiện tại")
    return out


def move(d, to, actor, reason):
    with lock(d):
        job = load(d)
        cur = job["status"]
        if to == "APPROVED":
            raise JobError("dùng lệnh approve để phê duyệt")
        if to == "PUBLISHED":
            raise JobError("dùng wp_publish.py --publish, hoặc lệnh published nếu đăng thủ công")
        if to != "FAILED" and to not in FLOW.get(cur, set()):
            raise JobError(f"không chuyển được {cur} → {to}. Cho phép: {', '.join(sorted(FLOW[cur])) or 'không có'}")
        bad = []
        if cur in ("NEW", "NEED_INPUT") and to == "RESEARCHING":
            bad = [m for _, m in validators.check_input(job["input"])]
        elif to == "WRITING" and not (job["brief"] and "8" in job["steps"]):
            bad = ["chưa có Content Brief (bước 8)"]
        elif to == "VALIDATING" and not read_draft(d).strip():
            bad = ["chưa có bản thảo"]
        elif to == "REVIEW_PENDING":
            bad = gate_problems(d, job)
        if bad:
            raise JobError(f"CHẶN {cur} → {to}:\n  - " + "\n  - ".join(bad))
        if cur == "HUMAN_REVIEW":
            job["revision_rounds"] = {}
        job["status"] = to
        log(job, actor, f"{cur} → {to}", reason)
        save(d, job)
        return job


def approve(d, reviewer, version):
    with lock(d):
        job = load(d)
        if not reviewer.strip():
            raise JobError("cần tên người duyệt")
        if job["status"] != "REVIEW_PENDING":
            raise JobError(f"chỉ duyệt khi REVIEW_PENDING, hiện là {job['status']}")
        if version != job["version_id"]:
            raise JobError(f"WRONG_VERSION: duyệt {version} nhưng bản hiện tại là {job['version_id']}")
        bad = gate_problems(d, job)
        if bad:
            raise JobError("CHẶN phê duyệt:\n  - " + "\n  - ".join(bad))
        job["review"] = {"reviewer": reviewer, "decision": "approved", "approved_at": now(),
                         "version_id": version, "content_hash": content_hash(d, job)}
        job["status"] = "APPROVED"
        log(job, reviewer, "REVIEW_PENDING → APPROVED", "người duyệt phê duyệt")
        save(d, job)
        return job


def published(d, url, actor):
    with lock(d):
        job = load(d)
        bad = approval_problems(d, job)
        if validators.host(url) != validators.host(job["input"]["website"]):
            bad.append("URL không thuộc website của job")
        if bad:
            raise JobError("CHẶN ghi nhận xuất bản:\n  - " + "\n  - ".join(bad))
        job["publication"].update({"mode": "manual", "status": "publish", "url": url,
                                   "version_id": job["version_id"], "at": now()})
        job["status"] = "PUBLISHED"
        log(job, actor, "APPROVED → PUBLISHED", url)
        save(d, job)
        return job


def clean_html(html):
    """HTML để đăng: bỏ H1 (theme tự in tiêu đề) và mã nguồn nội bộ."""
    html = re.sub(r"<h1\b[^>]*>.*?</h1>", "", html, flags=re.S | re.I)
    return re.sub(r"\sdata-claim=(\"[^\"]*\"|'[^']*'|[^\s>]+)", "", html)


def export(d):
    job, out = load(d), os.path.join(d, "export")
    os.makedirs(out, exist_ok=True)
    body, meta = clean_html(read_draft(d)), job["seo_meta"]
    view = body
    for m in job["media"]:
        p = os.path.join(d, m.get("file") or m["src"])
        if os.path.isfile(p):
            with open(p, "rb") as f:
                data = base64.b64encode(f.read()).decode()
            ext = os.path.splitext(p)[1].lstrip(".").lower().replace("jpg", "jpeg").replace("svg", "svg+xml")
            view = re.sub(r"src=([\"'])" + re.escape(m["src"]) + r"\1", lambda _: f'src="data:image/{ext};base64,{data}"', view)
    e = lambda k: H.escape(str(meta.get(k, "")))
    page = f"""<!DOCTYPE html><html lang="{H.escape(job['input'].get('language') or 'vi')}"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{e('title')}</title>
<style>body{{max-width:720px;margin:0 auto;padding:24px 16px;font:18px/1.7 system-ui,sans-serif;color:#1c1c1c;background:#fff}}
h1,h2,h3{{line-height:1.3}}img{{max-width:100%;height:auto}}table{{border-collapse:collapse;display:block;overflow-x:auto}}
td,th{{border:1px solid #bbb;padding:8px;text-align:left}}figure{{margin:24px 0}}figcaption{{font-size:15px;color:#555}}
.info{{font-size:15px;border:1px solid #bbb;padding:12px 16px;margin-bottom:32px}}</style>
<div class="info">Bản xem trước {job['version_id']}, trạng thái {job['status']}<br>Title: {e('title')}<br>
Meta: {e('meta_description')}<br>Slug: {e('slug')}</div>
<h1>{e('h1') or e('title')}</h1>{view}</html>"""
    files = {"xem-truoc.html": page, "noi-dung-wordpress.html": body}
    for name, data in {"metadata.json": meta, "schema.json": job["schema"],
                       "bao-cao-qc.json": {k: job[k] for k in ("job_id", "version_id", "status", "keyword_report",
                                                               "validation", "quality_score", "evidence", "review")}}.items():
        files[name] = json.dumps(data, ensure_ascii=False, indent=2)
    for name, data in files.items():
        with open(os.path.join(out, name), "w", encoding="utf-8") as f:
            f.write(data)
    return out


def show(d, job):
    print(f"{job['job_id']}  {job['version_id']}  {job['status']}  ({d})")
    done = job["steps"]
    for i, name in enumerate(STEPS[:19], 1):
        s = done.get(str(i))
        mark = "[x]" if s and s["status"] == "done" else "[-]" if s else "[ ]"
        print(f"  {mark} {i:02d} {name}" + (f": {s['note']}" if s else ""))
    if job["validation"]:
        print_validation(job)
    if job["quality_score"]:
        print(f"Điểm QC: {job['quality_score']['total']}/100 → {job['quality_score']['verdict']}")
    if job["status"] in ("VALIDATING", "REVISE"):
        for g in gate_problems(d, job):
            print("  còn thiếu:", g)
    print("Chuyển tiếp được tới:", ", ".join(sorted(FLOW[job["status"]])) or "không có")


def print_validation(job):
    v = job["validation"]
    print(f"Kiểm tra ({v['scope']}, {v['version_id']}): {'PASS' if v['pass'] else 'FAIL'}")
    for e in v["errors"]:
        print(f"  LỖI [{e['group']}] {e['code']}: {e['message']}")
    for w in v["warnings"]:
        print(f"  CẢNH BÁO [{w['group']}] {w['code']}: {w['message']}")
    if v["needs_human"]:
        print(f"  Đã hết {MAX_ROUNDS} vòng tự sửa cho: {', '.join(v['needs_human'])} → HUMAN_REVIEW")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("init"); p.add_argument("input"); p.add_argument("--root", default="jobs")
    p = sp.add_parser("show"); p.add_argument("job")
    p = sp.add_parser("step"); p.add_argument("job"); p.add_argument("n", type=int)
    p.add_argument("--note", required=True); p.add_argument("--skip", action="store_true")
    p = sp.add_parser("set"); p.add_argument("job"); p.add_argument("field"); p.add_argument("file")
    p = sp.add_parser("draft"); p.add_argument("job"); p.add_argument("file")
    p = sp.add_parser("validate"); p.add_argument("job"); p.add_argument("--only", choices=validators.GROUPS)
    p = sp.add_parser("score"); p.add_argument("job"); p.add_argument("file")
    p = sp.add_parser("move"); p.add_argument("job"); p.add_argument("status")
    p.add_argument("--actor", required=True); p.add_argument("--reason", required=True)
    p = sp.add_parser("approve"); p.add_argument("job"); p.add_argument("--reviewer", required=True)
    p.add_argument("--version", required=True)
    p = sp.add_parser("export"); p.add_argument("job")
    p = sp.add_parser("published"); p.add_argument("job"); p.add_argument("--url", required=True)
    p.add_argument("--actor", required=True)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "init":
            d, job, problems = init(read_json(a.input), a.root)
            print(f"{d}  {job['status']}")
            for _, m in problems:
                print("  -", m)
            return 1 if problems else 0
        if a.cmd == "show":
            show(a.job, load(a.job))
        elif a.cmd == "step":
            step(a.job, a.n, a.note, a.skip); print("đã ghi bước", a.n)
        elif a.cmd == "set":
            print(a.field, "→", set_field(a.job, a.field, read_json(a.file))["version_id"])
        elif a.cmd == "draft":
            with open(a.file, encoding="utf-8") as f:
                print("bản thảo →", set_draft(a.job, f.read())["version_id"])
        elif a.cmd == "validate":
            job = validate(a.job, a.only)
            if job["keyword_report"]:
                print_report(job["keyword_report"] | {"warnings": []})
            print_validation(job)
            return 0 if job["validation"]["pass"] else 1
        elif a.cmd == "score":
            q = score(a.job, read_json(a.file))["quality_score"]
            print(f"{q['total']}/100 → {q['verdict']}")
        elif a.cmd == "move":
            print(move(a.job, a.status, a.actor, a.reason)["status"])
        elif a.cmd == "approve":
            print(approve(a.job, a.reviewer, a.version)["status"])
        elif a.cmd == "export":
            print(export(a.job))
        elif a.cmd == "published":
            print(published(a.job, a.url, a.actor)["status"])
    except (JobError, OSError) as e:
        print(e, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
