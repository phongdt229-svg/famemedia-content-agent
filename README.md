# famemedia-content-agent

Tool chạy trên máy: nhập từ khóa, AI lập brief và viết bài, kiểm tra tự động, người duyệt, rồi đăng lên
WordPress. Đặc tả: [TOOL-VIET-VA-DANG-BAI-WP.md](TOOL-VIET-VA-DANG-BAI-WP.md).

## Chạy

Cần Python 3.11 trở lên.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python run.py            # mở http://127.0.0.1:8765/
```

Nhập trên giao diện: URL website, tên đăng nhập, mật khẩu WordPress, và API key của Gemini, Claude hoặc OpenAI.
Có thể đặt sẵn trong `.env` (xem `.env.example`).

Nên dùng tài khoản WordPress riêng vai trò Author hoặc Editor, không dùng tài khoản quản trị.

## Lưu ý khi dùng

- Nút đăng, kể cả **lưu nháp**, chỉ mở khi bài không còn lỗi và được từ 75 điểm. Bài chưa đạt vẫn tải được
  bằng "Tải bộ bàn giao".
- Điểm E-E-A-T (15 điểm) khó cao nếu không khai tác giả đã duyệt và thông tin thương hiệu.
- "Dữ kiện đã xác minh" nghĩa là đoạn trích có thật trong trang nguồn, không bảo đảm câu viết diễn giải đúng.
  Người duyệt cần đọc danh sách nguồn.
- Title SEO và meta description của Yoast, Rank Math phải nhập tay (có nút Sao chép).
- Bản đầu chỉ viết bài mới, chưa sửa bài đã đăng.
- Mật khẩu, cookie, nonce và API key chỉ giữ trong bộ nhớ; tắt tool thì phải nhập lại.

## Lưu thông tin và checklist

- Bấm **Lập brief** thì form được nhớ theo thương hiệu trong `jobs/profiles.json`, lần sau tự điền. Mật khẩu và
  API key không được lưu; ô xác nhận tác giả phải tích lại mỗi bài.
- Bản đang sửa được giữ trong trình duyệt; tải lại trang thì tool hỏi khôi phục.
- Mục C có checklist theo yêu cầu đã nhập, điều kiện được đăng và SOP 21 bước. Checklist chỉ để thông báo,
  việc khóa nút đăng do quy tắc trong `core/`.
- **Xem hồ sơ bài** / **Tải hồ sơ bài**: yêu cầu, brief, điểm, nguồn, checklist, lịch sử, link WordPress.

## Kiểm thử

```bash
.venv/bin/python -m pytest -q tests
```

`core/` là mã lấy nguyên từ skill `famemedia-content-agent`; không sửa quy tắc trong đó để test đạt.
