"""GPU hizlandirmali sayfa goruntuleme widget'i."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Graphene", "1.0")

from gi.repository import Gdk, Graphene, Gtk


class MangaPageWidget(Gtk.DrawingArea):
    """GPU hizlandirmali (Gsk GLRenderer) ve gercek zoom olcekleme destekli sayfa widget'i."""

    def __init__(self) -> None:
        super().__init__()
        self._texture: Gdk.Texture | None = None

    def set_paintable(self, texture: Gdk.Texture | None) -> None:
        self._texture = texture
        self.queue_draw()

    def set_target_size(self, width: int, height: int) -> None:
        self.set_content_width(max(0, int(width)))
        self.set_content_height(max(0, int(height)))
        self.queue_resize()
        self.queue_draw()

    def do_snapshot(self, snapshot: Gtk.Snapshot) -> None:
        if self._texture is None:
            return
        w = float(self.get_width())
        h = float(self.get_height())
        tw = float(self._texture.get_width())
        th = float(self._texture.get_height())
        if w <= 0 or h <= 0 or tw <= 0 or th <= 0:
            return
        scale = min(w / tw, h / th)
        dw = tw * scale
        dh = th * scale
        dx = (w - dw) / 2.0
        dy = (h - dh) / 2.0
        rect = Graphene.Rect().init(dx, dy, dw, dh)
        snapshot.append_texture(self._texture, rect)
