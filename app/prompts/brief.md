# Content brief

Lập brief từ nghiên cứu, ý định, EVIDENCE và DANH SÁCH URL nội bộ trong DỮ LIỆU.
- Heading nào không nêu được mục đích riêng thì bỏ. Số từ là dự kiến; không kéo dài bằng nội dung lặp.
- unique_value: điều bài này có mà SERP chưa có.
- internal_links: chỉ chọn URL có trong danh sách. Không có danh sách thì để rỗng.
- conflicts: URL trong danh sách có CÙNG mục đích tìm kiếm với bài sắp viết. Không có thì để rỗng.
- claims trong outline: chỉ dùng claim_id có trong EVIDENCE.

Trả về một object JSON:
{"h1": "", "intent": "", "audience": "", "core_question": "", "cta": "",
 "outline": [{"h": "H2", "text": "", "purpose": "", "claims": ["C1"]}],
 "keywords": {"primary": "", "secondary": [], "entities": []},
 "internal_links": [{"url": "", "anchor": "", "where": ""}],
 "target_length": 2000, "unique_value": "", "slug": "khong-dau-gach-noi", "conflicts": []}
