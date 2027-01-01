# Thu thập dữ kiện

Tìm trên web các dữ kiện cần cho bài. Ưu tiên: cơ quan và tài liệu gốc, báo cáo có phương pháp, báo chí.
Không lấy câu chữ quảng cáo của đối thủ làm dữ kiện.

Mỗi dữ kiện gồm:
- Nội dung claim: không nói quá nguồn, đúng năm, đúng đối tượng, đúng đơn vị.
- source: URL đầy đủ của đúng trang chứa đoạn trích.
- quote: một đoạn NGẮN 8-20 chữ lấy đúng từ trang đó, chỉ đủ chứa con số hoặc điều được khẳng định.
  Không chép cả câu dài hay cả đoạn. Tool sẽ tải trang và tìm đúng chuỗi chữ này; sửa một chữ là dữ kiện bị loại.
- claim: diễn đạt bằng lời của bạn, không chép lại câu của nguồn.
- max_age_days: chỉ thêm cho giá, luật, số liệu thị trường.

Trả về một object JSON: {"claims": [{"claim": "", "source": "", "quote": ""}]}
Tối đa 12 dữ kiện. Không tìm được thì trả danh sách rỗng.
