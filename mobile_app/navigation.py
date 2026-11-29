"""Sayfa gecisi, dokunma/kaydirma, klavye kisayollari ve yakinlastirma hesaplamalari."""

from __future__ import annotations

VALID_VIEW_MODES = ("single", "double", "vertical")


def compute_page_step(current_idx: int, total_pages: int, delta: int) -> int:
    """Sayfa indeksini [0, total_pages - 1] araliginda sinirlar."""
    if total_pages <= 0:
        return 0
    return max(0, min(total_pages - 1, current_idx + delta))


def compute_page_navigation(
    chapter_idx: int,
    total_chapters: int,
    page_idx: int,
    total_pages: int,
    delta: int,
    step_size: int = 1,
) -> dict[str, int | str]:
    """Sayfa/bolum sinirlarinda sonraki veya onceki bolume otomatik gecisi hesaplar."""
    if total_pages <= 0 or delta == 0:
        return {
            "action": "stay",
            "chapter_idx": chapter_idx,
            "page_idx": max(0, page_idx),
        }
    step = max(1, int(step_size))
    if delta > 0:
        nxt = page_idx + step
        if nxt < total_pages:
            return {"action": "page", "chapter_idx": chapter_idx, "page_idx": nxt}
        if chapter_idx + 1 < total_chapters:
            return {"action": "next_chapter", "chapter_idx": chapter_idx + 1, "page_idx": 0}
        return {
            "action": "stay",
            "chapter_idx": chapter_idx,
            "page_idx": max(0, total_pages - 1),
        }

    # delta < 0
    nxt = page_idx - step
    if nxt >= 0:
        return {"action": "page", "chapter_idx": chapter_idx, "page_idx": nxt}
    if page_idx > 0:
        return {"action": "page", "chapter_idx": chapter_idx, "page_idx": 0}
    if chapter_idx > 0:
        return {"action": "prev_chapter", "chapter_idx": chapter_idx - 1, "page_idx": -1}
    return {"action": "stay", "chapter_idx": chapter_idx, "page_idx": 0}


def resolve_swipe_delta(
    dx: float, dy: float, rtl_mode: bool, threshold: float = 45.0
) -> int:
    """Yatay suruklemeden sayfa yonu (+1/-1/0) hesaplar."""
    if abs(dx) < threshold or abs(dx) <= abs(dy) * 1.2:
        return 0
    if dx < 0:
        return -1 if rtl_mode else 1
    return 1 if rtl_mode else -1


def resolve_tap_delta(x: float, width: float, rtl_mode: bool) -> int:
    """Dokunma X konumuna gore sayfa yonu (+1/-1/0) hesaplar."""
    w = max(1.0, float(width))
    if x < w * 0.30:
        return 1 if rtl_mode else -1
    if x > w * 0.70:
        return -1 if rtl_mode else 1
    return 0


def resolve_touch_action(
    x: float,
    y: float,
    width: float,
    height: float,
    rtl_mode: bool,
    zoom_scale: float = 1.0,
) -> str:
    """3x3 dokunma bolgesi matrisine gore eylem dondurur (LTR; RTL'de sol/sag terslenir)."""
    w = max(1.0, float(width))
    h = max(1.0, float(height))

    if x < w / 3.0:
        col = "left"
    elif x > (2.0 * w) / 3.0:
        col = "right"
    else:
        col = "mid"

    if y < h / 3.0:
        row = "top"
    elif y > (2.0 * h) / 3.0:
        row = "bottom"
    else:
        row = "mid"

    if zoom_scale > 1.01:
        return "toggle_panel" if (row == "top" and col == "mid") else "none"

    if row == "top":
        return "toggle_panel" if col == "mid" else "none"

    if rtl_mode and col in ("left", "right"):
        col = "right" if col == "left" else "left"

    if row == "mid":
        if col == "left":
            return "prev_chapter"
        if col == "right":
            return "next_chapter"
        return "none"

    # row == "bottom"
    if col == "left":
        return "prev_page"
    if col == "right":
        return "next_page"
    return "none"


def resolve_keyboard_action(
    key_name: str,
    *,
    ctrl: bool = False,
    shift: bool = False,
    rtl_mode: bool = False,
    in_text_entry: bool = False,
) -> str:
    """Klavye kisayolunu standart okuyucu/kutuphane eylemine cevirir."""
    kl = (key_name or "").strip().lower()
    if not kl:
        return "none"

    if in_text_entry:
        if kl == "escape":
            return "close_or_back"
        if kl == "f11":
            return "toggle_fullscreen"
        if ctrl and kl == "f":
            return "focus_search"
        if ctrl and kl == "l":
            return "lock_vault"
        return "none"

    if ctrl:
        if kl == "f":
            return "focus_search"
        if kl == "l":
            return "lock_vault"
        if kl == "left":
            return "next_chapter" if rtl_mode else "prev_chapter"
        if kl == "right":
            return "prev_chapter" if rtl_mode else "next_chapter"
        if kl in ("plus", "equal", "kp_add"):
            return "zoom_in"
        if kl in ("minus", "kp_subtract"):
            return "zoom_out"
        if kl in ("0", "kp_0"):
            return "zoom_reset"
        return "none"

    if kl == "left":
        return "next_page" if rtl_mode else "prev_page"
    if kl == "right":
        return "prev_page" if rtl_mode else "next_page"
    if kl == "space":
        return "prev_page" if shift else "next_page"
    if kl == "page_down":
        return "next_page"
    if kl == "page_up":
        return "prev_page"
    if kl == "home":
        return "first_page"
    if kl == "end":
        return "last_page"
    if kl in ("escape", "backspace"):
        return "close_or_back"
    if kl == "m":
        return "toggle_panel"
    if kl == "i":
        return "open_info"
    if kl in ("f", "f11"):
        return "toggle_fullscreen"
    if kl in ("plus", "equal", "kp_add"):
        return "zoom_in"
    if kl in ("minus", "kp_subtract"):
        return "zoom_out"
    if kl in ("0", "kp_0"):
        return "zoom_reset"
    return "none"


def compute_spread_pages(
    page_idx: int, total_pages: int, rtl_mode: bool, view_mode: str = "single"
) -> list[int]:
    """Tek veya cift sayfa gorunumunde gosterilecek sayfa indekslerini (0-tabanli) dondurur."""
    if total_pages <= 0:
        return []
    p = max(0, min(total_pages - 1, int(page_idx)))
    if view_mode == "double":
        if p + 1 < total_pages:
            return [p + 1, p] if rtl_mode else [p, p + 1]
        return [p]
    return [p]


def compute_zoom_dimensions(
    tex_w: int, tex_h: int, view_w: int, view_h: int, zoom_scale: float
) -> tuple[int, int] | None:
    """Zoom > 1.0 iken gercek hedef piksel boyutunu, 1.0 iken None (ekrana sigdir) doner."""
    if zoom_scale <= 1.01 or tex_w <= 0 or tex_h <= 0 or view_w <= 0 or view_h <= 0:
        return None
    fit_ratio = min(view_w / tex_w, view_h / tex_h)
    scaled_w = max(1, int(round(tex_w * fit_ratio * zoom_scale)))
    scaled_h = max(1, int(round(tex_h * fit_ratio * zoom_scale)))
    return scaled_w, scaled_h
