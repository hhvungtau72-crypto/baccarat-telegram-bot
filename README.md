# Baccarat Telegram Image Bot

## Các tệp trong gói (đều hiển thị trên điện thoại)

- `bot.py`: mã nguồn bot.
- `requirements.txt`: thư viện cần cài.
- `runtime.txt`: chọn Python 3.12.
- `railway.json`: cấu hình Railway tự chạy `python bot.py`.
- `README.md`: hướng dẫn.

## Tính năng

- Nhận ảnh bảng Baccarat, dùng OpenAI vision trích xuất Banker (B), Player (P), Tie (T).
- Hiển thị kết quả nhận dạng để người dùng xác nhận trước khi lưu.
- Lưu lịch sử trong SQLite.
- `/start`, `/help`, `/predict`, `/history`, `/score`, `/undo`, `/clear`.
- `/predict` chỉ chọn bên xuất hiện nhiều hơn trong tối đa 20 kết quả gần nhất; không phải dự đoán chắc chắn.

## Đưa lên GitHub và Railway bằng điện thoại

1. Giải nén ZIP. Tải **cả 5 tệp** lên repository GitHub, ở ngay thư mục gốc (không lồng thêm một thư mục con).
2. Trên Railway chọn New Project → Deploy from GitHub Repo → chọn repository.
3. Trong service → Variables, thêm:
   - `TELEGRAM_BOT_TOKEN` = token bot mới từ @BotFather
   - `OPENAI_API_KEY` = API key từ OpenAI Platform
   - `OPENAI_VISION_MODEL` = `gpt-4.1-mini`
   - `DATABASE_PATH` = `/data/baccarat.db`
4. Trong service → Volumes, tạo volume và mount tại `/data` để lịch sử SQLite không mất khi deploy lại.
5. Deploy. Mở Deploy Logs, tìm `Baccarat Telegram bot started`.
6. Mở bot Telegram, gửi `/start`.

Không cần Dockerfile với cấu hình Nixpacks trong `railway.json`. Chỉ chạy một service/replica để tránh hai tiến trình polling cùng một bot.

## Bảo mật và lưu ý

- Không đưa Telegram token hoặc OpenAI API key vào GitHub hay gửi cho người khác. Nếu token đã lộ, thu hồi tại @BotFather và dùng token mới.
- OpenAI API có thể tính phí riêng, không nằm trong phí ChatGPT.
- Ảnh được chuyển tới OpenAI API để nhận dạng. Không gửi ảnh có dữ liệu riêng tư.
- Baccarat là trò chơi ngẫu nhiên. Lịch sử không đảm bảo kết quả ván tiếp theo; bot không đảm bảo thắng và không đưa ra lời khuyên đặt cược. Luôn kiểm tra kết quả đọc ảnh trước khi xác nhận.
