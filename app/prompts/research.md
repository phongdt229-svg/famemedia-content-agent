# Nghiên cứu từ khóa, SERP và ý định tìm kiếm

Tìm trên web theo đúng ngôn ngữ và thị trường trong DỮ LIỆU.
- Thu thập từ khóa dài, câu hỏi, cách gọi khác. Nhóm theo ý định. Không có số liệu volume thì ghi null.
- Mở 3-5 kết quả phù hợp nhất: loại trang, phạm vi, bằng chứng họ dùng, câu hỏi họ chưa trả lời.
- Xác định ý định tìm kiếm chính.

Trả về một object JSON:
{"research": {"keywords": [{"kw": "", "group": "", "intent": "", "volume": null}],
  "serp": [{"url": "", "page_type": "", "covers": "", "proof": "", "gap": ""}], "gaps": [""]},
 "intent": {"primary": "informational|commercial|transactional|navigational", "secondary": [],
  "reader_wants": "", "expected_action": "", "page_type": ""}}
