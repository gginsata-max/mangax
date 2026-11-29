"""Okuyucu yapilandirma, XDG yol cozumleme ve dil/bolum yardimcilari."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_LANG_DIR_RE = re.compile(r"[a-z]{2}(?:-[a-z]{2,4})?")
_LANG_TITLE_RE = re.compile(r"(.*) \[([A-Z]{2}(?:-[A-Z]{2,4})?)\]")


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    return slug or "manga"


def _chapter_sort_key(name: str) -> float:
    m = re.search(r"(\d+(?:\.\d+)?)", name)
    return float(m.group(1)) if m else 0.0


def _chapter_number_from_stem(stem: str) -> str:
    if stem.lower().startswith("chapter_"):
        return stem[8:] or stem
    return stem


def config_file_path() -> Path:
    """XDG Base Directory standardina uygun kullanici ayar dosyasi yolu."""
    xdg_cfg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg_cfg).expanduser() if xdg_cfg else (Path.home() / ".config")
    return base / "manga-reader" / "config.json"


def load_app_config() -> dict[str, Any]:
    """Kullanici ayarlarini JSON dosyasindan guvenle okur."""
    cfg_path = config_file_path()
    if not cfg_path.is_file():
        return {}
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_app_config(updates: dict[str, Any]) -> Path:
    """Ayarlari mevcut config.json ile birlestirip atomik olarak kaydeder."""
    cfg_path = config_file_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    data = load_app_config()
    data.update(updates)
    tmp = cfg_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(cfg_path)
    return cfg_path


def resolve_library_root() -> Path:
    """Gercek Linux kullanici ve XDG kurallarina gore kutuphane kok dizinini cozer (varsayilan ~/manga)."""
    env_val = os.environ.get("MANGA_LIBRARY_ROOT", "").strip()
    if env_val:
        return Path(env_val).expanduser().resolve()
    saved = str(load_app_config().get("library_root", "") or "").strip()
    if saved:
        return Path(saved).expanduser().resolve()
    home = Path.home()
    for cand in (home / "manga", home / "Manga"):
        if cand.is_dir():
            return cand.resolve()
    local_default = Path(__file__).resolve().parent.parent / "MangaLibrary"
    if local_default.is_dir():
        return local_default.resolve()
    return (home / "manga").resolve()


def resolve_db_path(
    db_path: str | Path | None = None, library_root: Path | None = None
) -> Path:
    if db_path is not None:
        return Path(db_path).expanduser().resolve()
    return (library_root or resolve_library_root()) / "library.db"


def _safe_dir_name(title: str) -> str:
    return re.sub(r"[\\/:*?\"<>|]+", "_", title).strip().strip(".") or "Manga"


def _is_lang_dir(p: Path) -> bool:
    return p.is_dir() and bool(_LANG_DIR_RE.fullmatch(p.name.lower()))
