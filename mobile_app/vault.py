"""Gizli alan: tuzlu hashlib.scrypt sifre yonetimi, kurallar ve aninda kilitleme oturumu."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from pathlib import Path
from typing import Any

from .config import _utcnow_iso
from .db import _connect_db, init_reader_db, parse_tag_list

_SCRYPT_N = 16384
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32
VALID_RULE_TYPES = ("series", "chapter", "tag")


def hash_vault_password(
    password: str,
    salt: bytes | None = None,
    *,
    n: int = _SCRYPT_N,
    r: int = _SCRYPT_R,
    p: int = _SCRYPT_P,
) -> tuple[str, str, int, int, int]:
    """Parolayi tuzlu hashlib.scrypt ile ozetler; duz metin saklanmaz."""
    if not password or len(password) < 4:
        raise ValueError("Şifre en az 4 karakter olmalıdır.")
    salt_bytes = salt if salt is not None else secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt_bytes,
        n=int(n),
        r=int(r),
        p=int(p),
        dklen=_SCRYPT_DKLEN,
    )
    return salt_bytes.hex(), digest.hex(), int(n), int(r), int(p)


def verify_vault_password(
    password: str,
    salt_hex: str,
    hash_hex: str,
    n: int = _SCRYPT_N,
    r: int = _SCRYPT_R,
    p: int = _SCRYPT_P,
) -> bool:
    if not password or not salt_hex or not hash_hex:
        return False
    try:
        salt_bytes = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
        actual = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt_bytes,
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(expected),
        )
    except Exception:
        return False
    return hmac.compare_digest(actual, expected)


def has_vault_password(db_path: str | Path | None = None) -> bool:
    target = init_reader_db(db_path)
    with _connect_db(target) as conn:
        row = conn.execute("SELECT 1 FROM vault_auth WHERE id = 1").fetchone()
    return row is not None


def set_initial_vault_password(db_path: str | Path | None, new_password: str) -> None:
    target = init_reader_db(db_path)
    with _connect_db(target) as conn:
        if conn.execute("SELECT 1 FROM vault_auth WHERE id = 1").fetchone() is not None:
            raise ValueError("Gizli alan şifresi zaten tanımlı.")
        salt_hex, hash_hex, n, r, p = hash_vault_password(new_password)
        conn.execute(
            """
            INSERT INTO vault_auth (id, salt_hex, hash_hex, scrypt_n, scrypt_r, scrypt_p, updated_at)
            VALUES (1, ?, ?, ?, ?, ?, ?)
            """,
            (salt_hex, hash_hex, n, r, p, _utcnow_iso()),
        )
        conn.commit()


def verify_db_vault_password(db_path: str | Path | None, password: str) -> bool:
    target = init_reader_db(db_path)
    with _connect_db(target) as conn:
        row = conn.execute(
            "SELECT salt_hex, hash_hex, scrypt_n, scrypt_r, scrypt_p FROM vault_auth WHERE id = 1"
        ).fetchone()
    if row is None:
        return False
    return verify_vault_password(
        password,
        row["salt_hex"],
        row["hash_hex"],
        int(row["scrypt_n"]),
        int(row["scrypt_r"]),
        int(row["scrypt_p"]),
    )


def change_vault_password(
    db_path: str | Path | None,
    current_password: str,
    new_password: str,
    *,
    session_unlocked: bool,
) -> None:
    """Sifre degistirme yalnizca gizli alan acikken ve mevcut sifre dogruysa calisir."""
    if not session_unlocked:
        raise PermissionError("Şifre yalnızca gizli alan açıkken değiştirilebilir.")
    if not verify_db_vault_password(db_path, current_password):
        raise ValueError("Mevcut şifre hatalı.")
    target = init_reader_db(db_path)
    salt_hex, hash_hex, n, r, p = hash_vault_password(new_password)
    with _connect_db(target) as conn:
        conn.execute(
            """
            UPDATE vault_auth
            SET salt_hex = ?, hash_hex = ?, scrypt_n = ?, scrypt_r = ?, scrypt_p = ?, updated_at = ?
            WHERE id = 1
            """,
            (salt_hex, hash_hex, n, r, p, _utcnow_iso()),
        )
        conn.commit()


def add_vault_rule(
    db_path: str | Path | None,
    rule_type: str,
    target_val: str,
    *,
    session_unlocked: bool,
) -> int:
    if not session_unlocked:
        raise PermissionError("Kurallar yalnızca gizli alan açıkken değiştirilebilir.")
    rtype = str(rule_type or "").strip().lower()
    if rtype not in VALID_RULE_TYPES:
        raise ValueError(f"Geçersiz kural türü: {rule_type}")
    cleaned = str(target_val or "").strip()
    if not cleaned:
        raise ValueError("Kural hedefi boş olamaz.")
    if rtype == "tag":
        cleaned = cleaned.casefold()
    db_target = init_reader_db(db_path)
    with _connect_db(db_target) as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO vault_rules (rule_type, target, created_at)
            VALUES (?, ?, ?)
            """,
            (rtype, cleaned, _utcnow_iso()),
        )
        row = conn.execute(
            "SELECT id FROM vault_rules WHERE rule_type = ? AND target = ?",
            (rtype, cleaned),
        ).fetchone()
        conn.commit()
    return int(row["id"])


def remove_vault_rule(
    db_path: str | Path | None,
    rule_id: int,
    *,
    session_unlocked: bool,
) -> bool:
    if not session_unlocked:
        raise PermissionError("Kurallar yalnızca gizli alan açıkken değiştirilebilir.")
    db_target = init_reader_db(db_path)
    with _connect_db(db_target) as conn:
        cur = conn.execute("DELETE FROM vault_rules WHERE id = ?", (int(rule_id),))
        conn.commit()
        return cur.rowcount > 0


def list_vault_rules(
    db_path: str | Path | None, *, session_unlocked: bool
) -> list[dict[str, Any]]:
    """Kilitliyken kural listesi bos doner; gizli bilgi sizdirmaz."""
    if not session_unlocked:
        return []
    db_target = init_reader_db(db_path)
    with _connect_db(db_target) as conn:
        rows = conn.execute(
            "SELECT id, rule_type, target, created_at FROM vault_rules ORDER BY rule_type, target"
        ).fetchall()
    return [dict(r) for r in rows]


def get_hidden_scope(db_path: str | Path | None) -> dict[str, Any]:
    """Gizli seri id'lerini, gizli bolum id'lerini ve gizli etiket kumesini hesaplar."""
    db_target = init_reader_db(db_path)
    with _connect_db(db_target) as conn:
        rules = conn.execute("SELECT rule_type, target FROM vault_rules").fetchall()
        mangas = conn.execute(
            "SELECT id, seri_id, tags FROM mangas WHERE is_deleted = 0"
        ).fetchall()
        chapters = conn.execute(
            "SELECT id, manga_id, chapter_number, lang, tags FROM chapters"
        ).fetchall()

    series_targets = {str(r["target"]).strip() for r in rules if r["rule_type"] == "series"}
    chapter_targets = {str(r["target"]).strip() for r in rules if r["rule_type"] == "chapter"}
    tag_targets_cf = {str(r["target"]).strip().casefold() for r in rules if r["rule_type"] == "tag"}

    hidden_manga_ids: set[int] = set()
    manga_by_id: dict[int, Any] = {}
    for m in mangas:
        mid = int(m["id"])
        manga_by_id[mid] = m
        sid = str(m["seri_id"] or "").strip()
        m_tags_cf = {t.casefold() for t in parse_tag_list(str(m["tags"] or ""))}
        if (
            f"id:{mid}" in series_targets
            or (sid and sid in series_targets)
            or bool(m_tags_cf & tag_targets_cf)
        ):
            hidden_manga_ids.add(mid)

    chapters_by_mid: dict[int, list[Any]] = {}
    directly_hidden_ch_ids: set[int] = set()
    for c in chapters:
        cid = int(c["id"])
        mid = int(c["manga_id"])
        chapters_by_mid.setdefault(mid, []).append(c)
        c_tags_cf = {t.casefold() for t in parse_tag_list(str(c["tags"] or ""))}
        ch_key_1 = f"id:{cid}"
        ch_key_2 = f"{mid}:{c['lang']}:{c['chapter_number']}"
        if (
            mid in hidden_manga_ids
            or ch_key_1 in chapter_targets
            or ch_key_2 in chapter_targets
            or bool(c_tags_cf & tag_targets_cf)
        ):
            directly_hidden_ch_ids.add(cid)

    # Tum bolumleri gizli olan seri de kilitliyken gizli sayilir
    for mid, chs in chapters_by_mid.items():
        if chs and all(int(c["id"]) in directly_hidden_ch_ids for c in chs):
            hidden_manga_ids.add(mid)

    hidden_chapter_ids = set(directly_hidden_ch_ids)
    for mid in hidden_manga_ids:
        for c in chapters_by_mid.get(mid, []):
            hidden_chapter_ids.add(int(c["id"]))

    visible_tags_cf: set[str] = set()
    hidden_only_tags_cf: set[str] = set(tag_targets_cf)
    for m in mangas:
        mid = int(m["id"])
        m_tags = {t.casefold() for t in parse_tag_list(str(m["tags"] or ""))}
        if mid in hidden_manga_ids:
            hidden_only_tags_cf.update(m_tags)
        else:
            visible_tags_cf.update(m_tags - tag_targets_cf)
    for c in chapters:
        cid = int(c["id"])
        c_tags = {t.casefold() for t in parse_tag_list(str(c["tags"] or ""))}
        if cid in hidden_chapter_ids:
            hidden_only_tags_cf.update(c_tags)
        else:
            visible_tags_cf.update(c_tags - tag_targets_cf)

    hidden_tags_cf = tag_targets_cf | (hidden_only_tags_cf - visible_tags_cf)
    return {
        "hidden_manga_ids": hidden_manga_ids,
        "hidden_chapter_ids": hidden_chapter_ids,
        "hidden_tags_cf": hidden_tags_cf,
        "series_rule_targets": series_targets,
        "chapter_rule_targets": chapter_targets,
        "tag_rule_targets": tag_targets_cf,
    }


class VaultSession:
    """Yalnizca bellekte tutulan (asla diske yazilmayan) gizli alan oturumu."""

    def __init__(self) -> None:
        self.unlocked: bool = False
        self.internal_dialog_depth: int = 0
        self.last_lock_reason: str = ""

    def unlock(self, db_path: str | Path | None, password: str) -> bool:
        if verify_db_vault_password(db_path, password):
            self.unlocked = True
            self.last_lock_reason = ""
            return True
        return False

    def lock(self, reason: str = "manual") -> bool:
        was_unlocked = self.unlocked
        self.unlocked = False
        self.last_lock_reason = reason
        return was_unlocked

    def enter_internal_dialog(self) -> None:
        self.internal_dialog_depth += 1

    def leave_internal_dialog(self) -> None:
        self.internal_dialog_depth = max(0, self.internal_dialog_depth - 1)

    def on_focus_lost(self) -> bool:
        if self.internal_dialog_depth > 0:
            return False
        return self.lock("focus_lost")

    def on_minimized(self) -> bool:
        return self.lock("minimized")

    def on_screen_locked(self) -> bool:
        return self.lock("screen_locked")

    def on_sleep(self) -> bool:
        return self.lock("sleep")

    def on_app_exit(self) -> bool:
        return self.lock("app_exit")

    def on_shortcut_lock(self) -> bool:
        return self.lock("shortcut")
