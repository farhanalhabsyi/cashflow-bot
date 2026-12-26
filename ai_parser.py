"""Modul AI parser berbasis Gemini (gemini-3.5-flash-lite) dengan Structured Output JSON."""

from __future__ import annotations

import os
import re
from datetime import datetime
from typing import Literal

from google import genai
from google.genai import types
from pydantic import BaseModel, Field

MODEL_NAME = "gemini-3.5-flash-lite"

CATEGORIES = (
    "Makan/Minum",
    "Transportasi",
    "Belanja",
    "Tagihan",
    "Hiburan",
    "Lainnya",
)

CategoryType = Literal[
    "Makan/Minum",
    "Transportasi",
    "Belanja",
    "Tagihan",
    "Hiburan",
    "Lainnya",
]

_DATETIME_PATTERN = re.compile(
    r"^(\d{4}-\d{2}-\d{2})(?:[T\s]+(\d{2}:\d{2})(?::\d{2})?)?(?:\s*WIB)?$",
    re.IGNORECASE,
)
_client: genai.Client | None = None


class TransactionItem(BaseModel):
    """Satu transaksi pengeluaran hasil ekstraksi AI."""

    item: str = Field(
        description="Nama barang, makanan, jasa, atau pengeluaran yang singkat dan jelas."
    )
    nominal: int = Field(
        description="Nominal pengeluaran dalam Rupiah sebagai integer positif (contoh: 25rb -> 25000, 1.5jt -> 1500000)."
    )
    kategori: CategoryType = Field(
        description="Kategori pengeluaran: Makan/Minum, Transportasi, Belanja, Tagihan, Hiburan, atau Lainnya."
    )
    tanggal: str = Field(
        description="Tanggal dan waktu transaksi dalam zona waktu WIB berformat YYYY-MM-DD HH:MM WIB."
    )


class TransactionListResponse(BaseModel):
    """Daftar transaksi hasil parsing pesan teks santai."""

    transactions: list[TransactionItem] = Field(
        default_factory=list,
        description="Daftar transaksi pengeluaran yang ditemukan. Kosongkan jika teks tidak berisi pengeluaran.",
    )


class ReceiptResponse(BaseModel):
    """Hasil ekstraksi foto struk belanja."""

    is_receipt: bool = Field(
        description="True jika gambar adalah struk, nota, invoice, atau bukti pembayaran yang terbaca; False jika bukan."
    )
    item: str = Field(
        default="",
        description="Nama toko dan/atau item utama pada struk (misal: 'Indomaret - Kopi & Roti').",
    )
    nominal: int = Field(
        default=0,
        description="Total pembayaran akhir (Grand Total) dalam Rupiah sebagai integer positif.",
    )
    kategori: CategoryType = Field(
        default="Lainnya",
        description="Kategori pengeluaran yang paling sesuai untuk struk ini.",
    )
    tanggal: str = Field(
        default="",
        description="Tanggal dan waktu transaksi pada struk berformat YYYY-MM-DD HH:MM WIB.",
    )


def _get_client() -> genai.Client:
    """Inisialisasi lazy Gemini client menggunakan GEMINI_API_KEY."""
    global _client
    if _client is None:
        api_key = os.getenv("GEMINI_API_KEY")
        if not api_key:
            raise ValueError("GEMINI_API_KEY belum diatur di file .env.")
        _client = genai.Client(api_key=api_key)
    return _client


def _normalize_datetime(dt_str: str, fallback_wib: str) -> str:
    """Memastikan tanggal & waktu valid berformat 'YYYY-MM-DD HH:MM WIB'."""
    cleaned = (dt_str or "").strip()
    match = _DATETIME_PATTERN.match(cleaned)
    if not match:
        return fallback_wib

    date_part, time_part = match.group(1), match.group(2)
    try:
        datetime.strptime(date_part, "%Y-%m-%d")
    except ValueError:
        return fallback_wib

    if time_part:
        try:
            datetime.strptime(time_part, "%H:%M")
        except ValueError:
            time_part = None

    if not time_part:
        fallback_match = _DATETIME_PATTERN.match(fallback_wib.strip())
        time_part = fallback_match.group(2) if (fallback_match and fallback_match.group(2)) else "00:00"

    return f"{date_part} {time_part} WIB"


def _normalize_category(kategori: str) -> str:
    """Memastikan kategori termasuk dalam daftar kategori yang diizinkan."""
    return kategori if kategori in CATEGORIES else "Lainnya"


async def parse_text_transactions(text: str, received_at_wib: str) -> list[dict[str, object]]:
    """Mengekstrak satu atau lebih transaksi dari teks santai berbahasa Indonesia."""
    client = _get_client()

    prompt = (
        f"Waktu saat pesan diterima adalah {received_at_wib} (zona waktu WIB / Asia/Jakarta).\n"
        "Kamu adalah asisten pencatat keuangan pribadi berbahasa Indonesia.\n"
        "Ekstrak semua transaksi pengeluaran dari pesan pengguna berikut menjadi daftar JSON terstruktur.\n"
        "Aturan:\n"
        "1. Pahami singkatan nominal Indonesia: 'rb'/'k' = ribu (x1.000), 'jt' = juta (x1.000.000), 'ceban' = 10000, 'goceng' = 5000, 'seceng' = 1000, dll.\n"
        "2. Jika pengguna menyebut beberapa pengeluaran dalam satu pesan, pisahkan menjadi item terpisah.\n"
        "3. Pilih kategori PALING sesuai hanya dari: Makan/Minum, Transportasi, Belanja, Tagihan, Hiburan, Lainnya.\n"
        f"4. Format field `tanggal` WAJIB `YYYY-MM-DD HH:MM WIB`. Jika tanggal/waktu tidak disebut oleh pengguna, gunakan persis `{received_at_wib}`. Jika hanya tanggal yang disebut (misal 'kemarin') tanpa jam, gunakan tanggal tersebut dengan jam dan menit dari `{received_at_wib}`.\n"
        "5. Jika pesan tidak mengandung pengeluaran atau nominal tidak jelas, kembalikan daftar kosong.\n\n"
        f"Pesan pengguna:\n{text}"
    )

    response = await client.aio.models.generate_content(
        model=MODEL_NAME,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=TransactionListResponse,
            temperature=0.1,
        ),
    )

    parsed: TransactionListResponse
    if isinstance(response.parsed, TransactionListResponse):
        parsed = response.parsed
    else:
        parsed = TransactionListResponse.model_validate_json(response.text or '{"transactions": []}')

    results: list[dict[str, object]] = []
    for tx in parsed.transactions:
        item_name = tx.item.strip()
        if not item_name or tx.nominal <= 0:
            continue
        results.append(
            {
                "item": item_name,
                "nominal": int(tx.nominal),
                "kategori": _normalize_category(tx.kategori),
                "tanggal": _normalize_datetime(tx.tanggal, received_at_wib),
            }
        )
    return results


async def parse_receipt_image(
    image_bytes: bytes,
    received_at_wib: str,
    mime_type: str = "image/jpeg",
    caption: str | None = None,
) -> dict[str, object] | None:
    """Membaca foto struk belanja menggunakan Gemini multimodal dan mengembalikan satu transaksi."""
    client = _get_client()

    caption_note = f"\nCatatan tambahan dari pengguna: {caption}" if caption else ""
    prompt = (
        f"Waktu saat pesan diterima adalah {received_at_wib} (zona waktu WIB / Asia/Jakarta).\n"
        "Kamu adalah asisten pencatat keuangan pribadi berbahasa Indonesia.\n"
        "Analisis gambar berikut. Jika gambar adalah struk belanja, nota, invoice, atau bukti pembayaran:\n"
        "1. Set is_receipt = true.\n"
        "2. Ekstrak nama toko/merchant dan ringkasan item utama pada field `item` (singkat dan jelas, misal: 'Alfamart - Susu & Roti' atau 'Pertamina - Pertamax').\n"
        "3. Ekstrak TOTAL BAYAR akhir (Grand Total / Total Pembayaran) dalam Rupiah sebagai integer positif pada field `nominal`.\n"
        "4. Tentukan kategori paling sesuai hanya dari: Makan/Minum, Transportasi, Belanja, Tagihan, Hiburan, Lainnya.\n"
        f"5. Ekstrak tanggal beserta jam dan menit transaksi yang tertera pada struk dalam format `YYYY-MM-DD HH:MM WIB`. Jika struk hanya menampilkan tanggal tanpa jam/menit, gabungkan tanggal struk dengan jam dan menit dari `{received_at_wib}`. Jika tanggal dan waktu tidak terlihat pada struk, gunakan `{received_at_wib}`.\n"
        "Jika gambar BUKAN struk/bukti pembayaran atau total tidak terbaca, set is_receipt = false."
        f"{caption_note}"
    )

    image_part = types.Part.from_bytes(data=image_bytes, mime_type=mime_type)

    response = await client.aio.models.generate_content(
        model=MODEL_NAME,
        contents=[prompt, image_part],
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=ReceiptResponse,
            temperature=0.1,
        ),
    )

    parsed: ReceiptResponse
    if isinstance(response.parsed, ReceiptResponse):
        parsed = response.parsed
    else:
        parsed = ReceiptResponse.model_validate_json(response.text or '{"is_receipt": false}')

    if not parsed.is_receipt or parsed.nominal <= 0:
        return None

    item_name = parsed.item.strip() or "Belanja Struk"
    return {
        "item": item_name,
        "nominal": int(parsed.nominal),
        "kategori": _normalize_category(parsed.kategori),
        "tanggal": _normalize_datetime(parsed.tanggal, received_at_wib),
    }
