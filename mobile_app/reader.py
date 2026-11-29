#!/usr/bin/env python3
"""Linux Mobile (Phosh / KDE Plasma Mobile) uyumlu GTK4 + Libadwaita + Poppler PDF Okuyucu.

Moduler paket cephesi: tum cekirdek sembolleri mobile_app.* alt modullerinden disa aktarir.
"""

from __future__ import annotations

import argparse
import os
import signal
import sys
from pathlib import Path

import gi

gi.require_version("GLib", "2.0")
from gi.repository import GLib

try:
    from gi.repository import GLibUnix  # type: ignore
except ImportError:
    GLibUnix = None

from .app import MangaReaderApp
from .config import (
    _chapter_number_from_stem,
    _chapter_sort_key,
    _is_lang_dir,
    _safe_dir_name,
    _slugify,
    _utcnow_iso,
    config_file_path,
    load_app_config,
    resolve_db_path,
    resolve_library_root,
    save_app_config,
)
from .db import (
    SCHEMA_VERSION,
    _connect_db,
    delete_series,
    filter_library,
    filter_library_advanced,
    get_resume_target,
    init_reader_db,
    iter_library_groups,
    list_all_library_tags,
    load_library_summary,
    load_series_info_payload,
    parse_tag_list,
    pick_continue_chapter,
    reading_fraction,
    resolve_chapter_pdf,
    save_reading_progress,
    sync_disk_library,
)
from .importer import (
    _find_manga_by_title,
    _transfer_pdf,
    import_info_txt,
    import_manga_folder,
    import_pdf_files,
    import_zip_package,
    plan_import_destination,
)
from .info_txt import parse_info_txt
from .info_view import build_series_info_dialog, format_info_sections
from .navigation import (
    VALID_VIEW_MODES,
    compute_page_navigation,
    compute_page_step,
    compute_spread_pages,
    compute_zoom_dimensions,
    resolve_keyboard_action,
    resolve_swipe_delta,
    resolve_tap_delta,
    resolve_touch_action,
)
from .renderer import (
    PageRenderCache,
    extract_single_page_image_bytes,
    render_pdf_page_info,
    render_pdf_page_texture,
)
from .styles import _APP_CSS, _esc
from .vault import (
    VALID_RULE_TYPES,
    VaultSession,
    add_vault_rule,
    change_vault_password,
    get_hidden_scope,
    has_vault_password,
    hash_vault_password,
    list_vault_rules,
    remove_vault_rule,
    set_initial_vault_password,
    verify_db_vault_password,
    verify_vault_password,
)
from .widgets import MangaPageWidget

__all__ = [
    "MangaPageWidget",
    "MangaReaderApp",
    "PageRenderCache",
    "SCHEMA_VERSION",
    "VALID_RULE_TYPES",
    "VALID_VIEW_MODES",
    "VaultSession",
    "_APP_CSS",
    "_chapter_number_from_stem",
    "_chapter_sort_key",
    "_connect_db",
    "_esc",
    "_find_manga_by_title",
    "_is_lang_dir",
    "_safe_dir_name",
    "_slugify",
    "_transfer_pdf",
    "_utcnow_iso",
    "add_vault_rule",
    "build_series_info_dialog",
    "change_vault_password",
    "compute_page_navigation",
    "compute_page_step",
    "compute_spread_pages",
    "compute_zoom_dimensions",
    "config_file_path",
    "delete_series",
    "extract_single_page_image_bytes",
    "filter_library",
    "filter_library_advanced",
    "format_info_sections",
    "get_hidden_scope",
    "get_resume_target",
    "has_vault_password",
    "hash_vault_password",
    "import_info_txt",
    "import_manga_folder",
    "import_pdf_files",
    "import_zip_package",
    "init_reader_db",
    "iter_library_groups",
    "list_all_library_tags",
    "list_vault_rules",
    "load_app_config",
    "load_library_summary",
    "load_series_info_payload",
    "main",
    "parse_args",
    "parse_info_txt",
    "parse_tag_list",
    "pick_continue_chapter",
    "plan_import_destination",
    "reading_fraction",
    "remove_vault_rule",
    "render_pdf_page_info",
    "render_pdf_page_texture",
    "resolve_chapter_pdf",
    "resolve_db_path",
    "resolve_keyboard_action",
    "resolve_library_root",
    "resolve_swipe_delta",
    "resolve_tap_delta",
    "resolve_touch_action",
    "save_app_config",
    "save_reading_progress",
    "set_initial_vault_password",
    "sync_disk_library",
    "verify_db_vault_password",
    "verify_vault_password",
]


def parse_args(argv: list[str]) -> tuple[argparse.Namespace, list[str]]:
    parser = argparse.ArgumentParser(
        prog="manga-reader",
        description="Linux Mobile GTK4 + Libadwaita + Poppler PDF Manga Okuyucu",
    )
    parser.add_argument(
        "--db",
        dest="db_path",
        default=None,
        help="library.db dosya yolu (varsayilan: <kutuphane>/library.db)",
    )
    parser.add_argument(
        "--open",
        dest="open_pdf",
        default=None,
        help="Belirli bir PDF dosyasini dogrudan okuyucuda ac",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Acilista kalinan son bolum ve sayfaya dogrudan devam et",
    )
    return parser.parse_known_args(argv)


def parse_open_target(raw: str | None) -> tuple[tuple[str, str, int] | None, Path | None]:
    """--open argumanini <Seri:Bolum:Sayfa> veya dogrudan PDF yolu olarak cozer."""
    val = (raw or "").strip()
    if not val:
        return None, None
    p = Path(val).expanduser()
    if val.lower().endswith(".pdf") or p.is_file():
        return None, p
    parts = val.split(":")
    if len(parts) >= 2:
        title = parts[0].strip()
        ch = parts[1].strip()
        pg = int(parts[2]) if len(parts) >= 3 and parts[2].strip().isdigit() else 1
        return (title, ch, pg), None
    return None, p


def main() -> None:
    os.environ.setdefault("GSK_RENDERER", "gl")
    args, remaining = parse_args(sys.argv[1:])
    lib_root = resolve_library_root()
    db_path = resolve_db_path(args.db_path, library_root=lib_root)
    init_reader_db(db_path)
    open_target, open_pdf = parse_open_target(args.open_pdf)
    app = MangaReaderApp(
        db_path=db_path,
        library_root=lib_root,
        open_target=open_target,
        open_pdf=open_pdf,
        resume_on_start=bool(args.resume),
    )

    if GLibUnix is not None:
        GLibUnix.signal_add_full(GLib.PRIORITY_DEFAULT, signal.SIGINT, lambda *_: app.quit() or False)
    else:
        signal.signal(signal.SIGINT, lambda *_: GLib.idle_add(app.quit))

    app.run([sys.argv[0], *remaining])


if __name__ == "__main__":
    main()
