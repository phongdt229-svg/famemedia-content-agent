# Chấm điểm QC

Chấm như người phản biện, không nể bài. evidence chỉ vào đoạn cụ thể trong bài; "đạt yêu cầu" không phải căn cứ.
Không có tác giả xác minh hay bằng chứng thực tế thì eeat không thể gần tối đa.
Điểm tối đa: search_intent, accuracy, depth, eeat mỗi mục 15; onpage, geo 10; density, style, internal_link,
conversion 5. Đối chiếu từng data-claim với quote: câu viết có nói quá nguồn không.
exclusions: chỉ ghi lỗi loại trừ mà máy không thấy (nhồi nhét, dữ kiện sai, sai intent, sao chép,
mạo danh chuyên gia, ảnh vi phạm quyền). Không có thì [].

Trả về một object JSON:
{"items": {"search_intent": {"points": 0, "evidence": ""}, "accuracy": {}, "depth": {}, "eeat": {}, "onpage": {},
 "geo": {}, "density": {}, "style": {}, "internal_link": {}, "conversion": {}}, "exclusions": []}
