"""mobile_app birim ve Poppler/SQLite dogrulama testleri."""

import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from mobile_app.reader import (
    PageRenderCache,
    compute_page_step,
    compute_zoom_dimensions,
    config_file_path,
    filter_library,
    get_resume_target,
    import_manga_folder,
    import_pdf_files,
    init_reader_db,
    load_app_config,
    load_library_summary,
    pick_continue_chapter,
    plan_import_destination,
    reading_fraction,
    render_pdf_page_info,
    render_pdf_page_texture,
    resolve_chapter_pdf,
    resolve_library_root,
    resolve_swipe_delta,
    resolve_tap_delta,
    save_app_config,
    save_reading_progress,
    sync_disk_library,
)


def _make_sample_pdf(path: Path, n_pages: int = 3) -> None:
    """Harici dosyaya bagimli olmadan Poppler ile acilabilen cok sayfali sentetik PDF uretir."""
    objs: list[tuple[int, bytes]] = []
    page_ids: list[int] = []
    next_id = 3
    for _ in range(n_pages):
        pid = next_id
        cid = next_id + 1
        next_id += 2
        page_ids.append(pid)
        stream = b"0.95 0.95 0.95 rg 0 0 200 300 re f 0.1 0.1 0.1 RG 10 10 180 280 re S\n"
        objs.append((pid, f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 300] /Contents {cid} 0 R >>".encode("ascii")))
        objs.append((cid, f"<< /Length {len(stream)} >>\nstream\n".encode("ascii") + stream + b"endstream"))
    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    all_objs = [
        (1, b"<< /Type /Catalog /Pages 2 0 R >>"),
        (2, f"<< /Type /Pages /Kids [{kids}] /Count {n_pages} >>".encode("ascii")),
        *objs,
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0] * (len(all_objs) + 1)
    for oid, body in all_objs:
        offsets[oid] = len(out)
        out.extend(f"{oid} 0 obj\n".encode("ascii") + body + b"\nendobj\n")
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(all_objs) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for oid in range(1, len(all_objs) + 1):
        out.extend(f"{offsets[oid]:010d} 00000 n \n".encode("ascii"))
    out.extend(f"trailer\n<< /Size {len(all_objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii"))
    path.write_bytes(bytes(out))


class MobileAppTests(unittest.TestCase):
    def test_01_poppler_render_real_pdf(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdf_path = Path(td) / "sample.pdf"
            _make_sample_pdf(pdf_path, n_pages=3)
            self.assertTrue(pdf_path.exists())
            info = render_pdf_page_info(pdf_path, 0)
            self.assertEqual(info["pages"], 3)
            self.assertGreater(info["width"], 0)
            self.assertGreater(info["height"], 0)
            self.assertGreater(info["bytes"], 0)

    def test_02_progress_save_and_resume_portable(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            lib = Path(td)
            manga_dir = lib / "Demo Manga"
            manga_dir.mkdir(parents=True)
            (manga_dir / "1.pdf").write_bytes(b"%PDF-1.4\n")
            db_path = lib / "library.db"
            init_reader_db(db_path)

            with sqlite3.connect(db_path) as conn:
                conn.execute(
                    "INSERT INTO mangas (slug,title,source_type,source_id,source_url,source_lang,target_lang,library_dir,status,created_at,updated_at) "
                    "VALUES ('demo','Demo Manga','local','','','en','tr','/nonexistent/pc/path','active','2026-01-01','2026-01-01')"
                )
                mid = conn.execute("SELECT id FROM mangas WHERE slug='demo'").fetchone()[0]
                conn.execute(
                    "INSERT INTO chapters (manga_id,chapter_number,chapter_sort,title,page_count,library_pdf_path,updated_at) "
                    "VALUES (?,'1',1.0,'Bölüm 1',12,'/nonexistent/pc/path/1.pdf','2026-01-01')",
                    (mid,),
                )
                ch_id = conn.execute("SELECT id FROM chapters WHERE manga_id=?", (mid,)).fetchone()[0]
                conn.commit()

            resolved = resolve_chapter_pdf(lib, "Demo Manga", "1", "/nonexistent/pc/path/1.pdf")
            self.assertEqual(resolved, manga_dir / "1.pdf")

            save_reading_progress(ch_id, current_page=7, total_pages=12, db_path=db_path)
            resumed = get_resume_target(db_path=db_path)
            self.assertIsNotNone(resumed)
            self.assertEqual(resumed["current_page"], 7)
            self.assertEqual(resumed["chapter_number"], "1")
            self.assertEqual(len(load_library_summary(db_path)), 1)

    def test_03_fast_page_decode_and_lru_cache(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdf_path = Path(td) / "cache_sample.pdf"
            _make_sample_pdf(pdf_path, n_pages=2)
            cache = PageRenderCache(max_entries=5)
            try:
                self.assertIsNone(cache.get_cached(pdf_path, 0))
                tex, w, h = render_pdf_page_texture(pdf_path, 0)
                self.assertGreater(w, 0)
                self.assertGreater(h, 0)
                cache.put_cached(pdf_path, 0, tex, w, h)
                hit = cache.get_cached(pdf_path, 0)
                self.assertIsNotNone(hit)
                self.assertEqual(hit[1], w)
                self.assertEqual(hit[2], h)
            finally:
                cache.shutdown()

    def test_04_page_boundaries_and_chapter_auto_advance(self) -> None:
        from mobile_app.reader import compute_page_navigation

        # Tekil sayfa siniri yardimcisi
        self.assertEqual(compute_page_step(0, 11, -1), 0)
        self.assertEqual(compute_page_step(10, 11, 1), 10)
        self.assertEqual(compute_page_step(4, 11, 1), 5)

        # Kilitli Asama 4 karari: son sayfada ileri basinca dogrudan sonraki bolume gecer
        nav_next = compute_page_navigation(0, 3, 10, 11, 1)
        self.assertEqual(nav_next, {"action": "next_chapter", "chapter_idx": 1, "page_idx": 0})
        # Son bolumun son sayfasinda kalir
        nav_end = compute_page_navigation(2, 3, 10, 11, 1)
        self.assertEqual(nav_end, {"action": "stay", "chapter_idx": 2, "page_idx": 10})
        # Ilk sayfada geri basinca onceki bolumun son sayfasina (-1) gecer
        nav_prev = compute_page_navigation(1, 3, 0, 11, -1)
        self.assertEqual(nav_prev, {"action": "prev_chapter", "chapter_idx": 0, "page_idx": -1})
        # Bolum ici ileri/geri
        self.assertEqual(compute_page_navigation(1, 3, 4, 11, 1), {"action": "page", "chapter_idx": 1, "page_idx": 5})
        self.assertEqual(compute_page_navigation(1, 3, 4, 11, -1), {"action": "page", "chapter_idx": 1, "page_idx": 3})

    def test_05_swipe_and_tap_direction_ltr_rtl(self) -> None:
        # LTR: sola kaydir = ileri (+1), saga kaydir = geri (-1)
        self.assertEqual(resolve_swipe_delta(-90.0, 5.0, rtl_mode=False), 1)
        self.assertEqual(resolve_swipe_delta(90.0, 5.0, rtl_mode=False), -1)
        # RTL: sola kaydir = geri (-1), saga kaydir = ileri (+1)
        self.assertEqual(resolve_swipe_delta(-90.0, 5.0, rtl_mode=True), -1)
        self.assertEqual(resolve_swipe_delta(90.0, 5.0, rtl_mode=True), 1)
        # Kucuk veya dikey hareketler sayfa cevirmez
        self.assertEqual(resolve_swipe_delta(-20.0, 2.0, rtl_mode=False), 0)
        self.assertEqual(resolve_swipe_delta(-60.0, 80.0, rtl_mode=False), 0)

        # Dokunma bolgeleri: sol %30, orta %40, sag %30
        self.assertEqual(resolve_tap_delta(50.0, 400.0, rtl_mode=False), -1)
        self.assertEqual(resolve_tap_delta(200.0, 400.0, rtl_mode=False), 0)
        self.assertEqual(resolve_tap_delta(350.0, 400.0, rtl_mode=False), 1)
        self.assertEqual(resolve_tap_delta(50.0, 400.0, rtl_mode=True), 1)
        self.assertEqual(resolve_tap_delta(350.0, 400.0, rtl_mode=True), -1)

    def test_06_zoom_target_size_scales_picture(self) -> None:
        self.assertIsNone(compute_zoom_dimensions(800, 1200, 576, 884, 1.0))
        z14 = compute_zoom_dimensions(800, 1200, 576, 884, 1.4)
        self.assertIsNotNone(z14)
        self.assertGreater(z14[0], 576)
        self.assertGreater(z14[1], 884)
        z20 = compute_zoom_dimensions(800, 1200, 576, 884, 2.0)
        self.assertIsNotNone(z20)
        self.assertGreater(z20[0], z14[0])

    def test_07_non_destructive_disk_sync_preserves_progress(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            lib = Path(td)
            m1 = lib / "Seri A"
            m1.mkdir(parents=True)
            (m1 / "1.pdf").write_bytes(b"%PDF-1.4\n")
            (m1 / "2.pdf").write_bytes(b"%PDF-1.4\n")
            db_path = lib / "library.db"
            init_reader_db(db_path)

            res1 = sync_disk_library(lib, db_path)
            self.assertEqual(res1["added_mangas"], 1)
            self.assertEqual(res1["added_chapters"], 2)

            with sqlite3.connect(db_path) as conn:
                ch1_id = conn.execute("SELECT id FROM chapters WHERE chapter_number='1'").fetchone()[0]
            save_reading_progress(ch1_id, current_page=3, total_pages=10, db_path=db_path)

            # Yeni manga/bolum ekle, mevcut ilerleme korunmali
            m2 = lib / "Seri B"
            m2.mkdir(parents=True)
            (m2 / "5.pdf").write_bytes(b"%PDF-1.4\n")
            res2 = sync_disk_library(lib, db_path)
            self.assertEqual(res2["added_mangas"], 1)
            self.assertEqual(res2["added_chapters"], 1)

            resumed = get_resume_target(db_path=db_path)
            self.assertIsNotNone(resumed)
            self.assertEqual(resumed["manga_title"], "Seri A")
            self.assertEqual(resumed["chapter_number"], "1")
            self.assertEqual(resumed["current_page"], 3)

    def test_08_yeni_lang_layout_sync_and_resolve(self) -> None:
        """Cok dilli klasor duzeni: <Kok>/<Seri>/<dil>/<bolum>.pdf tek seri altinda birlesir."""
        with tempfile.TemporaryDirectory() as td:
            lib = Path(td)
            (lib / "Seri A" / "tr").mkdir(parents=True)
            (lib / "Seri A" / "tr" / "155.pdf").write_bytes(b"%PDF-1.4\n")
            (lib / "Seri A" / "tr" / "156.pdf.tmp").write_bytes(b"x")
            (lib / "Seri B" / "tr").mkdir(parents=True)
            (lib / "Seri B" / "tr" / "1.pdf").write_bytes(b"%PDF-1.4\n")
            db_path = lib / "library.db"
            res = sync_disk_library(lib, db_path)
            self.assertEqual(res, {"added_mangas": 2, "added_chapters": 2})

            # TR bolum 1'de okuma ilerlemesi kaydet, sonra ikinci dil (DE) ekle -> ayni seri altinda kalmali ve ilerleme korunmali
            with sqlite3.connect(db_path) as conn:
                ch_tr_id = conn.execute("SELECT id FROM chapters WHERE chapter_number='1' AND lang='tr'").fetchone()[0]
            save_reading_progress(ch_tr_id, current_page=5, total_pages=10, db_path=db_path)

            (lib / "Seri B" / "de").mkdir(parents=True)
            (lib / "Seri B" / "de" / "1.pdf").write_bytes(b"%PDF-1.4\n")
            res2 = sync_disk_library(lib, db_path)
            self.assertEqual(res2, {"added_mangas": 0, "added_chapters": 1})

            titles = sorted(m["title"] for m in load_library_summary(db_path))
            self.assertEqual(titles, ["Seri A", "Seri B"])
            self.assertEqual(resolve_chapter_pdf(lib, "Seri A", "155", lang="tr"), lib / "Seri A" / "tr" / "155.pdf")
            self.assertEqual(resolve_chapter_pdf(lib, "Seri B", "1", lang="de"), lib / "Seri B" / "de" / "1.pdf")
            resumed = get_resume_target(db_path=db_path)
            self.assertIsNotNone(resumed)
            self.assertEqual(resumed["manga_title"], "Seri B")
            self.assertEqual(resumed["current_page"], 5)
            # Ucuncu tarama yeni kayit eklememeli
            self.assertEqual(sync_disk_library(lib, db_path), {"added_mangas": 0, "added_chapters": 0})

    def test_09_ui_helpers(self) -> None:
        self.assertEqual(reading_fraction(3, 0), 0.0)
        self.assertAlmostEqual(reading_fraction(5, 10), 0.5)
        self.assertEqual(reading_fraction(20, 10), 1.0)
        items = [{"title": "Alpha Chronicles", "slug": "alpha_chronicles"}, {"title": "Beta Tales", "slug": "beta_tales"}]
        self.assertEqual(len(filter_library(items, "")), 2)
        self.assertEqual(filter_library(items, "CHRONICLES")[0]["slug"], "alpha_chronicles")
        chs = [
            {"current_page": 0, "is_completed": False, "last_read_at": ""},
            {"current_page": 10, "is_completed": True, "last_read_at": "2026-01-02"},
            {"current_page": 4, "is_completed": False, "last_read_at": ""},
        ]
        self.assertEqual(pick_continue_chapter([]), None)
        self.assertEqual(pick_continue_chapter([dict(c, last_read_at="") for c in chs]), (0, 0))
        self.assertEqual(pick_continue_chapter(chs), (2, 3))
        chs[0]["last_read_at"] = "2026-01-03"
        chs[0]["current_page"] = 6
        self.assertEqual(pick_continue_chapter(chs), (0, 5))

    def test_10_xdg_config_and_real_linux_library_resolution(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            cfg_home = td_p / "xdg_cfg"
            fake_home = td_p / "home"
            (fake_home / "Manga").mkdir(parents=True)
            custom_lib = td_p / "CustomManga"
            custom_lib.mkdir(parents=True)

            old_env = {
                "XDG_CONFIG_HOME": os.environ.get("XDG_CONFIG_HOME"),
                "MANGA_LIBRARY_ROOT": os.environ.get("MANGA_LIBRARY_ROOT"),
                "HOME": os.environ.get("HOME"),
            }
            try:
                os.environ["XDG_CONFIG_HOME"] = str(cfg_home)
                os.environ["HOME"] = str(fake_home)
                os.environ.pop("MANGA_LIBRARY_ROOT", None)

                self.assertEqual(config_file_path(), cfg_home / "manga-reader" / "config.json")
                self.assertEqual(resolve_library_root(), (fake_home / "Manga").resolve())

                save_app_config({"library_root": str(custom_lib), "rtl_mode": True})
                loaded = load_app_config()
                self.assertEqual(loaded["library_root"], str(custom_lib))
                self.assertTrue(loaded["rtl_mode"])
                self.assertEqual(resolve_library_root(), custom_lib.resolve())

                env_lib = td_p / "EnvManga"
                os.environ["MANGA_LIBRARY_ROOT"] = str(env_lib)
                self.assertEqual(resolve_library_root(), env_lib.resolve())
            finally:
                for k, v in old_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

    def test_11_import_folder_flat_and_yeni_multilang(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            lib = td_p / "Lib"
            lib.mkdir()
            db = lib / "library.db"

            # 1) Duz klasor kopyalama
            flat_src = td_p / "Downloads" / "Flat Manga"
            flat_src.mkdir(parents=True)
            (flat_src / "1.pdf").write_bytes(b"%PDF-1.4\n1")
            (flat_src / "2.pdf").write_bytes(b"%PDF-1.4\n2")

            res1 = import_manga_folder(flat_src, library_root=lib, db_path=db, lang="tr", move=False)
            self.assertEqual(res1["imported_files"], 2)
            self.assertIsNotNone(res1["manga_id"])
            self.assertTrue((lib / "Flat Manga" / "tr" / "1.pdf").exists())
            self.assertTrue((flat_src / "1.pdf").exists())  # kopyalandi, kaynak korundu

            # 2) Cok dilli alt klasor yapisi (<seri>/<dil>/*.pdf) tasima modu
            yeni_src = td_p / "yeni_out" / "Multi Manga"
            (yeni_src / "tr").mkdir(parents=True)
            (yeni_src / "en").mkdir(parents=True)
            (yeni_src / "tr" / "10.pdf").write_bytes(b"%PDF-1.4\ntr")
            (yeni_src / "en" / "10.pdf").write_bytes(b"%PDF-1.4\nen")

            res2 = import_manga_folder(yeni_src, library_root=lib, db_path=db, move=True)
            self.assertEqual(res2["imported_files"], 2)
            self.assertTrue((lib / "Multi Manga" / "tr" / "10.pdf").exists())
            self.assertTrue((lib / "Multi Manga" / "en" / "10.pdf").exists())
            self.assertFalse((yeni_src / "tr" / "10.pdf").exists())

            # 3) Bos klasor hata vermeli
            empty_dir = td_p / "EmptyDir"
            empty_dir.mkdir()
            with self.assertRaises(ValueError):
                import_manga_folder(empty_dir, library_root=lib, db_path=db)

    def test_12_import_pdf_files_and_plan_destination(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            lib = td_p / "Lib"
            lib.mkdir()
            db = lib / "library.db"

            self.assertEqual(plan_import_destination(lib, "Deneme: Seri", "TR"), lib / "Deneme_ Seri" / "tr")
            self.assertEqual(plan_import_destination(lib, "Deneme Seri", ""), lib / "Deneme Seri")

            p1 = td_p / "5.pdf"
            p1.write_bytes(b"%PDF-1.4\n5")
            res = import_pdf_files([p1], library_root=lib, db_path=db, manga_title="Tekil Seri", lang="tr")
            self.assertEqual(res["imported_files"], 1)
            self.assertIsNotNone(res["manga_id"])
            self.assertEqual(res["dest_dir"], str(lib / "Tekil Seri" / "tr"))

            # Ayni hedef dosyayi tekrar yuklemeye calisinca skipped sayilmali
            same_file = lib / "Tekil Seri" / "tr" / "5.pdf"
            res_dup = import_pdf_files([same_file], library_root=lib, db_path=db, manga_title="Tekil Seri", lang="tr")
            self.assertEqual(res_dup["imported_files"], 0)
            self.assertEqual(res_dup["skipped_files"], 1)

    def test_13_modular_package_exports_and_schema_version(self) -> None:
        import mobile_app.app
        import mobile_app.config
        import mobile_app.db
        import mobile_app.importer
        import mobile_app.navigation
        import mobile_app.renderer
        import mobile_app.styles
        import mobile_app.widgets

        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "library.db"
            init_reader_db(db_path)
            with sqlite3.connect(db_path) as conn:
                ver = conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()[0]
                cols = {r[1] for r in conn.execute("PRAGMA table_info(mangas)").fetchall()}
            self.assertEqual(ver, str(mobile_app.db.SCHEMA_VERSION))
            self.assertIn("seri_id", cols)

    def test_14_library_root_prefers_lowercase_manga_and_resume_skips_missing_pdf(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            fake_home = td_p / "home"
            (fake_home / "Manga").mkdir(parents=True)
            (fake_home / "manga").mkdir(parents=True)
            old_env = {
                "XDG_CONFIG_HOME": os.environ.get("XDG_CONFIG_HOME"),
                "MANGA_LIBRARY_ROOT": os.environ.get("MANGA_LIBRARY_ROOT"),
                "HOME": os.environ.get("HOME"),
            }
            try:
                os.environ["XDG_CONFIG_HOME"] = str(td_p / "xdg")
                os.environ["HOME"] = str(fake_home)
                os.environ.pop("MANGA_LIBRARY_ROOT", None)
                self.assertEqual(resolve_library_root(), (fake_home / "manga").resolve())
            finally:
                for k, v in old_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

            lib = td_p / "Lib"
            (lib / "Seri" / "tr").mkdir(parents=True)
            p1 = lib / "Seri" / "tr" / "1.pdf"
            p2 = lib / "Seri" / "tr" / "2.pdf"
            p1.write_bytes(b"%PDF-1.4\n1")
            p2.write_bytes(b"%PDF-1.4\n2")
            db_path = lib / "library.db"
            sync_disk_library(lib, db_path)

            with sqlite3.connect(db_path) as conn:
                c1_id = conn.execute("SELECT id FROM chapters WHERE chapter_number='1'").fetchone()[0]
                c2_id = conn.execute("SELECT id FROM chapters WHERE chapter_number='2'").fetchone()[0]

            save_reading_progress(c1_id, 4, 10, db_path=db_path)
            save_reading_progress(c2_id, 2, 10, db_path=db_path)
            p2.unlink()

            resumed = get_resume_target(db_path=db_path)
            self.assertIsNotNone(resumed)
            self.assertEqual(resumed["chapter_number"], "1")
            self.assertEqual(resumed["current_page"], 4)

    def test_15_import_zip_idempotent_and_preserves_reading_progress(self) -> None:
        import hashlib
        import zipfile
        from mobile_app.reader import import_zip_package

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            lib = td_p / "Lib"
            db_path = lib / "library.db"
            pdf1 = td_p / "8.pdf"
            _make_sample_pdf(pdf1, n_pages=2)
            sha1 = hashlib.sha256(pdf1.read_bytes()).hexdigest()

            info1 = (
                "format_surumu: 1\n[SERI]\nseri_id: ms_demo1\nad: Zip Seri\nrevizyon: 1\n"
                "[DURUM]\nyayin_durumu: devam\n[DUYURULAR]\n[ILISKILI]\n[OZET]\ntoplam_bolum: 1\n"
                f"[BOLUMLER]\n1 | 1 | 8 | 2026-01-01 | tr | sansursuz | aksiyon | tamamlandi | {pdf1.stat().st_size} | {sha1} | tr/8.pdf\n"
                "[NOTLAR]\n"
            )
            z1 = td_p / "p1.zip"
            with zipfile.ZipFile(z1, "w") as zf:
                zf.writestr("Zip Seri/info.txt", info1)
                zf.write(pdf1, "Zip Seri/tr/8.pdf")

            r1 = import_zip_package(z1, lib, db_path)
            self.assertEqual(r1["added"], ["Zip Seri/tr/8.pdf"])

            # Okuma ilerlemesi kaydet
            with sqlite3.connect(db_path) as conn:
                ch_id = conn.execute("SELECT id FROM chapters WHERE chapter_number='8'").fetchone()[0]
            save_reading_progress(ch_id, current_page=2, total_pages=5, db_path=db_path)

            # Ayni zip ikinci kez yuklenince atlanmali ve kayit cogalmamali
            r2 = import_zip_package(z1, lib, db_path)
            self.assertEqual(r2["added"], [])
            self.assertEqual(r2["skipped"], ["Zip Seri/tr/8.pdf"])

            # Yeni surum (farkli PDF) yuklenince dosya guncellenmeli ama okuma konumu korunmali
            pdf2 = td_p / "8_v2.pdf"
            _make_sample_pdf(pdf2, n_pages=4)
            sha2 = hashlib.sha256(pdf2.read_bytes()).hexdigest()
            info2 = info1.replace("revizyon: 1", "revizyon: 2").replace(sha1, sha2).replace(str(pdf1.stat().st_size), str(pdf2.stat().st_size))
            z2 = td_p / "p2.zip"
            with zipfile.ZipFile(z2, "w") as zf:
                zf.writestr("Zip Seri/info.txt", info2)
                zf.write(pdf2, "Zip Seri/tr/8.pdf")

            r3 = import_zip_package(z2, lib, db_path)
            self.assertEqual(r3["updated"], ["Zip Seri/tr/8.pdf"])
            resumed = get_resume_target(db_path=db_path)
            self.assertIsNotNone(resumed)
            self.assertEqual(resumed["current_page"], 2)

    def test_16_reject_corrupt_traversal_symlink_and_forbidden_zip(self) -> None:
        import zipfile
        from mobile_app.reader import import_zip_package

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            lib = td_p / "Lib"
            lib.mkdir()
            db_path = lib / "library.db"

            # 1) Klasor disina cikan yol
            z_trav = td_p / "trav.zip"
            with zipfile.ZipFile(z_trav, "w") as zf:
                zf.writestr("../evil.pdf", b"%PDF-1.4\n")
            with self.assertRaises(ValueError):
                import_zip_package(z_trav, lib, db_path)
            self.assertFalse((td_p / "evil.pdf").exists())

            # 2) .env veya .db iceren zip
            z_env = td_p / "env.zip"
            with zipfile.ZipFile(z_env, "w") as zf:
                zf.writestr("Seri/.env", "API_KEY=leak")
            with self.assertRaises(ValueError):
                import_zip_package(z_env, lib, db_path)

            # 3) Sembolik bag iceren zip
            z_sym = td_p / "sym.zip"
            with zipfile.ZipFile(z_sym, "w") as zf:
                zi = zipfile.ZipInfo("Seri/tr/1.pdf")
                zi.external_attr = (0o120777 << 16)
                zf.writestr(zi, "/etc/passwd")
            with self.assertRaises(ValueError):
                import_zip_package(z_sym, lib, db_path)

            # 4) Bozuk zip
            z_bad = td_p / "bad.zip"
            z_bad.write_bytes(b"not a zip at all")
            with self.assertRaises(Exception):
                import_zip_package(z_bad, lib, db_path)

    def test_17_info_txt_standalone_import_revision_guard_and_deleted_series(self) -> None:
        from mobile_app.reader import import_info_txt

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            lib = td_p / "Lib"
            lib.mkdir()
            db_path = lib / "library.db"

            # Mevcut yerel PDF silinmemeli
            (lib / "Meta Seri" / "tr").mkdir(parents=True)
            (lib / "Meta Seri" / "tr" / "1.pdf").write_bytes(b"%PDF-1.4\n1")

            info_v2 = td_p / "info_v2.txt"
            info_v2.write_text(
                "format_surumu: 1\n[SERI]\nseri_id: ms_meta\nad: Meta Seri\nrevizyon: 2\n"
                "[DURUM]\nyayin_durumu: devam\n[DUYURULAR]\n[ILISKILI]\n[OZET]\ntoplam_bolum: 2\n"
                "[BOLUMLER]\n1 | 1 | 2 | 2026-01-01 | tr | sansursuz | | tamamlandi | 0 | | tr/2.pdf\n"
                "[NOTLAR]\n",
                encoding="utf-8",
            )
            r1 = import_info_txt(info_v2, lib, db_path)
            self.assertEqual(r1["status"], "updated")
            self.assertTrue((lib / "Meta Seri" / "tr" / "1.pdf").exists())

            with sqlite3.connect(db_path) as conn:
                ch2 = conn.execute("SELECT file_missing FROM chapters WHERE chapter_number='2'").fetchone()
            self.assertEqual(ch2[0], 1)

            # Eski revizyon yeni bilgiyi ezmemeli
            info_v1 = td_p / "info_v1.txt"
            info_v1.write_text(info_v2.read_text(encoding="utf-8").replace("revizyon: 2", "revizyon: 1"), encoding="utf-8")
            r_old = import_info_txt(info_v1, lib, db_path)
            self.assertTrue(r_old["skipped_older_revision"])

            # Silinen seri taramayla geri gelmemeli
            with sqlite3.connect(db_path) as conn:
                conn.execute("UPDATE mangas SET is_deleted = 1 WHERE seri_id = 'ms_meta'")
                conn.commit()
            sync_disk_library(lib, db_path)
            self.assertEqual(load_library_summary(db_path), [])

    def test_18_cli_export_zip_end_to_end_into_reader(self) -> None:
        import sys
        from mobile_app.reader import import_zip_package

        cli_root = str(Path(__file__).resolve().parents[3] / "agantic_manga_manager")
        if cli_root not in sys.path:
            sys.path.insert(0, cli_root)
        from manga_studio.db import Store
        from manga_studio.exporter import export_series_zip

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            cli_out = td_p / "cli_out"
            store = Store(td_p / "cli.db")
            try:
                m = store.upsert_manga("Kopru Seri", "mangadex", "k1")
                tr_dir = cli_out / "Kopru Seri" / "tr"
                tr_dir.mkdir(parents=True)
                pdf_p = tr_dir / "8.pdf"
                _make_sample_pdf(pdf_p, n_pages=2)
                store.upsert_chapter_translation(m.id, "8", "tr", status="tamamlandi", output_pdf_path=str(pdf_p))
                zip_p = td_p / "kopru.zip"
                export_series_zip(store, cli_out, ["Kopru Seri"], zip_p)
            finally:
                store.close()

            lib = td_p / "ReaderLib"
            db_r = lib / "library.db"
            imp = import_zip_package(zip_p, lib, db_r)
            self.assertEqual(imp["added"], ["Kopru Seri/tr/8.pdf"])
            summary = load_library_summary(db_r)
            self.assertEqual(len(summary), 1)
            self.assertEqual(summary[0]["seri_id"], m.seri_id)
            self.assertEqual(summary[0]["title"], "Kopru Seri")

    def test_19_touch_zones_3x3_ltr_rtl_and_zoomed(self) -> None:
        from mobile_app.reader import resolve_touch_action

        w, h = 300.0, 600.0
        # LTR 3x3 matris
        self.assertEqual(resolve_touch_action(30, 50, w, h, rtl_mode=False), "none")
        self.assertEqual(resolve_touch_action(150, 50, w, h, rtl_mode=False), "toggle_panel")
        self.assertEqual(resolve_touch_action(270, 50, w, h, rtl_mode=False), "none")
        self.assertEqual(resolve_touch_action(30, 300, w, h, rtl_mode=False), "prev_chapter")
        self.assertEqual(resolve_touch_action(150, 300, w, h, rtl_mode=False), "none")
        self.assertEqual(resolve_touch_action(270, 300, w, h, rtl_mode=False), "next_chapter")
        self.assertEqual(resolve_touch_action(30, 520, w, h, rtl_mode=False), "prev_page")
        self.assertEqual(resolve_touch_action(150, 520, w, h, rtl_mode=False), "none")
        self.assertEqual(resolve_touch_action(270, 520, w, h, rtl_mode=False), "next_page")

        # RTL: sol <-> sag yer degistirir; ust orta yine panel acar
        self.assertEqual(resolve_touch_action(150, 50, w, h, rtl_mode=True), "toggle_panel")
        self.assertEqual(resolve_touch_action(30, 300, w, h, rtl_mode=True), "next_chapter")
        self.assertEqual(resolve_touch_action(270, 300, w, h, rtl_mode=True), "prev_chapter")
        self.assertEqual(resolve_touch_action(30, 520, w, h, rtl_mode=True), "next_page")
        self.assertEqual(resolve_touch_action(270, 520, w, h, rtl_mode=True), "prev_page")

        # Yakinlastirilmisken yalnizca ust orta paneli acar; digerleri sayfa degistirmez
        self.assertEqual(resolve_touch_action(150, 50, w, h, rtl_mode=False, zoom_scale=1.5), "toggle_panel")
        self.assertEqual(resolve_touch_action(270, 520, w, h, rtl_mode=False, zoom_scale=1.5), "none")
        self.assertEqual(resolve_touch_action(30, 300, w, h, rtl_mode=True, zoom_scale=2.0), "none")

    def test_20_keyboard_shortcuts_and_text_entry_suppression(self) -> None:
        from mobile_app.reader import resolve_keyboard_action

        # LTR & RTL ok tuslari ve Ctrl+oklar
        self.assertEqual(resolve_keyboard_action("Right", rtl_mode=False), "next_page")
        self.assertEqual(resolve_keyboard_action("Left", rtl_mode=False), "prev_page")
        self.assertEqual(resolve_keyboard_action("Right", rtl_mode=True), "prev_page")
        self.assertEqual(resolve_keyboard_action("Left", rtl_mode=True), "next_page")
        self.assertEqual(resolve_keyboard_action("Right", ctrl=True, rtl_mode=False), "next_chapter")
        self.assertEqual(resolve_keyboard_action("Left", ctrl=True, rtl_mode=False), "prev_chapter")
        self.assertEqual(resolve_keyboard_action("Right", ctrl=True, rtl_mode=True), "prev_chapter")
        self.assertEqual(resolve_keyboard_action("Left", ctrl=True, rtl_mode=True), "next_chapter")

        # Diger kisayollar
        self.assertEqual(resolve_keyboard_action("space"), "next_page")
        self.assertEqual(resolve_keyboard_action("space", shift=True), "prev_page")
        self.assertEqual(resolve_keyboard_action("Page_Down"), "next_page")
        self.assertEqual(resolve_keyboard_action("Page_Up"), "prev_page")
        self.assertEqual(resolve_keyboard_action("Home"), "first_page")
        self.assertEqual(resolve_keyboard_action("End"), "last_page")
        self.assertEqual(resolve_keyboard_action("Escape"), "close_or_back")
        self.assertEqual(resolve_keyboard_action("BackSpace"), "close_or_back")
        self.assertEqual(resolve_keyboard_action("m"), "toggle_panel")
        self.assertEqual(resolve_keyboard_action("i"), "open_info")
        self.assertEqual(resolve_keyboard_action("f"), "toggle_fullscreen")
        self.assertEqual(resolve_keyboard_action("F11"), "toggle_fullscreen")
        self.assertEqual(resolve_keyboard_action("plus"), "zoom_in")
        self.assertEqual(resolve_keyboard_action("minus"), "zoom_out")
        self.assertEqual(resolve_keyboard_action("0"), "zoom_reset")
        self.assertEqual(resolve_keyboard_action("f", ctrl=True), "focus_search")
        self.assertEqual(resolve_keyboard_action("l", ctrl=True), "lock_vault")

        # Metin yazilan alanda tek tuslu kisayollar calismaz
        for k in ("Right", "Left", "space", "m", "i", "f", "plus", "minus", "0", "BackSpace", "Home"):
            self.assertEqual(resolve_keyboard_action(k, in_text_entry=True), "none")
        self.assertEqual(resolve_keyboard_action("f", ctrl=True, in_text_entry=True), "focus_search")
        self.assertEqual(resolve_keyboard_action("l", ctrl=True, in_text_entry=True), "lock_vault")
        self.assertEqual(resolve_keyboard_action("Escape", in_text_entry=True), "close_or_back")

    def test_21_advanced_library_filter_tags_chapter_tags_status_and_query(self) -> None:
        from mobile_app.reader import filter_library_advanced, import_info_txt, list_all_library_tags

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            lib = td_p / "Lib"
            db = lib / "library.db"
            (lib / "Aksiyon Seri" / "tr").mkdir(parents=True)
            (lib / "Aksiyon Seri" / "tr" / "1.pdf").write_bytes(b"%PDF-1.4\n1")
            (lib / "Aksiyon Seri" / "tr" / "2.pdf").write_bytes(b"%PDF-1.4\n2")
            (lib / "Dram Seri" / "tr").mkdir(parents=True)
            (lib / "Dram Seri" / "tr" / "1.pdf").write_bytes(b"%PDF-1.4\n1")

            info_a = td_p / "info_a.txt"
            info_a.write_text(
                "format_surumu: 1\n[SERI]\nseri_id: s1\nad: Aksiyon Seri\nyazar: Oda\nyayin_durumu: devam\n"
                "etiketler: aksiyon\nrevizyon: 1\n"
                "[DURUM]\nyayin_durumu: devam\n[DUYURULAR]\n[ILISKILI]\n[OZET]\ntoplam_bolum: 2\n"
                "[BOLUMLER]\n"
                "1 | 1 | 1 | 2026-01-01 | tr | sansursuz | dovus | tamamlandi | 10 | | tr/1.pdf\n"
                "2 | 1 | 2 | 2026-01-02 | tr | sansursuz | komedi | tamamlandi | 10 | | tr/2.pdf\n"
                "[NOTLAR]\n",
                encoding="utf-8",
            )
            info_b = td_p / "info_b.txt"
            info_b.write_text(
                "format_surumu: 1\n[SERI]\nseri_id: s2\nad: Dram Seri\nyazar: Sato\n"
                "etiketler: dram; komedi\nrevizyon: 1\n"
                "[DURUM]\nyayin_durumu: bitti\n[DUYURULAR]\n[ILISKILI]\n[OZET]\ntoplam_bolum: 1\n"
                "[BOLUMLER]\n"
                "1 | 1 | 1 | 2026-01-01 | tr | sansursuz | | tamamlandi | 10 | | tr/1.pdf\n"
                "[NOTLAR]\n",
                encoding="utf-8",
            )
            import_info_txt(info_a, lib, db)
            import_info_txt(info_b, lib, db)

            all_tags = list_all_library_tags(db)
            self.assertIn("dovus", all_tags)
            self.assertIn("dram", all_tags)

            items = load_library_summary(db)
            # Bolum etiketi seriyi eslestirmeli ve matched_chapter_numbers dondurmeli
            res_dovus = filter_library_advanced(items, selected_tags=["dovus"], db_path=db)
            self.assertEqual([x["title"] for x in res_dovus], ["Aksiyon Seri"])
            self.assertEqual(res_dovus[0]["matched_chapter_numbers"], ["1"])

            # Coklu etiket: varsayilan "all" (hepsi) vs "any" (herhangi biri)
            res_all = filter_library_advanced(items, selected_tags=["aksiyon", "dram"], tag_mode="all", db_path=db)
            self.assertEqual(res_all, [])
            res_any = filter_library_advanced(items, selected_tags=["aksiyon", "dram"], tag_mode="any", db_path=db)
            self.assertEqual(sorted(x["title"] for x in res_any), ["Aksiyon Seri", "Dram Seri"])

            # Durum + ad/yazar aramasi
            res_bitti = filter_library_advanced(items, pub_status="bitti", query="Sato")
            self.assertEqual([x["title"] for x in res_bitti], ["Dram Seri"])

    def test_22_info_screen_payload_sections_sorting_and_revision_guard(self) -> None:
        from mobile_app.reader import format_info_sections, import_info_txt, load_series_info_payload

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            lib = td_p / "Lib"
            db = lib / "library.db"
            (lib / "Bilgi Seri" / "tr").mkdir(parents=True)
            (lib / "Bilgi Seri" / "tr" / "1.pdf").write_bytes(b"%PDF-1.4\n1")

            info_v3 = td_p / "info_v3.txt"
            info_v3.write_text(
                "format_surumu: 1\n[SERI]\nseri_id: ms_info\nad: Bilgi Seri\ndiger_adlar: Info Series\n"
                "yazar: Yazar X\ncizer: Cizer Y\nkategoriler: Seinen\netiketler: aksiyon\norijinal_dil: ja\nrevizyon: 3\n"
                "[DURUM]\nyayin_durumu: ara_verdi\nertelendi: evet\nsonraki_bolum_tarihi: 2026-12-15\n"
                "final_yayinlandi: hayir\nson_kontrol: 2026-11-29T10:00:00Z\n"
                "[DUYURULAR]\n"
                "2026-10-01 | genel | Eski duyuru | https://eski.example | dogrulanmamis\n"
                "2026-11-28 | erteleme | Yeni erteleme | https://resmi.example | resmi\n"
                "[ILISKILI]\nYan Hikaye | spin-off\n"
                "[OZET]\ntoplam_bolum: 3\n"
                "[BOLUMLER]\n"
                "1 | 1 | 1 | 2026-01-01 | tr | sansursuz | | tamamlandi | 10 | | tr/1.pdf\n"
                "2 | 1 | 2 | 2026-01-08 | tr | belirsiz | | sansursuz_bekliyor | 0 | | \n"
                "3 | 1 | 3 | 2026-01-15 | tr | sansursuz | | uyarili | 0 | | tr/3.pdf\n"
                "[NOTLAR]\nOzel okuma notu.\n",
                encoding="utf-8",
            )
            import_info_txt(info_v3, lib, db)
            # Eski revizyon (2) yeni bilgiyi (3) ezmemeli
            info_v2 = td_p / "info_v2.txt"
            info_v2.write_text(
                info_v3.read_text(encoding="utf-8").replace("revizyon: 3", "revizyon: 2").replace("Yazar X", "Eski Yazar"),
                encoding="utf-8",
            )
            r_old = import_info_txt(info_v2, lib, db)
            self.assertTrue(r_old["skipped_older_revision"])

            mid = load_library_summary(db)[0]["id"]
            payload = load_series_info_payload(mid, db)
            self.assertEqual(payload["kunye"]["yazar"], "Yazar X")
            self.assertEqual(payload["guncel_durum"]["yayin_durumu"], "ara_verdi")
            # Duyurular en yeni ustte siralanmali
            self.assertEqual(payload["duyurular"][0]["tarih"], "2026-11-28")
            self.assertEqual(payload["duyurular"][0]["kaynak"], "https://resmi.example")
            self.assertEqual(payload["bolumlerim"]["counts"]["mevcut"], 1)
            self.assertEqual(payload["bolumlerim"]["counts"]["bekleyen"], 1)
            self.assertEqual(payload["bolumlerim"]["counts"]["uyarili"], 1)
            self.assertEqual(payload["notlar"], "Ozel okuma notu.")

            sections = format_info_sections(payload)
            self.assertEqual(
                [s["key"] for s in sections],
                ["guncel_durum", "duyurular", "kunye", "iliskili", "bolumlerim", "notlar"],
            )

    def test_23_reading_views_single_double_vertical_and_config_persistence(self) -> None:
        from mobile_app.reader import VALID_VIEW_MODES, compute_spread_pages

        self.assertEqual(VALID_VIEW_MODES, ("single", "double", "vertical"))
        self.assertEqual(compute_spread_pages(0, 5, rtl_mode=False, view_mode="single"), [0])
        self.assertEqual(compute_spread_pages(0, 5, rtl_mode=False, view_mode="double"), [0, 1])
        self.assertEqual(compute_spread_pages(0, 5, rtl_mode=True, view_mode="double"), [1, 0])
        self.assertEqual(compute_spread_pages(4, 5, rtl_mode=True, view_mode="double"), [4])
        self.assertEqual(compute_spread_pages(2, 5, rtl_mode=False, view_mode="vertical"), [2])

        with tempfile.TemporaryDirectory() as td:
            old_xdg = os.environ.get("XDG_CONFIG_HOME")
            try:
                os.environ["XDG_CONFIG_HOME"] = td
                save_app_config({"view_mode": "double"})
                self.assertEqual(load_app_config().get("view_mode"), "double")
            finally:
                if old_xdg is None:
                    os.environ.pop("XDG_CONFIG_HOME", None)
                else:
                    os.environ["XDG_CONFIG_HOME"] = old_xdg

    def test_24_static_symbols_and_cli_args_smoke(self) -> None:
        import py_compile
        from mobile_app.reader import parse_args, parse_open_target

        mod_dir = Path(__file__).resolve().parents[1]
        for py_file in sorted(mod_dir.glob("*.py")):
            py_compile.compile(str(py_file), doraise=True)

        args, _ = parse_args(["--resume", "--open", "Seri A:12:4"])
        self.assertTrue(args.resume)
        target, pdf = parse_open_target(args.open_pdf)
        self.assertEqual(target, ("Seri A", "12", 4))
        self.assertIsNone(pdf)

        target2, pdf2 = parse_open_target("/tmp/ornek.pdf")
        self.assertIsNone(target2)
        self.assertEqual(pdf2, Path("/tmp/ornek.pdf"))

    def test_25_vault_scrypt_password_and_change_only_when_unlocked(self) -> None:
        from mobile_app.reader import (
            VaultSession,
            change_vault_password,
            has_vault_password,
            set_initial_vault_password,
            verify_db_vault_password,
        )

        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "library.db"
            init_reader_db(db)
            self.assertFalse(has_vault_password(db))

            set_initial_vault_password(db, "gizli1234")
            self.assertTrue(has_vault_password(db))
            self.assertFalse(verify_db_vault_password(db, "yanlis"))
            self.assertTrue(verify_db_vault_password(db, "gizli1234"))

            # Veritabaninda duz metin sifre saklanmaz (hashlib.scrypt ozeti)
            with sqlite3.connect(db) as conn:
                row = conn.execute("SELECT salt_hex, hash_hex FROM vault_auth WHERE id=1").fetchone()
            self.assertNotIn("gizli1234", row[0])
            self.assertNotIn("gizli1234", row[1])
            self.assertEqual(len(row[1]), 64)

            # Kilitliyken sifre degistirilemez
            with self.assertRaises(PermissionError):
                change_vault_password(db, "gizli1234", "yeni5678", session_unlocked=False)

            session = VaultSession()
            self.assertFalse(session.unlocked)
            self.assertFalse(session.unlock(db, "yanlis"))
            self.assertTrue(session.unlock(db, "gizli1234"))

            # Yanlis mevcut sifre reddedilir
            with self.assertRaises(ValueError):
                change_vault_password(db, "yanlis", "yeni5678", session_unlocked=session.unlocked)

            change_vault_password(db, "gizli1234", "yeni5678", session_unlocked=session.unlocked)
            self.assertFalse(verify_db_vault_password(db, "gizli1234"))
            self.assertTrue(verify_db_vault_password(db, "yeni5678"))

    def test_26_vault_locked_total_invisibility_across_all_surfaces(self) -> None:
        import hashlib
        import zipfile
        from mobile_app.reader import (
            add_vault_rule,
            filter_library_advanced,
            import_info_txt,
            import_zip_package,
            list_all_library_tags,
            list_vault_rules,
            load_series_info_payload,
            set_initial_vault_password,
        )

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            lib = td_p / "Lib"
            db = lib / "library.db"
            (lib / "Gorunur Seri" / "tr").mkdir(parents=True)
            (lib / "Gorunur Seri" / "tr" / "1.pdf").write_bytes(b"%PDF-1.4\n1")
            (lib / "Gizli Seri" / "tr").mkdir(parents=True)
            p_gizli = lib / "Gizli Seri" / "tr" / "1.pdf"
            _make_sample_pdf(p_gizli, n_pages=2)
            sha_g = hashlib.sha256(p_gizli.read_bytes()).hexdigest()

            info_vis = td_p / "vis.txt"
            info_vis.write_text(
                "format_surumu: 1\n[SERI]\nseri_id: ms_vis\nad: Gorunur Seri\netiketler: macera\nrevizyon: 1\n"
                "[DURUM]\nyayin_durumu: devam\n[DUYURULAR]\n[ILISKILI]\n[OZET]\ntoplam_bolum: 1\n"
                "[BOLUMLER]\n1 | 1 | 1 | 2026-01-01 | tr | sansursuz | macera | tamamlandi | 100 | | tr/1.pdf\n"
                "[NOTLAR]\n",
                encoding="utf-8",
            )
            info_hid = td_p / "hid.txt"
            info_hid.write_text(
                "format_surumu: 1\n[SERI]\nseri_id: ms_hid\nad: Gizli Seri\netiketler: +18; ozel_etiket\nrevizyon: 1\n"
                "[DURUM]\nyayin_durumu: devam\n[DUYURULAR]\n2026-11-01 | genel | Gizli duyuru | https://g.example | resmi\n"
                "[ILISKILI]\n[OZET]\ntoplam_bolum: 1\n"
                f"[BOLUMLER]\n1 | 1 | 1 | 2026-01-01 | tr | sansursuz | +18 | tamamlandi | {p_gizli.stat().st_size} | {sha_g} | tr/1.pdf\n"
                "[NOTLAR]\n",
                encoding="utf-8",
            )
            import_info_txt(info_vis, lib, db)
            import_info_txt(info_hid, lib, db)

            set_initial_vault_password(db, "1234")
            add_vault_rule(db, "tag", "+18", session_unlocked=True)

            # Okuma ilerlemesi: en yeni gizli seri, ondan onceki gorunur seri
            with sqlite3.connect(db) as conn:
                ch_vis = conn.execute("SELECT id FROM chapters WHERE manga_id = (SELECT id FROM mangas WHERE seri_id='ms_vis')").fetchone()[0]
                ch_hid = conn.execute("SELECT id FROM chapters WHERE manga_id = (SELECT id FROM mangas WHERE seri_id='ms_hid')").fetchone()[0]
                mid_hid = conn.execute("SELECT id FROM mangas WHERE seri_id='ms_hid'").fetchone()[0]
            save_reading_progress(ch_vis, 1, 5, db_path=db)
            import time
            time.sleep(0.02)
            save_reading_progress(ch_hid, 2, 5, db_path=db)

            # Kilitliyken: gizli seri, etiket, kural listesi, Info ve Devam Et gizlenir
            locked_items = load_library_summary(db, vault_unlocked=False)
            self.assertEqual([x["title"] for x in locked_items], ["Gorunur Seri"])
            self.assertEqual(list_all_library_tags(db, vault_unlocked=False), ["macera"])
            self.assertEqual(list_vault_rules(db, session_unlocked=False), [])
            self.assertEqual(filter_library_advanced(locked_items, query="Gizli"), [])
            with self.assertRaises(PermissionError):
                load_series_info_payload(mid_hid, db, vault_unlocked=False)
            res_locked = get_resume_target(db, vault_unlocked=False)
            self.assertIsNotNone(res_locked)
            self.assertEqual(res_locked["manga_title"], "Gorunur Seri")

            # Kilitliyken zip ice aktarma ozeti gizli seriyi sizdirmaz
            z_hid = td_p / "hid.zip"
            with zipfile.ZipFile(z_hid, "w") as zf:
                zf.writestr("Gizli Seri/info.txt", info_hid.read_text(encoding="utf-8"))
                zf.write(p_gizli, "Gizli Seri/tr/1.pdf")
            imp_locked = import_zip_package(z_hid, lib, db, vault_unlocked=False)
            self.assertEqual(imp_locked["skipped"], [])
            self.assertEqual(imp_locked["series"], [])

            # Kilit acikken hepsi gorunur + Yalnizca gizli filtresi calisir
            unlocked_items = load_library_summary(db, vault_unlocked=True)
            self.assertEqual(len(unlocked_items), 2)
            only_hid = load_library_summary(db, vault_unlocked=True, only_hidden=True)
            self.assertEqual([x["title"] for x in only_hid], ["Gizli Seri"])
            res_unlocked = get_resume_target(db, vault_unlocked=True)
            self.assertEqual(res_unlocked["manga_title"], "Gizli Seri")

    def test_27_vault_hidden_chapter_skip_and_sticky_rule_on_package_update(self) -> None:
        from mobile_app.reader import add_vault_rule, get_hidden_scope, import_info_txt, load_series_info_payload

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            lib = td_p / "Lib"
            db = lib / "library.db"
            (lib / "Karma Seri" / "tr").mkdir(parents=True)
            for n in ("1", "2", "3"):
                (lib / "Karma Seri" / "tr" / f"{n}.pdf").write_bytes(b"%PDF-1.4\n1")

            info1 = td_p / "k1.txt"
            info1.write_text(
                "format_surumu: 1\n[SERI]\nseri_id: ms_karma\nad: Karma Seri\netiketler: aksiyon\nrevizyon: 1\n"
                "[DURUM]\nyayin_durumu: devam\n[DUYURULAR]\n[ILISKILI]\n[OZET]\ntoplam_bolum: 3\n"
                "[BOLUMLER]\n"
                "1 | 1 | 1 | 2026-01-01 | tr | sansursuz | aksiyon | tamamlandi | 10 | | tr/1.pdf\n"
                "2 | 1 | 2 | 2026-01-02 | tr | sansursuz | kan | tamamlandi | 10 | | tr/2.pdf\n"
                "3 | 1 | 3 | 2026-01-03 | tr | sansursuz | aksiyon | tamamlandi | 10 | | tr/3.pdf\n"
                "[NOTLAR]\n",
                encoding="utf-8",
            )
            import_info_txt(info1, lib, db)
            add_vault_rule(db, "tag", "kan", session_unlocked=True)

            # Kilitliyken bolum 2 gizli; gorunur bolum sayisi 2 (bolum 1 -> 3 atlanir)
            locked_sum = load_library_summary(db, vault_unlocked=False)
            self.assertEqual(locked_sum[0]["chapter_count"], 2)
            mid = locked_sum[0]["id"]
            payload_locked = load_series_info_payload(mid, db, vault_unlocked=False)
            self.assertEqual([c["chapter_number"] for c in payload_locked["bolumlerim"]["mevcut"]], ["1", "3"])

            # Yeni paket (revizyon 2) bolum 2'den 'kan' etiketini kaldirsa bile gizleme kurali korunmali
            info2 = td_p / "k2.txt"
            info2.write_text(
                info1.read_text(encoding="utf-8").replace("revizyon: 1", "revizyon: 2").replace("| kan |", "| aksiyon |"),
                encoding="utf-8",
            )
            import_info_txt(info2, lib, db)
            scope = get_hidden_scope(db)
            with sqlite3.connect(db) as conn:
                ch2_id = conn.execute("SELECT id FROM chapters WHERE chapter_number='2'").fetchone()[0]
            self.assertIn(ch2_id, scope["hidden_chapter_ids"])
            self.assertEqual(load_library_summary(db, vault_unlocked=False)[0]["chapter_count"], 2)

    def test_28_vault_instant_auto_lock_focus_minimize_screenlock_and_dialogs(self) -> None:
        from mobile_app.reader import VaultSession, set_initial_vault_password

        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "library.db"
            init_reader_db(db)
            set_initial_vault_password(db, "sifre99")

            # Yeni oturum her zaman kilitli baslar (diske yazilmaz)
            s = VaultSession()
            self.assertFalse(s.unlocked)
            self.assertTrue(s.unlock(db, "sifre99"))

            # Ic dosya secici/diyalog acikken odak kaybi kilitlemez, ama ekran kilidi yine kilitler
            s.enter_internal_dialog()
            self.assertFalse(s.on_focus_lost())
            self.assertTrue(s.unlocked)
            self.assertTrue(s.on_screen_locked())
            self.assertFalse(s.unlocked)
            s.leave_internal_dialog()

            # Normal odak kaybi, kucultme, uyku, kisayol ve cikis aninda kilitler
            for trigger in ("on_focus_lost", "on_minimized", "on_sleep", "on_shortcut_lock", "on_app_exit"):
                self.assertTrue(s.unlock(db, "sifre99"))
                self.assertTrue(getattr(s, trigger)())
                self.assertFalse(s.unlocked)

    def test_29_series_delete_list_only_vs_files_no_rescan_revive_and_zip_restore(self) -> None:
        import zipfile
        from mobile_app.reader import delete_series, import_zip_package

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            lib = td_p / "Lib"
            db = lib / "library.db"
            (lib / "Sil A" / "tr").mkdir(parents=True)
            (lib / "Sil A" / "tr" / "1.pdf").write_bytes(b"%PDF-1.4\n1")
            (lib / "Sil B" / "tr").mkdir(parents=True)
            p_b = lib / "Sil B" / "tr" / "1.pdf"
            _make_sample_pdf(p_b, n_pages=2)
            sync_disk_library(lib, db)

            items = {m["title"]: m["id"] for m in load_library_summary(db)}
            # 1) Listeden kaldir: dosyalar diskte kalir ama taramayla geri gelmez
            delete_series(items["Sil A"], db, lib, delete_files=False)
            self.assertTrue((lib / "Sil A" / "tr" / "1.pdf").exists())
            sync_disk_library(lib, db)
            self.assertNotIn("Sil A", [m["title"] for m in load_library_summary(db)])

            # 2) Dosyalari da sil: klasor diskten silinir
            delete_series(items["Sil B"], db, lib, delete_files=True)
            self.assertFalse((lib / "Sil B").exists())

            # 3) Elle zip yuklenirse geri yukleme sorulur (restore_required) ve allow_restore=True ile geri gelir
            pdf_src = td_p / "b1.pdf"
            _make_sample_pdf(pdf_src, n_pages=2)
            z_b = td_p / "sil_b.zip"
            with zipfile.ZipFile(z_b, "w") as zf:
                zf.write(pdf_src, "Sil B/tr/1.pdf")
            r_ask = import_zip_package(z_b, lib, db, allow_restore=False)
            self.assertEqual(r_ask["series"][0]["status"], "restore_required")
            self.assertNotIn("Sil B", [m["title"] for m in load_library_summary(db)])

            r_ok = import_zip_package(z_b, lib, db, allow_restore=True)
            self.assertEqual(r_ok["series"][0]["status"], "imported")
            self.assertIn("Sil B", [m["title"] for m in load_library_summary(db)])


if __name__ == "__main__":
    unittest.main()
