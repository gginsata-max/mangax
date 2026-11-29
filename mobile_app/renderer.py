"""PDF sayfa render motoru ve arka plan LRU onbellegi."""

from __future__ import annotations

import ctypes
import os
import queue
import subprocess
import tempfile
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Poppler", "0.18")

from gi.repository import Gdk, GLib, Poppler

try:
    import cairo  # type: ignore
except ImportError:
    cairo = None

_CAIRO_LOCK = threading.Lock()
_CTYPES_CAIRO: tuple[Any, Any] | None | bool = False

def _get_tmp_dir() -> str | None:
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if runtime_dir and os.path.isdir(runtime_dir) and os.access(runtime_dir, os.W_OK):
        return runtime_dir
    return None


def extract_single_page_image_bytes(pdf_path: Path, page_index: int) -> bytes | None:
    """PDF sayfasinda tek gomulu JPEG/PNG varsa onu sifir yeniden-encode ile cikarir."""
    page_num = page_index + 1
    try:
        with tempfile.TemporaryDirectory(dir=_get_tmp_dir()) as td:
            prefix = os.path.join(td, "p")
            subprocess.run(
                ["pdfimages", "-j", "-f", str(page_num), "-l", str(page_num), str(pdf_path), prefix],
                capture_output=True,
                check=True,
                timeout=10,
            )
            files = sorted(Path(td).iterdir())
            if len(files) != 1:
                return None
            img = files[0]
            if img.suffix.lower() not in (".jpg", ".jpeg", ".png"):
                return None
            data = img.read_bytes()
            return data if data else None
    except Exception:
        return None


def _load_ctypes_cairo() -> tuple[Any, Any] | None:
    global _CTYPES_CAIRO
    with _CAIRO_LOCK:
        if _CTYPES_CAIRO is not False:
            return _CTYPES_CAIRO  # type: ignore[return-value]
        try:
            libcairo = ctypes.CDLL("libcairo.so.2")
            libpop = ctypes.CDLL("libpoppler-glib.so.8")
            libcairo.cairo_image_surface_create.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int]
            libcairo.cairo_image_surface_create.restype = ctypes.c_void_p
            libcairo.cairo_create.argtypes = [ctypes.c_void_p]
            libcairo.cairo_create.restype = ctypes.c_void_p
            libcairo.cairo_set_source_rgb.argtypes = [
                ctypes.c_void_p,
                ctypes.c_double,
                ctypes.c_double,
                ctypes.c_double,
            ]
            libcairo.cairo_paint.argtypes = [ctypes.c_void_p]
            libcairo.cairo_scale.argtypes = [ctypes.c_void_p, ctypes.c_double, ctypes.c_double]
            libcairo.cairo_surface_flush.argtypes = [ctypes.c_void_p]
            libcairo.cairo_image_surface_get_data.argtypes = [ctypes.c_void_p]
            libcairo.cairo_image_surface_get_data.restype = ctypes.c_void_p
            libcairo.cairo_image_surface_get_stride.argtypes = [ctypes.c_void_p]
            libcairo.cairo_image_surface_get_stride.restype = ctypes.c_int
            libcairo.cairo_destroy.argtypes = [ctypes.c_void_p]
            libcairo.cairo_surface_destroy.argtypes = [ctypes.c_void_p]
            libpop.poppler_page_render.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            _CTYPES_CAIRO = (libcairo, libpop)
        except Exception:
            _CTYPES_CAIRO = None
        return _CTYPES_CAIRO  # type: ignore[return-value]


class _PyGObjectStruct(ctypes.Structure):
    _fields_ = [
        ("ob_refcnt", ctypes.c_ssize_t),
        ("ob_type", ctypes.c_void_p),
        ("obj", ctypes.c_void_p),
    ]


def _render_via_ctypes_cairo(
    page: Poppler.Page, pw: float, ph: float, target_width: int = 900
) -> tuple[Gdk.Texture, int, int] | None:
    libs = _load_ctypes_cairo()
    if not libs:
        return None
    libcairo, libpop = libs
    surf = None
    cr = None
    try:
        scale = max(0.5, min(2.5, target_width / max(1.0, pw)))
        iw = max(1, int(round(pw * scale)))
        ih = max(1, int(round(ph * scale)))
        surf = libcairo.cairo_image_surface_create(0, iw, ih)
        if not surf:
            return None
        cr = libcairo.cairo_create(surf)
        if not cr:
            return None
        libcairo.cairo_set_source_rgb(cr, 1.0, 1.0, 1.0)
        libcairo.cairo_paint(cr)
        libcairo.cairo_scale(cr, scale, scale)
        gobj_ptr = _PyGObjectStruct.from_address(id(page)).obj
        if not gobj_ptr:
            return None
        libpop.poppler_page_render(gobj_ptr, cr)
        libcairo.cairo_surface_flush(surf)
        stride = int(libcairo.cairo_image_surface_get_stride(surf))
        data_ptr = libcairo.cairo_image_surface_get_data(surf)
        if not data_ptr or stride <= 0:
            return None
        raw = ctypes.string_at(data_ptr, stride * ih)
        tex = Gdk.MemoryTexture.new(
            iw, ih, Gdk.MemoryFormat.B8G8R8A8_PREMULTIPLIED, GLib.Bytes.new(raw), stride
        )
        return tex, iw, ih
    except Exception:
        return None
    finally:
        if cr:
            libcairo.cairo_destroy(cr)
        if surf:
            libcairo.cairo_surface_destroy(surf)


def _render_via_pdftoppm_jpeg(pdf_path: Path, page_index: int, max_dim: int = 1080) -> bytes:
    page_num = page_index + 1
    proc = subprocess.run(
        [
            "pdftoppm",
            "-jpeg",
            "-singlefile",
            "-scale-to",
            str(max_dim),
            "-f",
            str(page_num),
            "-l",
            str(page_num),
            str(pdf_path),
        ],
        capture_output=True,
        check=True,
        timeout=15,
    )
    if not proc.stdout:
        raise RuntimeError(f"pdftoppm bos cikti verdi: {pdf_path} sayfa {page_num}")
    return proc.stdout


def render_pdf_page_texture(
    pdf_path: Path,
    page_index: int,
    scale: float = 1.35,
    poppler_doc: Poppler.Document | None = None,
    target_width: int = 900,
) -> tuple[Gdk.Texture, int, int]:
    """PDF sayfasini en hizli uygun arka ucla Gdk.Texture olarak cozer."""
    doc = poppler_doc or Poppler.Document.new_from_file(pdf_path.resolve().as_uri(), None)
    page = doc.get_page(page_index)
    pw, ph = page.get_size()

    has_text = bool((page.get_text() or "").strip())
    if not has_text:
        img_bytes = extract_single_page_image_bytes(pdf_path, page_index)
        if img_bytes:
            try:
                tex = Gdk.Texture.new_from_bytes(GLib.Bytes.new(img_bytes))
                return tex, tex.get_width(), tex.get_height()
            except Exception:
                pass

    if cairo is not None:
        iw = max(1, int(pw * scale))
        ih = max(1, int(ph * scale))
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, iw, ih)
        cr = cairo.Context(surf)
        cr.set_source_rgb(1, 1, 1)
        cr.paint()
        cr.scale(scale, scale)
        page.render(cr)
        surf.flush()
        gbytes = GLib.Bytes.new(bytes(surf.get_data()))
        tex = Gdk.MemoryTexture.new(
            iw, ih, Gdk.MemoryFormat.B8G8R8A8_PREMULTIPLIED, gbytes, surf.get_stride()
        )
        return tex, iw, ih

    ctypes_res = _render_via_ctypes_cairo(page, pw, ph, target_width=target_width)
    if ctypes_res is not None:
        return ctypes_res

    jpeg_bytes = _render_via_pdftoppm_jpeg(pdf_path, page_index, max_dim=max(720, target_width))
    tex = Gdk.Texture.new_from_bytes(GLib.Bytes.new(jpeg_bytes))
    return tex, tex.get_width(), tex.get_height()


def render_pdf_page_info(pdf_path: str | Path, page_index: int = 0) -> dict[str, Any]:
    """Poppler + hizli arka ucla PDF sayfasini acip boyut ve piksel dogrulamasi yapar."""
    p = Path(pdf_path).resolve()
    doc = Poppler.Document.new_from_file(p.as_uri(), None)
    n_pages = doc.get_n_pages()
    if n_pages <= 0:
        raise ValueError(f"PDF sayfa icermiyor: {p}")
    idx = max(0, min(n_pages - 1, page_index))
    page = doc.get_page(idx)
    w, h = page.get_size()

    raw_img = extract_single_page_image_bytes(p, idx)
    if raw_img:
        byte_len = len(raw_img)
        backend = "pdfimages"
    elif cairo is not None:
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, max(1, int(w)), max(1, int(h)))
        cr = cairo.Context(surf)
        cr.set_source_rgb(1, 1, 1)
        cr.paint()
        page.render(cr)
        surf.flush()
        byte_len = len(surf.get_data())
        backend = "cairo"
    else:
        jpeg_bytes = _render_via_pdftoppm_jpeg(p, idx, max_dim=900)
        byte_len = len(jpeg_bytes)
        backend = "pdftoppm_jpeg"

    return {
        "pages": n_pages,
        "page_index": idx,
        "width": int(w),
        "height": int(h),
        "bytes": byte_len,
        "backend": backend,
    }


class PageRenderCache:
    """Tek is parcacikli oncelikli arka plan PDF cozucu ve 5 sayfalik LRU onbellek."""

    def __init__(self, max_entries: int = 5) -> None:
        self.max_entries = max(1, max_entries)
        self._cache: OrderedDict[tuple[str, int], tuple[Gdk.Texture, int, int]] = OrderedDict()
        self._lock = threading.Lock()
        self._queue: queue.PriorityQueue[tuple[Any, ...]] = queue.PriorityQueue()
        self._seq = 0
        self._stop = False
        self._worker_doc_path: str | None = None
        self._worker_doc: Poppler.Document | None = None
        self._thread = threading.Thread(target=self._worker_loop, name="pdf-render-worker", daemon=True)
        self._thread.start()

    def get_cached(self, pdf_path: Path, page_idx: int) -> tuple[Gdk.Texture, int, int] | None:
        key = (str(pdf_path), int(page_idx))
        with self._lock:
            val = self._cache.get(key)
            if val is not None:
                self._cache.move_to_end(key)
            return val

    def put_cached(
        self, pdf_path: Path, page_idx: int, tex: Gdk.Texture, w: int, h: int
    ) -> None:
        key = (str(pdf_path), int(page_idx))
        with self._lock:
            self._cache[key] = (tex, w, h)
            self._cache.move_to_end(key)
            while len(self._cache) > self.max_entries:
                self._cache.popitem(last=False)

    def request_page(
        self,
        pdf_path: Path,
        page_idx: int,
        gen: int,
        priority: int = 0,
        target_width: int = 900,
        callback: Callable[[int, Path, int, tuple[Gdk.Texture, int, int] | None, Exception | None], None] | None = None,
    ) -> None:
        with self._lock:
            self._seq += 1
            seq = self._seq
        self._queue.put((priority, -seq, gen, str(pdf_path), int(page_idx), target_width, callback))

    def clear_cache(self) -> None:
        with self._lock:
            self._cache.clear()

    def shutdown(self) -> None:
        self._stop = True
        self._queue.put((-1, 0, -1, "", -1, 0, None))
        if self._thread.is_alive():
            self._thread.join(timeout=1.0)

    def _get_worker_doc(self, pdf_path: Path) -> Poppler.Document:
        key = str(pdf_path)
        if self._worker_doc_path != key or self._worker_doc is None:
            self._worker_doc = Poppler.Document.new_from_file(pdf_path.resolve().as_uri(), None)
            self._worker_doc_path = key
        return self._worker_doc

    def _worker_loop(self) -> None:
        while not self._stop:
            try:
                item = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            priority, _neg_seq, gen, path_str, page_idx, target_width, callback = item
            if self._stop or page_idx < 0 or not path_str:
                continue
            pdf_path = Path(path_str)
            cached = self.get_cached(pdf_path, page_idx)
            if cached is not None:
                if callback is not None:
                    GLib.idle_add(self._deliver, callback, gen, pdf_path, page_idx, cached, None)
                continue
            try:
                doc = self._get_worker_doc(pdf_path)
                if page_idx >= doc.get_n_pages():
                    continue
                res = render_pdf_page_texture(
                    pdf_path,
                    page_idx,
                    scale=1.35,
                    poppler_doc=doc,
                    target_width=target_width,
                )
                self.put_cached(pdf_path, page_idx, *res)
                if callback is not None:
                    GLib.idle_add(self._deliver, callback, gen, pdf_path, page_idx, res, None)
            except Exception as exc:
                if callback is not None:
                    GLib.idle_add(self._deliver, callback, gen, pdf_path, page_idx, None, exc)

    @staticmethod
    def _deliver(
        callback: Callable[[int, Path, int, tuple[Gdk.Texture, int, int] | None, Exception | None], None],
        gen: int,
        pdf_path: Path,
        page_idx: int,
        res: tuple[Gdk.Texture, int, int] | None,
        exc: Exception | None,
    ) -> bool:
        callback(gen, pdf_path, page_idx, res, exc)
        return False


