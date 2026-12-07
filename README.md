# yt-channel-revenue-scout

Ứng dụng web local chạy bằng **Python + Streamlit** sử dụng **YouTube Data API v3** để quét toàn bộ lịch sử video (all-time) của một hoặc nhiều kênh YouTube, thống kê lượt xem theo từng tháng đăng tải, tính chỉ số Outlier của từng video và ước tính doanh thu AdSense theo dải RPM.

## Tính năng chính

- **Tối ưu Quota (10,000 units/ngày):** Không dùng `search.list` (100 units/lần). Chỉ dùng `channels.list` (1 unit) → `playlistItems.list` (1 unit/50 video) → `videos.list` (1 unit/50 video), kết hợp `@st.cache_data(ttl=3600)` theo `(channel_input, filter_type)`.
- **Hỗ trợ đa định dạng & nhiều kênh:** Nhập 1 hoặc nhiều Handle (`@KhonNhuCho`), URL kênh (`https://www.youtube.com/@KhonNhuCho/shorts`), hoặc Channel ID (`UC...`).
- **Bộ lọc loại video:** YouTube Shorts (`<= 180s`), Video Dài (`> 180s`), hoặc Tất cả video.
- **Tính toán Realtime (không tốn lại Quota):** Điều chỉnh `RPM Min`, `RPM Max`, `Tỷ giá USD -> VNĐ`, và tùy chọn trừ thuế TNCN + VAT (`7%`) ngay lập tức.
- **Thống kê theo tháng & Biểu đồ Plotly:** Bảng tổng hợp theo `YYYY-MM`, thẻ KPI All-Time, và biểu đồ cột tương tác Views & Doanh thu ước tính.
- **Chi tiết video & Export CSV:** Xem Thumbnail, Ngày đăng, Tiêu đề, Thời lượng, Lượt xem, Outlier Score (`x`), Doanh thu ước tính, Link YouTube và tải CSV (`utf-8-sig`) cho cả bảng tháng lẫn bảng chi tiết video.

## Cấu trúc thư mục

```text
yt-channel-revenue-scout/
├── app.py              # Giao diện Streamlit, KPI, biểu đồ Plotly, tính tiền realtime, Export CSV
├── youtube_api.py      # Client YouTube Data API v3, chuẩn hóa kênh, parse ISO 8601 duration, phân trang
├── requirements.txt    # Danh sách thư viện Python
└── README.md           # Hướng dẫn cài đặt và chạy
```

## Cài đặt & Chạy ứng dụng

### 1. Tạo môi trường ảo và cài thư viện

```bash
cd yt-channel-revenue-scout
python -m venv .venv
```

Kích hoạt môi trường ảo:
- **Windows (PowerShell):** `.\.venv\Scripts\Activate.ps1`
- **macOS / Linux:** `source .venv/bin/activate`

Cài dependencies:

```bash
pip install -r requirements.txt
```

### 2. Cấu hình YouTube Data API v3 Key

Chọn một trong các cách sau (không hardcode key vào mã nguồn):

1. **Nhập trực tiếp trên giao diện Streamlit** tại ô `YouTube Data API v3 Key` ở Sidebar.
2. **File `.env`** đặt trong thư mục dự án:
   ```env
   YOUTUBE_API_KEY=your_api_key_here
   ```
3. **Biến môi trường hệ thống** (`YOUTUBE_API_KEY`) hoặc `.streamlit/secrets.toml`:
   ```toml
   YOUTUBE_API_KEY = "your_api_key_here"
   ```

### 3. Khởi chạy Streamlit

```bash
streamlit run app.py
```

Sau khi chạy, trình duyệt sẽ tự động mở địa chỉ `http://localhost:8501`.
