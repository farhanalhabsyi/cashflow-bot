"""Modul manajemen database multi-user (PostgreSQL Neon + fallback SQLite) untuk Bot Cashflow."""

from __future__ import annotations

import os
import sqlite3
import time
from contextlib import contextmanager
from typing import Any, Iterator
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:  # pragma: no cover - ditangani saat DATABASE_URL dipakai tanpa psycopg
    psycopg = None  # type: ignore[assignment]
    dict_row = None  # type: ignore[assignment]


def get_database_url(database_url: str | None = None) -> str:
    """Mengembalikan connection string PostgreSQL yang siap untuk Neon & serverless."""
    url = database_url if database_url is not None else os.getenv("DATABASE_URL", "")
    url = url.strip()
    if not url:
        return ""

    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://") :]

    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    query_params = dict(parse_qsl(parsed.query, keep_blank_values=True))

    # Neon mewajibkan TLS; tambahkan sslmode=require otomatis jika belum ada untuk host remote
    if host and host not in ("localhost", "127.0.0.1", "::1") and "sslmode" not in query_params:
        query_params["sslmode"] = "require"
        url = urlunparse(parsed._replace(query=urlencode(query_params)))

    return url


def get_db_path(db_path: str | None = None) -> str:
    """Mengembalikan path file SQLite lokal dari argumen atau env DB_PATH."""
    return db_path if db_path is not None else os.getenv("DB_PATH", "cashflow.db")


def is_postgres(db_path: str | None = None, database_url: str | None = None) -> bool:
    """Menentukan apakah koneksi menggunakan PostgreSQL (Neon) atau fallback SQLite."""
    if db_path is not None:
        return False
    if get_database_url(database_url):
        return True
    if os.getenv("VERCEL"):
        raise RuntimeError(
            "DATABASE_URL wajib diatur di Environment Variables Vercel untuk menggunakan PostgreSQL Neon."
        )
    return False


def get_backend_description(db_path: str | None = None, database_url: str | None = None) -> str:
    """Mengembalikan deskripsi aman backend database aktif (tanpa kredensial)."""
    if is_postgres(db_path=db_path, database_url=database_url):
        return "PostgreSQL (DATABASE_URL)"
    return f"SQLite ({get_db_path(db_path)})"


@contextmanager
def _get_sqlite_connection(db_path: str | None = None) -> Iterator[sqlite3.Connection]:
    """Membuka koneksi SQLite dengan auto-commit/rollback dan penutupan otomatis."""
    conn = sqlite3.connect(get_db_path(db_path))
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@contextmanager
def _get_pg_connection(database_url: str | None = None) -> Iterator[Any]:
    """Membuka dan menutup koneksi PostgreSQL (Neon) secara aman untuk serverless & cold start."""
    if psycopg is None or dict_row is None:
        raise RuntimeError(
            "Library 'psycopg[binary]' belum terinstal. Jalankan: pip install psycopg[binary]"
        )

    url = get_database_url(database_url)
    if not url:
        raise ValueError("DATABASE_URL kosong atau belum diatur.")

    # Buka koneksi baru per operasi dengan retry ringan untuk cold start Neon scale-to-zero
    # dan prepare_threshold=None agar aman di Neon PgBouncer (-pooler).
    conn = None
    last_error: Exception | None = None
    for attempt in range(2):
        try:
            conn = psycopg.connect(
                url,
                row_factory=dict_row,
                connect_timeout=30,
                prepare_threshold=None,
            )
            break
        except psycopg.OperationalError as exc:
            last_error = exc
            if attempt == 0:
                time.sleep(0.5)
                continue
            raise

    if conn is None:  # pragma: no cover - defensive guard
        raise last_error or RuntimeError("Gagal membuka koneksi PostgreSQL.")

    try:
        yield conn
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        try:
            conn.close()
        except Exception:
            pass


def init_db(db_path: str | None = None, database_url: str | None = None) -> None:
    """Inisialisasi tabel transactions dan indeks per user_id."""
    if is_postgres(db_path=db_path, database_url=database_url):
        with _get_pg_connection(database_url) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS transactions (
                        id BIGSERIAL PRIMARY KEY,
                        user_id BIGINT NOT NULL,
                        item TEXT NOT NULL,
                        nominal BIGINT NOT NULL,
                        kategori TEXT NOT NULL,
                        tanggal TEXT NOT NULL,
                        created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
                    )
                    """
                )
                cur.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_transactions_user_date
                    ON transactions (user_id, tanggal)
                    """
                )
        return

    with _get_sqlite_connection(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                item TEXT NOT NULL,
                nominal INTEGER NOT NULL,
                kategori TEXT NOT NULL,
                tanggal TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_transactions_user_date
            ON transactions (user_id, tanggal)
            """
        )


def add_transaction(
    user_id: int,
    item: str,
    nominal: int,
    kategori: str,
    tanggal: str,
    db_path: str | None = None,
    database_url: str | None = None,
) -> int:
    """Menyimpan satu transaksi milik user tertentu dan mengembalikan ID barisnya."""
    if is_postgres(db_path=db_path, database_url=database_url):
        with _get_pg_connection(database_url) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO transactions (user_id, item, nominal, kategori, tanggal)
                    VALUES (%s, %s, %s, %s, %s)
                    RETURNING id
                    """,
                    (user_id, item, int(nominal), kategori, tanggal),
                )
                row = cur.fetchone()
                return int(row["id"])

    with _get_sqlite_connection(db_path) as conn:
        cursor = conn.execute(
            """
            INSERT INTO transactions (user_id, item, nominal, kategori, tanggal)
            VALUES (?, ?, ?, ?, ?)
            """,
            (user_id, item, int(nominal), kategori, tanggal),
        )
        return int(cursor.lastrowid)


def add_transactions(
    user_id: int,
    transactions: list[dict[str, Any]],
    db_path: str | None = None,
    database_url: str | None = None,
) -> list[int]:
    """Menyimpan beberapa transaksi sekaligus dalam satu transaksi database."""
    inserted_ids: list[int] = []

    if is_postgres(db_path=db_path, database_url=database_url):
        with _get_pg_connection(database_url) as conn:
            with conn.cursor() as cur:
                for tx in transactions:
                    cur.execute(
                        """
                        INSERT INTO transactions (user_id, item, nominal, kategori, tanggal)
                        VALUES (%s, %s, %s, %s, %s)
                        RETURNING id
                        """,
                        (
                            user_id,
                            tx["item"],
                            int(tx["nominal"]),
                            tx["kategori"],
                            tx["tanggal"],
                        ),
                    )
                    row = cur.fetchone()
                    inserted_ids.append(int(row["id"]))
        return inserted_ids

    with _get_sqlite_connection(db_path) as conn:
        for tx in transactions:
            cursor = conn.execute(
                """
                INSERT INTO transactions (user_id, item, nominal, kategori, tanggal)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    user_id,
                    tx["item"],
                    int(tx["nominal"]),
                    tx["kategori"],
                    tx["tanggal"],
                ),
            )
            inserted_ids.append(int(cursor.lastrowid))
    return inserted_ids


def get_summary(
    user_id: int,
    today_str: str,
    month_prefix: str,
    db_path: str | None = None,
    database_url: str | None = None,
) -> dict[str, Any]:
    """Mengambil ringkasan pengeluaran hari ini dan bulan ini khusus milik user_id."""
    if is_postgres(db_path=db_path, database_url=database_url):
        with _get_pg_connection(database_url) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT kategori, SUM(nominal) AS total
                    FROM transactions
                    WHERE user_id = %s AND tanggal LIKE %s
                    GROUP BY kategori
                    ORDER BY total DESC, kategori ASC
                    """,
                    (user_id, f"{today_str}%"),
                )
                today_rows = cur.fetchall()

                cur.execute(
                    """
                    SELECT kategori, SUM(nominal) AS total
                    FROM transactions
                    WHERE user_id = %s AND tanggal LIKE %s
                    GROUP BY kategori
                    ORDER BY total DESC, kategori ASC
                    """,
                    (user_id, f"{month_prefix}%"),
                )
                month_rows = cur.fetchall()
    else:
        with _get_sqlite_connection(db_path) as conn:
            today_rows = conn.execute(
                """
                SELECT kategori, SUM(nominal) AS total
                FROM transactions
                WHERE user_id = ? AND tanggal LIKE ?
                GROUP BY kategori
                ORDER BY total DESC, kategori ASC
                """,
                (user_id, f"{today_str}%"),
            ).fetchall()

            month_rows = conn.execute(
                """
                SELECT kategori, SUM(nominal) AS total
                FROM transactions
                WHERE user_id = ? AND tanggal LIKE ?
                GROUP BY kategori
                ORDER BY total DESC, kategori ASC
                """,
                (user_id, f"{month_prefix}%"),
            ).fetchall()

    today_by_category = [(row["kategori"], int(row["total"])) for row in today_rows]
    month_by_category = [(row["kategori"], int(row["total"])) for row in month_rows]

    return {
        "today_total": sum(amount for _, amount in today_by_category),
        "today_by_category": today_by_category,
        "month_total": sum(amount for _, amount in month_by_category),
        "month_by_category": month_by_category,
    }


def delete_last_transaction(
    user_id: int,
    db_path: str | None = None,
    database_url: str | None = None,
) -> dict[str, Any] | None:
    """Menghapus transaksi terakhir milik user_id dan mengembalikan data yang dihapus."""
    if is_postgres(db_path=db_path, database_url=database_url):
        with _get_pg_connection(database_url) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    DELETE FROM transactions
                    WHERE id = (
                        SELECT id
                        FROM transactions
                        WHERE user_id = %s
                        ORDER BY id DESC
                        LIMIT 1
                    )
                    AND user_id = %s
                    RETURNING id, user_id, item, nominal, kategori, tanggal
                    """,
                    (user_id, user_id),
                )
                row = cur.fetchone()
                return dict(row) if row is not None else None

    with _get_sqlite_connection(db_path) as conn:
        row = conn.execute(
            """
            SELECT id, user_id, item, nominal, kategori, tanggal
            FROM transactions
            WHERE user_id = ?
            ORDER BY id DESC
            LIMIT 1
            """,
            (user_id,),
        ).fetchone()

        if row is None:
            return None

        conn.execute(
            "DELETE FROM transactions WHERE id = ? AND user_id = ?",
            (row["id"], user_id),
        )
        return dict(row)
