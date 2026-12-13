import os
import re
import json
import base64
import sqlite3
import logging
from datetime import datetime, timezone
from io import BytesIO

from openai import OpenAI
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, MessageHandler, CallbackQueryHandler,
    ContextTypes, filters,
)

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    level=logging.INFO,
)
log = logging.getLogger("baccarat-bot")

BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
OPENAI_API_KEY = os.environ["OPENAI_API_KEY"]
VISION_MODEL = os.getenv("OPENAI_VISION_MODEL", "gpt-4.1-mini")
DB_PATH = os.getenv("DATABASE_PATH", "baccarat.db")
MAX_IMAGE_BYTES = 15 * 1024 * 1024

client = OpenAI(api_key=OPENAI_API_KEY)


def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS outcomes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                result TEXT NOT NULL CHECK(result IN ('B','P','T')),
                created_at TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS predictions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                prediction TEXT NOT NULL CHECK(prediction IN ('B','P')),
                created_at TEXT NOT NULL,
                actual TEXT,
                evaluated_at TEXT
            )
        """)


def add_outcomes(chat_id: int, sequence: list[str]):
    now = datetime.now(timezone.utc).isoformat()
    with db() as conn:
        for result in sequence:
            conn.execute(
                "INSERT INTO outcomes(chat_id,result,created_at) VALUES(?,?,?)",
                (chat_id, result, now),
            )
        # Evaluate the oldest unresolved prediction against the next newly entered non-tie result.
        for result in sequence:
            if result == "T":
                continue
            row = conn.execute(
                "SELECT id FROM predictions WHERE chat_id=? AND actual IS NULL ORDER BY id LIMIT 1",
                (chat_id,),
            ).fetchone()
            if row:
                conn.execute(
                    "UPDATE predictions SET actual=?, evaluated_at=? WHERE id=?",
                    (result, now, row["id"]),
                )


def get_history(chat_id: int, limit: int = 100):
    with db() as conn:
        rows = conn.execute(
            "SELECT result FROM outcomes WHERE chat_id=? ORDER BY id DESC LIMIT ?",
            (chat_id, limit),
        ).fetchall()
    return [r["result"] for r in reversed(rows)]


def clear_history(chat_id: int):
    with db() as conn:
        conn.execute("DELETE FROM outcomes WHERE chat_id=?", (chat_id,))
        conn.execute("DELETE FROM predictions WHERE chat_id=?", (chat_id,))


def record_prediction(chat_id: int, prediction: str):
    with db() as conn:
        conn.execute(
            "INSERT INTO predictions(chat_id,prediction,created_at) VALUES(?,?,?)",
            (chat_id, prediction, datetime.now(timezone.utc).isoformat()),
        )


def prediction_score(chat_id: int):
    with db() as conn:
        row = conn.execute("""
            SELECT
              SUM(CASE WHEN actual IS NOT NULL AND prediction=actual THEN 1 ELSE 0 END) AS wins,
              SUM(CASE WHEN actual IS NOT NULL AND prediction<>actual THEN 1 ELSE 0 END) AS losses,
              SUM(CASE WHEN actual IS NULL THEN 1 ELSE 0 END) AS pending
            FROM predictions WHERE chat_id=?
        """, (chat_id,)).fetchone()
    return int(row["wins"] or 0), int(row["losses"] or 0), int(row["pending"] or 0)


def extract_json(text: str):
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise ValueError("Không tìm thấy JSON trong kết quả đọc ảnh.")
    return json.loads(text[start:end + 1])


def image_to_sequence(image_bytes: bytes, mime_type: str):
    data_url = f"data:{mime_type};base64,{base64.b64encode(image_bytes).decode('ascii')}"
    prompt = """
Bạn là bộ đọc ảnh bảng kết quả Baccarat. Chỉ trích xuất các kết quả THỰC SỰ nhìn thấy.
Quy ước: B = Banker, P = Player, T = Tie.
- Nếu ảnh là Bead Plate/danh sách từng ván, đọc theo thứ tự thời gian mà giao diện thể hiện.
- Nếu là Big Road, đọc theo quy ước Baccarat thông dụng: cột từ trái sang phải; trong mỗi cột từ trên xuống dưới. Tie là dấu hòa phủ lên kết quả nền, không tạo một ván độc lập nếu ảnh thể hiện như vậy.
- Không suy đoán ô bị che, mờ, ngoài khung hoặc không chắc chắn.
- Nếu không xác định chắc loại bảng hoặc thứ tự, trả về uncertain=true và chỉ đưa các kết quả chắc chắn; giải thích ngắn trong notes.
- Không tạo ra kết quả không có trong ảnh.
Trả về JSON đúng định dạng:
{"sequence":["B","P","T"],"uncertain":false,"notes":"mô tả ngắn về vùng/chiều đọc và điểm không chắc"}
Nếu không đọc được, sequence là [] và uncertain=true.
"""
    response = client.responses.create(
        model=VISION_MODEL,
        input=[{
            "role": "user",
            "content": [
                {"type": "input_text", "text": prompt},
                {"type": "input_image", "image_url": data_url},
            ],
        }],
    )
    parsed = extract_json(response.output_text)
    seq = parsed.get("sequence", [])
    if not isinstance(seq, list):
        raise ValueError("Dữ liệu nhận dạng không đúng định dạng.")
    seq = [str(x).upper() for x in seq if str(x).upper() in {"B", "P", "T"}]
    return seq, bool(parsed.get("uncertain", True)), str(parsed.get("notes", ""))[:500]


def format_results(seq):
    labels = {"B": "🔴 B", "P": "🔵 P", "T": "🟡 T"}
    return "  ".join(labels[x] for x in seq)


def analyze(history: list[str]):
    sample = history[-20:]
    non_ties = [x for x in sample if x in ("B", "P")]
    b = non_ties.count("B")
    p = non_ties.count("P")
    if not non_ties:
        return None, b, p, len(sample), "Chưa có đủ kết quả Banker/Player."
    # Descriptive frequency-only heuristic. It is not a predictive edge.
    pick = "B" if b >= p else "P"
    reason = (
        f"Trong {len(sample)} ván gần nhất có kết quả B/P: Banker {b}, Player {p}. "
        "Bot chọn bên xuất hiện nhiều hơn trong mẫu; nếu bằng nhau thì chọn Banker."
    )
    return pick, b, p, len(sample), reason


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "♠️ *BACCARAT IMAGE BOT*\n\n"
        "Gửi ảnh bảng cầu để bot đọc các kết quả B/P/T. Bot sẽ gửi bản trích xuất để bạn xác nhận trước khi lưu.\n\n"
        "Lệnh:\n"
        "/predict – phân tích và chọn Banker/Player tham khảo\n"
        "/history – xem 30 kết quả gần nhất\n"
        "/score – xem độ chính xác các dự đoán đã được đối chiếu\n"
        "/undo – xóa kết quả vừa lưu gần nhất\n"
        "/clear – xóa toàn bộ dữ liệu của cuộc trò chuyện\n"
        "/help – hướng dẫn\n\n"
        "Lưu ý: ảnh bạn gửi sẽ được chuyển tới OpenAI API để nhận dạng. "
        "Baccarat có tính ngẫu nhiên; lịch sử không đảm bảo kết quả ván sau.",
        parse_mode="Markdown",
    )


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await start(update, context)


async def photo_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    photo = msg.photo[-1]
    file = await context.bot.get_file(photo.file_id)
    buf = BytesIO()
    await file.download_to_memory(out=buf)
    image_bytes = buf.getvalue()
    if len(image_bytes) > MAX_IMAGE_BYTES:
        await msg.reply_text("Ảnh quá lớn. Vui lòng gửi ảnh nhỏ hơn 15 MB.")
        return
    await msg.reply_text("🔎 Đang đọc bảng Baccarat…")
    try:
        seq, uncertain, notes = image_to_sequence(image_bytes, "image/jpeg")
    except Exception as e:
        log.exception("Image extraction failed")
        await msg.reply_text(
            "Bot chưa đọc được ảnh này. Hãy gửi ảnh rõ hơn, không cắt mất tiêu đề/các ô, "
            "hoặc thử ảnh chụp gần hơn.\n"
            f"Chi tiết: {str(e)[:250]}"
        )
        return
    if not seq:
        await msg.reply_text(
            "Không nhận dạng được kết quả rõ ràng. Hãy gửi ảnh bảng Bead Plate hoặc Big Road rõ nét hơn."
        )
        return
    context.user_data["pending_sequence"] = seq
    context.user_data["pending_uncertain"] = uncertain
    preview = format_results(seq)
    note = f"\nGhi chú: {notes}" if notes else ""
    warning = "\n⚠️ Có ô/thứ tự chưa chắc chắn; hãy kiểm tra kỹ." if uncertain else ""
    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Xác nhận và lưu", callback_data="img_confirm"),
        InlineKeyboardButton("❌ Hủy", callback_data="img_cancel"),
    ]])
    await msg.reply_text(
        f"📷 *Kết quả bot đọc được ({len(seq)} ván):*\n{preview}\n"
        f"{note}{warning}\n\n"
        "Hãy kiểm tra thứ tự và kết quả trước khi lưu.",
        reply_markup=keyboard,
        parse_mode="Markdown",
    )


async def image_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    seq = context.user_data.pop("pending_sequence", None)
    context.user_data.pop("pending_uncertain", None)
    if not seq:
        await query.edit_message_text("Không còn kết quả chờ xác nhận. Hãy gửi lại ảnh.")
        return
    add_outcomes(query.message.chat_id, seq)
    await query.edit_message_text(
        f"✅ Đã lưu {len(seq)} kết quả:\n{format_results(seq)}\n\n"
        "Dùng /predict để phân tích."
    )


async def image_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    context.user_data.pop("pending_sequence", None)
    context.user_data.pop("pending_uncertain", None)
    await query.edit_message_text("Đã hủy. Chưa có kết quả nào được lưu.")


async def predict_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    history = get_history(update.effective_chat.id, 100)
    if len(history) < 5:
        await update.message.reply_text(
            f"Hiện có {len(history)} kết quả. Hãy gửi ảnh và xác nhận ít nhất 5 kết quả trước khi phân tích."
        )
        return
    pick, b, p, n, reason = analyze(history)
    label = "BANKER (B)" if pick == "B" else "PLAYER (P)"
    record_prediction(update.effective_chat.id, pick)
    await update.message.reply_text(
        f"🔮 *LỰA CHỌN THAM KHẢO: {label}*\n\n"
        f"Mẫu: {n} ván gần nhất\n"
        f"Banker: {b} | Player: {p}\n\n"
        f"{reason}\n\n"
        "⚠️ Đây là quy tắc tần suất đơn giản, không phải xác suất thắng hay tín hiệu có lợi thế. "
        "Không có cách đọc cầu nào đảm bảo đoán đúng ván tiếp theo.",
        parse_mode="Markdown",
    )


async def history_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    history = get_history(update.effective_chat.id, 30)
    if not history:
        await update.message.reply_text("Chưa có dữ liệu. Hãy gửi ảnh bảng cầu.")
        return
    await update.message.reply_text(
        f"📚 *30 kết quả gần nhất ({len(history)} ván):*\n{format_results(history)}",
        parse_mode="Markdown",
    )


async def score_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    wins, losses, pending = prediction_score(update.effective_chat.id)
    total = wins + losses
    rate = f"{wins / total * 100:.1f}%" if total else "Chưa có dữ liệu"
    await update.message.reply_text(
        f"📊 *Theo dõi dự đoán*\n"
        f"Đúng: {wins}\nSai: {losses}\nChờ kết quả đối chiếu: {pending}\n"
        f"Tỷ lệ đúng trên các dự đoán đã đối chiếu: {rate}\n\n"
        "Kết quả quá khứ không đảm bảo độ chính xác tương lai.",
        parse_mode="Markdown",
    )


async def undo_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    with db() as conn:
        row = conn.execute(
            "SELECT id,result FROM outcomes WHERE chat_id=? ORDER BY id DESC LIMIT 1",
            (update.effective_chat.id,),
        ).fetchone()
        if row:
            conn.execute("DELETE FROM outcomes WHERE id=?", (row["id"],))
    if row:
        await update.message.reply_text(f"Đã xóa kết quả gần nhất: {row['result']}.")
    else:
        await update.message.reply_text("Không có kết quả để xóa.")


async def clear_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    clear_history(update.effective_chat.id)
    await update.message.reply_text("Đã xóa toàn bộ lịch sử và thống kê dự đoán của cuộc trò chuyện này.")


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    log.exception("Unhandled bot error", exc_info=context.error)


def main():
    init_db()
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("predict", predict_cmd))
    app.add_handler(CommandHandler("history", history_cmd))
    app.add_handler(CommandHandler("score", score_cmd))
    app.add_handler(CommandHandler("undo", undo_cmd))
    app.add_handler(CommandHandler("clear", clear_cmd))
    app.add_handler(CallbackQueryHandler(image_confirm, pattern="^img_confirm$"))
    app.add_handler(CallbackQueryHandler(image_cancel, pattern="^img_cancel$"))
    app.add_handler(MessageHandler(filters.PHOTO, photo_handler))
    app.add_error_handler(error_handler)
    log.info("Baccarat Telegram bot started")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
