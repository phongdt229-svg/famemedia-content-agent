"""Nhớ form đã điền, mỗi thương hiệu một hồ sơ. Không bao giờ lưu mật khẩu hay API key."""
import datetime as dt
import json
import os

# Danh sách cho phép: trường không có tên ở đây sẽ không được ghi xuống đĩa.
FIELDS = ("brand", "audience", "objective", "content_type", "language", "market", "density_max", "brand_info",
          "author", "wp_url", "wp_user")


def load(path):
    """Danh sách hồ sơ, mới dùng nhất đứng đầu."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return sorted(data.values(), key=lambda p: p.get("updated", ""), reverse=True)
    except (OSError, ValueError, AttributeError):
        return []


def _write(path, profiles):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({p["brand"]: p for p in profiles}, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def save(path, values):
    profile = {k: values[k] for k in FIELDS if values.get(k) not in (None, "")}
    profile["updated"] = dt.datetime.now(dt.timezone.utc).isoformat()
    _write(path, [profile] + [p for p in load(path) if p.get("brand") != profile["brand"]])


def delete(path, brand):
    _write(path, [p for p in load(path) if p.get("brand") != brand])
