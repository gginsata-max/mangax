"""Klasor ve PDF dosyasi ice aktarma araclari."""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Any

from .config import (
    _LANG_DIR_RE,
    _chapter_number_from_stem,
    _chapter_sort_key,
    _is_lang_dir,
    _safe_dir_name,
    _slugify,
    _utcnow_iso,
)
from .db import _connect_db, init_reader_db, iter_library_groups, resolve_db_path, resolve_library_root, sync_disk_library

def plan_import_destination(library_root: Path, manga_title: str, lang: str = "") -> Path:
    """Yuklenecek PDF'lerin kutuphane altinda yerlestirilecegi gercek hedef dizini hesaplar."""
    safe_title = _safe_dir_name(manga_title)
    clean_lang = (lang or "").strip().lower()
    if clean_lang and _LANG_DIR_RE.fullmatch(clean_lang):
        return library_root / safe_title / clean_lang
    return library_root / safe_title


def _find_manga_by_title(db_path: Path, title: str) -> tuple[int, str] | None:
    slug = _slugify(title)
    with _connect_db(db_path) as conn:
        row = conn.execute(
            "SELECT id, title FROM mangas WHERE title = ? OR slug = ? LIMIT 1",
            (title, slug),
        ).fetchone()
    if row is None:
        return None
    return int(row["id"]), str(row["title"])


def _transfer_pdf(src: Path, dst: Path, move: bool) -> bool:
    """Tek PDF dosyasini hedefe kopyalar veya tasir; ayni dosyaysa False doner."""
    src_r = src.resolve()
    dst_r = dst.resolve()
    if src_r == dst_r:
        return False
    if move:
        shutil.move(str(src_r), str(dst_r))
    else:
        shutil.copy2(str(src_r), str(dst_r))
    return True


def import_pdf_files(
    pdf_paths: list[Path],
    library_root: Path,
    db_path: Path,
    manga_title: str,
    lang: str = "",
    move: bool = False,
) -> dict[str, Any]:
    """Secilen PDF dosyalarini kutuphane dizinine yukler ve library.db ile esitler."""
    clean_title = (manga_title or "").strip()
    if not clean_title:
        raise ValueError("Seri adı boş olamaz.")
    valid_pdfs = [Path(p).expanduser().resolve() for p in pdf_paths if Path(p).is_file() and Path(p).suffix.lower() == ".pdf"]
    if not valid_pdfs:
        raise ValueError("Yüklenecek geçerli bir PDF dosyası bulunamadı.")

    dest_dir = plan_import_destination(library_root, clean_title, lang)
    dest_dir.mkdir(parents=True, exist_ok=True)

    imported = 0
    skipped = 0
    for src in valid_pdfs:
        dst = dest_dir / src.name
        if _transfer_pdf(src, dst, move=move):
            imported += 1
        else:
            skipped += 1

    sync_disk_library(library_root, db_path)

    clean_lang = (lang or "").strip().lower()
    cand_titles = []
    if clean_lang and _LANG_DIR_RE.fullmatch(clean_lang):
        cand_titles.append(f"{_safe_dir_name(clean_title)} [{clean_lang.upper()}]")
    cand_titles.append(_safe_dir_name(clean_title))

    found: tuple[int, str] | None = None
    for cand in cand_titles:
        found = _find_manga_by_title(db_path, cand)
        if found is not None:
            break

    return {
        "imported_files": imported,
        "skipped_files": skipped,
        "dest_dir": str(dest_dir),
        "manga_title": found[1] if found else clean_title,
        "manga_id": found[0] if found else None,
    }


def import_manga_folder(
    source_dir: Path,
    library_root: Path,
    db_path: Path,
    manga_title: str = "",
    lang: str = "",
    move: bool = False,
) -> dict[str, Any]:
    """Bir manga klasorunu (duz PDF, <seri>/<dil>/*.pdf veya coklu seri) kutuphaneye yukler."""
    src = Path(source_dir).expanduser().resolve()
    if not src.is_dir():
        raise ValueError(f"Kaynak klasör bulunamadı: {source_dir}")

    direct_pdfs = sorted(src.glob("*.pdf"), key=lambda p: _chapter_sort_key(p.stem))
    if direct_pdfs:
        return import_pdf_files(
            direct_pdfs,
            library_root=library_root,
            db_path=db_path,
            manga_title=(manga_title or "").strip() or src.name,
            lang=lang,
            move=move,
        )

    lang_dirs = [
        d for d in sorted(src.iterdir(), key=lambda p: p.name.lower())
        if _is_lang_dir(d) and any(d.glob("*.pdf"))
    ]
    if lang_dirs:
        series_name = (manga_title or "").strip() or src.name
        total_imported = 0
        total_skipped = 0
        last_res: dict[str, Any] = {}
        for d in lang_dirs:
            pdfs = sorted(d.glob("*.pdf"), key=lambda p: _chapter_sort_key(p.stem))
            res = import_pdf_files(
                pdfs,
                library_root=library_root,
                db_path=db_path,
                manga_title=series_name,
                lang=d.name,
                move=move,
            )
            total_imported += res["imported_files"]
            total_skipped += res["skipped_files"]
            last_res = res
        return {
            "imported_files": total_imported,
            "skipped_files": total_skipped,
            "dest_dir": str(library_root / _safe_dir_name(series_name)),
            "manga_title": last_res.get("manga_title", series_name),
            "manga_id": last_res.get("manga_id"),
        }

    groups = iter_library_groups(src)
    if groups:
        total_imported = 0
        total_skipped = 0
        first_res: dict[str, Any] = {}
        for g_title, _g_dir, g_pdfs in groups:
            m = _LANG_TITLE_RE.fullmatch(g_title)
            base_t = m.group(1) if m else g_title
            g_lang = m.group(2).lower() if m else (_g_dir.name if _is_lang_dir(_g_dir) else lang)
            res = import_pdf_files(
                g_pdfs,
                library_root=library_root,
                db_path=db_path,
                manga_title=base_t,
                lang=g_lang,
                move=move,
            )
            total_imported += res["imported_files"]
            total_skipped += res["skipped_files"]
            if not first_res:
                first_res = res
        return {
            "imported_files": total_imported,
            "skipped_files": total_skipped,
            "dest_dir": str(library_root),
            "manga_title": first_res.get("manga_title", src.name),
            "manga_id": first_res.get("manga_id"),
        }

    raise ValueError("Seçilen klasörde veya alt klasörlerinde hiç .pdf dosyası bulunamadı.")




import hashlib
import stat
import uuid
import zipfile

from .db import apply_parsed_info_to_db
from .info_txt import parse_info_txt

_FORBIDDEN_IMPORT_NAMES = {".env", ".env.local", "manga_meta.db", "manga_agent.db", "library.db"}
_FORBIDDEN_IMPORT_SUFFIXES = (".db", ".db-wal", ".db-shm", ".sqlite", ".sqlite3", ".key", ".pem", ".env")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _is_forbidden_zip_member(rel_parts: list[str]) -> bool:
    for p in rel_parts:
        low = p.lower()
        if low in _FORBIDDEN_IMPORT_NAMES or low.startswith(".env"):
            return True
        if any(low.endswith(sfx) for sfx in _FORBIDDEN_IMPORT_SUFFIXES):
            return True
    return False


def _validate_zip_member_path(info: zipfile.ZipInfo) -> list[str]:
    # Sembolik baglari reddet (Unix mode S_IFLNK)
    mode = (info.external_attr >> 16) & 0o170000
    if mode == stat.S_IFLNK:
        raise ValueError(f"Sembolik bag zip icinde yasaktir: {info.filename}")

    raw = info.filename
    if not raw or "\\" in raw or raw.startswith("/"):
        raise ValueError(f"Gecersiz zip dosya yolu: {raw}")
    parts = [p for p in raw.split("/") if p]
    if any(p in (".", "..") for p in parts):
        raise ValueError(f"Klasor disina cikan yol reddedildi: {raw}")
    if _is_forbidden_zip_member(parts):
        raise ValueError(f"Yasakli dosya zip icinde bulunamaz: {raw}")
    return parts


def import_info_txt(
    info_path: Path,
    library_root: Path,
    db_path: Path,
    *,
    allow_restore: bool = False,
    vault_unlocked: bool = False,
) -> dict[str, Any]:
    """Tek basina bir info.txt dosyasini dogrular, seri klasorune kopyalar ve library.db'yi gunceller."""
    src = Path(info_path).expanduser().resolve()
    if not src.is_file():
        raise ValueError(f"info.txt bulunamadi: {info_path}")
    raw_text = src.read_text(encoding="utf-8")
    parsed = parse_info_txt(raw_text)

    library_root = Path(library_root).expanduser().resolve()
    library_root.mkdir(parents=True, exist_ok=True)
    series_dir = library_root / _safe_dir_name(parsed["seri"]["ad"])

    target_db = init_reader_db(db_path)
    with _connect_db(target_db) as conn:
        res = apply_parsed_info_to_db(conn, parsed, series_dir, allow_restore=allow_restore)
        if res.get("restore_required"):
            return {
                "status": "restore_required",
                "seri_id": res["seri_id"],
                "title": parsed["seri"]["ad"],
                "skipped_older_revision": False,
            }
        if res.get("skipped_older_revision"):
            return {
                "status": "skipped_older_revision",
                "seri_id": res["seri_id"],
                "title": parsed["seri"]["ad"],
                "skipped_older_revision": True,
            }
        series_dir.mkdir(parents=True, exist_ok=True)
        dest_info = series_dir / "info.txt"
        tmp_info = dest_info.with_suffix(".txt.tmp")
        tmp_info.write_text(raw_text, encoding="utf-8")
        tmp_info.replace(dest_info)
        conn.commit()

    if not vault_unlocked:
        from .vault import get_hidden_scope

        scope = get_hidden_scope(target_db)
        if int(res["manga_id"]) in scope["hidden_manga_ids"]:
            return {
                "status": "updated",
                "hidden_omitted": True,
                "skipped_older_revision": False,
            }

    return {
        "status": "updated",
        "manga_id": res["manga_id"],
        "seri_id": res["seri_id"],
        "title": parsed["seri"]["ad"],
        "revision": parsed["revision"],
        "skipped_older_revision": False,
    }


def import_zip_package(
    zip_path: Path,
    library_root: Path,
    db_path: Path,
    *,
    allow_restore: bool = False,
    vault_unlocked: bool = False,
) -> dict[str, Any]:
    """Guvenli zip paketi ice aktarma: dogrula -> gecici ac -> yerlestir -> library.db guncelle."""
    zpath = Path(zip_path).expanduser().resolve()
    if not zpath.is_file():
        raise ValueError(f"Zip dosyasi bulunamadi: {zip_path}")

    library_root = Path(library_root).expanduser().resolve()
    library_root.mkdir(parents=True, exist_ok=True)
    tmp_root = library_root / f".import_tmp_{uuid.uuid4().hex[:10]}"

    added: list[str] = []
    updated: list[str] = []
    skipped: list[str] = []
    errors: list[str] = []
    series_results: list[dict[str, Any]] = []

    try:
        with zipfile.ZipFile(zpath, "r") as zf:
            bad = zf.testzip()
            if bad is not None:
                raise ValueError(f"Bozuk zip girdisi: {bad}")

            infos = zf.infolist()
            total_uncompressed = 0
            series_files: dict[str, list[tuple[zipfile.ZipInfo, list[str]]]] = {}

            for info in infos:
                if info.is_dir():
                    _validate_zip_member_path(info)
                    continue
                parts = _validate_zip_member_path(info)
                if len(parts) < 2:
                    raise ValueError(f"Beklenmeyen kok dosyasi: {info.filename}")
                total_uncompressed += max(0, int(info.file_size))
                series_name = parts[0]
                if parts[1:] == ["info.txt"]:
                    pass
                elif len(parts) == 3 and _LANG_DIR_RE.fullmatch(parts[1].lower()) and parts[2].lower().endswith(".pdf"):
                    pass
                else:
                    raise ValueError(f"Pakette beklenmeyen dosya yapisi: {info.filename}")
                series_files.setdefault(series_name, []).append((info, parts))

            if not series_files:
                raise ValueError("Zip paketi bos.")

            free_bytes = shutil.disk_usage(library_root).free
            if total_uncompressed > 0 and free_bytes < total_uncompressed + (1024 * 1024):
                raise ValueError("Yetersiz disk alani.")

            tmp_root.mkdir(parents=True, exist_ok=True)
            for info in infos:
                if info.is_dir():
                    continue
                parts = _validate_zip_member_path(info)
                dest = tmp_root.joinpath(*parts)
                dest.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src_f, dest.open("wb") as dst_f:
                    shutil.copyfileobj(src_f, dst_f)

        # Gecici klasorde her serinin info.txt ve PDF ozetlerini dogrula
        parsed_by_series: dict[str, tuple[Path, dict[str, Any] | None]] = {}
        for s_name in sorted(series_files.keys()):
            s_tmp_dir = tmp_root / s_name
            info_file = s_tmp_dir / "info.txt"
            parsed_info: dict[str, Any] | None = None
            expected_hashes: dict[str, str] = {}
            if info_file.is_file():
                parsed_info = parse_info_txt(info_file.read_text(encoding="utf-8"))
                for b in parsed_info.get("bolumler", []):
                    if b.get("dosya") and b.get("sha256"):
                        expected_hashes[b["dosya"]] = b["sha256"]

            for pdf_file in s_tmp_dir.rglob("*.pdf"):
                if not pdf_file.is_file():
                    continue
                with pdf_file.open("rb") as pf:
                    hdr = pf.read(5)
                if hdr != b"%PDF-":
                    raise ValueError(f"Gecersiz PDF dosyasi: {pdf_file.name}")
                rel_posix = pdf_file.relative_to(s_tmp_dir).as_posix()
                exp_sha = expected_hashes.get(rel_posix)
                if exp_sha:
                    actual_sha = _sha256_file(pdf_file)
                    if actual_sha != exp_sha:
                        raise ValueError(f"SHA-256 dogrulamasi basarisiz ({rel_posix})")

            parsed_by_series[s_name] = (s_tmp_dir, parsed_info)

        # Veritabanini ve kutuphaneyi guncelle
        target_db = init_reader_db(db_path)
        with _connect_db(target_db) as conn:
            for s_name, (s_tmp_dir, parsed_info) in parsed_by_series.items():
                dest_title = parsed_info["seri"]["ad"] if parsed_info else s_name
                dest_series_dir = library_root / _safe_dir_name(dest_title)

                if parsed_info is not None:
                    res_meta = apply_parsed_info_to_db(conn, parsed_info, dest_series_dir, allow_restore=allow_restore)
                    if res_meta.get("restore_required"):
                        series_results.append(
                            {"title": dest_title, "seri_id": res_meta["seri_id"], "status": "restore_required"}
                        )
                        continue
                    dest_series_dir.mkdir(parents=True, exist_ok=True)
                    if not res_meta.get("skipped_older_revision"):
                        tmp_info = dest_series_dir / "info.txt.tmp"
                        shutil.copy2(s_tmp_dir / "info.txt", tmp_info)
                        tmp_info.replace(dest_series_dir / "info.txt")
                else:
                    ex_del = conn.execute(
                        "SELECT id, is_deleted FROM mangas WHERE title = ? OR slug = ?",
                        (dest_title, _slugify(dest_title)),
                    ).fetchone()
                    if ex_del is not None and bool(ex_del["is_deleted"]):
                        if not allow_restore:
                            series_results.append(
                                {"title": dest_title, "seri_id": "", "status": "restore_required"}
                            )
                            continue
                        conn.execute(
                            "UPDATE mangas SET is_deleted = 0, updated_at = ? WHERE id = ?",
                            (_utcnow_iso(), int(ex_del["id"])),
                        )
                    dest_series_dir.mkdir(parents=True, exist_ok=True)

                for pdf_file in sorted(s_tmp_dir.rglob("*.pdf")):
                    rel_posix = pdf_file.relative_to(s_tmp_dir).as_posix()
                    dest_pdf = dest_series_dir / rel_posix
                    dest_pdf.parent.mkdir(parents=True, exist_ok=True)
                    new_sha = _sha256_file(pdf_file)
                    if dest_pdf.is_file():
                        old_sha = _sha256_file(dest_pdf)
                        if old_sha == new_sha:
                            skipped.append(f"{dest_title}/{rel_posix}")
                            continue
                        tmp_pdf = dest_pdf.with_suffix(".pdf.tmp")
                        shutil.copy2(pdf_file, tmp_pdf)
                        tmp_pdf.replace(dest_pdf)
                        updated.append(f"{dest_title}/{rel_posix}")
                    else:
                        tmp_pdf = dest_pdf.with_suffix(".pdf.tmp")
                        shutil.copy2(pdf_file, tmp_pdf)
                        tmp_pdf.replace(dest_pdf)
                        added.append(f"{dest_title}/{rel_posix}")

                if parsed_info is not None and not res_meta.get("skipped_older_revision"):
                    apply_parsed_info_to_db(conn, parsed_info, dest_series_dir, allow_restore=allow_restore)

                series_results.append(
                    {
                        "title": dest_title,
                        "seri_id": parsed_info["seri_id"] if parsed_info else "",
                        "status": "imported",
                    }
                )
            conn.commit()

        # info.txt olmayan seriler icin disk esitlemesi
        if any(p is None for _, p in parsed_by_series.values()):
            sync_disk_library(library_root, db_path)

        # Kilitliyken ice aktarma ozeti gizli seri veya gizli bolum bilgisi sizdirmaz
        if not vault_unlocked:
            from .vault import get_hidden_scope

            scope = get_hidden_scope(target_db)
            hidden_mids = scope["hidden_manga_ids"]
            hidden_cids = scope["hidden_chapter_ids"]
            with _connect_db(target_db) as conn:
                hidden_titles = {
                    str(r["title"])
                    for r in conn.execute("SELECT id, title FROM mangas WHERE is_deleted = 0").fetchall()
                    if int(r["id"]) in hidden_mids
                }
                hidden_rel_items: set[str] = set()
                for r in conn.execute(
                    """
                    SELECT c.id, m.title, c.lang, c.chapter_number, c.rel_path
                    FROM chapters c JOIN mangas m ON m.id = c.manga_id
                    """
                ).fetchall():
                    if int(r["id"]) in hidden_cids:
                        if r["rel_path"]:
                            hidden_rel_items.add(f"{r['title']}/{r['rel_path']}")
                        hidden_rel_items.add(f"{r['title']}/{r['lang']}/{r['chapter_number']}.pdf")
                        hidden_rel_items.add(f"{r['title']}/{r['chapter_number']}.pdf")

            def _is_hidden_item(entry: str) -> bool:
                s_title = entry.split("/", 1)[0]
                return s_title in hidden_titles or entry in hidden_rel_items

            added = [x for x in added if not _is_hidden_item(x)]
            updated = [x for x in updated if not _is_hidden_item(x)]
            skipped = [x for x in skipped if not _is_hidden_item(x)]
            series_results = [s for s in series_results if s.get("title") not in hidden_titles]

    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)

    return {
        "added": added,
        "updated": updated,
        "skipped": skipped,
        "errors": errors,
        "series": series_results,
    }
