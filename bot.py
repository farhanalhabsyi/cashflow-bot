"""Entrypoint Bot Telegram Pencatat Keuangan Multi-User 'Cashflow'."""

from __future__ import annotations

import html
import logging
import os
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotenv import load_dotenv
from telegram import BotCommand, Update
from telegram.constants import ChatAction, ParseMode
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

import ai_parser
import database

load_dotenv()

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("cashflow_bot")

CATEGORY_EMOJIS = {
    "Makan/Minum": "🍽️",
    "Transportasi": "🚗",
    "Belanja": "🛍️",
    "Tagihan": "🧾",
    "Hiburan": "🎬",
    "Lainnya": "📦",
}

MONTH_NAMES_ID = {
    1: "Januari",
    2: "Februari",
    3: "Maret",
    4: "April",
    5: "Mei",
    6: "Juni",
    7: "Juli",
    8: "Agustus",
    9: "September",
    10: "Oktober",
    11: "November",
    12: "Desember",
}


def get_wib_timezone():
    """Mengembalikan objek zona waktu WIB (Asia/Jakarta)."""
    try:
        return ZoneInfo("Asia/Jakarta")
    except ZoneInfoNotFoundError:
        return timezone(timedelta(hours=7))


def get_local_now() -> datetime:
    """Mengambil waktu saat ini dalam zona waktu WIB (Asia/Jakarta)."""
    return datetime.now(get_wib_timezone())


def get_message_wib_datetime(update: Update) -> datetime:
    """Mengambil waktu pesan diterima dalam zona waktu WIB (Asia/Jakarta)."""
    wib_tz = get_wib_timezone()
    if update.message and update.message.date:
        msg_dt = update.message.date
        if msg_dt.tzinfo is None:
            msg_dt = msg_dt.replace(tzinfo=timezone.utc)
        return msg_dt.astimezone(wib_tz)
    return datetime.now(wib_tz)


def format_wib_datetime(dt: datetime) -> str:
    """Memformat datetime ke string 'YYYY-MM-DD HH:MM WIB'."""
    return dt.astimezone(get_wib_timezone()).strftime("%Y-%m-%d %H:%M WIB")


def format_rupiah(amount: int) -> str:
    """Memformat integer ke format mata uang Rupiah, misal Rp25.000."""
    return f"Rp{int(amount):,}".replace(",", ".")


def format_category(kategori: str) -> str:
    """Menambahkan emoji yang sesuai untuk setiap kategori."""
    emoji = CATEGORY_EMOJIS.get(kategori, "📦")
    return f"{emoji} {html.escape(kategori)}"


def format_saved_transactions(transactions: list[dict[str, object]], source_label: str = "") -> str:
    """Menyusun pesan konfirmasi transaksi tersimpan yang rapi dalam HTML."""
    header = "✅ <b>Transaksi Berhasil Dicatat!</b>"
    if source_label:
        header = f"✅ <b>{html.escape(source_label)} Berhasil Dicatat!</b>"

    lines = [header, ""]
    total = 0
    for idx, tx in enumerate(transactions, start=1):
        item = html.escape(str(tx["item"]))
        nominal = int(tx["nominal"])
        kategori = str(tx["kategori"])
        tanggal = html.escape(str(tx["tanggal"]))
        total += nominal

        prefix = f"{idx}. " if len(transactions) > 1 else "• "
        lines.append(f"{prefix}<b>{item}</b>")
        lines.append(f"   💵 {format_rupiah(nominal)}  |  {format_category(kategori)}")
        lines.append(f"   🕒 {tanggal}")

    if len(transactions) > 1:
        lines.extend(["", f"💰 <b>Total ({len(transactions)} item): {format_rupiah(total)}</b>"])

    lines.extend(["", "<i>Salah input? Ketik /hapus untuk menghapus transaksi terakhir.</i>"])
    return "\n".join(lines)


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Menampilkan sambutan bot Cashflow dan panduan singkat cara pakai."""
    if not update.message or not update.effective_user:
        return

    first_name = html.escape(update.effective_user.first_name or "Teman")
    welcome_text = (
        f"👋 Halo <b>{first_name}</b>! Selamat datang di <b>Cashflow</b>.\n\n"
        "Cashflow adalah asisten pencatat keuangan pribadi berbasis AI. "
        "Data transaksi kamu tersimpan aman dan terpisah otomatis berdasarkan akun Telegram kamu.\n\n"
        "<b>📝 Cara Pakai:</b>\n"
        "1️⃣ <b>Ketik santai</b> pengeluaranmu langsung di chat.\n"
        "   Contoh: <code>kopi 25rb, parkir 2rb, bensin 50rb</code>\n"
        "2️⃣ <b>Kirim foto struk</b> belanja/pembayaran, bot akan otomatis membaca toko, total bayar, dan kategorinya.\n\n"
        "<b>⚙️ Perintah Tersedia:</b>\n"
        "• /start — Tampilkan panduan ini\n"
        "• /rekap — Lihat total pengeluaran hari ini &amp; bulan ini per kategori\n"
        "• /hapus — Hapus transaksi terakhirmu jika salah input"
    )
    await update.message.reply_text(welcome_text, parse_mode=ParseMode.HTML)


async def rekap_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Menampilkan total pengeluaran hari ini & bulan ini milik user per kategori."""
    if not update.message or not update.effective_user:
        return

    user_id = update.effective_user.id
    now = get_local_now()
    today_str = now.strftime("%Y-%m-%d")
    month_prefix = now.strftime("%Y-%m")
    today_label = f"{now.day} {MONTH_NAMES_ID[now.month]} {now.year}"
    month_label = f"{MONTH_NAMES_ID[now.month]} {now.year}"

    summary = database.get_summary(user_id=user_id, today_str=today_str, month_prefix=month_prefix)

    lines = ["📊 <b>Rekap Pengeluaran Cashflow</b>", ""]

    lines.append(f"📅 <b>Hari Ini ({today_label})</b>")
    if summary["today_by_category"]:
        for kategori, subtotal in summary["today_by_category"]:
            lines.append(f"• {format_category(kategori)}: <b>{format_rupiah(subtotal)}</b>")
        lines.append(f"➡️ Total Hari Ini: <b>{format_rupiah(summary['today_total'])}</b>")
    else:
        lines.append("<i>Belum ada pengeluaran hari ini.</i>")

    lines.append("")

    lines.append(f"🗓️ <b>Bulan Ini ({month_label})</b>")
    if summary["month_by_category"]:
        for kategori, subtotal in summary["month_by_category"]:
            lines.append(f"• {format_category(kategori)}: <b>{format_rupiah(subtotal)}</b>")
        lines.append(f"➡️ Total Bulan Ini: <b>{format_rupiah(summary['month_total'])}</b>")
    else:
        lines.append("<i>Belum ada pengeluaran bulan ini.</i>")

    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


async def hapus_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Menghapus transaksi terakhir milik user pengirim."""
    if not update.message or not update.effective_user:
        return

    user_id = update.effective_user.id
    deleted = database.delete_last_transaction(user_id=user_id)

    if deleted is None:
        await update.message.reply_text(
            "ℹ️ Belum ada transaksi yang bisa dihapus.",
            parse_mode=ParseMode.HTML,
        )
        return

    item = html.escape(str(deleted["item"]))
    nominal = format_rupiah(int(deleted["nominal"]))
    kategori = format_category(str(deleted["kategori"]))
    tanggal = html.escape(str(deleted["tanggal"]))

    reply = (
        "🗑️ <b>Transaksi Terakhir Dihapus</b>\n\n"
        f"• <b>{item}</b>\n"
        f"  💵 {nominal}  |  {kategori}\n"
        f"  🕒 {tanggal}"
    )
    await update.message.reply_text(reply, parse_mode=ParseMode.HTML)


async def handle_text_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Memproses pesan teks santai menggunakan Gemini Structured Output."""
    if not update.message or not update.effective_user or not update.message.text:
        return

    user_id = update.effective_user.id
    user_text = update.message.text.strip()
    if not user_text:
        return

    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action=ChatAction.TYPING)

    received_at_wib = format_wib_datetime(get_message_wib_datetime(update))
    try:
        transactions = await ai_parser.parse_text_transactions(
            user_text, received_at_wib=received_at_wib
        )
    except Exception:
        logger.exception("Gagal memproses pesan teks dengan Gemini untuk user_id=%s", user_id)
        await update.message.reply_text(
            "⚠️ Maaf, terjadi kendala saat menganalisis pesanmu dengan AI. Coba kirim ulang beberapa saat lagi."
        )
        return

    if not transactions:
        await update.message.reply_text(
            "🤔 Aku belum menemukan catatan pengeluaran yang jelas dari pesanmu.\n"
            "Coba kirim dengan format santai seperti:\n"
            "<code>kopi 25rb, parkir 2rb, bensin 50rb</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    database.add_transactions(user_id=user_id, transactions=transactions)
    reply_text = format_saved_transactions(transactions)
    await update.message.reply_text(reply_text, parse_mode=ParseMode.HTML)


async def handle_photo_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Memproses foto struk belanja menggunakan Gemini multimodal."""
    if not update.message or not update.effective_user or not update.message.photo:
        return

    user_id = update.effective_user.id
    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action=ChatAction.TYPING)

    received_at_wib = format_wib_datetime(get_message_wib_datetime(update))
    try:
        largest_photo = update.message.photo[-1]
        telegram_file = await largest_photo.get_file()
        image_bytes = bytes(await telegram_file.download_as_bytearray())

        receipt = await ai_parser.parse_receipt_image(
            image_bytes=image_bytes,
            received_at_wib=received_at_wib,
            mime_type="image/jpeg",
            caption=update.message.caption,
        )
    except Exception:
        logger.exception("Gagal memproses foto struk dengan Gemini untuk user_id=%s", user_id)
        await update.message.reply_text(
            "⚠️ Maaf, terjadi kendala saat membaca foto struk dengan AI. Coba kirim ulang beberapa saat lagi."
        )
        return

    if receipt is None:
        await update.message.reply_text(
            "🧐 Maaf, foto ini tidak terbaca sebagai struk belanja atau total bayarnya tidak terlihat jelas.\n"
            "Pastikan foto terang, tidak buram, dan menampilkan total pembayaran."
        )
        return

    database.add_transaction(
        user_id=user_id,
        item=str(receipt["item"]),
        nominal=int(receipt["nominal"]),
        kategori=str(receipt["kategori"]),
        tanggal=str(receipt["tanggal"]),
    )

    reply_text = format_saved_transactions([receipt], source_label="Struk Belanja")
    await update.message.reply_text(reply_text, parse_mode=ParseMode.HTML)


class HealthCheckHandler(BaseHTTPRequestHandler):
    """Handler HTTP ringan untuk health check Render Web Service."""

    def _send_health_response(self, send_body: bool = True) -> None:
        if self.path.split("?", 1)[0] in ("/", "/health"):
            body = b"OK - Cashflow Bot is running\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if send_body:
                self.wfile.write(body)
        else:
            body = b"Not Found\n"
            self.send_response(404)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if send_body:
                self.wfile.write(body)

    def do_GET(self) -> None:
        self._send_health_response(send_body=True)

    def do_HEAD(self) -> None:
        self._send_health_response(send_body=False)

    def log_message(self, format: str, *args: object) -> None:
        logger.debug("HealthCheck HTTP: " + format, *args)


def start_health_server(port: int | None = None) -> ThreadingHTTPServer:
    """Menjalankan HTTP health-check server di background thread untuk Render."""
    listen_port = port if port is not None else int(os.getenv("PORT", "8080"))
    server = ThreadingHTTPServer(("0.0.0.0", listen_port), HealthCheckHandler)
    thread = threading.Thread(target=server.serve_forever, name="health-server", daemon=True)
    thread.start()
    logger.info("Health-check HTTP server aktif di http://0.0.0.0:%s/", listen_port)
    return server


async def post_init(application: Application) -> None:
    """Mendaftarkan daftar perintah bot agar muncul di menu Telegram."""
    await application.bot.set_my_commands(
        [
            BotCommand("start", "Sambutan dan panduan penggunaan Cashflow"),
            BotCommand("rekap", "Rekap pengeluaran hari ini dan bulan ini"),
            BotCommand("hapus", "Hapus transaksi terakhir"),
        ]
    )


def build_application(token: str, register_commands: bool = False) -> Application:
    """Membangun instance Application python-telegram-bot dengan semua handler Cashflow."""
    builder = Application.builder().token(token)
    if register_commands:
        builder = builder.post_init(post_init)

    application = builder.build()
    application.add_handler(CommandHandler("start", start_command))
    application.add_handler(CommandHandler("rekap", rekap_command))
    application.add_handler(CommandHandler("hapus", hapus_command))
    application.add_handler(MessageHandler(filters.PHOTO, handle_photo_message))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text_message))
    return application


def main() -> None:
    """Menjalankan Bot Telegram Cashflow beserta HTTP health-check server (mode lokal/Render)."""
    telegram_token = os.getenv("TELEGRAM_BOT_TOKEN")
    gemini_api_key = os.getenv("GEMINI_API_KEY")

    if not telegram_token or telegram_token == "your_telegram_bot_token_here":
        raise RuntimeError(
            "TELEGRAM_BOT_TOKEN belum diisi. Isi token bot Telegram Anda di file .env."
        )
    if not gemini_api_key or gemini_api_key == "your_gemini_api_key_here":
        raise RuntimeError(
            "GEMINI_API_KEY belum diisi. Isi API key Gemini Anda di file .env."
        )

    database.init_db()
    logger.info("Database siap digunakan: %s.", database.get_backend_description())

    health_server = start_health_server()
    application = build_application(telegram_token, register_commands=True)

    logger.info("Bot Cashflow berjalan. Tekan Ctrl+C untuk berhenti.")
    try:
        application.run_polling(allowed_updates=Update.ALL_TYPES)
    finally:
        health_server.shutdown()
        health_server.server_close()


if __name__ == "__main__":
    main()
