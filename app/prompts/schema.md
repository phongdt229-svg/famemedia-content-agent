# Schema JSON-LD

Trả về object {"schema": [ ... ]} gồm JSON-LD từ dữ liệu đã có. Mỗi phần tử có "@context": "https://schema.org".
Article hoặc BlogPosting (bắt buộc headline) cho bài viết; Service (name, provider) cho trang dịch vụ.
FAQPage chỉ khi câu hỏi hiển thị nguyên văn trong bài. Person chỉ khi author_verified là true, đúng tên author.
Không thêm Rating, Review. Thiếu trường tùy chọn thì bỏ trường, không điền giữ chỗ.
