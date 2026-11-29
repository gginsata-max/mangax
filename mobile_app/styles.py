"""GTK4/Libadwaita tema stilleri ve metin kacis yardimcisi."""

from __future__ import annotations

import html
from typing import Any

_APP_CSS = b"""
button.reader-touch-btn {
    min-height: 46px;
    min-width: 46px;
    padding: 6px 10px;
}
button.reader-nav-btn {
    min-height: 48px;
    min-width: 52px;
    padding: 8px 12px;
    font-weight: 600;
    border-radius: 14px;
}
scale.reader-slider trough {
    min-height: 8px;
    border-radius: 999px;
}
scale.reader-slider slider {
    min-height: 26px;
    min-width: 26px;
}
.hero-card {
    padding: 18px;
    border-radius: 20px;
    background-image: linear-gradient(135deg, alpha(@accent_bg_color, 0.95), alpha(@accent_bg_color, 0.65));
    color: @accent_fg_color;
}
.hero-eyebrow {
    font-size: 0.75em;
    font-weight: 800;
    letter-spacing: 0.08em;
    opacity: 0.85;
}
.hero-title {
    font-size: 1.3em;
    font-weight: 800;
}
.hero-sub {
    opacity: 0.9;
}
.hero-card progressbar trough {
    min-height: 6px;
    border-radius: 999px;
    background-color: alpha(@accent_fg_color, 0.25);
}
.hero-card progressbar progress {
    min-height: 6px;
    border-radius: 999px;
    background-color: @accent_fg_color;
}
.hero-card button.hero-btn {
    background: #ffffff;
    background-image: none;
    color: #1d1d1f;
    font-weight: 800;
    min-height: 48px;
    border-radius: 999px;
    box-shadow: 0 2px 6px rgba(0, 0, 0, 0.18);
}
.hero-card button.hero-btn:hover {
    background: #f2f2f4;
    background-image: none;
    color: #1d1d1f;
}
.hero-card button.hero-btn:active {
    background: #e5e5ea;
    background-image: none;
    color: #1d1d1f;
}
.section-title {
    font-weight: 800;
    font-size: 1.05em;
}
.count-badge {
    padding: 2px 10px;
    border-radius: 999px;
    background-color: alpha(@window_fg_color, 0.08);
    font-size: 0.85em;
    font-weight: 700;
}
.pct-badge {
    padding: 3px 9px;
    border-radius: 999px;
    font-size: 0.8em;
    font-weight: 800;
    background-color: alpha(@accent_bg_color, 0.35);
    color: @window_fg_color;
}
.pct-badge.done {
    background-color: alpha(@success_color, 0.18);
    color: @success_color;
}
row.big-row {
    min-height: 64px;
}
.chapter-num {
    font-weight: 800;
    min-width: 44px;
    opacity: 0.55;
}
progressbar.thin trough, progressbar.thin progress {
    min-height: 4px;
    border-radius: 999px;
}
.status-done {
    color: @success_color;
}
.status-reading {
    color: @accent_color;
}
.reader-surface {
    background-color: #121212;
}
.osd-badge {
    padding: 5px 12px;
    border-radius: 999px;
    background-color: alpha(black, 0.65);
    color: white;
    font-weight: 700;
}
button.tag-chip {
    min-height: 30px;
    padding: 2px 10px;
    border-radius: 999px;
    font-size: 0.82em;
    font-weight: 600;
}
row.matched-chapter {
    background-color: alpha(@accent_bg_color, 0.12);
}
"""


def _esc(text: Any) -> str:
    return html.escape(str(text), quote=False)


