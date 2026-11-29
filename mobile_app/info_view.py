"""Seri Info ekrani: ham info.txt yerine 6 duzenli bolumu gosterir."""

from __future__ import annotations

from typing import Any

from .styles import _esc


def _fmt_ch_list(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "Yok"
    parts: list[str] = []
    for ch in rows[:20]:
        num = ch.get("chapter_number", "?")
        lang = str(ch.get("lang") or "").strip()
        parts.append(f"Bölüm {num} ({lang})" if lang else f"Bölüm {num}")
    if len(rows) > 20:
        parts.append(f"+{len(rows) - 20} daha")
    return ", ".join(parts)


def format_info_sections(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Info ekrani verisini 6 duzenli bolume donusturur (cevrimdisi)."""
    durum = payload.get("guncel_durum", {})
    kunye = payload.get("kunye", {})
    duyurular = payload.get("duyurular", [])
    iliskili = payload.get("iliskili", [])
    bolumlerim = payload.get("bolumlerim", {})
    counts = bolumlerim.get("counts", {})
    notlar = str(payload.get("notlar", "") or "").strip()

    durum_rows = [
        ("Yayın Durumu", str(durum.get("yayin_durumu") or "bilinmiyor")),
        ("Erteleme", str(durum.get("ertelendi") or "hayir")),
        ("Sonraki Bölüm Tarihi", str(durum.get("sonraki_bolum_tarihi") or "-")),
        ("Final Yayınlandı mı", str(durum.get("final_yayinlandi") or "bilinmiyor")),
        ("Son Kontrol", str(durum.get("son_kontrol") or "-")),
    ]

    duyuru_rows: list[tuple[str, str]] = []
    for d in duyurular:
        tarih = str(d.get("tarih") or "-")
        tur = str(d.get("tur") or "duyuru")
        ozet = str(d.get("ozet") or "")
        guven = str(d.get("guven") or "-")
        kaynak = str(d.get("kaynak") or "-")
        duyuru_rows.append((f"{tarih} • {tur} ({guven})", f"{ozet}\nKaynak: {kaynak}"))
    if not duyuru_rows:
        duyuru_rows.append(("Duyuru yok", "Kayıtlı duyuru bulunmuyor."))

    kunye_rows = [
        ("Ad", str(kunye.get("ad") or "-")),
        ("Diğer Adlar", str(kunye.get("diger_adlar") or "-")),
        ("Yazar", str(kunye.get("yazar") or "-")),
        ("Çizer", str(kunye.get("cizer") or "-")),
        ("Kategoriler", str(kunye.get("kategoriler") or "-")),
        ("Etiketler", str(kunye.get("etiketler") or "-")),
        ("Orijinal Dil", str(kunye.get("orijinal_dil") or "-")),
    ]

    iliskili_rows: list[tuple[str, str]] = []
    for rel in iliskili:
        ad = str(rel.get("ad") or "-")
        iliski = str(rel.get("iliski") or "iliskili")
        iliskili_rows.append((ad, iliski))
    if not iliskili_rows:
        iliskili_rows.append(("İlişkili seri yok", "-"))

    bolum_rows = [
        (f"Mevcut ({counts.get('mevcut', 0)})", _fmt_ch_list(bolumlerim.get("mevcut", []))),
        (f"Eksik ({counts.get('eksik', 0)})", _fmt_ch_list(bolumlerim.get("eksik", []))),
        (f"Uyarılı ({counts.get('uyarili', 0)})", _fmt_ch_list(bolumlerim.get("uyarili", []))),
        (f"Sürüm Bekleyen ({counts.get('bekleyen', 0)})", _fmt_ch_list(bolumlerim.get("bekleyen", []))),
    ]

    notlar_rows = [("Notlar", notlar or "Kayıtlı not yok.")]

    return [
        {"key": "guncel_durum", "title": "Güncel Durum", "rows": durum_rows},
        {"key": "duyurular", "title": "Duyurular", "rows": duyuru_rows},
        {"key": "kunye", "title": "Künye", "rows": kunye_rows},
        {"key": "iliskili", "title": "İlişkili Seriler", "rows": iliskili_rows},
        {"key": "bolumlerim", "title": "Bölümlerim", "rows": bolum_rows},
        {"key": "notlar", "title": "Notlar", "rows": notlar_rows},
    ]


def build_series_info_dialog(payload: dict[str, Any]):
    """Verilen payload icin 6 duzenli bolumlu GTK4/Adwaita Info diyalogu olusturur."""
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gtk

    kunye = payload.get("kunye", {})
    durum = payload.get("guncel_durum", {})
    series_title = str(kunye.get("ad") or "Seri Bilgisi")
    last_checked = str(durum.get("son_kontrol") or "").strip()
    subtitle = f"Son kontrol: {last_checked}" if last_checked else "Çevrimdışı kütüphane kaydı"

    dialog = Adw.Dialog(title=series_title)
    dialog.set_content_width(440)
    dialog.set_content_height(620)

    toolbar = Adw.ToolbarView()
    header = Adw.HeaderBar()
    header.set_title_widget(Adw.WindowTitle(title=series_title, subtitle=subtitle))
    toolbar.add_top_bar(header)

    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
    content.set_margin_top(12)
    content.set_margin_bottom(24)
    content.set_margin_start(14)
    content.set_margin_end(14)

    for section in format_info_sections(payload):
        group = Adw.PreferencesGroup(title=section["title"])
        for row_title, row_sub in section["rows"]:
            row = Adw.ActionRow(title=_esc(row_title), subtitle=_esc(row_sub))
            row.set_subtitle_lines(4)
            group.add(row)
        content.append(group)

    clamp = Adw.Clamp(maximum_size=560)
    clamp.set_child(content)
    scrolled = Gtk.ScrolledWindow(vexpand=True)
    scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    scrolled.set_child(clamp)
    toolbar.set_content(scrolled)
    dialog.set_child(toolbar)
    return dialog
