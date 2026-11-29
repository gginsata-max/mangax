"""GTK4 + Libadwaita ana uygulama penceresi ve okuma akisi."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Poppler", "0.18")
gi.require_version("Gdk", "4.0")

from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk, Pango, Poppler

try:
    from gi.repository import GLibUnix  # type: ignore
except ImportError:
    GLibUnix = None

from .config import (
    _LANG_TITLE_RE,
    _chapter_sort_key,
    _slugify,
    _utcnow_iso,
    config_file_path,
    load_app_config,
    resolve_db_path,
    resolve_library_root,
    save_app_config,
)
from .db import (
    _connect_db,
    delete_series,
    filter_library,
    filter_library_advanced,
    get_resume_target,
    init_reader_db,
    list_all_library_tags,
    load_library_summary,
    load_series_info_payload,
    pick_continue_chapter,
    reading_fraction,
    resolve_chapter_pdf,
    save_reading_progress,
    sync_disk_library,
)
from .importer import (
    import_info_txt,
    import_manga_folder,
    import_pdf_files,
    import_zip_package,
    plan_import_destination,
)
from .info_view import build_series_info_dialog
from .navigation import (
    VALID_VIEW_MODES,
    compute_page_navigation,
    compute_page_step,
    compute_spread_pages,
    compute_zoom_dimensions,
    resolve_keyboard_action,
    resolve_swipe_delta,
    resolve_touch_action,
)
from .renderer import PageRenderCache, render_pdf_page_texture
from .styles import _APP_CSS, _esc
from .vault import (
    VaultSession,
    add_vault_rule,
    change_vault_password,
    get_hidden_scope,
    has_vault_password,
    list_vault_rules,
    remove_vault_rule,
    set_initial_vault_password,
)
from .widgets import MangaPageWidget

class MangaReaderApp(Adw.Application):
    def __init__(
        self,
        db_path: Path | None = None,
        library_root: Path | None = None,
        open_target: tuple[str, str, int] | None = None,
        resume_on_start: bool = False,
        open_pdf: Path | None = None,
        resume: bool | None = None,
    ) -> None:
        super().__init__(application_id="dev.hobi.MangaReader")
        if library_root is not None:
            self.library_root = Path(library_root).expanduser().resolve()
        elif db_path is not None and not os.environ.get("MANGA_LIBRARY_ROOT", "").strip():
            self.library_root = Path(db_path).expanduser().resolve().parent
        else:
            self.library_root = resolve_library_root()
        self.db_path = resolve_db_path(db_path, library_root=self.library_root)
        self.open_target = open_target
        self.open_pdf = Path(open_pdf).expanduser().resolve() if open_pdf is not None else None
        self.resume_on_start = bool(resume_on_start or resume)

        self.win: Adw.ApplicationWindow | None = None
        self.toast_overlay: Adw.ToastOverlay | None = None
        self.nav_view: Adw.NavigationView | None = None

        # Kutuphane
        self.library_list: Gtk.ListBox | None = None
        self.library_stack: Gtk.Stack | None = None
        self.empty_status_page: Adw.StatusPage | None = None
        self.library_count_label: Gtk.Label | None = None
        self.library_window_title: Adw.WindowTitle | None = None
        self.search_bar: Gtk.SearchBar | None = None
        self.search_entry: Gtk.SearchEntry | None = None
        self.status_dropdown: Gtk.DropDown | None = None
        self.tag_mode_btn: Gtk.ToggleButton | None = None
        self.only_hidden_btn: Gtk.ToggleButton | None = None
        self.vault_btn: Gtk.Button | None = None
        self.tag_chip_box: Gtk.FlowBox | None = None
        self._library_items: list[dict[str, Any]] = []
        self._filtered_items: list[dict[str, Any]] = []
        self._library_query: str = ""
        self._selected_tags: set[str] = set()
        self._tag_mode: str = "all"
        self._pub_status: str = "all"
        self._only_hidden_filter: bool = False
        self._matched_chapters_by_mid: dict[int, set[int]] = {}
        self._row_keys: dict[Any, int] = {}
        self.vault = VaultSession()
        self._vault_dialogs: list[Any] = []
        self._dbus_subs: list[tuple[Any, int]] = []
        self.resume_card: Gtk.Box | None = None
        self.resume_title: Gtk.Label | None = None
        self.resume_label: Gtk.Label | None = None
        self.resume_progress: Gtk.ProgressBar | None = None
        self.resume_btn: Gtk.Button | None = None

        # Bolumler
        self.chapters_page: Adw.NavigationPage | None = None
        self.chapters_listbox: Gtk.ListBox | None = None
        self.chapters_manga_id: int | None = None
        self.chapters_manga_title: str = ""
        self.chapters_window_title: Adw.WindowTitle | None = None
        self.chapters_stats_label: Gtk.Label | None = None
        self.chapters_progress: Gtk.ProgressBar | None = None
        self.chapters_continue_btn: Gtk.Button | None = None
        self.chapters_filter_banner: Gtk.Box | None = None
        self.chapters_desc: bool = False
        self._show_all_chapters_override: bool = False

        # Okuyucu
        self.reader_page: Adw.NavigationPage | None = None
        self.reader_toolbar: Adw.ToolbarView | None = None
        self.reader_title: Adw.WindowTitle | None = None
        self.page_picture: MangaPageWidget | None = None
        self.page_picture_second: MangaPageWidget | None = None
        self.page_spread_box: Gtk.Box | None = None
        self.vertical_strip_box: Gtk.Box | None = None
        self.page_scroll: Gtk.ScrolledWindow | None = None
        self.page_osd: Gtk.Label | None = None
        self.page_label: Gtk.Label | None = None
        self.page_scale: Gtk.Scale | None = None
        self.series_progress_bar: Gtk.ProgressBar | None = None
        self.series_progress_label: Gtk.Label | None = None
        self.view_mode_btn: Gtk.Button | None = None
        self.prev_ch_btn: Gtk.Button | None = None
        self.prev_pg_btn: Gtk.Button | None = None
        self.next_pg_btn: Gtk.Button | None = None
        self.next_ch_btn: Gtk.Button | None = None
        self.zoom_out_btn: Gtk.Button | None = None
        self.zoom_reset_btn: Gtk.Button | None = None
        self.zoom_in_btn: Gtk.Button | None = None
        self.zoom_label: Gtk.Label | None = None
        self.zoom_popover: Gtk.Popover | None = None
        self.rtl_btn: Gtk.ToggleButton | None = None

        cfg = load_app_config()
        saved_view = str(cfg.get("view_mode", "single") or "single").strip().lower()
        self.view_mode: str = saved_view if saved_view in VALID_VIEW_MODES else "single"
        self.rtl_mode: bool = bool(cfg.get("rtl_mode", False))

        self.current_manga_id: int | None = None
        self.current_manga_title: str = ""
        self.current_chapters: list[dict[str, Any]] = []
        self.current_chapter_idx: int = 0
        self.poppler_doc: Poppler.Document | None = None
        self.current_page_idx: int = 0
        self.total_pages: int = 0
        self.zoom_scale: float = 1.0

        self.render_cache = PageRenderCache(max_entries=8)
        self._render_generation: int = 0
        self._current_tex_size: tuple[int, int] = (0, 0)
        self._suppress_next_tap: bool = False
        self._slider_debounce_id: int = 0
        self._scale_handler: int = 0
        self._chrome_visible: bool = False
        self._panel_autohide_id: int = 0
        self._panel_interacting: bool = False
        self._is_fullscreen: bool = False
        self._chapter_last_pages: dict[int, int] = {}
        self._vertical_widgets: dict[int, MangaPageWidget] = {}
        self._boundary_toast: Adw.Toast | None = None

        if GLibUnix is not None:
            GLibUnix.signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, self._on_sigterm)
        else:
            GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, self._on_sigterm)

    # ------------------------------------------------------------------ yasam dongusu
    def _on_sigterm(self) -> bool:
        self._persist_active_page()
        self.render_cache.shutdown()
        if self.win is not None:
            self.win.close()
        self.quit()
        return GLib.SOURCE_REMOVE

    def _persist_active_page(self) -> None:
        if self.poppler_doc is not None and 0 <= self.current_chapter_idx < len(self.current_chapters):
            ch = self.current_chapters[self.current_chapter_idx]
            save_reading_progress(
                chapter_id=ch["id"],
                current_page=self.current_page_idx + 1,
                total_pages=self.total_pages,
                db_path=self.db_path,
            )

    def _toast(self, text: str, button: str | None = None, on_click: Callable[[], None] | None = None) -> Adw.Toast | None:
        if self.toast_overlay is None:
            return None
        toast = Adw.Toast(title=_esc(text))
        toast.set_timeout(3)
        if button and on_click is not None:
            toast.set_button_label(button)
            toast.connect("button-clicked", lambda *_: on_click())
        self.toast_overlay.add_toast(toast)
        return toast

    def do_activate(self) -> None:
        init_reader_db(self.db_path)
        sync_disk_library(self.library_root, self.db_path)

        if self.win is not None:
            self.win.present()
            return

        css = Gtk.CssProvider()
        css.load_from_data(_APP_CSS)
        disp = Gdk.Display.get_default()
        if disp is not None:
            Gtk.StyleContext.add_provider_for_display(
                disp, css, Gtk.STYLE_PROVIDER_PRIORITY_USER
            )

        self.win = Adw.ApplicationWindow(application=self)
        self.win.set_title("Manga Okuyucu")
        self.win.set_default_size(360, 720)
        self.win.connect("close-request", self._on_close_request)
        self.win.connect("notify::is-active", self._on_win_is_active_changed)
        self.win.connect("realize", self._on_win_realized)

        win_key = Gtk.EventControllerKey()
        win_key.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        win_key.connect("key-pressed", self._on_window_key_pressed)
        self.win.add_controller(win_key)

        self._setup_system_lock_watchers()

        self.nav_view = Adw.NavigationView()
        self.nav_view.connect("popped", self._on_nav_popped)
        self.toast_overlay = Adw.ToastOverlay()
        self.toast_overlay.set_child(self.nav_view)
        self.win.set_content(self.toast_overlay)
        self.nav_view.push(self._build_library_page())
        self._refresh_library(resync=False)
        self.win.present()

        if self.open_pdf is not None and self.open_pdf.is_file():
            self._open_pdf_file_direct(self.open_pdf)
        elif self.open_target is not None:
            manga_q, ch_num, page_1based = self.open_target
            self._open_direct(manga_q, ch_num, page_1based)
        elif self.resume_on_start:
            resume = get_resume_target(self.db_path, vault_unlocked=self.vault.unlocked)
            if resume:
                self._open_chapters(resume["manga_id"], resume["manga_title"])
                for idx, ch in enumerate(self.current_chapters):
                    if ch["id"] == resume["chapter_id"]:
                        self._open_reader(idx, start_page=max(0, resume["current_page"] - 1))
                        print(
                            f"[RESUME] {resume['manga_title']} | Bolum {resume['chapter_number']} | "
                            f"Sayfa {resume['current_page']}/{self.total_pages}",
                            flush=True,
                        )
                        break

    def _on_win_realized(self, *_args) -> None:
        if self.win is None:
            return
        surf = self.win.get_surface()
        if surf is not None:
            try:
                surf.connect("notify::state", self._on_surface_state_changed)
            except Exception:
                pass

    def _on_surface_state_changed(self, surf: Any, _pspec: Any) -> None:
        try:
            state = surf.get_state()
            minimized_mask = getattr(Gdk.ToplevelState, "MINIMIZED", 0)
            suspended_mask = getattr(Gdk.ToplevelState, "SUSPENDED", 0)
            if (minimized_mask and (state & minimized_mask)) or (suspended_mask and (state & suspended_mask)):
                if self.vault.on_minimized():
                    self._handle_vault_locked()
        except Exception:
            pass

    def _on_win_is_active_changed(self, win: Any, _pspec: Any) -> None:
        if not win.is_active():
            if self.vault.on_focus_lost():
                self._handle_vault_locked()

    def _setup_system_lock_watchers(self) -> None:
        try:
            bus_session = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            for iface in ("org.gnome.ScreenSaver", "org.freedesktop.ScreenSaver"):
                sid = bus_session.signal_subscribe(
                    None,
                    iface,
                    "ActiveChanged",
                    None,
                    None,
                    Gio.DBusSignalFlags.NONE,
                    self._on_screensaver_signal,
                )
                self._dbus_subs.append((bus_session, sid))
        except Exception:
            pass
        try:
            bus_sys = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
            sid2 = bus_sys.signal_subscribe(
                None,
                "org.freedesktop.login1.Manager",
                "PrepareForSleep",
                None,
                None,
                Gio.DBusSignalFlags.NONE,
                self._on_sleep_signal,
            )
            self._dbus_subs.append((bus_sys, sid2))
        except Exception:
            pass

    def _on_screensaver_signal(self, _conn, _sender, _obj, _iface, _sig, params) -> None:
        try:
            active = bool(params.unpack()[0])
        except Exception:
            active = True
        if active and self.vault.on_screen_locked():
            self._handle_vault_locked()

    def _on_sleep_signal(self, _conn, _sender, _obj, _iface, _sig, params) -> None:
        try:
            going_to_sleep = bool(params.unpack()[0])
        except Exception:
            going_to_sleep = True
        if going_to_sleep and self.vault.on_sleep():
            self._handle_vault_locked()

    def _on_close_request(self, *_args) -> bool:
        self._cancel_panel_autohide()
        if self.vault.on_app_exit():
            self._handle_vault_locked(refresh_ui=False)
        self._persist_active_page()
        self.render_cache.shutdown()
        return False

    def _on_nav_popped(self, _nav_view: Adw.NavigationView, page: Adw.NavigationPage) -> None:
        if page is self.reader_page:
            self._cancel_panel_autohide()
            self._persist_active_page()
            self.reader_page = None
            self.reader_toolbar = None
            self.poppler_doc = None
            self.page_picture = None
            self.page_picture_second = None
            self.vertical_strip_box = None
            self._vertical_widgets.clear()
            if self.chapters_manga_id is not None:
                self._load_manga_chapters(self.chapters_manga_id, self.chapters_manga_title)
                self._populate_chapters_listbox()
        self._refresh_library(resync=False)

    def _exit_reader(self) -> None:
        self._cancel_panel_autohide()
        self._persist_active_page()
        if self._boundary_toast is not None:
            self._boundary_toast.dismiss()
            self._boundary_toast = None
        if self.reader_page is not None:
            self.reader_page.set_can_pop(True)
        if self.nav_view is not None:
            self.nav_view.pop()

    def _open_pdf_file_direct(self, pdf_path: Path) -> None:
        with _connect_db(self.db_path) as conn:
            row = conn.execute(
                "SELECT c.id AS ch_id, c.chapter_number, m.id AS manga_id, m.title AS manga_title "
                "FROM chapters c JOIN mangas m ON m.id = c.manga_id "
                "WHERE c.library_pdf_path = ? AND m.is_deleted = 0 LIMIT 1",
                (str(pdf_path),),
            ).fetchone()
        if row is not None:
            if not self.vault.unlocked:
                scope = get_hidden_scope(self.db_path)
                if (
                    int(row["manga_id"]) in scope["hidden_manga_ids"]
                    or int(row["ch_id"]) in scope["hidden_chapter_ids"]
                ):
                    return
            self._open_chapters(int(row["manga_id"]), str(row["manga_title"]))
            for idx, ch in enumerate(self.current_chapters):
                if ch["id"] == int(row["ch_id"]):
                    self._open_reader(idx, start_page=0)
                    return

    def _is_focus_in_text_entry(self) -> bool:
        if self.win is None:
            return False
        focus = self.win.get_focus()
        cur = focus
        for _ in range(4):
            if cur is None:
                break
            if isinstance(cur, (Gtk.Editable, Gtk.TextView, Gtk.SearchEntry, Gtk.Entry)):
                return True
            cur = cur.get_parent()
        return False

    def _toggle_fullscreen(self) -> None:
        if self.win is None:
            return
        self._is_fullscreen = not self._is_fullscreen
        if self._is_fullscreen:
            self.win.fullscreen()
        else:
            self.win.unfullscreen()

    def _clear_rendered_textures(self) -> None:
        self.render_cache.clear_cache()
        if self.page_picture is not None:
            self.page_picture.set_paintable(None)
        if self.page_picture_second is not None:
            self.page_picture_second.set_paintable(None)
        for w in self._vertical_widgets.values():
            w.set_paintable(None)

    def _handle_vault_locked(self, refresh_ui: bool = True) -> None:
        for dlg in list(self._vault_dialogs):
            try:
                dlg.close()
            except Exception:
                pass
        self._vault_dialogs.clear()
        self._only_hidden_filter = False
        if self.only_hidden_btn is not None:
            self.only_hidden_btn.set_active(False)
            self.only_hidden_btn.set_visible(False)

        self._clear_rendered_textures()

        if self.reader_page is not None:
            self._exit_reader()
        if self.nav_view is not None and self.chapters_page is not None:
            if self.nav_view.get_visible_page() == self.chapters_page:
                self.nav_view.pop()

        self._update_vault_ui_state()
        if refresh_ui:
            self._refresh_library(resync=False)

    def _update_vault_ui_state(self) -> None:
        if self.vault_btn is not None:
            if self.vault.unlocked:
                self.vault_btn.set_icon_name("changes-allow-symbolic")
                self.vault_btn.set_tooltip_text("Gizli Alan Açık (Kurallar / Kilitle)")
            else:
                self.vault_btn.set_icon_name("changes-prevent-symbolic")
                self.vault_btn.set_tooltip_text("Gizli Alanı Aç")
        if self.only_hidden_btn is not None:
            self.only_hidden_btn.set_visible(self.vault.unlocked)
            if not self.vault.unlocked:
                self.only_hidden_btn.set_active(False)

    def _lock_vault_now(self) -> None:
        """Gizli alani aninda kilitler ve gizli icerigi ekrandan kaldirir."""
        was_unlocked = self.vault.on_shortcut_lock()
        self._handle_vault_locked(refresh_ui=True)
        if was_unlocked:
            self._toast("Gizli alan kilitlendi")

    def _open_info_dialog(self, manga_id: int | None = None) -> None:
        if self.win is None:
            return
        mid = manga_id if manga_id is not None else (self.current_manga_id or self.chapters_manga_id)
        if mid is None:
            return
        try:
            payload = load_series_info_payload(int(mid), self.db_path, vault_unlocked=self.vault.unlocked)
        except Exception as exc:
            self._toast(f"Bilgi yüklenemedi: {exc}")
            return
        dialog = build_series_info_dialog(payload)
        self.vault.enter_internal_dialog()
        dialog.connect("closed", lambda *_: self.vault.leave_internal_dialog())
        dialog.present(self.win)

    def _on_window_key_pressed(self, _ctrl, keyval: int, _keycode: int, state: Gdk.ModifierType) -> bool:
        key_name = Gdk.keyval_name(keyval) or ""
        ctrl_on = bool(state & Gdk.ModifierType.CONTROL_MASK)
        shift_on = bool(state & Gdk.ModifierType.SHIFT_MASK)
        in_text = self._is_focus_in_text_entry()
        action = resolve_keyboard_action(
            key_name,
            ctrl=ctrl_on,
            shift=shift_on,
            rtl_mode=self.rtl_mode,
            in_text_entry=in_text,
        )
        if action == "none":
            return False
        if action == "toggle_fullscreen":
            self._toggle_fullscreen()
            return True
        if action == "lock_vault":
            self._lock_vault_now()
            return True
        if action == "focus_search":
            if self.search_bar is not None and self.search_entry is not None:
                if self.reader_page is not None:
                    self._exit_reader()
                if self.nav_view is not None:
                    while self.nav_view.get_visible_page() is not None and self.chapters_page is not None:
                        if self.nav_view.get_visible_page() == self.chapters_page:
                            self.nav_view.pop()
                        else:
                            break
                self.search_bar.set_search_mode(True)
                self.search_entry.grab_focus()
                return True
            return False

        in_reader = (
            self.reader_page is not None
            and self.nav_view is not None
            and self.nav_view.get_visible_page() == self.reader_page
        )
        if action == "open_info":
            mid = self.current_manga_id if in_reader else self.chapters_manga_id
            if mid is not None:
                self._open_info_dialog(mid)
                return True
            return False

        if not in_reader:
            if action == "close_or_back":
                if self.search_bar is not None and self.search_bar.get_search_mode():
                    self.search_bar.set_search_mode(False)
                    return True
                if self.nav_view is not None and self.chapters_page is not None and self.nav_view.get_visible_page() == self.chapters_page:
                    self.nav_view.pop()
                    return True
            return False

        if action == "toggle_panel":
            self._set_chrome_visible(not self._chrome_visible)
            return True
        if action == "close_or_back":
            if self._chrome_visible:
                self._set_chrome_visible(False)
            else:
                self._exit_reader()
            return True
        if action == "next_page":
            self._step_page(1)
            return True
        if action == "prev_page":
            self._step_page(-1)
            return True
        if action == "next_chapter":
            self._switch_chapter(1)
            return True
        if action == "prev_chapter":
            self._switch_chapter(-1)
            return True
        if action == "first_page":
            if self.total_pages > 0:
                self.current_page_idx = 0
                self._render_current_page()
            return True
        if action == "last_page":
            if self.total_pages > 0:
                self.current_page_idx = self.total_pages - 1
                self._render_current_page()
            return True
        if action == "zoom_in":
            self._change_zoom(0.25)
            return True
        if action == "zoom_out":
            self._change_zoom(-0.25)
            return True
        if action == "zoom_reset":
            self._reset_zoom()
            return True
        return False

    def _open_direct(self, manga_query: str, chapter_num: str, page_1based: int) -> None:
        q_low = manga_query.strip().lower()
        target_m = None
        for m in load_library_summary(self.db_path, vault_unlocked=self.vault.unlocked):
            if m["slug"].lower() == q_low or m["title"].lower() == q_low:
                target_m = m
                break
        if target_m is None:
            print(f"[!] Manga bulunamadi: {manga_query}", file=sys.stderr, flush=True)
            return
        self._open_chapters(int(target_m["id"]), target_m["title"])
        for idx, ch in enumerate(self.current_chapters):
            if str(ch["chapter_number"]) == str(chapter_num):
                self._open_reader(idx, start_page=max(0, page_1based - 1))
                print(
                    f"[OPEN] {target_m['title']} | Bolum {ch['chapter_number']} | "
                    f"Sayfa {self.current_page_idx + 1}/{self.total_pages}",
                    flush=True,
                )
                return
        print(f"[!] Bolum bulunamadi: {chapter_num}", file=sys.stderr, flush=True)

    # ------------------------------------------------------------------ kutuphane
    def _build_library_page(self) -> Adw.NavigationPage:
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        self.library_window_title = Adw.WindowTitle(title="Kütüphane", subtitle="")
        header.set_title_widget(self.library_window_title)

        search_btn = Gtk.ToggleButton(icon_name="system-search-symbolic")
        search_btn.add_css_class("reader-touch-btn")
        search_btn.set_tooltip_text("Seri ara")
        header.pack_start(search_btn)

        refresh_btn = Gtk.Button(icon_name="view-refresh-symbolic")
        refresh_btn.add_css_class("reader-touch-btn")
        refresh_btn.set_tooltip_text("Klasörü yeniden tara")
        refresh_btn.connect("clicked", lambda *_: self._refresh_library(resync=True, announce=True))

        settings_btn = Gtk.Button(icon_name="folder-symbolic")
        settings_btn.add_css_class("reader-touch-btn")
        settings_btn.set_tooltip_text("Kütüphane dizini ve ayarlar")
        settings_btn.connect("clicked", lambda *_: self._open_settings_dialog())

        add_btn = Gtk.Button(icon_name="list-add-symbolic")
        add_btn.add_css_class("reader-touch-btn")
        add_btn.add_css_class("suggested-action")
        add_btn.set_tooltip_text("Manga / PDF yükle")
        add_btn.connect("clicked", lambda *_: self._open_import_dialog())

        self.vault_btn = Gtk.Button(icon_name="changes-prevent-symbolic")
        self.vault_btn.add_css_class("reader-touch-btn")
        self.vault_btn.set_tooltip_text("Gizli Alanı Aç")
        self.vault_btn.connect("clicked", lambda *_: self._on_vault_button_clicked())

        header.pack_end(add_btn)
        header.pack_end(self.vault_btn)
        header.pack_end(refresh_btn)
        header.pack_end(settings_btn)
        toolbar.add_top_bar(header)

        self.search_entry = Gtk.SearchEntry(placeholder_text="Seri adı, yazar, etiket yaz…")
        self.search_entry.set_hexpand(True)
        self.search_entry.connect("search-changed", self._on_search_changed)
        self.search_bar = Gtk.SearchBar()
        self.search_bar.set_child(self.search_entry)
        self.search_bar.connect_entry(self.search_entry)
        search_btn.bind_property(
            "active", self.search_bar, "search-mode-enabled",
            GObject.BindingFlags.BIDIRECTIONAL | GObject.BindingFlags.SYNC_CREATE,
        )
        toolbar.add_top_bar(self.search_bar)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        content.set_margin_top(12)
        content.set_margin_bottom(24)
        content.set_margin_start(12)
        content.set_margin_end(12)

        # Durum ve etiket filtre cubugu
        filter_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        filter_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)

        status_model = Gtk.StringList.new(["Tüm Durumlar", "Devam Ediyor", "Ara Verdi", "Bitti", "Bilinmiyor"])
        self.status_dropdown = Gtk.DropDown(model=status_model)
        self.status_dropdown.set_hexpand(True)
        self.status_dropdown.connect("notify::selected", self._on_status_filter_changed)

        self.tag_mode_btn = Gtk.ToggleButton(label="Etiket: Hepsi")
        self.tag_mode_btn.add_css_class("tag-chip")
        self.tag_mode_btn.set_tooltip_text("Etiket eşleştirme kipi (Hepsi / Herhangi biri)")
        self.tag_mode_btn.connect("toggled", self._on_tag_mode_toggled)

        self.only_hidden_btn = Gtk.ToggleButton(label="Yalnızca gizli")
        self.only_hidden_btn.add_css_class("tag-chip")
        self.only_hidden_btn.set_tooltip_text("Yalnızca gizli serileri göster")
        self.only_hidden_btn.set_visible(False)
        self.only_hidden_btn.connect("toggled", self._on_only_hidden_toggled)

        filter_row.append(self.status_dropdown)
        filter_row.append(self.tag_mode_btn)
        filter_row.append(self.only_hidden_btn)
        filter_box.append(filter_row)

        self.tag_chip_box = Gtk.FlowBox()
        self.tag_chip_box.set_selection_mode(Gtk.SelectionMode.NONE)
        self.tag_chip_box.set_row_spacing(6)
        self.tag_chip_box.set_column_spacing(6)
        self.tag_chip_box.set_visible(False)
        filter_box.append(self.tag_chip_box)
        content.append(filter_box)

        # Kaldigin yerden karti
        self.resume_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.resume_card.add_css_class("hero-card")
        eyebrow = Gtk.Label(label="KALDIĞIN YERDEN", xalign=0)
        eyebrow.add_css_class("hero-eyebrow")
        self.resume_title = Gtk.Label(label="", xalign=0)
        self.resume_title.add_css_class("hero-title")
        self.resume_title.set_wrap(True)
        self.resume_label = Gtk.Label(label="Henüz okuma geçmişi yok", xalign=0)
        self.resume_label.add_css_class("hero-sub")
        self.resume_label.set_wrap(True)
        self.resume_progress = Gtk.ProgressBar()
        self.resume_progress.set_margin_top(4)
        self.resume_btn = Gtk.Button()
        self.resume_btn.set_child(Adw.ButtonContent(icon_name="media-playback-start-symbolic", label="Okumaya Devam Et"))
        self.resume_btn.add_css_class("hero-btn")
        self.resume_btn.add_css_class("opaque")
        self.resume_btn.set_margin_top(6)
        self.resume_btn.connect("clicked", self._on_resume_clicked)
        for w in (eyebrow, self.resume_title, self.resume_label, self.resume_progress, self.resume_btn):
            self.resume_card.append(w)
        self.resume_card.set_visible(False)
        content.append(self.resume_card)

        # Bolum basligi
        sec = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        sec_title = Gtk.Label(label="Seriler", xalign=0)
        sec_title.add_css_class("section-title")
        self.library_count_label = Gtk.Label(label="0")
        self.library_count_label.add_css_class("count-badge")
        sec.append(sec_title)
        sec.append(self.library_count_label)
        content.append(sec)

        self.library_list = Gtk.ListBox()
        self.library_list.add_css_class("boxed-list")
        self.library_list.set_selection_mode(Gtk.SelectionMode.NONE)
        self.library_list.set_filter_func(self._library_filter)

        empty_actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        empty_actions.set_halign(Gtk.Align.CENTER)
        empty_import_btn = Gtk.Button(label="Manga Yükle")
        empty_import_btn.add_css_class("pill")
        empty_import_btn.add_css_class("suggested-action")
        empty_import_btn.add_css_class("reader-nav-btn")
        empty_import_btn.connect("clicked", lambda *_: self._open_import_dialog())
        empty_dir_btn = Gtk.Button(label="Kütüphane Klasörünü Seç")
        empty_dir_btn.add_css_class("pill")
        empty_dir_btn.add_css_class("reader-nav-btn")
        empty_dir_btn.connect("clicked", lambda *_: self._open_settings_dialog())
        empty_actions.append(empty_import_btn)
        empty_actions.append(empty_dir_btn)

        empty = Adw.StatusPage(
            icon_name="folder-documents-symbolic",
            title="Kütüphane boş",
            description=_esc(f"PDF klasörlerini şuraya kopyala:\n{self.library_root}\n\nÖrn: <Seri>/tr/1.pdf"),
            child=empty_actions,
        )
        self.empty_status_page = empty
        no_hit = Adw.StatusPage(
            icon_name="system-search-symbolic",
            title="Sonuç yok",
            description="Farklı bir arama dene.",
        )
        self.library_stack = Gtk.Stack()
        self.library_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.library_stack.set_vhomogeneous(False)
        self.library_stack.set_hhomogeneous(False)
        self.library_stack.add_named(self.library_list, "list")
        self.library_stack.add_named(empty, "empty")
        self.library_stack.add_named(no_hit, "nohit")
        content.append(self.library_stack)

        clamp = Adw.Clamp(maximum_size=640)
        clamp.set_child(content)
        scrolled = Gtk.ScrolledWindow(vexpand=True)
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_child(clamp)
        toolbar.set_content(scrolled)
        return Adw.NavigationPage(title="Kütüphane", child=toolbar)

    def _library_filter(self, row: Gtk.ListBoxRow) -> bool:
        mid = self._row_keys.get(row)
        if mid is None:
            return True
        return any(int(item["id"]) == mid for item in self._filtered_items)

    def _on_search_changed(self, entry: Gtk.SearchEntry) -> None:
        self._library_query = entry.get_text().strip().casefold()
        self._apply_library_filters()

    def _on_status_filter_changed(self, dropdown: Gtk.DropDown, _pspec: Any) -> None:
        idx = int(dropdown.get_selected())
        mapping = ["all", "devam", "ara_verdi", "bitti", "bilinmiyor"]
        self._pub_status = mapping[idx] if 0 <= idx < len(mapping) else "all"
        self._apply_library_filters()

    def _on_tag_mode_toggled(self, btn: Gtk.ToggleButton) -> None:
        if btn.get_active():
            self._tag_mode = "any"
            btn.set_label("Etiket: Herhangi biri")
        else:
            self._tag_mode = "all"
            btn.set_label("Etiket: Hepsi")
        self._apply_library_filters()

    def _on_only_hidden_toggled(self, btn: Gtk.ToggleButton) -> None:
        self._only_hidden_filter = bool(btn.get_active()) and self.vault.unlocked
        self._refresh_library(resync=False)

    def _on_tag_chip_toggled(self, btn: Gtk.ToggleButton, tag: str) -> None:
        if btn.get_active():
            self._selected_tags.add(tag)
        else:
            self._selected_tags.discard(tag)
        self._apply_library_filters()

    def _rebuild_tag_chips(self) -> None:
        if self.tag_chip_box is None:
            return
        while (child := self.tag_chip_box.get_first_child()) is not None:
            self.tag_chip_box.remove(child)
        tags = list_all_library_tags(self.db_path, vault_unlocked=self.vault.unlocked)
        self._selected_tags = {t for t in self._selected_tags if any(t.casefold() == x.casefold() for x in tags)}
        for tag in tags:
            btn = Gtk.ToggleButton(label=tag)
            btn.add_css_class("tag-chip")
            btn.set_active(any(t.casefold() == tag.casefold() for t in self._selected_tags))
            btn.connect("toggled", self._on_tag_chip_toggled, tag)
            self.tag_chip_box.append(btn)
        self.tag_chip_box.set_visible(bool(tags))

    def _apply_library_filters(self) -> None:
        self._filtered_items = filter_library_advanced(
            self._library_items,
            query=self._library_query,
            selected_tags=sorted(self._selected_tags),
            tag_mode=self._tag_mode,
            pub_status=self._pub_status,
            db_path=self.db_path,
        )
        self._matched_chapters_by_mid = {
            int(item["id"]): set(int(cid) for cid in item.get("matched_chapter_ids", []))
            for item in self._filtered_items
            if item.get("matched_chapter_ids")
        }
        if self.library_list is not None:
            self.library_list.invalidate_filter()
        self._update_library_stack()

    def _update_library_stack(self) -> None:
        if self.library_stack is None:
            return
        if not self._library_items:
            self.library_stack.set_visible_child_name("empty")
        elif not self._filtered_items:
            self.library_stack.set_visible_child_name("nohit")
        else:
            self.library_stack.set_visible_child_name("list")

    def _refresh_library(self, resync: bool = True, announce: bool = False) -> None:
        if resync:
            res = sync_disk_library(self.library_root, self.db_path)
            if announce:
                if res["added_mangas"] or res["added_chapters"]:
                    self._toast(f"{res['added_mangas']} yeni seri, {res['added_chapters']} yeni bölüm eklendi")
                else:
                    self._toast("Kütüphane güncel")
        if self.library_list is None:
            return
        while (child := self.library_list.get_first_child()) is not None:
            self.library_list.remove(child)
        self._row_keys.clear()

        self._update_vault_ui_state()
        resume = get_resume_target(self.db_path, vault_unlocked=self.vault.unlocked)
        if self.resume_card is not None and self.resume_btn is not None:
            if resume:
                self.resume_title.set_text(resume["manga_title"])
                self.resume_label.set_text(
                    f"Bölüm {resume['chapter_number']} • Sayfa {resume['current_page']}/{resume['total_pages']}"
                )
                self.resume_progress.set_fraction(reading_fraction(resume["current_page"], resume["total_pages"]))
                self.resume_btn.set_sensitive(True)
                self.resume_card.set_visible(True)
            else:
                self.resume_label.set_text("Henüz okuma geçmişi yok")
                self.resume_btn.set_sensitive(False)
                self.resume_card.set_visible(False)

        self._library_items = load_library_summary(
            self.db_path,
            vault_unlocked=self.vault.unlocked,
            only_hidden=(self._only_hidden_filter and self.vault.unlocked),
        )
        self._rebuild_tag_chips()
        total_ch = 0
        for m in self._library_items:
            total = int(m["chapter_count"] or 0)
            done = int(m.get("completed_count") or 0)
            started = int(m.get("started_count") or 0)
            total_ch += total
            parts = [f"{total} bölüm"]
            if done:
                parts.append(f"{done} okundu")
            elif started:
                parts.append("okunuyor")
            else:
                parts.append("yeni")
            meta_parts: list[str] = []
            if m.get("author"):
                meta_parts.append(str(m["author"]))
            if m.get("artist") and m.get("artist") != m.get("author"):
                meta_parts.append(f"Çizer: {m['artist']}")
            if m.get("publication_status") and m.get("publication_status") != "bilinmiyor":
                meta_parts.append(str(m["publication_status"]))
            if m.get("categories"):
                meta_parts.append(str(m["categories"]))
            subtitle_str = " • ".join(parts)
            if meta_parts:
                subtitle_str = f"{subtitle_str}\n{' • '.join(meta_parts)}"

            row = Adw.ActionRow(title=_esc(m["title"]), subtitle=_esc(subtitle_str))
            row.set_subtitle_lines(2)
            row.add_css_class("big-row")
            row.set_activatable(True)
            avatar = Adw.Avatar(size=44, text=m["title"], show_initials=True)
            row.add_prefix(avatar)

            mid = int(m["id"])
            info_btn = Gtk.Button(icon_name="dialog-information-symbolic")
            info_btn.add_css_class("flat")
            info_btn.add_css_class("reader-touch-btn")
            info_btn.set_tooltip_text("Seri Bilgisi (Info)")
            info_btn.set_valign(Gtk.Align.CENTER)
            info_btn.connect("clicked", lambda _b, i=mid: self._open_info_dialog(i))
            row.add_suffix(info_btn)

            if total > 0 and (done or started):
                pct = int(round(reading_fraction(done, total) * 100))
                badge = Gtk.Label(label="✓" if done >= total else f"%{pct}")
                badge.add_css_class("pct-badge")
                if done >= total:
                    badge.add_css_class("done")
                badge.set_valign(Gtk.Align.CENTER)
                row.add_suffix(badge)
            row.add_suffix(Gtk.Image.new_from_icon_name("go-next-symbolic"))
            mtitle = m["title"]
            row.connect("activated", lambda _r, i=mid, t=mtitle: self._open_chapters(i, t))
            self._row_keys[row] = mid
            self.library_list.append(row)

        n = len(self._library_items)
        if self.empty_status_page is not None:
            self.empty_status_page.set_description(
                _esc(f"PDF klasörlerini şuraya kopyala:\n{self.library_root}\n\nÖrn: <Seri>/tr/1.pdf")
            )
        if self.library_count_label is not None:
            self.library_count_label.set_text(str(n))
        if self.library_window_title is not None:
            self.library_window_title.set_subtitle(f"{n} seri • {total_ch} bölüm" if n else "")
        self._apply_library_filters()

    def _on_resume_clicked(self, *_args) -> None:
        resume = get_resume_target(self.db_path, vault_unlocked=self.vault.unlocked)
        if not resume:
            return
        self._open_chapters(resume["manga_id"], resume["manga_title"])
        for idx, ch in enumerate(self.current_chapters):
            if ch["id"] == resume["chapter_id"]:
                self._open_reader(idx, start_page=max(0, resume["current_page"] - 1))
                return

    # ------------------------------------------------------------------ bolumler
    def _load_manga_chapters(self, manga_id: int, manga_title: str) -> None:
        self.current_manga_id = manga_id
        self.current_manga_title = manga_title
        hidden_cids: set[int] = set()
        if not self.vault.unlocked:
            scope = get_hidden_scope(self.db_path)
            if int(manga_id) in scope["hidden_manga_ids"]:
                self.current_chapters = []
                return
            hidden_cids = scope["hidden_chapter_ids"]

        with _connect_db(self.db_path) as conn:
            chapters = conn.execute(
                """
                SELECT c.id, c.chapter_number, c.lang, c.volume, c.tags, c.page_count,
                       c.library_pdf_path, rp.current_page, rp.total_pages AS rp_total_pages,
                       rp.is_completed, rp.last_read_at
                FROM chapters c
                LEFT JOIN reading_progress rp ON rp.chapter_id = c.id
                WHERE c.manga_id = ?
                ORDER BY c.chapter_sort, c.lang
                """,
                (manga_id,),
            ).fetchall()

        self.current_chapters = []
        for c in chapters:
            if not self.vault.unlocked and int(c["id"]) in hidden_cids:
                continue
            resolved = resolve_chapter_pdf(
                self.library_root, manga_title, c["chapter_number"], c["library_pdf_path"], lang=c["lang"] or ""
            )
            if resolved is None:
                continue
            pg_count = int(c["page_count"] or c["rp_total_pages"] or 0)
            self.current_chapters.append(
                {
                    "id": int(c["id"]),
                    "chapter_number": c["chapter_number"],
                    "lang": c["lang"] or "tr",
                    "volume": c["volume"] or "",
                    "tags": c["tags"] or "",
                    "page_count": pg_count,
                    "pdf_path": str(resolved),
                    "current_page": int(c["current_page"] or 0),
                    "is_completed": bool(c["is_completed"]),
                    "last_read_at": c["last_read_at"] or "",
                }
            )

    def _update_chapters_header(self) -> None:
        total = len(self.current_chapters)
        done = sum(1 for c in self.current_chapters if c["is_completed"])
        if self.chapters_window_title is not None:
            self.chapters_window_title.set_subtitle(f"{total} bölüm")
        if self.chapters_stats_label is not None:
            self.chapters_stats_label.set_text(f"{done} / {total} bölüm okundu")
        if self.chapters_progress is not None:
            self.chapters_progress.set_fraction(reading_fraction(done, total))
        if self.chapters_continue_btn is not None:
            target = pick_continue_chapter(self.current_chapters)
            started = any(c["last_read_at"] for c in self.current_chapters)
            if target is None:
                label = "Okunacak bölüm yok"
            elif not started:
                label = "Okumaya Başla"
            else:
                label = f"Devam Et • Bölüm {self.current_chapters[target[0]]['chapter_number']}"
            self.chapters_continue_btn.set_child(
                Adw.ButtonContent(icon_name="media-playback-start-symbolic", label=label)
            )
            self.chapters_continue_btn.set_sensitive(target is not None)

    def _populate_chapters_listbox(self) -> None:
        self._update_chapters_header()
        if self.chapters_listbox is None:
            return
        while (child := self.chapters_listbox.get_first_child()) is not None:
            self.chapters_listbox.remove(child)

        matched_ids = set()
        if self.chapters_manga_id is not None:
            matched_ids = self._matched_chapters_by_mid.get(self.chapters_manga_id, set())

        filter_active = bool(matched_ids) and not self._show_all_chapters_override
        if self.chapters_filter_banner is not None:
            self.chapters_filter_banner.set_visible(bool(matched_ids))

        order = list(range(len(self.current_chapters)))
        if self.chapters_desc:
            order.reverse()
        for idx in order:
            ch = self.current_chapters[idx]
            is_matched = ch["id"] in matched_ids
            if filter_active and not is_matched:
                continue
            pg_total = ch["page_count"] or 0
            if ch["is_completed"]:
                sub = f"Okundu • {pg_total} sayfa" if pg_total else "Okundu"
                icon, icon_css = "object-select-symbolic", "status-done"
            elif ch["current_page"] > 0:
                sub = f"Sayfa {ch['current_page']}/{pg_total or '?'}"
                icon, icon_css = "media-playback-start-symbolic", "status-reading"
            else:
                sub = f"{pg_total} sayfa" if pg_total else "Yeni"
                icon, icon_css = None, ""
            if ch.get("tags"):
                sub = f"{sub} • {ch['tags']}"
            title_txt = f"Bölüm {ch['chapter_number']}"
            if ch.get("lang"):
                title_txt = f"{title_txt} ({ch['lang']})"
            row = Adw.ActionRow(title=_esc(title_txt), subtitle=_esc(sub))
            row.add_css_class("big-row")
            if is_matched:
                row.add_css_class("matched-chapter")
            row.set_activatable(True)
            if icon:
                img = Gtk.Image.new_from_icon_name(icon)
                img.add_css_class(icon_css)
                row.add_suffix(img)
            if not ch["is_completed"] and ch["current_page"] > 0 and pg_total:
                bar = Gtk.ProgressBar()
                bar.add_css_class("thin")
                bar.set_fraction(reading_fraction(ch["current_page"], pg_total))
                bar.set_size_request(56, -1)
                bar.set_valign(Gtk.Align.CENTER)
                row.add_suffix(bar)
            if ch["is_completed"]:
                row.set_opacity(0.7)
            row.connect("activated", lambda _r, i=idx: self._open_chapter_from_list(i))
            self.chapters_listbox.append(row)

    def _open_chapter_from_list(self, idx: int) -> None:
        if 0 <= idx < len(self.current_chapters):
            ch = self.current_chapters[idx]
            start_pg = (
                max(0, ch["current_page"] - 1)
                if ch["current_page"] > 0 and not ch["is_completed"]
                else 0
            )
            self._open_reader(idx, start_pg)

    def _on_continue_clicked(self, *_args) -> None:
        target = pick_continue_chapter(self.current_chapters)
        if target is not None:
            self._open_reader(target[0], target[1])

    def _toggle_chapter_sort(self, btn: Gtk.Button) -> None:
        self.chapters_desc = not self.chapters_desc
        btn.set_icon_name("view-sort-descending-symbolic" if self.chapters_desc else "view-sort-ascending-symbolic")
        self._populate_chapters_listbox()

    def _open_chapters(self, manga_id: int, title: str) -> None:
        self.chapters_manga_id = manga_id
        self.chapters_manga_title = title
        self._show_all_chapters_override = False
        self._load_manga_chapters(manga_id, title)

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        self.chapters_window_title = Adw.WindowTitle(title=title, subtitle="")
        header.set_title_widget(self.chapters_window_title)

        info_btn = Gtk.Button(icon_name="dialog-information-symbolic")
        info_btn.add_css_class("reader-touch-btn")
        info_btn.set_tooltip_text("Seri Bilgisi (Info)")
        info_btn.connect("clicked", lambda *_, mid=manga_id: self._open_info_dialog(mid))

        sort_btn = Gtk.Button(
            icon_name="view-sort-descending-symbolic" if self.chapters_desc else "view-sort-ascending-symbolic"
        )
        sort_btn.add_css_class("reader-touch-btn")
        sort_btn.set_tooltip_text("Sıralamayı değiştir")
        sort_btn.connect("clicked", self._toggle_chapter_sort)

        m_lang = _LANG_TITLE_RE.fullmatch(title)
        preset_title = m_lang.group(1) if m_lang else title
        preset_lang = m_lang.group(2).lower() if m_lang else ""
        add_ch_btn = Gtk.Button(icon_name="list-add-symbolic")
        add_ch_btn.add_css_class("reader-touch-btn")
        add_ch_btn.set_tooltip_text("Bu seriye bölüm ekle")
        add_ch_btn.connect(
            "clicked",
            lambda *_, pt=preset_title, pl=preset_lang: self._open_import_dialog(
                preset_title=pt, preset_lang=pl
            ),
        )

        del_btn = Gtk.Button(icon_name="user-trash-symbolic")
        del_btn.add_css_class("reader-touch-btn")
        del_btn.set_tooltip_text("Seriyi sil")
        del_btn.connect("clicked", lambda *_, mid=manga_id, mt=title: self._confirm_delete_series(mid, mt))

        header.pack_end(add_ch_btn)
        header.pack_end(sort_btn)
        header.pack_end(info_btn)
        header.pack_end(del_btn)
        toolbar.add_top_bar(header)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        content.set_margin_top(12)
        content.set_margin_bottom(24)
        content.set_margin_start(12)
        content.set_margin_end(12)

        hero = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        hero.add_css_class("hero-card")
        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        top.append(Adw.Avatar(size=56, text=title, show_initials=True))
        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        info.set_valign(Gtk.Align.CENTER)
        t_lbl = Gtk.Label(label=title, xalign=0)
        t_lbl.add_css_class("hero-title")
        t_lbl.set_wrap(True)
        self.chapters_stats_label = Gtk.Label(label="", xalign=0)
        self.chapters_stats_label.add_css_class("hero-sub")
        info.append(t_lbl)
        info.append(self.chapters_stats_label)
        top.append(info)
        hero.append(top)
        self.chapters_progress = Gtk.ProgressBar()
        self.chapters_progress.set_margin_top(4)
        hero.append(self.chapters_progress)
        self.chapters_continue_btn = Gtk.Button()
        self.chapters_continue_btn.add_css_class("hero-btn")
        self.chapters_continue_btn.add_css_class("opaque")
        self.chapters_continue_btn.set_margin_top(6)
        self.chapters_continue_btn.connect("clicked", self._on_continue_clicked)
        hero.append(self.chapters_continue_btn)
        content.append(hero)

        self.chapters_filter_banner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        banner_lbl = Gtk.Label(label="Seçili etiketle eşleşen bölümler gösteriliyor", xalign=0)
        banner_lbl.add_css_class("dim-label")
        banner_lbl.set_hexpand(True)
        show_all_btn = Gtk.ToggleButton(label="Tümünü Göster")
        show_all_btn.add_css_class("tag-chip")
        show_all_btn.connect(
            "toggled",
            lambda b: (
                setattr(self, "_show_all_chapters_override", b.get_active()),
                self._populate_chapters_listbox(),
            ),
        )
        self.chapters_filter_banner.append(banner_lbl)
        self.chapters_filter_banner.append(show_all_btn)
        self.chapters_filter_banner.set_visible(False)
        content.append(self.chapters_filter_banner)

        self.chapters_listbox = Gtk.ListBox()
        self.chapters_listbox.add_css_class("boxed-list")
        self.chapters_listbox.set_selection_mode(Gtk.SelectionMode.NONE)
        if self.current_chapters:
            content.append(self.chapters_listbox)
        else:
            content.append(
                Adw.StatusPage(
                    icon_name="dialog-warning-symbolic",
                    title="PDF bulunamadı",
                    description="Bu serinin bölüm dosyaları diskte yok.",
                )
            )
        self._populate_chapters_listbox()

        clamp = Adw.Clamp(maximum_size=640)
        clamp.set_child(content)
        scrolled = Gtk.ScrolledWindow(vexpand=True)
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_child(clamp)
        toolbar.set_content(scrolled)
        self.chapters_page = Adw.NavigationPage(title=title, child=toolbar)
        if self.nav_view:
            self.nav_view.push(self.chapters_page)

    # ------------------------------------------------------------------ okuyucu
    def _format_chapter_subtitle(self, ch: dict[str, Any]) -> str:
        parts: list[str] = []
        if ch.get("volume"):
            parts.append(f"Cilt {ch['volume']}")
        parts.append(f"Bölüm {ch['chapter_number']}")
        if self.total_pages > 0:
            parts.append(f"Sayfa {self.current_page_idx + 1}/{self.total_pages}")
        return " • ".join(parts)

    def _view_mode_label(self) -> str:
        return {"single": "Tek", "double": "Çift", "vertical": "Dikey"}.get(self.view_mode, "Tek")

    def _open_reader(self, chapter_idx: int, start_page: int = 0) -> None:
        if not (0 <= chapter_idx < len(self.current_chapters)):
            return
        self.current_chapter_idx = chapter_idx
        ch = self.current_chapters[chapter_idx]
        pdf_uri = Path(ch["pdf_path"]).resolve().as_uri()
        self.poppler_doc = Poppler.Document.new_from_file(pdf_uri, None)
        self.total_pages = self.poppler_doc.get_n_pages()
        self.current_page_idx = max(0, min(max(0, self.total_pages - 1), start_page))
        self._chapter_last_pages[int(ch["id"])] = self.current_page_idx
        self.zoom_scale = 1.0
        self._chrome_visible = False

        toolbar = Adw.ToolbarView()
        self.reader_toolbar = toolbar
        toolbar.set_reveal_top_bars(False)
        toolbar.set_reveal_bottom_bars(False)

        header = Adw.HeaderBar()
        header.set_show_back_button(False)

        back_btn = Gtk.Button(icon_name="go-previous-symbolic")
        back_btn.add_css_class("reader-touch-btn")
        back_btn.set_tooltip_text("Bölüm listesine dön")
        back_btn.connect("clicked", lambda *_: self._exit_reader())
        header.pack_start(back_btn)

        self.reader_title = Adw.WindowTitle(
            title=self.current_manga_title, subtitle=self._format_chapter_subtitle(ch)
        )
        header.set_title_widget(self.reader_title)

        info_btn = Gtk.Button(icon_name="dialog-information-symbolic")
        info_btn.add_css_class("reader-touch-btn")
        info_btn.set_tooltip_text("Seri Bilgisi (I)")
        info_btn.connect("clicked", lambda *_: (self._touch_panel_activity(), self._open_info_dialog()))

        settings_btn = Gtk.Button(icon_name="emblem-system-symbolic")
        settings_btn.add_css_class("reader-touch-btn")
        settings_btn.set_tooltip_text("Ayarlar")
        settings_btn.connect("clicked", lambda *_: (self._touch_panel_activity(), self._open_settings_dialog()))

        self.view_mode_btn = Gtk.Button(label=self._view_mode_label())
        self.view_mode_btn.add_css_class("reader-touch-btn")
        self.view_mode_btn.set_tooltip_text("Okuma görünümü (Tek / Çift / Dikey)")
        self.view_mode_btn.connect("clicked", lambda *_: (self._touch_panel_activity(), self._cycle_view_mode()))

        # Zoom: header'i sikistirmamak icin acilir panelde
        self.zoom_out_btn = Gtk.Button(icon_name="zoom-out-symbolic")
        self.zoom_out_btn.add_css_class("reader-touch-btn")
        self.zoom_out_btn.connect("clicked", lambda *_: (self._touch_panel_activity(), self._change_zoom(-0.25)))
        self.zoom_label = Gtk.Label(label="100%")
        self.zoom_label.set_width_chars(5)
        self.zoom_in_btn = Gtk.Button(icon_name="zoom-in-symbolic")
        self.zoom_in_btn.add_css_class("reader-touch-btn")
        self.zoom_in_btn.connect("clicked", lambda *_: (self._touch_panel_activity(), self._change_zoom(0.25)))
        self.zoom_reset_btn = Gtk.Button(icon_name="zoom-original-symbolic")
        self.zoom_reset_btn.add_css_class("reader-touch-btn")
        self.zoom_reset_btn.set_tooltip_text("Ekrana sığdır (0)")
        self.zoom_reset_btn.connect("clicked", lambda *_: (self._touch_panel_activity(), self._reset_zoom()))
        zbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        for w in (self.zoom_out_btn, self.zoom_label, self.zoom_in_btn, self.zoom_reset_btn):
            zbox.append(w)
        zoom_pop = Gtk.Popover()
        zoom_pop.set_child(zbox)
        zoom_pop.connect("notify::visible", lambda *_: self._touch_panel_activity())
        self.zoom_popover = zoom_pop
        zoom_menu = Gtk.MenuButton(icon_name="zoom-in-symbolic", popover=zoom_pop)
        zoom_menu.add_css_class("reader-touch-btn")
        zoom_menu.set_tooltip_text("Yakınlaştır")

        self.rtl_btn = Gtk.ToggleButton(label="RTL")
        self.rtl_btn.add_css_class("reader-touch-btn")
        self.rtl_btn.set_tooltip_text("Sağdan sola okuma (manga yönü)")
        self.rtl_btn.set_active(self.rtl_mode)
        self.rtl_btn.connect("toggled", self._on_rtl_toggled)

        header.pack_end(settings_btn)
        header.pack_end(info_btn)
        header.pack_end(zoom_menu)
        header.pack_end(self.view_mode_btn)
        header.pack_end(self.rtl_btn)
        toolbar.add_top_bar(header)

        self.page_picture = MangaPageWidget()
        self.page_picture.set_hexpand(True)
        self.page_picture.set_vexpand(True)

        self.page_picture_second = MangaPageWidget()
        self.page_picture_second.set_hexpand(True)
        self.page_picture_second.set_vexpand(True)
        self.page_picture_second.set_visible(False)

        self.page_spread_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.page_spread_box.set_hexpand(True)
        self.page_spread_box.set_vexpand(True)
        self.page_spread_box.append(self.page_picture)
        self.page_spread_box.append(self.page_picture_second)

        self.vertical_strip_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.vertical_strip_box.set_hexpand(True)
        self.vertical_strip_box.set_vexpand(True)
        self._vertical_widgets.clear()

        self.page_scroll = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        self.page_scroll.add_css_class("reader-surface")
        self.page_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        self.page_scroll.set_kinetic_scrolling(self.view_mode == "vertical")
        self.page_scroll.set_child(
            self.vertical_strip_box if self.view_mode == "vertical" else self.page_spread_box
        )

        drag = Gtk.GestureDrag()
        drag.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        drag.connect("drag-end", self._on_drag_end)
        self.page_scroll.add_controller(drag)

        click = Gtk.GestureClick()
        click.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        click.connect("released", self._on_picture_tap)
        self.page_scroll.add_controller(click)

        overlay = Gtk.Overlay()
        overlay.set_child(self.page_scroll)
        self.page_osd = Gtk.Label(label="")
        self.page_osd.add_css_class("osd-badge")
        self.page_osd.set_halign(Gtk.Align.END)
        self.page_osd.set_valign(Gtk.Align.END)
        self.page_osd.set_margin_end(14)
        self.page_osd.set_margin_bottom(14)
        self.page_osd.set_can_target(False)
        self.page_osd.set_visible(False)
        overlay.add_overlay(self.page_osd)
        toolbar.set_content(overlay)

        controls = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        controls.set_margin_top(6)
        controls.set_margin_bottom(8)
        controls.set_margin_start(10)
        controls.set_margin_end(10)

        panel_motion = Gtk.EventControllerMotion()
        panel_motion.connect("enter", lambda *_: self._set_panel_interacting(True))
        panel_motion.connect("leave", lambda *_: self._set_panel_interacting(False))
        panel_motion.connect("motion", lambda *_: self._touch_panel_activity())
        controls.add_controller(panel_motion)

        top_motion = Gtk.EventControllerMotion()
        top_motion.connect("enter", lambda *_: self._set_panel_interacting(True))
        top_motion.connect("leave", lambda *_: self._set_panel_interacting(False))
        top_motion.connect("motion", lambda *_: self._touch_panel_activity())
        header.add_controller(top_motion)

        slider_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        upper_bound = max(2, self.total_pages)
        self.page_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 1, upper_bound, 1)
        self.page_scale.add_css_class("reader-slider")
        self.page_scale.set_hexpand(True)
        self.page_scale.set_draw_value(False)
        self.page_scale.set_sensitive(self.total_pages > 1)
        self._scale_handler = self.page_scale.connect("value-changed", self._on_slider_changed)

        self.page_label = Gtk.Label(label="1 / 1")
        self.page_label.add_css_class("numeric")
        self.page_label.set_width_chars(8)
        slider_row.append(self.page_scale)
        slider_row.append(self.page_label)
        controls.append(slider_row)

        series_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.series_progress_bar = Gtk.ProgressBar()
        self.series_progress_bar.add_css_class("thin")
        self.series_progress_bar.set_hexpand(True)
        self.series_progress_bar.set_valign(Gtk.Align.CENTER)
        self.series_progress_label = Gtk.Label(label="")
        self.series_progress_label.add_css_class("dim-label")
        self.series_progress_label.add_css_class("numeric")
        series_row.append(self.series_progress_bar)
        series_row.append(self.series_progress_label)
        controls.append(series_row)

        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.prev_ch_btn = Gtk.Button(icon_name="media-skip-backward-symbolic")
        self.prev_ch_btn.set_tooltip_text("Önceki bölüm")
        self.prev_ch_btn.add_css_class("reader-nav-btn")
        self.prev_ch_btn.connect("clicked", lambda *_: (self._touch_panel_activity(), self._switch_chapter(-1)))

        self.prev_pg_btn = Gtk.Button()
        self.prev_pg_btn.set_child(Adw.ButtonContent(icon_name="go-previous-symbolic", label="Önceki"))
        self.prev_pg_btn.add_css_class("reader-nav-btn")
        self.prev_pg_btn.set_hexpand(True)
        self.prev_pg_btn.connect("clicked", lambda *_: (self._touch_panel_activity(), self._step_page(-1)))

        self.next_pg_btn = Gtk.Button()
        self.next_pg_btn.set_child(Adw.ButtonContent(icon_name="go-next-symbolic", label="Sonraki"))
        self.next_pg_btn.add_css_class("reader-nav-btn")
        self.next_pg_btn.add_css_class("suggested-action")
        self.next_pg_btn.set_hexpand(True)
        self.next_pg_btn.connect("clicked", lambda *_: (self._touch_panel_activity(), self._step_page(1)))

        self.next_ch_btn = Gtk.Button(icon_name="media-skip-forward-symbolic")
        self.next_ch_btn.set_tooltip_text("Sonraki bölüm")
        self.next_ch_btn.add_css_class("reader-nav-btn")
        self.next_ch_btn.connect("clicked", lambda *_: (self._touch_panel_activity(), self._switch_chapter(1)))

        for w in (self.prev_ch_btn, self.prev_pg_btn, self.next_pg_btn, self.next_ch_btn):
            btn_row.append(w)
        controls.append(btn_row)
        toolbar.add_bottom_bar(controls)

        self.reader_page = Adw.NavigationPage(
            title=f"Bölüm {ch['chapter_number']}", child=toolbar
        )
        self.reader_page.set_can_pop(False)
        if self.nav_view:
            self.nav_view.push(self.reader_page)

        self._update_series_progress_bar()
        self._render_current_page()

    def _on_rtl_toggled(self, btn: Gtk.ToggleButton) -> None:
        self._touch_panel_activity()
        self.rtl_mode = btn.get_active()
        try:
            save_app_config({"rtl_mode": self.rtl_mode})
        except Exception:
            pass
        self._toast("Sağdan sola okuma açık" if self.rtl_mode else "Soldan sağa okuma açık")
        if self.poppler_doc is not None and self.view_mode == "double":
            self._render_current_page()

    # ------------------------------------------------------------------ yukleme ve dizin yonetimi
    def _open_folder_externally(self, path: Path) -> None:
        """Verilen dizini olusturup sistem dosya yoneticisinde acar."""
        target = Path(path).expanduser().resolve()
        try:
            target.mkdir(parents=True, exist_ok=True)
        except Exception as exc:
            self._toast(f"Dizin oluşturulamadı: {exc}")
            return

        if hasattr(Gtk, "FileLauncher") and self.win is not None:
            try:
                launcher = Gtk.FileLauncher.new(Gio.File.new_for_path(str(target)))

                def _on_done(_obj: Any, res: Any) -> None:
                    try:
                        launcher.launch_finish(res)
                    except Exception:
                        try:
                            subprocess.Popen(["xdg-open", str(target)])
                        except Exception as exc2:
                            self._toast(f"Klasör açılamadı: {exc2}")

                launcher.launch(self.win, None, _on_done)
                return
            except Exception:
                pass
        try:
            subprocess.Popen(["xdg-open", str(target)])
        except Exception as exc:
            self._toast(f"Klasör açılamadı: {exc}")

    def _open_import_dialog(self, preset_title: str = "", preset_lang: str = "") -> None:
        """Kullanicinin klasor veya PDF secip hedef dizine yukleyebildigi diyalog."""
        if self.win is None:
            return

        state: dict[str, Any] = {"source_dir": None, "pdf_files": []}

        dialog = Adw.Dialog(title="Manga Yükle")
        dialog.set_content_width(360)
        dialog.set_content_height(560)

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title="Manga Yükle", subtitle="Klasör veya PDF ekle"))
        toolbar.add_top_bar(header)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        content.set_margin_top(12)
        content.set_margin_bottom(24)
        content.set_margin_start(14)
        content.set_margin_end(14)

        # Kaynak grubu
        src_group = Adw.PreferencesGroup(title="Kaynak")
        pick_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        pick_row.set_margin_bottom(8)

        pick_dir_btn = Gtk.Button()
        pick_dir_btn.set_child(Adw.ButtonContent(icon_name="folder-open-symbolic", label="Klasör Seç"))
        pick_dir_btn.add_css_class("reader-nav-btn")
        pick_dir_btn.set_hexpand(True)

        pick_pdf_btn = Gtk.Button()
        pick_pdf_btn.set_child(Adw.ButtonContent(icon_name="document-open-symbolic", label="PDF Seç"))
        pick_pdf_btn.add_css_class("reader-nav-btn")
        pick_pdf_btn.set_hexpand(True)

        pick_zip_btn = Gtk.Button()
        pick_zip_btn.set_child(Adw.ButtonContent(icon_name="package-x-generic-symbolic", label="Zip Seç"))
        pick_zip_btn.add_css_class("reader-nav-btn")
        pick_zip_btn.set_hexpand(True)

        pick_info_btn = Gtk.Button()
        pick_info_btn.set_child(Adw.ButtonContent(icon_name="text-x-generic-symbolic", label="info.txt"))
        pick_info_btn.add_css_class("reader-nav-btn")
        pick_info_btn.set_hexpand(True)

        pick_row.append(pick_dir_btn)
        pick_row.append(pick_pdf_btn)
        pick_row.append(pick_zip_btn)
        pick_row.append(pick_info_btn)
        src_group.add(pick_row)

        src_entry = Adw.EntryRow(title="Kaynak dizin yolu")
        src_group.add(src_entry)

        src_status = Gtk.Label(label="Bir manga klasörü veya PDF dosyaları seçin.", xalign=0)
        src_status.add_css_class("dim-label")
        src_status.set_wrap(True)
        src_status.set_margin_top(6)
        src_group.add(src_status)
        content.append(src_group)

        # Hedef konum grubu
        dst_group = Adw.PreferencesGroup(title="Hedef Konum")
        title_entry = Adw.EntryRow(title="Seri Adı")
        if preset_title:
            title_entry.set_text(preset_title)
        lang_entry = Adw.EntryRow(title="Dil Klasörü (opsiyonel, örn: tr)")
        if preset_lang:
            lang_entry.set_text(preset_lang)
        move_switch = Adw.SwitchRow(
            title="Dosyaları taşı",
            subtitle="Kapalıysa güvenli kopya alınır",
        )
        preview_row = Adw.ActionRow(title="Yerleştirileceği Dizin", subtitle=str(self.library_root))
        preview_row.set_subtitle_lines(3)
        open_dst_btn = Gtk.Button(icon_name="folder-open-symbolic")
        open_dst_btn.add_css_class("flat")
        open_dst_btn.add_css_class("reader-touch-btn")
        open_dst_btn.set_tooltip_text("Hedef dizini dosya yöneticisinde aç")
        open_dst_btn.set_valign(Gtk.Align.CENTER)
        preview_row.add_suffix(open_dst_btn)

        for w in (title_entry, lang_entry, move_switch, preview_row):
            dst_group.add(w)
        content.append(dst_group)

        submit_btn = Gtk.Button()
        submit_btn.set_child(
            Adw.ButtonContent(icon_name="document-save-symbolic", label="Kütüphaneye Yükle ve Aç")
        )
        submit_btn.add_css_class("suggested-action")
        submit_btn.add_css_class("pill")
        submit_btn.add_css_class("reader-nav-btn")
        content.append(submit_btn)

        def _current_dest() -> Path:
            t_val = title_entry.get_text().strip()
            if not t_val and state["source_dir"] is not None:
                t_val = Path(state["source_dir"]).name
            if not t_val:
                return self.library_root
            return plan_import_destination(self.library_root, t_val, lang_entry.get_text().strip())

        def _refresh_preview(*_args) -> None:
            preview_row.set_subtitle(_esc(str(_current_dest())))

        title_entry.connect("changed", _refresh_preview)
        lang_entry.connect("changed", _refresh_preview)
        open_dst_btn.connect("clicked", lambda *_: self._open_folder_externally(_current_dest()))

        def _on_src_entry_changed(entry: Any) -> None:
            raw = entry.get_text().strip()
            if raw:
                p = Path(raw).expanduser()
                state["source_dir"] = p
                state["pdf_files"] = []
                if not title_entry.get_text().strip() and p.name:
                    title_entry.set_text(p.name)
                src_status.set_text(f"Klasör: {p}")
            else:
                state["source_dir"] = None
                if not state["pdf_files"]:
                    src_status.set_text("Bir manga klasörü veya PDF dosyaları seçin.")
            _refresh_preview()

        src_entry.connect("changed", _on_src_entry_changed)

        def _pick_folder(*_args) -> None:
            fd = Gtk.FileDialog(title="Manga Klasörü Seç")
            fd.select_folder(
                self.win,
                None,
                lambda d, res: _on_folder_picked(d, res),
            )

        def _on_folder_picked(fd: Gtk.FileDialog, res: Any) -> None:
            try:
                folder = fd.select_folder_finish(res)
            except Exception:
                return
            if folder is None or not folder.get_path():
                return
            p = Path(folder.get_path())
            state["pdf_files"] = []
            state["source_dir"] = p
            src_entry.set_text(str(p))
            if not title_entry.get_text().strip():
                title_entry.set_text(p.name)
            src_status.set_text(f"Seçilen klasör: {p.name}")
            _refresh_preview()

        def _pick_pdfs(*_args) -> None:
            fd = Gtk.FileDialog(title="PDF Dosyaları Seç")
            filt = Gtk.FileFilter()
            filt.set_name("PDF Dosyaları")
            filt.add_pattern("*.pdf")
            filt.add_pattern("*.PDF")
            filters = Gio.ListStore.new(Gtk.FileFilter)
            filters.append(filt)
            fd.set_filters(filters)
            fd.open_multiple(
                self.win,
                None,
                lambda d, res: _on_pdfs_picked(d, res),
            )

        def _on_pdfs_picked(fd: Gtk.FileDialog, res: Any) -> None:
            try:
                files = fd.open_multiple_finish(res)
            except Exception:
                return
            paths = []
            for i in range(files.get_n_items()):
                gfile = files.get_item(i)
                if gfile is not None and gfile.get_path():
                    paths.append(Path(gfile.get_path()))
            if not paths:
                return
            state["source_dir"] = None
            state["pdf_files"] = paths
            src_entry.set_text("")
            if not title_entry.get_text().strip():
                title_entry.set_text(paths[0].parent.name or paths[0].stem)
            src_status.set_text(f"{len(paths)} PDF seçildi ({paths[0].parent.name})")
            _refresh_preview()

        pick_dir_btn.connect("clicked", _pick_folder)
        pick_pdf_btn.connect("clicked", _pick_pdfs)

        def _pick_zip(*_args) -> None:
            fd = Gtk.FileDialog(title="Manga Zip Paketi Seç")
            filt = Gtk.FileFilter()
            filt.set_name("ZIP Paketi")
            filt.add_pattern("*.zip")
            filters = Gio.ListStore.new(Gtk.FileFilter)
            filters.append(filt)
            fd.set_filters(filters)
            self.vault.enter_internal_dialog()
            fd.open(self.win, None, _on_zip_picked)

        def _on_zip_picked(fd: Gtk.FileDialog, res: Any) -> None:
            self.vault.leave_internal_dialog()
            try:
                gfile = fd.open_finish(res)
            except Exception:
                return
            if gfile is None or not gfile.get_path():
                return
            zpath = Path(gfile.get_path())
            try:
                out = import_zip_package(
                    zpath,
                    self.library_root,
                    self.db_path,
                    vault_unlocked=self.vault.unlocked,
                )
            except Exception as exc:
                self._toast(f"Zip yükleme hatası: {exc}")
                return
            restore_items = [s for s in out.get("series", []) if s.get("status") == "restore_required"]
            if restore_items:
                names = ", ".join(s.get("title", "?") for s in restore_items)
                self._ask_restore_deleted_zip(zpath, names)
                dialog.close()
                return
            dialog.close()
            self._refresh_library(resync=False)
            self._toast(
                f"Zip içe aktarıldı: +{len(out['added'])} eklendi, "
                f"{len(out['updated'])} güncellendi, {len(out['skipped'])} atlandı"
            )

        def _pick_info(*_args) -> None:
            fd = Gtk.FileDialog(title="info.txt Dosyası Seç")
            filt = Gtk.FileFilter()
            filt.set_name("info.txt")
            filt.add_pattern("*.txt")
            filters = Gio.ListStore.new(Gtk.FileFilter)
            filters.append(filt)
            fd.set_filters(filters)
            self.vault.enter_internal_dialog()
            fd.open(self.win, None, _on_info_picked)

        def _on_info_picked(fd: Gtk.FileDialog, res: Any) -> None:
            self.vault.leave_internal_dialog()
            try:
                gfile = fd.open_finish(res)
            except Exception:
                return
            if gfile is None or not gfile.get_path():
                return
            try:
                out = import_info_txt(
                    Path(gfile.get_path()),
                    self.library_root,
                    self.db_path,
                    vault_unlocked=self.vault.unlocked,
                )
            except Exception as exc:
                self._toast(f"info.txt yükleme hatası: {exc}")
                return
            dialog.close()
            self._refresh_library(resync=False)
            if out.get("hidden_omitted"):
                self._toast("info.txt işlendi")
            else:
                self._toast(f"info.txt işlendi ({out.get('title', '')}: {out['status']})")

        pick_zip_btn.connect("clicked", _pick_zip)
        pick_info_btn.connect("clicked", _pick_info)

        def _on_submit(*_args) -> None:
            move_mode = bool(move_switch.get_active())
            m_title = title_entry.get_text().strip()
            m_lang = lang_entry.get_text().strip()
            try:
                if state["pdf_files"]:
                    res = import_pdf_files(
                        state["pdf_files"],
                        library_root=self.library_root,
                        db_path=self.db_path,
                        manga_title=m_title or state["pdf_files"][0].parent.name,
                        lang=m_lang,
                        move=move_mode,
                    )
                elif state["source_dir"] is not None:
                    res = import_manga_folder(
                        Path(state["source_dir"]),
                        library_root=self.library_root,
                        db_path=self.db_path,
                        manga_title=m_title,
                        lang=m_lang,
                        move=move_mode,
                    )
                else:
                    self._toast("Önce bir klasör veya PDF dosyası seçin")
                    return
            except Exception as exc:
                self._toast(f"Yükleme hatası: {exc}")
                return

            dialog.close()
            self._refresh_library(resync=False)
            self._toast(f"{res['imported_files']} PDF yüklendi → {res['dest_dir']}")

            mid = res.get("manga_id")
            mname = res.get("manga_title") or ""
            if mid is not None:
                if self.chapters_page is not None and self.chapters_manga_id == mid:
                    self._load_manga_chapters(mid, mname)
                    self._populate_chapters_listbox()
                else:
                    self._open_chapters(int(mid), str(mname))

        submit_btn.connect("clicked", _on_submit)
        _refresh_preview()

        clamp = Adw.Clamp(maximum_size=520)
        clamp.set_child(content)
        scrolled = Gtk.ScrolledWindow(vexpand=True)
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_child(clamp)
        toolbar.set_content(scrolled)
        dialog.set_child(toolbar)
        self.vault.enter_internal_dialog()
        dialog.connect("closed", lambda *_: self.vault.leave_internal_dialog())
        dialog.present(self.win)

    def _open_settings_dialog(self) -> None:
        """Gercek Linux kutuphane dizinini goruntuleme, secme ve acma diyalogu."""
        if self.win is None:
            return

        dialog = Adw.Dialog(title="Kütüphane Dizini")
        dialog.set_content_width(360)
        dialog.set_content_height(500)

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title="Kütüphane Dizini", subtitle="Gerçek Linux yolu"))
        toolbar.add_top_bar(header)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        content.set_margin_top(12)
        content.set_margin_bottom(24)
        content.set_margin_start(14)
        content.set_margin_end(14)

        dir_group = Adw.PreferencesGroup(title="Aktif Dizinler")
        dir_entry = Adw.EntryRow(title="Kütüphane Ana Dizini")
        dir_entry.set_text(str(self.library_root))

        browse_btn = Gtk.Button(icon_name="folder-open-symbolic")
        browse_btn.add_css_class("flat")
        browse_btn.add_css_class("reader-touch-btn")
        browse_btn.set_tooltip_text("Klasör seç")
        browse_btn.set_valign(Gtk.Align.CENTER)
        dir_entry.add_suffix(browse_btn)
        dir_group.add(dir_entry)

        open_row = Adw.ActionRow(
            title="Kütüphane Klasörünü Aç",
            subtitle=_esc(str(self.library_root)),
        )
        open_row.set_subtitle_lines(2)
        open_row.set_activatable(True)
        open_row.add_suffix(Gtk.Image.new_from_icon_name("folder-open-symbolic"))
        open_row.connect("activated", lambda *_: self._open_folder_externally(Path(dir_entry.get_text().strip() or self.library_root)))
        dir_group.add(open_row)

        db_row = Adw.ActionRow(
            title="Veritabanı (library.db)",
            subtitle=_esc(str(self.db_path)),
        )
        db_row.set_subtitle_lines(2)
        dir_group.add(db_row)

        cfg_row = Adw.ActionRow(
            title="Ayar Dosyası",
            subtitle=_esc(str(config_file_path())),
        )
        cfg_row.set_subtitle_lines(2)
        dir_group.add(cfg_row)
        content.append(dir_group)

        info_group = Adw.PreferencesGroup(title="Desteklenen Klasör Düzenleri")
        info_row = Adw.ActionRow(
            title="Otomatik Tanıma",
            subtitle=_esc("<Kök>/<Seri>/<bölüm>.pdf  veya  <Kök>/<Seri>/<dil>/<bölüm>.pdf"),
        )
        info_row.set_subtitle_lines(3)
        info_group.add(info_row)
        content.append(info_group)

        save_btn = Gtk.Button()
        save_btn.set_child(
            Adw.ButtonContent(icon_name="object-select-symbolic", label="Dizini Kaydet ve Tara")
        )
        save_btn.add_css_class("suggested-action")
        save_btn.add_css_class("pill")
        save_btn.add_css_class("reader-nav-btn")
        content.append(save_btn)

        def _pick_root(*_args) -> None:
            fd = Gtk.FileDialog(title="Kütüphane Ana Klasörünü Seç")
            fd.select_folder(
                self.win,
                None,
                lambda d, res: _on_root_picked(d, res),
            )

        def _on_root_picked(fd: Gtk.FileDialog, res: Any) -> None:
            try:
                folder = fd.select_folder_finish(res)
            except Exception:
                return
            if folder is not None and folder.get_path():
                dir_entry.set_text(folder.get_path())

        def _on_save(*_args) -> None:
            raw = dir_entry.get_text().strip()
            if not raw:
                self._toast("Geçerli bir dizin yolu girin")
                return
            try:
                new_root = Path(raw).expanduser().resolve()
                new_root.mkdir(parents=True, exist_ok=True)
                save_app_config({"library_root": str(new_root)})
                self.library_root = new_root
                self.db_path = resolve_db_path(None, library_root=new_root)
            except Exception as exc:
                self._toast(f"Dizin kaydedilemedi: {exc}")
                return
            dialog.close()
            self._refresh_library(resync=True, announce=True)

        browse_btn.connect("clicked", _pick_root)
        save_btn.connect("clicked", _on_save)

        clamp = Adw.Clamp(maximum_size=520)
        clamp.set_child(content)
        scrolled = Gtk.ScrolledWindow(vexpand=True)
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_child(clamp)
        toolbar.set_content(scrolled)
        dialog.set_child(toolbar)
        self.vault.enter_internal_dialog()
        dialog.connect("closed", lambda *_: self.vault.leave_internal_dialog())
        dialog.present(self.win)

    def _cancel_panel_autohide(self) -> None:
        if self._panel_autohide_id:
            GLib.source_remove(self._panel_autohide_id)
            self._panel_autohide_id = 0

    def _schedule_panel_autohide(self) -> None:
        self._cancel_panel_autohide()
        if not self._chrome_visible or self._panel_interacting:
            return
        if self.zoom_popover is not None and self.zoom_popover.get_visible():
            return
        self._panel_autohide_id = GLib.timeout_add_seconds(4, self._on_panel_autohide_timeout)

    def _on_panel_autohide_timeout(self) -> bool:
        self._panel_autohide_id = 0
        if self._panel_interacting:
            return False
        if self.zoom_popover is not None and self.zoom_popover.get_visible():
            return False
        if self._chrome_visible:
            self._set_chrome_visible(False)
        return False

    def _set_panel_interacting(self, active: bool) -> None:
        self._panel_interacting = active
        if active:
            self._cancel_panel_autohide()
        elif self._chrome_visible:
            self._schedule_panel_autohide()

    def _touch_panel_activity(self) -> None:
        if self._chrome_visible:
            self._schedule_panel_autohide()

    def _set_chrome_visible(self, visible: bool) -> None:
        """Ust ortaya dokununca gizli paneli acar/kapatir; butonsuz okuma saglar."""
        self._chrome_visible = visible
        if self.reader_toolbar is not None:
            self.reader_toolbar.set_reveal_top_bars(visible)
            self.reader_toolbar.set_reveal_bottom_bars(visible)
        if self.page_osd is not None:
            self.page_osd.set_visible(False)
        if visible:
            self._schedule_panel_autohide()
        else:
            self._cancel_panel_autohide()

    def _update_series_progress_bar(self) -> None:
        total = len(self.current_chapters)
        done = sum(1 for c in self.current_chapters if c.get("is_completed"))
        if self.series_progress_bar is not None:
            self.series_progress_bar.set_fraction(reading_fraction(done, total))
        if self.series_progress_label is not None:
            self.series_progress_label.set_text(f"Seri {done}/{total}")

    def _cycle_view_mode(self) -> None:
        idx = VALID_VIEW_MODES.index(self.view_mode) if self.view_mode in VALID_VIEW_MODES else 0
        self.view_mode = VALID_VIEW_MODES[(idx + 1) % len(VALID_VIEW_MODES)]
        try:
            save_app_config({"view_mode": self.view_mode})
        except Exception:
            pass
        if self.view_mode_btn is not None:
            self.view_mode_btn.set_label(self._view_mode_label())
        if self.page_scroll is not None:
            self.page_scroll.set_child(
                self.vertical_strip_box if self.view_mode == "vertical" else self.page_spread_box
            )
            self.page_scroll.set_kinetic_scrolling(self.view_mode == "vertical" or self.zoom_scale > 1.01)
        self._toast(f"Görünüm: {self._view_mode_label()}")
        if self.poppler_doc is not None:
            self._render_current_page()

    def _apply_zoom_layout(self) -> None:
        if self.page_picture is None or self.page_scroll is None:
            return
        if self.view_mode in ("double", "vertical"):
            self.page_scroll.set_kinetic_scrolling(self.view_mode == "vertical" or self.zoom_scale > 1.01)
            for pic in (self.page_picture, self.page_picture_second):
                if pic is not None:
                    pic.set_hexpand(True)
                    pic.set_vexpand(True)
                    pic.set_target_size(0, 0)
            return
        tex_w, tex_h = self._current_tex_size
        view_w = self.page_scroll.get_width() or (self.win.get_width() if self.win else 576) or 576
        view_h = self.page_scroll.get_height() or 820
        dims = compute_zoom_dimensions(tex_w, tex_h, view_w, view_h, self.zoom_scale)
        if dims is None:
            self.page_scroll.set_kinetic_scrolling(False)
            self.page_picture.set_hexpand(True)
            self.page_picture.set_vexpand(True)
            self.page_picture.set_target_size(0, 0)
        else:
            sw, sh = dims
            self.page_scroll.set_kinetic_scrolling(True)
            self.page_picture.set_hexpand(False)
            self.page_picture.set_vexpand(False)
            self.page_picture.set_target_size(sw, sh)

    def _change_zoom(self, delta: float) -> None:
        self.zoom_scale = max(1.0, min(3.0, round(self.zoom_scale + delta, 2)))
        self._apply_zoom_layout()
        self._update_nav_buttons()

    def _reset_zoom(self) -> None:
        self.zoom_scale = 1.0
        self._apply_zoom_layout()
        self._update_nav_buttons()

    def _on_drag_end(self, _gesture: Gtk.GestureDrag, offset_x: float, offset_y: float) -> None:
        if self.zoom_scale > 1.01 or self.view_mode == "vertical":
            return
        delta = resolve_swipe_delta(offset_x, offset_y, self.rtl_mode)
        if delta != 0:
            self._suppress_next_tap = True
            self._step_page(delta)

    def _on_picture_tap(self, _gesture: Gtk.GestureClick, _n_press: int, x: float, y: float) -> None:
        if self._suppress_next_tap:
            self._suppress_next_tap = False
            return
        if self.page_scroll is None:
            return
        w = max(1, self.page_scroll.get_width())
        h = max(1, self.page_scroll.get_height())
        action = resolve_touch_action(x, y, w, h, self.rtl_mode, self.zoom_scale)
        if action == "toggle_panel":
            self._set_chrome_visible(not self._chrome_visible)
        elif action == "next_page":
            self._step_page(1)
        elif action == "prev_page":
            self._step_page(-1)
        elif action == "next_chapter":
            self._switch_chapter(1)
        elif action == "prev_chapter":
            self._switch_chapter(-1)

    def _on_slider_changed(self, scale: Gtk.Scale) -> None:
        self._touch_panel_activity()
        idx = compute_page_step(int(round(scale.get_value())) - 1, self.total_pages, 0)
        if idx == self.current_page_idx:
            return
        self.current_page_idx = idx
        self._update_page_labels()
        self._update_nav_buttons()

        if self._slider_debounce_id:
            GLib.source_remove(self._slider_debounce_id)
            self._slider_debounce_id = 0

        ch = self.current_chapters[self.current_chapter_idx]
        if self.render_cache.get_cached(Path(ch["pdf_path"]), idx) is not None:
            self._render_current_page()
        else:
            self._slider_debounce_id = GLib.timeout_add(60, self._flush_slider_render)

    def _flush_slider_render(self) -> bool:
        self._slider_debounce_id = 0
        self._render_current_page()
        return False

    def _update_page_labels(self) -> None:
        txt = f"{self.current_page_idx + 1} / {self.total_pages}"
        if self.page_label:
            self.page_label.set_text(txt)
        if self.page_osd:
            self.page_osd.set_text(txt)
        if self.reader_title and 0 <= self.current_chapter_idx < len(self.current_chapters):
            self.reader_title.set_subtitle(self._format_chapter_subtitle(self.current_chapters[self.current_chapter_idx]))

    def _update_nav_buttons(self) -> None:
        if self.prev_pg_btn:
            self.prev_pg_btn.set_sensitive(self.current_page_idx > 0 or self.current_chapter_idx > 0)
        if self.next_pg_btn:
            self.next_pg_btn.set_sensitive(
                self.current_page_idx < self.total_pages - 1
                or self.current_chapter_idx < len(self.current_chapters) - 1
            )
        if self.prev_ch_btn:
            self.prev_ch_btn.set_sensitive(self.current_chapter_idx > 0)
        if self.next_ch_btn:
            self.next_ch_btn.set_sensitive(self.current_chapter_idx < len(self.current_chapters) - 1)
        if self.zoom_out_btn:
            self.zoom_out_btn.set_sensitive(self.zoom_scale > 1.01)
        if self.zoom_in_btn:
            self.zoom_in_btn.set_sensitive(self.zoom_scale < 2.99)
        if self.zoom_label:
            self.zoom_label.set_text(f"{int(round(self.zoom_scale * 100))}%")

    def _step_page(self, delta: int) -> None:
        step = 2 if self.view_mode == "double" else 1
        nav = compute_page_navigation(
            self.current_chapter_idx,
            len(self.current_chapters),
            self.current_page_idx,
            self.total_pages,
            delta,
            step_size=step,
        )
        act = nav["action"]
        if act == "page":
            self.current_page_idx = int(nav["page_idx"])
            self._render_current_page()
        elif act == "next_chapter":
            self._switch_chapter(1, target_page=0)
        elif act == "prev_chapter":
            self._switch_chapter(-1, target_page=-1)
        elif delta > 0:
            self._toast("Serinin son sayfası")

    def _switch_chapter(self, delta: int, target_page: int | None = None) -> None:
        nxt_idx = self.current_chapter_idx + delta
        if not (0 <= nxt_idx < len(self.current_chapters)):
            return
        if 0 <= self.current_chapter_idx < len(self.current_chapters):
            cur_ch = self.current_chapters[self.current_chapter_idx]
            self._chapter_last_pages[int(cur_ch["id"])] = self.current_page_idx
            cur_ch["current_page"] = self.current_page_idx + 1
            if self.total_pages > 0 and self.current_page_idx + 1 >= self.total_pages:
                cur_ch["is_completed"] = True
        self._persist_active_page()

        self.current_chapter_idx = nxt_idx
        ch = self.current_chapters[nxt_idx]
        self.poppler_doc = Poppler.Document.new_from_file(Path(ch["pdf_path"]).resolve().as_uri(), None)
        self.total_pages = self.poppler_doc.get_n_pages()

        ch_id = int(ch["id"])
        if ch_id in self._chapter_last_pages:
            start_pg = self._chapter_last_pages[ch_id]
        elif target_page is not None:
            start_pg = (self.total_pages - 1) if target_page < 0 else target_page
        else:
            start_pg = 0
        self.current_page_idx = max(0, min(max(0, self.total_pages - 1), start_pg))
        self.zoom_scale = 1.0
        if self.reader_page:
            self.reader_page.set_title(f"Bölüm {ch['chapter_number']}")
        if self.page_scale:
            self.page_scale.handler_block(self._scale_handler)
            self.page_scale.set_range(1, max(2, self.total_pages))
            self.page_scale.set_value(self.current_page_idx + 1)
            self.page_scale.set_sensitive(self.total_pages > 1)
            self.page_scale.handler_unblock(self._scale_handler)
        self._update_series_progress_bar()
        self._toast(f"Bölüm {ch['chapter_number']}")
        self._render_current_page()

    def _schedule_prefetch(self, pdf_path: Path, page_idx: int, gen: int, target_w: int) -> None:
        if page_idx + 1 < self.total_pages:
            self.render_cache.request_page(pdf_path, page_idx + 1, gen, priority=1, target_width=target_w)
        if page_idx - 1 >= 0:
            self.render_cache.request_page(pdf_path, page_idx - 1, gen, priority=2, target_width=target_w)
        if page_idx + 2 < self.total_pages:
            self.render_cache.request_page(pdf_path, page_idx + 2, gen, priority=2, target_width=target_w)

    def _on_page_rendered(
        self,
        gen: int,
        pdf_path: Path,
        page_idx: int,
        res: tuple[Gdk.Texture, int, int] | None,
        exc: Exception | None,
    ) -> None:
        if exc is not None:
            print(f"[!] Sayfa render hatasi ({pdf_path.name} s.{page_idx + 1}): {exc}", file=sys.stderr, flush=True)
            self._toast(f"Sayfa {page_idx + 1} açılamadı")
            return
        if gen != self._render_generation or res is None:
            return
        tex, tw, th = res
        if self.view_mode == "vertical":
            w = self._vertical_widgets.get(page_idx)
            if w is not None:
                w.set_paintable(tex)
                w.set_target_size(tw, th)
            return

        spread = compute_spread_pages(self.current_page_idx, self.total_pages, self.rtl_mode, self.view_mode)
        if spread and page_idx == spread[0] and self.page_picture is not None:
            self._current_tex_size = (tw, th)
            self.page_picture.set_paintable(tex)
            self._apply_zoom_layout()
        elif len(spread) > 1 and page_idx == spread[1] and self.page_picture_second is not None:
            self.page_picture_second.set_paintable(tex)

    def _render_vertical_strip(self, pdf_path: Path, gen: int, target_w: int) -> None:
        if self.vertical_strip_box is None:
            return
        while (child := self.vertical_strip_box.get_first_child()) is not None:
            self.vertical_strip_box.remove(child)
        self._vertical_widgets.clear()
        for p_idx in range(self.total_pages):
            w = MangaPageWidget()
            w.set_hexpand(True)
            w.set_vexpand(False)
            w.set_size_request(-1, 420)
            self._vertical_widgets[p_idx] = w
            self.vertical_strip_box.append(w)
            cached = self.render_cache.get_cached(pdf_path, p_idx)
            if cached is not None:
                tex, tw, th = cached
                w.set_paintable(tex)
                w.set_target_size(tw, th)
            else:
                self.render_cache.request_page(
                    pdf_path, p_idx, gen, priority=(0 if abs(p_idx - self.current_page_idx) <= 1 else 2),
                    target_width=target_w, callback=self._on_page_rendered,
                )

    def _render_current_page(self) -> None:
        if self.poppler_doc is None or self.total_pages <= 0:
            return
        ch = self.current_chapters[self.current_chapter_idx]
        pdf_path = Path(ch["pdf_path"])
        page_idx = self.current_page_idx
        self._chapter_last_pages[int(ch["id"])] = page_idx

        self._render_generation += 1
        gen = self._render_generation

        self._update_page_labels()
        if self.page_scale:
            self.page_scale.handler_block(self._scale_handler)
            self.page_scale.set_value(page_idx + 1)
            self.page_scale.handler_unblock(self._scale_handler)
        self._update_nav_buttons()

        target_w = 900
        if self.win is not None and self.win.get_width() > 0:
            target_w = max(576, min(1200, int(self.win.get_width() * 1.5)))

        if self.view_mode == "vertical":
            self._render_vertical_strip(pdf_path, gen, target_w)
        else:
            spread = compute_spread_pages(page_idx, self.total_pages, self.rtl_mode, self.view_mode)
            if self.page_picture_second is not None:
                self.page_picture_second.set_visible(len(spread) > 1)
                if len(spread) <= 1:
                    self.page_picture_second.set_paintable(None)

            for slot_idx, sp_page in enumerate(spread):
                target_widget = self.page_picture if slot_idx == 0 else self.page_picture_second
                cached = self.render_cache.get_cached(pdf_path, sp_page)
                if cached is not None:
                    tex, tw, th = cached
                    if slot_idx == 0:
                        self._current_tex_size = (tw, th)
                    if target_widget is not None:
                        target_widget.set_paintable(tex)
                    if slot_idx == 0:
                        self._apply_zoom_layout()
                else:
                    self.render_cache.request_page(
                        pdf_path, sp_page, gen, priority=0,
                        target_width=target_w, callback=self._on_page_rendered,
                    )
            self._schedule_prefetch(pdf_path, page_idx, gen, target_w)

        save_reading_progress(
            chapter_id=ch["id"],
            current_page=page_idx + 1,
            total_pages=self.total_pages,
            db_path=self.db_path,
        )

    # ------------------------------------------------------------------ silme, geri yukleme ve gizli alan
    def _ask_restore_deleted_zip(self, zip_path: Path, series_names: str) -> None:
        if self.win is None:
            return
        dlg = Adw.AlertDialog(
            heading="Silinen Seri Geri Yüklensin mi?",
            body=f"Bu seriler daha önce silinmiş: {series_names}",
        )
        dlg.add_response("cancel", "İptal")
        dlg.add_response("restore", "Geri Yükle")
        dlg.set_response_appearance("restore", Adw.ResponseAppearance.SUGGESTED)

        def _on_resp(_d: Any, resp: str) -> None:
            if resp == "restore":
                try:
                    out = import_zip_package(
                        zip_path,
                        self.library_root,
                        self.db_path,
                        allow_restore=True,
                        vault_unlocked=self.vault.unlocked,
                    )
                    self._refresh_library(resync=False)
                    self._toast(
                        f"Geri yüklendi: +{len(out['added'])} eklendi, {len(out['updated'])} güncellendi"
                    )
                except Exception as exc:
                    self._toast(f"Geri yükleme hatası: {exc}")

        dlg.connect("response", _on_resp)
        self.vault.enter_internal_dialog()
        dlg.connect("closed", lambda *_: self.vault.leave_internal_dialog())
        dlg.present(self.win)

    def _confirm_delete_series(self, manga_id: int, title: str) -> None:
        if self.win is None:
            return
        dlg = Adw.AlertDialog(
            heading="Seriyi Sil",
            body=f"'{title}' için işlem seçin:",
        )
        dlg.add_response("cancel", "İptal")
        dlg.add_response("list_only", "Listeden Kaldır")
        dlg.add_response("with_files", "Dosyaları da Sil")
        dlg.set_response_appearance("with_files", Adw.ResponseAppearance.DESTRUCTIVE)

        def _do_delete(delete_files: bool) -> None:
            try:
                delete_series(manga_id, self.db_path, self.library_root, delete_files=delete_files)
            except Exception as exc:
                self._toast(f"Silme hatası: {exc}")
                return
            if self.nav_view is not None and self.chapters_page is not None:
                if self.nav_view.get_visible_page() == self.chapters_page:
                    self.nav_view.pop()
            self._refresh_library(resync=False)
            self._toast("Seri ve dosyalar silindi" if delete_files else "Seri listeden kaldırıldı")

        def _on_resp(_d: Any, resp: str) -> None:
            if resp == "list_only":
                _do_delete(False)
            elif resp == "with_files":
                confirm2 = Adw.AlertDialog(
                    heading="Dosyalar Kalıcı Olarak Silinsin mi?",
                    body=f"'{title}' klasöründeki tüm PDF ve info.txt dosyaları diskten silinecek.",
                )
                confirm2.add_response("cancel", "Vazgeç")
                confirm2.add_response("confirm", "Evet, Dosyaları Sil")
                confirm2.set_response_appearance("confirm", Adw.ResponseAppearance.DESTRUCTIVE)
                confirm2.connect("response", lambda _d2, r2: _do_delete(True) if r2 == "confirm" else None)
                self.vault.enter_internal_dialog()
                confirm2.connect("closed", lambda *_: self.vault.leave_internal_dialog())
                confirm2.present(self.win)

        dlg.connect("response", _on_resp)
        self.vault.enter_internal_dialog()
        dlg.connect("closed", lambda *_: self.vault.leave_internal_dialog())
        dlg.present(self.win)

    def _on_vault_button_clicked(self) -> None:
        if self.win is None:
            return
        if self.vault.unlocked:
            self._open_vault_manager_dialog()
        elif has_vault_password(self.db_path):
            self._open_vault_unlock_dialog()
        else:
            self._open_vault_setup_dialog()

    def _register_vault_dialog(self, dlg: Any) -> None:
        self._vault_dialogs.append(dlg)
        self.vault.enter_internal_dialog()

        def _on_closed(*_args) -> None:
            self.vault.leave_internal_dialog()
            if dlg in self._vault_dialogs:
                self._vault_dialogs.remove(dlg)

        dlg.connect("closed", _on_closed)

    def _open_vault_setup_dialog(self) -> None:
        if self.win is None:
            return
        dlg = Adw.Dialog(title="Gizli Alan Şifresi Oluştur")
        dlg.set_content_width(360)
        dlg.set_content_height(320)

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title="Gizli Alan Kurulumu", subtitle="En az 4 karakter"))
        toolbar.add_top_bar(header)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(16)
        box.set_margin_bottom(20)
        box.set_margin_start(16)
        box.set_margin_end(16)

        grp = Adw.PreferencesGroup()
        pw1 = Adw.PasswordEntryRow(title="Yeni Şifre")
        pw2 = Adw.PasswordEntryRow(title="Şifre (Tekrar)")
        grp.add(pw1)
        grp.add(pw2)
        box.append(grp)

        save_btn = Gtk.Button(label="Şifreyi Kaydet ve Aç")
        save_btn.add_css_class("suggested-action")
        save_btn.add_css_class("pill")
        box.append(save_btn)

        def _on_save(*_args) -> None:
            s1 = pw1.get_text()
            s2 = pw2.get_text()
            if s1 != s2:
                self._toast("Şifreler eşleşmiyor")
                return
            try:
                set_initial_vault_password(self.db_path, s1)
                self.vault.unlock(self.db_path, s1)
            except Exception as exc:
                self._toast(str(exc))
                return
            dlg.close()
            self._refresh_library(resync=False)
            self._open_vault_manager_dialog()

        save_btn.connect("clicked", _on_save)
        toolbar.set_content(box)
        dlg.set_child(toolbar)
        self._register_vault_dialog(dlg)
        dlg.present(self.win)

    def _open_vault_unlock_dialog(self) -> None:
        if self.win is None:
            return
        dlg = Adw.Dialog(title="Gizli Alanı Aç")
        dlg.set_content_width(340)
        dlg.set_content_height(260)

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title="Gizli Alanı Aç", subtitle="Şifre girin"))
        toolbar.add_top_bar(header)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(16)
        box.set_margin_bottom(20)
        box.set_margin_start(16)
        box.set_margin_end(16)

        grp = Adw.PreferencesGroup()
        pw = Adw.PasswordEntryRow(title="Şifre")
        grp.add(pw)
        box.append(grp)

        btn = Gtk.Button(label="Kilidi Aç")
        btn.add_css_class("suggested-action")
        btn.add_css_class("pill")
        box.append(btn)

        def _try_unlock(*_args) -> None:
            if self.vault.unlock(self.db_path, pw.get_text()):
                dlg.close()
                self._refresh_library(resync=False)
                self._toast("Gizli alan açıldı")
            else:
                self._toast("Hatalı şifre")

        btn.connect("clicked", _try_unlock)
        pw.connect("entry-activated", _try_unlock)
        toolbar.set_content(box)
        dlg.set_child(toolbar)
        self._register_vault_dialog(dlg)
        dlg.present(self.win)

    def _open_vault_manager_dialog(self) -> None:
        if self.win is None or not self.vault.unlocked:
            return
        dlg = Adw.Dialog(title="Gizli Alan Yönetimi")
        dlg.set_content_width(420)
        dlg.set_content_height(580)

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title="Gizli Alan Yönetimi", subtitle="Kilit açık"))

        lock_btn = Gtk.Button(label="Hemen Kilitle")
        lock_btn.add_css_class("destructive-action")
        lock_btn.connect("clicked", lambda *_: self._lock_vault_now())
        header.pack_end(lock_btn)
        toolbar.add_top_bar(header)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        content.set_margin_top(12)
        content.set_margin_bottom(24)
        content.set_margin_start(14)
        content.set_margin_end(14)

        # Etiket kurali ekle
        tag_grp = Adw.PreferencesGroup(title="Etiket Gizleme Kuralı Ekle")
        tag_entry = Adw.EntryRow(title="Etiket (örn: +18, siddet)")
        add_tag_btn = Gtk.Button(label="Ekle")
        add_tag_btn.set_valign(Gtk.Align.CENTER)
        tag_entry.add_suffix(add_tag_btn)
        tag_grp.add(tag_entry)
        content.append(tag_grp)

        # Seri gizleme kurali ekle
        series_grp = Adw.PreferencesGroup(title="Seri Gizle")
        all_series = load_library_summary(self.db_path, vault_unlocked=True)
        series_labels = [m["title"] for m in all_series] or ["(Seri yok)"]
        series_dd = Gtk.DropDown(model=Gtk.StringList.new(series_labels))
        series_dd.set_hexpand(True)
        hide_series_btn = Gtk.Button(label="Seriyi Gizle")
        s_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        s_row.append(series_dd)
        s_row.append(hide_series_btn)
        series_grp.add(s_row)
        content.append(series_grp)

        # Aktif kurallar
        rules_grp = Adw.PreferencesGroup(title="Aktif Gizleme Kuralları")
        rules_list = Gtk.ListBox()
        rules_list.add_css_class("boxed-list")
        rules_list.set_selection_mode(Gtk.SelectionMode.NONE)
        rules_grp.add(rules_list)
        content.append(rules_grp)

        def _reload_rules() -> None:
            while (c := rules_list.get_first_child()) is not None:
                rules_list.remove(c)
            for r in list_vault_rules(self.db_path, session_unlocked=self.vault.unlocked):
                row = Adw.ActionRow(title=_esc(f"[{r['rule_type']}] {r['target']}"))
                rm_btn = Gtk.Button(icon_name="edit-delete-symbolic")
                rm_btn.add_css_class("flat")
                rm_btn.set_valign(Gtk.Align.CENTER)
                rid = int(r["id"])
                rm_btn.connect(
                    "clicked",
                    lambda _b, rule_id=rid: (
                        remove_vault_rule(self.db_path, rule_id, session_unlocked=self.vault.unlocked),
                        _reload_rules(),
                        self._refresh_library(resync=False),
                    ),
                )
                row.add_suffix(rm_btn)
                rules_list.append(row)

        def _on_add_tag(*_args) -> None:
            val = tag_entry.get_text().strip()
            if not val:
                return
            try:
                add_vault_rule(self.db_path, "tag", val, session_unlocked=self.vault.unlocked)
                tag_entry.set_text("")
                _reload_rules()
                self._refresh_library(resync=False)
            except Exception as exc:
                self._toast(str(exc))

        def _on_hide_series(*_args) -> None:
            idx = int(series_dd.get_selected())
            if not (0 <= idx < len(all_series)):
                return
            m = all_series[idx]
            target_val = str(m.get("seri_id") or "").strip() or f"id:{m['id']}"
            try:
                add_vault_rule(self.db_path, "series", target_val, session_unlocked=self.vault.unlocked)
                _reload_rules()
                self._refresh_library(resync=False)
            except Exception as exc:
                self._toast(str(exc))

        add_tag_btn.connect("clicked", _on_add_tag)
        hide_series_btn.connect("clicked", _on_hide_series)
        _reload_rules()

        # Sifre degistirme (yalnizca gizli alan icinde, mevcut sifre ile)
        pw_grp = Adw.PreferencesGroup(title="Şifre Değiştir")
        cur_pw = Adw.PasswordEntryRow(title="Mevcut Şifre")
        new_pw = Adw.PasswordEntryRow(title="Yeni Şifre")
        chg_btn = Gtk.Button(label="Şifreyi Güncelle")
        chg_btn.add_css_class("pill")
        pw_grp.add(cur_pw)
        pw_grp.add(new_pw)
        content.append(pw_grp)
        content.append(chg_btn)

        def _on_change_pw(*_args) -> None:
            try:
                change_vault_password(
                    self.db_path,
                    cur_pw.get_text(),
                    new_pw.get_text(),
                    session_unlocked=self.vault.unlocked,
                )
                cur_pw.set_text("")
                new_pw.set_text("")
                self._toast("Gizli alan şifresi güncellendi")
            except Exception as exc:
                self._toast(str(exc))

        chg_btn.connect("clicked", _on_change_pw)

        clamp = Adw.Clamp(maximum_size=520)
        clamp.set_child(content)
        scrolled = Gtk.ScrolledWindow(vexpand=True)
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_child(clamp)
        toolbar.set_content(scrolled)
        dlg.set_child(toolbar)
        self._register_vault_dialog(dlg)
        dlg.present(self.win)


