"""Okuyucu tarafinda info.txt (format_surumu: 1) kati ayristiricisi ve dogrulayicisi."""

from __future__ import annotations

from pathlib import Path
from typing import Any

FORMAT_VERSION = "1"
_REQUIRED_SECTIONS = ("SERI", "DURUM", "DUYURULAR", "ILISKILI", "OZET", "BOLUMLER", "NOTLAR")


def unescape_field(value: str) -> str:
    return value.replace("\\|", "|").strip()


def split_pipe_row(line: str) -> list[str]:
    parts: list[str] = []
    cur: list[str] = []
    esc = False
    for ch in line:
        if esc:
            if ch == "|":
                cur.append("|")
            else:
                cur.append("\\" + ch)
            esc = False
        elif ch == "\\":
            esc = True
        elif ch == "|":
            parts.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    if esc:
        cur.append("\\")
    parts.append("".join(cur).strip())
    return parts


def _is_safe_rel_path(rel_path: str) -> bool:
    if not rel_path:
        return True
    if "\\" in rel_path or rel_path.startswith("/"):
        return False
    parts = rel_path.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return False
    return True


def parse_info_txt(content: str) -> dict[str, Any]:
    """UTF-8 info.txt icerigini dogrular ve yapilandirilmis sozluge donusturur."""
    if not isinstance(content, str) or not content.strip():
        raise ValueError("info.txt bos.")

    lines = content.splitlines()
    if not lines or not lines[0].strip().startswith("format_surumu:"):
        raise ValueError("format_surumu satiri eksik.")
    ver = lines[0].split(":", 1)[1].strip()
    if ver != FORMAT_VERSION:
        raise ValueError(f"Desteklenmeyen format_surumu: {ver}")

    sections: dict[str, list[str]] = {}
    current_sec: str | None = None
    for raw_line in lines[1:]:
        stripped = raw_line.strip()
        if stripped.startswith("[") and stripped.endswith("]") and len(stripped) >= 3:
            sec_name = stripped[1:-1].strip().upper()
            if sec_name not in _REQUIRED_SECTIONS:
                raise ValueError(f"Bilinmeyen bolum basligi: [{sec_name}]")
            current_sec = sec_name
            sections.setdefault(current_sec, [])
            continue
        if current_sec is None:
            if stripped:
                raise ValueError(f"Bolum disinda beklenmeyen satir: {stripped}")
            continue
        if current_sec == "NOTLAR":
            sections[current_sec].append(raw_line)
        elif stripped:
            sections[current_sec].append(raw_line)

    for req in _REQUIRED_SECTIONS:
        if req not in sections:
            raise ValueError(f"Zorunlu bolum eksik: [{req}]")

    def _parse_kv(sec_lines: list[str]) -> dict[str, str]:
        out: dict[str, str] = {}
        for ln in sec_lines:
            if ":" not in ln:
                raise ValueError(f"Gecersiz anahtar: deger satiri: {ln}")
            k, v = ln.split(":", 1)
            out[k.strip()] = unescape_field(v)
        return out

    seri = _parse_kv(sections["SERI"])
    if not seri.get("seri_id") or not seri.get("ad"):
        raise ValueError("[SERI] icinde seri_id ve ad zorunludur.")
    try:
        rev = int(seri.get("revizyon", "0"))
        if rev < 0:
            raise ValueError("revizyon negatif olamaz")
    except ValueError as exc:
        raise ValueError(f"Gecersiz revizyon: {seri.get('revizyon')}") from exc

    durum = _parse_kv(sections["DURUM"])
    ozet = _parse_kv(sections["OZET"])

    duyurular: list[dict[str, str]] = []
    for ln in sections["DUYURULAR"]:
        cols = split_pipe_row(ln)
        if len(cols) != 5:
            raise ValueError(f"[DUYURULAR] satirinda 5 sutun bekleniyordu: {ln}")
        duyurular.append(
            {"tarih": cols[0], "tur": cols[1], "ozet": cols[2], "kaynak": cols[3], "guven": cols[4]}
        )

    iliskili: list[dict[str, str]] = []
    for ln in sections["ILISKILI"]:
        cols = split_pipe_row(ln)
        if len(cols) != 2:
            raise ValueError(f"[ILISKILI] satirinda 2 sutun bekleniyordu: {ln}")
        iliskili.append({"ad": cols[0], "iliski": cols[1]})

    bolumler: list[dict[str, Any]] = []
    for ln in sections["BOLUMLER"]:
        cols = split_pipe_row(ln)
        if len(cols) != 11:
            raise ValueError(f"[BOLUMLER] satirinda 11 sutun bekleniyordu: {ln}")
        rel_file = cols[10]
        if not _is_safe_rel_path(rel_file):
            raise ValueError(f"Gecersiz veya tehlikeli dosya yolu: {rel_file}")
        try:
            size_val = int(cols[8]) if cols[8] else 0
        except ValueError as exc:
            raise ValueError(f"Gecersiz boyut: {cols[8]}") from exc
        bolumler.append(
            {
                "sira": cols[0],
                "cilt": cols[1],
                "bolum": cols[2],
                "yayin_tarihi": cols[3],
                "dil": cols[4] or "tr",
                "sansur": cols[5],
                "etiketler": [t.strip() for t in cols[6].split(";") if t.strip()],
                "durum": cols[7],
                "boyut": size_val,
                "sha256": cols[9],
                "dosya": rel_file,
            }
        )

    return {
        "format_surumu": ver,
        "seri": seri,
        "seri_id": seri["seri_id"],
        "revision": rev,
        "durum": durum,
        "duyurular": duyurular,
        "iliskili": iliskili,
        "ozet": ozet,
        "bolumler": bolumler,
        "notlar": "\n".join(sections["NOTLAR"]).rstrip("\n"),
    }


def validate_info_txt_file(path: Path) -> dict[str, Any]:
    raw = Path(path).read_text(encoding="utf-8")
    return parse_info_txt(raw)
