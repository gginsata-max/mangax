"""library.db SQLite sema yonetimi, disk senkronizasyonu ve okuma ilerlemesi."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
from pathlib import Path
from typing import Any

from .config import (
    _LANG_TITLE_RE,
    _chapter_number_from_stem,
    _chapter_sort_key,
    _is_lang_dir,
    _safe_dir_name,
    _slugify,
    _utcnow_iso,
    resolve_db_path,
    resolve_library_root,
)
from .info_txt import parse_info_txt

SCHEMA_VERSION = 4


def iter_library_groups(library_root: Path) -> list[tuple[str, Path, list[Path]]]:
    """Kutuphane kokunu tarar; her seri klasorunu TEK seri olarak (baslik, seri_klasoru, pdf_listesi) dondurur."""
    groups: list[tuple[str, Path, list[Path]]] = []
    if not library_root.is_dir():
        return groups
    for entry in sorted(library_root.iterdir(), key=lambda p: p.name.lower()):
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        pdfs: list[Path] = []
        pdfs.extend(sorted(entry.glob("*.pdf"), key=lambda p: _chapter_sort_key(p.stem)))
        for d in sorted(entry.iterdir(), key=lambda p: p.name.lower()):
            if _is_lang_dir(d):
                pdfs.extend(sorted(d.glob("*.pdf"), key=lambda p: _chapter_sort_key(p.stem)))
        if pdfs or (entry / "info.txt").is_file():
            groups.append((entry.name, entry, pdfs))
    return groups


def resolve_chapter_pdf(
    library_root: Path,
    manga_title: str,
    chapter_number: str,
    stored_path: str = "",
    lang: str = "",
) -> Path | None:
    m = _LANG_TITLE_RE.fullmatch(manga_title)
    if m:
        base_dir = library_root / _safe_dir_name(m.group(1))
        dirs = [base_dir / m.group(2).lower(), base_dir]
    else:
        base_dir = library_root / _safe_dir_name(manga_title)
        dirs = []
        if lang:
            dirs.append(base_dir / lang.lower())
        dirs.append(base_dir)
        if base_dir.is_dir():
            dirs += [d for d in sorted(base_dir.iterdir()) if _is_lang_dir(d) and d not in dirs]
    for base in dirs:
        for name in (f"{chapter_number}.pdf", f"chapter_{chapter_number}.pdf"):
            cand = base / name
            if cand.exists():
                return cand
    if stored_path:
        p = Path(stored_path)
        if p.exists():
            return p
    return None


def _connect_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def _migrate_chapters_table_if_needed(conn: sqlite3.Connection) -> None:
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='chapters'"
    ).fetchone()
    if row is None or not row["sql"]:
        return
    sql_text = str(row["sql"])
    if "UNIQUE (manga_id, lang, chapter_number)" in sql_text:
        return

    # Veri ve reading_progress foreign key iliskisini bozmadan chapters tablosunu yenile
    conn.execute("PRAGMA foreign_keys=OFF;")
    try:
        conn.executescript(
            """
            CREATE TABLE chapters_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                manga_id INTEGER NOT NULL REFERENCES mangas(id) ON DELETE CASCADE,
                chapter_number VARCHAR(32) NOT NULL,
                chapter_sort FLOAT NOT NULL DEFAULT 0.0,
                lang VARCHAR(16) NOT NULL DEFAULT 'tr',
                volume VARCHAR(32) NOT NULL DEFAULT '',
                title VARCHAR(256) NOT NULL DEFAULT '',
                release_date VARCHAR(64) NOT NULL DEFAULT '',
                censorship_status VARCHAR(32) NOT NULL DEFAULT 'denetlenemedi',
                tags TEXT NOT NULL DEFAULT '',
                file_size INTEGER NOT NULL DEFAULT 0,
                sha256 VARCHAR(64) NOT NULL DEFAULT '',
                rel_path VARCHAR(512) NOT NULL DEFAULT '',
                file_missing BOOLEAN NOT NULL DEFAULT 0,
                source_chapter_id VARCHAR(128) NOT NULL DEFAULT '',
                source_url VARCHAR(512) NOT NULL DEFAULT '',
                page_count INTEGER NOT NULL DEFAULT 0,
                orig_pdf_path VARCHAR(512) NOT NULL DEFAULT '',
                tr_pdf_path VARCHAR(512) NOT NULL DEFAULT '',
                library_pdf_path VARCHAR(512) NOT NULL DEFAULT '',
                transcript_path VARCHAR(512) NOT NULL DEFAULT '',
                download_status VARCHAR(32) NOT NULL DEFAULT 'pending',
                translation_status VARCHAR(32) NOT NULL DEFAULT 'pending',
                qc_status VARCHAR(32) NOT NULL DEFAULT 'pending',
                qc_notes TEXT NOT NULL DEFAULT '',
                updated_at DATETIME NOT NULL,
                UNIQUE (manga_id, lang, chapter_number)
            );
            INSERT INTO chapters_new (
                id, manga_id, chapter_number, chapter_sort, lang, title,
                source_chapter_id, source_url, page_count,
                orig_pdf_path, tr_pdf_path, library_pdf_path, transcript_path,
                download_status, translation_status, qc_status, qc_notes, updated_at
            )
            SELECT
                id, manga_id, chapter_number, chapter_sort, 'tr', title,
                source_chapter_id, source_url, page_count,
                orig_pdf_path, tr_pdf_path, library_pdf_path, transcript_path,
                download_status, translation_status, qc_status, qc_notes, updated_at
            FROM chapters;
            DROP TABLE chapters;
            ALTER TABLE chapters_new RENAME TO chapters;
            """
        )
    finally:
        conn.execute("PRAGMA foreign_keys=ON;")


def init_reader_db(db_path: str | Path | None = None) -> Path:
    target = resolve_db_path(db_path)
    with _connect_db(target) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS schema_meta (
                key VARCHAR(64) PRIMARY KEY,
                value VARCHAR(256) NOT NULL
            );
            CREATE TABLE IF NOT EXISTS mangas (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                slug VARCHAR(128) NOT NULL UNIQUE,
                seri_id VARCHAR(128) NOT NULL DEFAULT '',
                title VARCHAR(256) NOT NULL,
                revision INTEGER NOT NULL DEFAULT 0,
                alt_titles TEXT NOT NULL DEFAULT '',
                author VARCHAR(256) NOT NULL DEFAULT '',
                artist VARCHAR(256) NOT NULL DEFAULT '',
                categories TEXT NOT NULL DEFAULT '',
                tags TEXT NOT NULL DEFAULT '',
                original_lang VARCHAR(16) NOT NULL DEFAULT 'ja',
                publication_status VARCHAR(32) NOT NULL DEFAULT 'bilinmiyor',
                delayed VARCHAR(32) NOT NULL DEFAULT 'hayir',
                next_chapter_date VARCHAR(64) NOT NULL DEFAULT '',
                final_released VARCHAR(32) NOT NULL DEFAULT 'bilinmiyor',
                last_checked_at VARCHAR(64) NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT '',
                announcements_json TEXT NOT NULL DEFAULT '[]',
                related_json TEXT NOT NULL DEFAULT '[]',
                is_deleted BOOLEAN NOT NULL DEFAULT 0,
                source_type VARCHAR(32) NOT NULL DEFAULT 'local',
                source_id VARCHAR(128) NOT NULL DEFAULT '',
                source_url VARCHAR(512) NOT NULL DEFAULT '',
                source_lang VARCHAR(16) NOT NULL DEFAULT 'en',
                target_lang VARCHAR(16) NOT NULL DEFAULT 'tr',
                library_dir VARCHAR(512) NOT NULL DEFAULT '',
                status VARCHAR(32) NOT NULL DEFAULT 'active',
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL
            );
            CREATE TABLE IF NOT EXISTS chapters (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                manga_id INTEGER NOT NULL REFERENCES mangas(id) ON DELETE CASCADE,
                chapter_number VARCHAR(32) NOT NULL,
                chapter_sort FLOAT NOT NULL DEFAULT 0.0,
                lang VARCHAR(16) NOT NULL DEFAULT 'tr',
                volume VARCHAR(32) NOT NULL DEFAULT '',
                title VARCHAR(256) NOT NULL DEFAULT '',
                release_date VARCHAR(64) NOT NULL DEFAULT '',
                censorship_status VARCHAR(32) NOT NULL DEFAULT 'denetlenemedi',
                tags TEXT NOT NULL DEFAULT '',
                file_size INTEGER NOT NULL DEFAULT 0,
                sha256 VARCHAR(64) NOT NULL DEFAULT '',
                rel_path VARCHAR(512) NOT NULL DEFAULT '',
                file_missing BOOLEAN NOT NULL DEFAULT 0,
                source_chapter_id VARCHAR(128) NOT NULL DEFAULT '',
                source_url VARCHAR(512) NOT NULL DEFAULT '',
                page_count INTEGER NOT NULL DEFAULT 0,
                orig_pdf_path VARCHAR(512) NOT NULL DEFAULT '',
                tr_pdf_path VARCHAR(512) NOT NULL DEFAULT '',
                library_pdf_path VARCHAR(512) NOT NULL DEFAULT '',
                transcript_path VARCHAR(512) NOT NULL DEFAULT '',
                download_status VARCHAR(32) NOT NULL DEFAULT 'pending',
                translation_status VARCHAR(32) NOT NULL DEFAULT 'pending',
                qc_status VARCHAR(32) NOT NULL DEFAULT 'pending',
                qc_notes TEXT NOT NULL DEFAULT '',
                updated_at DATETIME NOT NULL,
                UNIQUE (manga_id, lang, chapter_number)
            );
            CREATE TABLE IF NOT EXISTS reading_progress (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                manga_id INTEGER NOT NULL REFERENCES mangas(id) ON DELETE CASCADE,
                chapter_id INTEGER NOT NULL UNIQUE REFERENCES chapters(id) ON DELETE CASCADE,
                current_page INTEGER NOT NULL DEFAULT 1,
                total_pages INTEGER NOT NULL DEFAULT 0,
                is_completed BOOLEAN NOT NULL DEFAULT 0,
                last_read_at DATETIME NOT NULL
            );
            CREATE TABLE IF NOT EXISTS vault_auth (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                salt_hex VARCHAR(64) NOT NULL,
                hash_hex VARCHAR(128) NOT NULL,
                scrypt_n INTEGER NOT NULL DEFAULT 16384,
                scrypt_r INTEGER NOT NULL DEFAULT 8,
                scrypt_p INTEGER NOT NULL DEFAULT 1,
                updated_at DATETIME NOT NULL
            );
            CREATE TABLE IF NOT EXISTS vault_rules (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                rule_type VARCHAR(16) NOT NULL,
                target VARCHAR(256) NOT NULL,
                created_at DATETIME NOT NULL,
                UNIQUE (rule_type, target)
            );
            """
        )

        m_cols = {row[1] for row in conn.execute("PRAGMA table_info(mangas)").fetchall()}
        manga_alters = {
            "seri_id": "VARCHAR(128) NOT NULL DEFAULT ''",
            "revision": "INTEGER NOT NULL DEFAULT 0",
            "alt_titles": "TEXT NOT NULL DEFAULT ''",
            "author": "VARCHAR(256) NOT NULL DEFAULT ''",
            "artist": "VARCHAR(256) NOT NULL DEFAULT ''",
            "categories": "TEXT NOT NULL DEFAULT ''",
            "tags": "TEXT NOT NULL DEFAULT ''",
            "original_lang": "VARCHAR(16) NOT NULL DEFAULT 'ja'",
            "publication_status": "VARCHAR(32) NOT NULL DEFAULT 'bilinmiyor'",
            "delayed": "VARCHAR(32) NOT NULL DEFAULT 'hayir'",
            "next_chapter_date": "VARCHAR(64) NOT NULL DEFAULT ''",
            "final_released": "VARCHAR(32) NOT NULL DEFAULT 'bilinmiyor'",
            "last_checked_at": "VARCHAR(64) NOT NULL DEFAULT ''",
            "notes": "TEXT NOT NULL DEFAULT ''",
            "announcements_json": "TEXT NOT NULL DEFAULT '[]'",
            "related_json": "TEXT NOT NULL DEFAULT '[]'",
            "is_deleted": "BOOLEAN NOT NULL DEFAULT 0",
        }
        for cname, cdef in manga_alters.items():
            if cname not in m_cols:
                conn.execute(f"ALTER TABLE mangas ADD COLUMN {cname} {cdef}")

        _migrate_chapters_table_if_needed(conn)
        c_cols = {row[1] for row in conn.execute("PRAGMA table_info(chapters)").fetchall()}
        ch_alters = {
            "lang": "VARCHAR(16) NOT NULL DEFAULT 'tr'",
            "volume": "VARCHAR(32) NOT NULL DEFAULT ''",
            "release_date": "VARCHAR(64) NOT NULL DEFAULT ''",
            "censorship_status": "VARCHAR(32) NOT NULL DEFAULT 'denetlenemedi'",
            "tags": "TEXT NOT NULL DEFAULT ''",
            "file_size": "INTEGER NOT NULL DEFAULT 0",
            "sha256": "VARCHAR(64) NOT NULL DEFAULT ''",
            "rel_path": "VARCHAR(512) NOT NULL DEFAULT ''",
            "file_missing": "BOOLEAN NOT NULL DEFAULT 0",
        }
        for cname, cdef in ch_alters.items():
            if cname not in c_cols:
                conn.execute(f"ALTER TABLE chapters ADD COLUMN {cname} {cdef}")

        conn.execute(
            "INSERT INTO schema_meta (key, value) VALUES ('schema_version', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (str(SCHEMA_VERSION),),
        )
        conn.commit()
    return target


def apply_parsed_info_to_db(
    conn: sqlite3.Connection,
    parsed: dict[str, Any],
    series_dir: Path,
    *,
    allow_restore: bool = False,
) -> dict[str, Any]:
    """Dogrulanmis info.txt icerigini library.db'ye isler; eski revizyon yeni bilgiyi ezmez."""
    now = _utcnow_iso()
    seri = parsed["seri"]
    seri_id = seri["seri_id"]
    title = seri["ad"]
    rev = int(parsed["revision"])

    row = conn.execute("SELECT * FROM mangas WHERE seri_id = ?", (seri_id,)).fetchone()
    if row is None:
        slug = _slugify(title)
        row = conn.execute("SELECT * FROM mangas WHERE title = ? OR slug = ?", (title, slug)).fetchone()

    tag_rules_cf = {
        str(r["target"]).strip().casefold()
        for r in conn.execute("SELECT target FROM vault_rules WHERE rule_type = 'tag'").fetchall()
    }

    if row is not None:
        if bool(row["is_deleted"]) and not allow_restore:
            return {"manga_id": int(row["id"]), "seri_id": seri_id, "restore_required": True, "skipped_older_revision": False}
        if int(row["revision"] or 0) > rev:
            return {"manga_id": int(row["id"]), "seri_id": seri_id, "restore_required": False, "skipped_older_revision": True}
        manga_id = int(row["id"])
        old_m_tags = {t.casefold() for t in parse_tag_list(str(row["tags"] or ""))}
        new_m_tags = {t.casefold() for t in parse_tag_list(str(seri.get("etiketler", "")))}
        if (old_m_tags & tag_rules_cf) and not (new_m_tags & tag_rules_cf):
            conn.execute(
                "INSERT OR IGNORE INTO vault_rules (rule_type, target, created_at) VALUES ('series', ?, ?)",
                (seri_id or f"id:{manga_id}", now),
            )
        conn.execute(
            """
            UPDATE mangas
            SET seri_id = ?, title = ?, revision = ?, alt_titles = ?, author = ?, artist = ?,
                categories = ?, tags = ?, original_lang = ?, publication_status = ?,
                delayed = ?, next_chapter_date = ?, final_released = ?, last_checked_at = ?,
                notes = ?, announcements_json = ?, related_json = ?, is_deleted = 0,
                library_dir = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                seri_id,
                title,
                rev,
                seri.get("diger_adlar", ""),
                seri.get("yazar", ""),
                seri.get("cizer", ""),
                seri.get("kategoriler", ""),
                seri.get("etiketler", ""),
                seri.get("orijinal_dil", "ja"),
                parsed["durum"].get("yayin_durumu", "bilinmiyor"),
                parsed["durum"].get("ertelendi", "hayir"),
                parsed["durum"].get("sonraki_bolum_tarihi", ""),
                parsed["durum"].get("final_yayinlandi", "bilinmiyor"),
                parsed["durum"].get("son_kontrol", ""),
                parsed.get("notlar", ""),
                json.dumps(parsed.get("duyurular", []), ensure_ascii=False),
                json.dumps(parsed.get("iliskili", []), ensure_ascii=False),
                str(series_dir),
                now,
                manga_id,
            ),
        )
    else:
        slug = _slugify(title)
        base_slug = slug
        idx = 2
        while conn.execute("SELECT 1 FROM mangas WHERE slug = ?", (slug,)).fetchone():
            slug = f"{base_slug}_{idx}"
            idx += 1
        cur = conn.execute(
            """
            INSERT INTO mangas (
                slug, seri_id, title, revision, alt_titles, author, artist, categories, tags,
                original_lang, publication_status, delayed, next_chapter_date, final_released,
                last_checked_at, notes, announcements_json, related_json, is_deleted,
                source_type, source_id, source_url, source_lang, target_lang, library_dir,
                status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'local', '', '', 'en', 'tr', ?, 'active', ?, ?)
            """,
            (
                slug,
                seri_id,
                title,
                rev,
                seri.get("diger_adlar", ""),
                seri.get("yazar", ""),
                seri.get("cizer", ""),
                seri.get("kategoriler", ""),
                seri.get("etiketler", ""),
                seri.get("orijinal_dil", "ja"),
                parsed["durum"].get("yayin_durumu", "bilinmiyor"),
                parsed["durum"].get("ertelendi", "hayir"),
                parsed["durum"].get("sonraki_bolum_tarihi", ""),
                parsed["durum"].get("final_yayinlandi", "bilinmiyor"),
                parsed["durum"].get("son_kontrol", ""),
                parsed.get("notlar", ""),
                json.dumps(parsed.get("duyurular", []), ensure_ascii=False),
                json.dumps(parsed.get("iliskili", []), ensure_ascii=False),
                str(series_dir),
                now,
                now,
            ),
        )
        manga_id = int(cur.lastrowid)

    for b in parsed.get("bolumler", []):
        ch_num = b["bolum"]
        lang = (b.get("dil") or "tr").lower()
        rel_path = b.get("dosya") or ""
        abs_pdf = (series_dir / rel_path) if rel_path else None
        is_missing = 0 if (abs_pdf is not None and abs_pdf.is_file() and abs_pdf.stat().st_size > 0) else 1
        lib_pdf = str(abs_pdf) if (abs_pdf is not None and abs_pdf.is_file()) else ""
        tags_str = "; ".join(b.get("etiketler", []))

        existing = conn.execute(
            "SELECT id, tags FROM chapters WHERE manga_id = ? AND lang = ? AND chapter_number = ?",
            (manga_id, lang, ch_num),
        ).fetchone()
        if existing is None:
            conn.execute(
                """
                INSERT INTO chapters (
                    manga_id, chapter_number, chapter_sort, lang, volume, title,
                    release_date, censorship_status, tags, file_size, sha256, rel_path,
                    file_missing, library_pdf_path, download_status, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    manga_id,
                    ch_num,
                    _chapter_sort_key(ch_num),
                    lang,
                    b.get("cilt", ""),
                    f"Bölüm {ch_num}",
                    b.get("yayin_tarihi", ""),
                    b.get("sansur", "denetlenemedi"),
                    tags_str,
                    int(b.get("boyut") or 0),
                    b.get("sha256", ""),
                    rel_path,
                    is_missing,
                    lib_pdf,
                    b.get("durum", "tamamlandi"),
                    now,
                ),
            )
        else:
            old_c_tags = {t.casefold() for t in parse_tag_list(str(existing["tags"] or ""))}
            new_c_tags = {t.casefold() for t in parse_tag_list(tags_str)}
            if (old_c_tags & tag_rules_cf) and not (new_c_tags & tag_rules_cf):
                conn.execute(
                    "INSERT OR IGNORE INTO vault_rules (rule_type, target, created_at) VALUES ('chapter', ?, ?)",
                    (f"id:{int(existing['id'])}", now),
                )
            conn.execute(
                """
                UPDATE chapters
                SET volume = ?, release_date = ?, censorship_status = ?, tags = ?,
                    file_size = ?, sha256 = ?, rel_path = ?, file_missing = ?,
                    library_pdf_path = CASE WHEN ? != '' THEN ? ELSE library_pdf_path END,
                    download_status = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    b.get("cilt", ""),
                    b.get("yayin_tarihi", ""),
                    b.get("sansur", "denetlenemedi"),
                    tags_str,
                    int(b.get("boyut") or 0),
                    b.get("sha256", ""),
                    rel_path,
                    is_missing,
                    lib_pdf,
                    lib_pdf,
                    b.get("durum", "tamamlandi"),
                    now,
                    int(existing["id"]),
                ),
            )

    return {"manga_id": manga_id, "seri_id": seri_id, "restore_required": False, "skipped_older_revision": False}


def sync_disk_library(library_root: Path, db_path: Path) -> dict[str, int]:
    """Ana Manga klasorunu tarar; eksik manga/bolumleri DB'ye ekler, silinmis seriyi geri getirmez."""
    target = init_reader_db(db_path)
    added_mangas = 0
    added_chapters = 0
    if not library_root.is_dir():
        return {"added_mangas": 0, "added_chapters": 0}

    now = _utcnow_iso()
    with _connect_db(target) as conn:
        for title, entry, pdfs in iter_library_groups(library_root):
            info_file = entry / "info.txt"
            parsed_info: dict[str, Any] | None = None
            if info_file.is_file():
                try:
                    parsed_info = parse_info_txt(info_file.read_text(encoding="utf-8"))
                except Exception:
                    parsed_info = None

            if parsed_info is not None:
                ex_by_sid = conn.execute(
                    "SELECT id, is_deleted FROM mangas WHERE seri_id = ?", (parsed_info["seri_id"],)
                ).fetchone()
                if ex_by_sid is not None and bool(ex_by_sid["is_deleted"]):
                    continue
                res_info = apply_parsed_info_to_db(conn, parsed_info, entry, allow_restore=False)
                if res_info.get("restore_required"):
                    continue
                if ex_by_sid is None:
                    # Yeni seri eklenmis olabilir
                    pass

            slug = _slugify(title)
            row = None
            if parsed_info is not None:
                row = conn.execute("SELECT id, is_deleted FROM mangas WHERE seri_id = ?", (parsed_info["seri_id"],)).fetchone()
            if row is None:
                row = conn.execute(
                    "SELECT id, is_deleted FROM mangas WHERE title = ? OR slug = ?", (title, slug)
                ).fetchone()

            if row is None:
                base_slug = slug
                idx = 2
                while conn.execute("SELECT 1 FROM mangas WHERE slug = ?", (slug,)).fetchone():
                    slug = f"{base_slug}_{idx}"
                    idx += 1
                cur = conn.execute(
                    """
                    INSERT INTO mangas
                        (slug, title, source_type, source_id, source_url,
                         source_lang, target_lang, library_dir, status, created_at, updated_at)
                    VALUES (?, ?, 'local', '', '', 'en', 'tr', ?, 'active', ?, ?)
                    """,
                    (slug, title, str(entry), now, now),
                )
                manga_id = int(cur.lastrowid)
                added_mangas += 1
            else:
                if bool(row["is_deleted"]):
                    continue
                manga_id = int(row["id"])

            for pdf_file in pdfs:
                ch_num = _chapter_number_from_stem(pdf_file.stem)
                lang = pdf_file.parent.name.lower() if (pdf_file.parent != entry and _is_lang_dir(pdf_file.parent)) else "tr"
                existing_ch = conn.execute(
                    "SELECT id FROM chapters WHERE manga_id = ? AND lang = ? AND chapter_number = ?",
                    (manga_id, lang, ch_num),
                ).fetchone()
                if existing_ch is not None:
                    continue
                conn.execute(
                    """
                    INSERT INTO chapters
                        (manga_id, chapter_number, chapter_sort, lang, title,
                         source_chapter_id, source_url, page_count,
                         orig_pdf_path, tr_pdf_path, library_pdf_path, transcript_path,
                         download_status, translation_status, qc_status, qc_notes, updated_at)
                    VALUES (?, ?, ?, ?, ?, '', '', 0, '', '', ?, '', 'completed', 'pending', 'pending', '', ?)
                    """,
                    (
                        manga_id,
                        ch_num,
                        _chapter_sort_key(ch_num),
                        lang,
                        f"Bölüm {ch_num}",
                        str(pdf_file),
                        now,
                    ),
                )
                added_chapters += 1
        conn.commit()
    return {"added_mangas": added_mangas, "added_chapters": added_chapters}


def save_reading_progress(
    chapter_id: int,
    current_page: int,
    total_pages: int,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Kalinan sayfa ve bolumu dogrudan library.db'ye kaydeder."""
    target = init_reader_db(db_path)
    now = _utcnow_iso()
    is_completed = 1 if (total_pages > 0 and current_page >= total_pages) else 0
    with _connect_db(target) as conn:
        row = conn.execute("SELECT manga_id FROM chapters WHERE id = ?", (chapter_id,)).fetchone()
        if row is None:
            raise ValueError(f"Bolum bulunamadi: {chapter_id}")
        manga_id = int(row["manga_id"])
        existing = conn.execute(
            "SELECT id FROM reading_progress WHERE chapter_id = ?", (chapter_id,)
        ).fetchone()
        if existing is None:
            conn.execute(
                """
                INSERT INTO reading_progress (manga_id, chapter_id, current_page, total_pages, is_completed, last_read_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (manga_id, chapter_id, current_page, total_pages, is_completed, now),
            )
        else:
            conn.execute(
                """
                UPDATE reading_progress
                SET current_page = ?, total_pages = ?, is_completed = ?, last_read_at = ?
                WHERE chapter_id = ?
                """,
                (current_page, total_pages, is_completed, now, chapter_id),
            )
        conn.commit()
    return {
        "manga_id": manga_id,
        "chapter_id": chapter_id,
        "current_page": current_page,
        "total_pages": total_pages,
        "is_completed": bool(is_completed),
    }


def delete_series(
    manga_id: int,
    db_path: str | Path | None,
    library_root: Path,
    *,
    delete_files: bool = False,
) -> dict[str, Any]:
    """Seriyi listeden kaldirir (is_deleted=1) ve istenirse yalnizca kutuphane icindeki klasorunu siler."""
    target = init_reader_db(db_path)
    lib_root_res = Path(library_root).expanduser().resolve()
    now = _utcnow_iso()
    deleted_dir = ""

    with _connect_db(target) as conn:
        row = conn.execute(
            "SELECT id, title, library_dir FROM mangas WHERE id = ?", (int(manga_id),)
        ).fetchone()
        if row is None:
            raise ValueError(f"Seri bulunamadi: {manga_id}")
        title = str(row["title"] or "")
        lib_dir_raw = str(row["library_dir"] or "").strip()

        conn.execute("DELETE FROM reading_progress WHERE manga_id = ?", (int(manga_id),))
        conn.execute(
            "UPDATE mangas SET is_deleted = 1, updated_at = ? WHERE id = ?",
            (now, int(manga_id)),
        )
        conn.commit()

    if delete_files:
        candidates: list[Path] = []
        if lib_dir_raw:
            candidates.append(Path(lib_dir_raw).expanduser().resolve())
        if title:
            candidates.append((lib_root_res / _safe_dir_name(title)).resolve())
        for cand in candidates:
            if not cand.exists() or cand == lib_root_res:
                continue
            try:
                cand.relative_to(lib_root_res)
            except ValueError:
                continue
            shutil.rmtree(cand, ignore_errors=True)
            deleted_dir = str(cand)
            break

    return {
        "manga_id": int(manga_id),
        "title": title,
        "deleted_files": bool(delete_files and deleted_dir),
        "deleted_dir": deleted_dir,
    }


def get_resume_target(
    db_path: str | Path | None = None,
    *,
    vault_unlocked: bool = False,
) -> dict[str, Any] | None:
    """En son okunan gecerli manga, bolum ve sayfa bilgisini getirir (kilitliyken gizlileri atlar)."""
    target = init_reader_db(db_path)
    lib_root = (
        resolve_library_root()
        if os.environ.get("MANGA_LIBRARY_ROOT", "").strip()
        else target.parent
    )
    hidden_manga_ids: set[int] = set()
    hidden_chapter_ids: set[int] = set()
    if not vault_unlocked:
        from .vault import get_hidden_scope

        scope = get_hidden_scope(target)
        hidden_manga_ids = scope["hidden_manga_ids"]
        hidden_chapter_ids = scope["hidden_chapter_ids"]

    with _connect_db(target) as conn:
        rows = conn.execute(
            """
            SELECT rp.manga_id, m.title AS manga_title, m.is_deleted, rp.chapter_id, c.chapter_number,
                   c.lang, c.library_pdf_path, rp.current_page, rp.total_pages
            FROM reading_progress rp
            JOIN mangas m ON m.id = rp.manga_id
            JOIN chapters c ON c.id = rp.chapter_id
            ORDER BY rp.last_read_at DESC
            """
        ).fetchall()
    for row in rows:
        if bool(row["is_deleted"]):
            continue
        if not vault_unlocked and (
            int(row["manga_id"]) in hidden_manga_ids
            or int(row["chapter_id"]) in hidden_chapter_ids
        ):
            continue
        pdf_path = resolve_chapter_pdf(
            lib_root, row["manga_title"], row["chapter_number"], row["library_pdf_path"], lang=row["lang"]
        )
        if pdf_path is not None:
            return {
                "manga_id": int(row["manga_id"]),
                "manga_title": row["manga_title"],
                "chapter_id": int(row["chapter_id"]),
                "chapter_number": row["chapter_number"],
                "pdf_path": str(pdf_path),
                "current_page": int(row["current_page"]),
                "total_pages": int(row["total_pages"]),
            }
    return None


def parse_tag_list(raw: str) -> list[str]:
    """';' veya ',' ile ayrilmis etiket metnini tekrarsiz, sirali listeye cevirir."""
    seen: set[str] = set()
    out: list[str] = []
    for part in str(raw or "").replace(",", ";").split(";"):
        t = part.strip()
        if not t:
            continue
        k = t.casefold()
        if k not in seen:
            seen.add(k)
            out.append(t)
    return out


def load_library_summary(
    db_path: str | Path | None = None,
    *,
    vault_unlocked: bool = False,
    only_hidden: bool = False,
) -> list[dict[str, Any]]:
    target = init_reader_db(db_path)
    if only_hidden and not vault_unlocked:
        return []

    from .vault import get_hidden_scope

    scope = get_hidden_scope(target)
    hidden_manga_ids: set[int] = scope["hidden_manga_ids"]
    hidden_chapter_ids: set[int] = scope["hidden_chapter_ids"]
    hidden_tags_cf: set[str] = scope["hidden_tags_cf"]

    with _connect_db(target) as conn:
        m_rows = conn.execute(
            """
            SELECT m.id, m.slug, m.seri_id, m.title, m.source_type, m.alt_titles,
                   m.author, m.artist, m.publication_status, m.delayed,
                   m.next_chapter_date, m.final_released, m.last_checked_at,
                   m.categories, m.tags, m.revision
            FROM mangas m
            WHERE m.is_deleted = 0
            ORDER BY m.title
            """
        ).fetchall()
        c_rows = conn.execute(
            """
            SELECT c.id, c.manga_id, c.tags, c.file_size, c.file_missing, c.download_status,
                   rp.id AS rp_id, rp.is_completed, rp.last_read_at
            FROM chapters c
            JOIN mangas m ON m.id = c.manga_id
            LEFT JOIN reading_progress rp ON rp.chapter_id = c.id
            WHERE m.is_deleted = 0
            """
        ).fetchall()

    chs_by_mid: dict[int, list[dict[str, Any]]] = {}
    for cr in c_rows:
        chs_by_mid.setdefault(int(cr["manga_id"]), []).append(dict(cr))

    result: list[dict[str, Any]] = []
    for r in m_rows:
        item = dict(r)
        mid = int(item["id"])
        is_hidden_series = mid in hidden_manga_ids
        if not vault_unlocked and is_hidden_series:
            continue

        all_chs = chs_by_mid.get(mid, [])
        hidden_ch_cnt = sum(1 for c in all_chs if int(c["id"]) in hidden_chapter_ids)
        if only_hidden and not is_hidden_series and hidden_ch_cnt == 0:
            continue

        visible_chs = all_chs if vault_unlocked else [c for c in all_chs if int(c["id"]) not in hidden_chapter_ids]
        item["chapter_count"] = len(visible_chs)
        item["completed_count"] = sum(1 for c in visible_chs if int(c.get("is_completed") or 0) == 1)
        item["started_count"] = sum(1 for c in visible_chs if c.get("rp_id") is not None)
        item["missing_count"] = sum(
            1 for c in visible_chs
            if int(c.get("file_missing") or 0) == 1 or str(c.get("download_status") or "") in ("kayip", "silindi")
        )
        item["warning_count"] = sum(
            1 for c in visible_chs
            if str(c.get("download_status") or "") in ("uyarili", "eksik_ceviri")
        )
        item["waiting_count"] = sum(
            1 for c in visible_chs
            if str(c.get("download_status") or "") == "sansursuz_bekliyor"
        )
        item["total_size"] = sum(int(c.get("file_size") or 0) for c in visible_chs)
        last_reads = [str(c["last_read_at"]) for c in visible_chs if c.get("last_read_at")]
        item["last_read_at"] = max(last_reads) if last_reads else None
        item["is_hidden"] = is_hidden_series
        item["hidden_chapter_count"] = hidden_ch_cnt if vault_unlocked else 0

        s_tags = parse_tag_list(str(item.get("tags", "")))
        if not vault_unlocked:
            s_tags = [t for t in s_tags if t.casefold() not in hidden_tags_cf]
            item["tags"] = "; ".join(s_tags)

        c_tags: list[str] = []
        for c in visible_chs:
            for tag in parse_tag_list(str(c.get("tags", ""))):
                if not vault_unlocked and tag.casefold() in hidden_tags_cf:
                    continue
                if all(tag.casefold() != x.casefold() for x in c_tags):
                    c_tags.append(tag)

        combined: list[str] = list(s_tags)
        for t in c_tags:
            if all(t.casefold() != x.casefold() for x in combined):
                combined.append(t)
        item["chapter_tags"] = "; ".join(c_tags)
        item["all_tags"] = combined
        result.append(item)
    return result


def list_all_library_tags(
    db_path: str | Path | None = None,
    *,
    vault_unlocked: bool = False,
) -> list[str]:
    """Kutuphanedeki silinmemis tum seri ve bolum etiketlerini alfabetik dondurur (kilitliyken gizlileri haric tutar)."""
    items = load_library_summary(db_path, vault_unlocked=vault_unlocked)
    seen: dict[str, str] = {}
    for item in items:
        for tag in item.get("all_tags", []):
            k = tag.casefold()
            if k not in seen:
                seen[k] = tag
    return sorted(seen.values(), key=lambda s: s.casefold())


def reading_fraction(current: int, total: int) -> float:
    """0.0-1.0 arasi okuma orani."""
    if total <= 0:
        return 0.0
    return max(0.0, min(1.0, float(current) / float(total)))


def filter_library(items: list[dict[str, Any]], query: str) -> list[dict[str, Any]]:
    """Baslik/slug icinde buyuk-kucuk harf duyarsiz arama."""
    q = (query or "").strip().casefold()
    if not q:
        return list(items)
    return [m for m in items if q in str(m.get("title", "")).casefold() or q in str(m.get("slug", "")).casefold()]


def filter_library_advanced(
    items: list[dict[str, Any]],
    *,
    query: str = "",
    selected_tags: list[str] | tuple[str, ...] | set[str] | None = None,
    tag_mode: str = "all",
    pub_status: str = "",
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Ad, yayin durumu ve coklu seri/bolum etiketi ile kutuphaneyi filtreler."""
    q = (query or "").strip().casefold()
    status_filter = (pub_status or "").strip().casefold()
    req_tags = [t.strip().casefold() for t in (selected_tags or []) if t and t.strip()]
    mode = "any" if str(tag_mode or "").strip().lower() == "any" else "all"

    ch_rows_by_mid: dict[int, list[dict[str, Any]]] = {}
    if req_tags and db_path is not None:
        target = init_reader_db(db_path)
        with _connect_db(target) as conn:
            for cr in conn.execute(
                "SELECT id, manga_id, chapter_number, lang, tags FROM chapters ORDER BY chapter_sort"
            ).fetchall():
                ch_rows_by_mid.setdefault(int(cr["manga_id"]), []).append(dict(cr))

    out: list[dict[str, Any]] = []
    for item in items:
        if status_filter and status_filter != "all":
            if str(item.get("publication_status", "")).strip().casefold() != status_filter:
                continue

        if q:
            haystack = " ".join(
                str(item.get(k, "") or "")
                for k in ("title", "slug", "alt_titles", "author", "artist", "categories", "tags", "chapter_tags")
            ).casefold()
            if q not in haystack:
                continue

        matched_ch_ids: list[int] = []
        matched_ch_nums: list[str] = []
        if req_tags:
            item_tags = {t.casefold() for t in item.get("all_tags", [])}
            if not item_tags:
                item_tags = {
                    t.casefold()
                    for t in parse_tag_list(str(item.get("tags", ""))) + parse_tag_list(str(item.get("chapter_tags", "")))
                }
            if mode == "any":
                if not any(rt in item_tags for rt in req_tags):
                    continue
            else:
                if not all(rt in item_tags for rt in req_tags):
                    continue

            mid = int(item.get("id") or 0)
            for cr in ch_rows_by_mid.get(mid, []):
                c_tag_set = {t.casefold() for t in parse_tag_list(str(cr.get("tags", "")))}
                if any(rt in c_tag_set for rt in req_tags):
                    matched_ch_ids.append(int(cr["id"]))
                    matched_ch_nums.append(str(cr["chapter_number"]))

        copy_item = dict(item)
        if req_tags:
            copy_item["matched_chapter_ids"] = matched_ch_ids
            copy_item["matched_chapter_numbers"] = matched_ch_nums
        out.append(copy_item)
    return out


def load_series_info_payload(
    manga_id: int,
    db_path: str | Path | None = None,
    *,
    vault_unlocked: bool = False,
) -> dict[str, Any]:
    """Info ekrani icin yalnizca library.db'den 6 duzenli bolum olusturur (cevrimdisi, kilit saygili)."""
    target = init_reader_db(db_path)
    hidden_manga_ids: set[int] = set()
    hidden_chapter_ids: set[int] = set()
    hidden_tags_cf: set[str] = set()
    if not vault_unlocked:
        from .vault import get_hidden_scope

        scope = get_hidden_scope(target)
        hidden_manga_ids = scope["hidden_manga_ids"]
        hidden_chapter_ids = scope["hidden_chapter_ids"]
        hidden_tags_cf = scope["hidden_tags_cf"]
        if int(manga_id) in hidden_manga_ids:
            raise PermissionError("Gizli seri bilgisi kilitliyken görüntülenemez.")

    with _connect_db(target) as conn:
        m = conn.execute("SELECT * FROM mangas WHERE id = ? AND is_deleted = 0", (manga_id,)).fetchone()
        if m is None:
            raise ValueError(f"Seri bulunamadi: {manga_id}")
        chapters = conn.execute(
            """
            SELECT id, chapter_number, lang, volume, release_date, censorship_status,
                   tags, file_size, file_missing, download_status, library_pdf_path
            FROM chapters
            WHERE manga_id = ?
            ORDER BY chapter_sort, lang
            """,
            (manga_id,),
        ).fetchall()

    try:
        raw_ann = json.loads(m["announcements_json"] or "[]")
        duyurular = raw_ann if isinstance(raw_ann, list) else []
    except Exception:
        duyurular = []
    duyurular_sorted = sorted(
        [d for d in duyurular if isinstance(d, dict)],
        key=lambda d: str(d.get("tarih", "")),
        reverse=True,
    )

    try:
        raw_rel = json.loads(m["related_json"] or "[]")
        iliskili = [r for r in raw_rel if isinstance(r, dict)] if isinstance(raw_rel, list) else []
    except Exception:
        iliskili = []

    visible_chapters = (
        chapters
        if vault_unlocked
        else [ch for ch in chapters if int(ch["id"]) not in hidden_chapter_ids]
    )

    mevcut: list[dict[str, Any]] = []
    eksik: list[dict[str, Any]] = []
    uyarili: list[dict[str, Any]] = []
    bekleyen: list[dict[str, Any]] = []
    for ch in visible_chapters:
        ch_d = dict(ch)
        if not vault_unlocked and ch_d.get("tags"):
            ch_d["tags"] = "; ".join(
                t for t in parse_tag_list(str(ch_d["tags"])) if t.casefold() not in hidden_tags_cf
            )
        d_status = str(ch_d.get("download_status") or "").strip().lower()
        missing_flag = bool(ch_d.get("file_missing"))
        if d_status == "sansursuz_bekliyor":
            bekleyen.append(ch_d)
        elif d_status in ("uyarili", "eksik_ceviri"):
            uyarili.append(ch_d)
        elif missing_flag or d_status in ("kayip", "silindi"):
            eksik.append(ch_d)
        else:
            mevcut.append(ch_d)

    tags_str = m["tags"] or ""
    if not vault_unlocked and tags_str:
        tags_str = "; ".join(
            t for t in parse_tag_list(tags_str) if t.casefold() not in hidden_tags_cf
        )

    return {
        "manga_id": int(m["id"]),
        "guncel_durum": {
            "yayin_durumu": m["publication_status"] or "bilinmiyor",
            "ertelendi": m["delayed"] or "hayir",
            "sonraki_bolum_tarihi": m["next_chapter_date"] or "",
            "final_yayinlandi": m["final_released"] or "bilinmiyor",
            "son_kontrol": m["last_checked_at"] or "",
        },
        "duyurular": duyurular_sorted,
        "kunye": {
            "seri_id": m["seri_id"] or "",
            "ad": m["title"] or "",
            "diger_adlar": m["alt_titles"] or "",
            "yazar": m["author"] or "",
            "cizer": m["artist"] or "",
            "kategoriler": m["categories"] or "",
            "etiketler": tags_str,
            "orijinal_dil": m["original_lang"] or "",
            "revizyon": int(m["revision"] or 0),
        },
        "iliskili": iliskili,
        "bolumlerim": {
            "mevcut": mevcut,
            "eksik": eksik,
            "uyarili": uyarili,
            "bekleyen": bekleyen,
            "counts": {
                "mevcut": len(mevcut),
                "eksik": len(eksik),
                "uyarili": len(uyarili),
                "bekleyen": len(bekleyen),
                "toplam": len(visible_chapters),
            },
        },
        "notlar": m["notes"] or "",
    }


def pick_continue_chapter(chapters: list[dict[str, Any]]) -> tuple[int, int] | None:
    """Bolum listesinden 'Devam Et' hedefini (bolum_idx, sayfa_idx_0) secer."""
    if not chapters:
        return None
    read = [(i, c) for i, c in enumerate(chapters) if c.get("last_read_at")]
    if not read:
        return 0, 0
    i, c = max(read, key=lambda t: str(t[1]["last_read_at"]))
    if c.get("is_completed"):
        if i + 1 < len(chapters):
            nxt = chapters[i + 1]
            pg = int(nxt.get("current_page") or 0)
            return i + 1, (pg - 1 if pg > 0 and not nxt.get("is_completed") else 0)
        return i, 0
    return i, max(0, int(c.get("current_page") or 1) - 1)
