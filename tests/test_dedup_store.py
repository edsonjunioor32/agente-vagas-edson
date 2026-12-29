import base64
import json
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import dedup_store


class DedupKeyExtractionTests(unittest.TestCase):
    def test_url_norm_strips_query_fragment_trailing_slash_and_lowercases(self):
        k1 = dedup_store.extract_dedup_keys(
            "HTTPS://Empresa.Gupy.io/jobs/9876543/?utm_source=linkedin&utm_medium=social#apply"
        )
        k2 = dedup_store.extract_dedup_keys("https://empresa.gupy.io/jobs/9876543")

        self.assertIsInstance(k1, dedup_store.DedupKeys)
        self.assertEqual(k1.url_norm, "https://empresa.gupy.io/jobs/9876543")
        self.assertEqual(k1.url_norm, k2.url_norm)
        self.assertIn("url_norm:https://empresa.gupy.io/jobs/9876543", k1.as_prefixed_keys())

    def test_gupy_base64_is_decoded_case_sensitively_before_lowercase_and_matches_direct_url(self):
        mcp_url = (
            "https://darede.gupy.io/job/"
            "eyJqb2JJZCI6MTI3NDA3MDksInNvdXJjZSI6Im1jcF9jYW5kaWRhdGUifQ=="
            "?jobBoardSource=mcp_candidate"
        )
        direct_url = "https://darede.gupy.io/jobs/12740709/?utm_source=gupy"
        unpadded_url = "https://empresa.gupy.io/job/eyJqb2JJZCI6MTIzNDV9"
        urlencoded_url = (
            "https://darede.gupy.io/job/"
            "eyJqb2JJZCI6MTI3NDA3MDksInNvdXJjZSI6Im1jcF9jYW5kaWRhdGUifQ%3D%3D"
        )

        k_mcp = dedup_store.extract_dedup_keys(mcp_url)
        k_direct = dedup_store.extract_dedup_keys(direct_url)
        k_unpadded = dedup_store.extract_dedup_keys(unpadded_url)
        k_urlencoded = dedup_store.extract_dedup_keys(urlencoded_url)

        self.assertEqual(k_mcp.gupy_id, "12740709")
        self.assertEqual(k_direct.gupy_id, "12740709")
        self.assertEqual(k_urlencoded.gupy_id, "12740709")
        self.assertEqual(k_unpadded.gupy_id, "12345")
        self.assertIn("gupy_id:12740709", k_mcp.as_prefixed_keys())
        self.assertIn("gupy_id:12740709", k_direct.as_prefixed_keys())

        # Invalid base64 token on Gupy must never raise
        k_bad = dedup_store.extract_dedup_keys("https://empresa.gupy.io/job/not_valid_base64!!!")
        self.assertIsNone(k_bad.gupy_id)

        # URL-safe base64 (with '-'/'_' and no padding) + uppercase host/JOB path
        urlsafe_tok = base64.urlsafe_b64encode(b'{"jobId":98765432,"tag":"?>?"}').decode("ascii").rstrip("=")
        self.assertTrue("-" in urlsafe_tok or "_" in urlsafe_tok)
        k_urlsafe = dedup_store.extract_dedup_keys(f"HTTPS://DAREDE.GUPY.IO/JOB/{urlsafe_tok}?src=test")
        self.assertEqual(k_urlsafe.gupy_id, "98765432")
        self.assertIn("gupy_id:98765432", k_urlsafe.as_prefixed_keys())

    def test_linkedin_id_from_view_slug_and_current_job_id(self):
        k_view = dedup_store.extract_dedup_keys("https://www.linkedin.com/jobs/view/4496777622/?trk=abc")
        k_slug = dedup_store.extract_dedup_keys(
            "https://br.linkedin.com/jobs/view/analista-de-suporte-n2-at-dock-4496777622/"
        )
        k_query = dedup_store.extract_dedup_keys(
            "https://www.linkedin.com/jobs/collections/recommended/?currentJobId=4496777622&utm_source=x"
        )
        k_other_query = dedup_store.extract_dedup_keys(
            "https://www.linkedin.com/jobs/collections/recommended/?currentJobId=999888777"
        )

        self.assertEqual(k_view.linkedin_id, "4496777622")
        self.assertEqual(k_slug.linkedin_id, "4496777622")
        self.assertEqual(k_query.linkedin_id, "4496777622")
        self.assertIn("linkedin_id:4496777622", k_view.as_prefixed_keys())
        self.assertIn("linkedin_id:4496777622", k_query.as_prefixed_keys())
        # Two different currentJobId on the same generic collection path must NOT share any prefixed key
        self.assertEqual(set(k_query.as_prefixed_keys()).intersection(k_other_query.as_prefixed_keys()), set())

    def test_inhire_uuid_from_vagas_and_public_api_urls(self):
        uuid_upper = "550E8400-E29B-41D4-A716-446655440000"
        uuid_lower = uuid_upper.lower()
        k_web = dedup_store.extract_dedup_keys(
            f"https://fintech.inhire.app/vagas/{uuid_upper}/analista-suporte-n2?utm_campaign=x"
        )
        k_api = dedup_store.extract_dedup_keys(
            f"https://api.inhire.app/job-posts/public/pages/{uuid_upper}"
        )

        self.assertEqual(k_web.inhire_uuid, uuid_lower)
        self.assertEqual(k_api.inhire_uuid, uuid_lower)
        self.assertIn(f"inhire_uuid:{uuid_lower}", k_web.as_prefixed_keys())
        self.assertIn(f"inhire_uuid:{uuid_lower}", k_api.as_prefixed_keys())

    def test_greenhouse_board_and_id_extraction(self):
        k_boards = dedup_store.extract_dedup_keys("https://boards.greenhouse.io/Nubank/jobs/5544332?gh_src=x")
        k_job_boards = dedup_store.extract_dedup_keys("https://job-boards.greenhouse.io/nubank/jobs/5544332/")
        k_api = dedup_store.extract_dedup_keys("https://boards-api.greenhouse.io/v1/boards/Nubank/jobs/5544332?content=true")
        k_embed = dedup_store.extract_dedup_keys("https://boards.greenhouse.io/embed/job_app?for=Nubank&token=5544332")

        for k in (k_boards, k_job_boards, k_api, k_embed):
            self.assertEqual(k.greenhouse_id, "nubank:5544332")
            self.assertIn("greenhouse_id:nubank:5544332", k.as_prefixed_keys())

    def test_greenhouse_rejects_dot_and_dotdot_traversal_boards(self):
        malicious_urls = (
            "https://boards.greenhouse.io/../jobs/5544332",
            "https://boards.greenhouse.io/./jobs/5544332",
            "https://boards.greenhouse.io/foo..bar/jobs/5544332",
            "https://boards.greenhouse.io/embed/job_app?for=..&token=5544332",
            "https://boards.greenhouse.io/embed/job_app?for=.&token=5544332",
            "https://boards.greenhouse.io/embed/job_app?for=a..b&token=5544332",
            "https://boards-api.greenhouse.io/v1/boards/../jobs/5544332",
        )
        for bad_url in malicious_urls:
            keys = dedup_store.extract_dedup_keys(bad_url)
            self.assertIsNone(keys.greenhouse_id, f"Board traversal não pode ser aceito em: {bad_url}")

    def test_dedup_keys_positional_order_and_extract_dedup_keys_url_kwarg(self):
        # design.md:160-165: (url_norm, gupy_id, linkedin_id, inhire_uuid, cross_board_key)
        positional = dedup_store.DedupKeys(
            "https://empresa.gupy.io/jobs/101",
            "101",
            None,
            None,
            "empresa|analista de suporte n2",
        )
        self.assertEqual(positional.url_norm, "https://empresa.gupy.io/jobs/101")
        self.assertEqual(positional.gupy_id, "101")
        self.assertIsNone(positional.linkedin_id)
        self.assertIsNone(positional.inhire_uuid)
        self.assertEqual(positional.cross_board_key, "empresa|analista de suporte n2")
        self.assertIsNone(positional.greenhouse_id)
        self.assertFalse(positional.url_is_generic_container)

        # extract_dedup_keys(url=..., company=..., title=...) deve funcionar sem TypeError
        kw_keys = dedup_store.extract_dedup_keys(
            url="https://empresa.gupy.io/jobs/101/?utm_source=test",
            company="Empresa Ltda",
            title="Analista de Suporte N2 (Remoto)",
        )
        self.assertEqual(kw_keys.url_norm, "https://empresa.gupy.io/jobs/101")
        self.assertEqual(kw_keys.gupy_id, "101")
        self.assertEqual(kw_keys.cross_board_key, "empresa|analista de suporte n2")

        # Também mantém compatibilidade com job_or_url=...
        kw_compat = dedup_store.extract_dedup_keys(
            job_or_url={"url": "https://empresa.gupy.io/jobs/101", "company": "Empresa", "title": "Suporte N2"}
        )
        self.assertEqual(kw_compat.gupy_id, "101")
        self.assertEqual(kw_compat.cross_board_key, "empresa|suporte n2")

    def test_indeed_jk_and_glassdoor_jl_extraction_without_generic_url_collision(self):
        k_ind_1 = dedup_store.extract_dedup_keys("https://br.indeed.com/viewjob?jk=a1b2c3d4e5f60708&utm_source=x")
        k_ind_2 = dedup_store.extract_dedup_keys("https://br.indeed.com/viewjob?jk=ffffffff11112222&utm_source=y")
        k_gd_1 = dedup_store.extract_dedup_keys(
            "https://www.glassdoor.com.br/job-listing/analista-suporte-n2-JV.htm?jl=100923456789"
        )
        k_gd_2 = dedup_store.extract_dedup_keys(
            "https://www.glassdoor.com/partner/jobListing.htm?jobListingId=100923456789"
        )

        self.assertEqual(k_ind_1.indeed_jk, "a1b2c3d4e5f60708")
        self.assertIn("indeed_jk:a1b2c3d4e5f60708", k_ind_1.as_prefixed_keys())
        self.assertEqual(set(k_ind_1.as_prefixed_keys()).intersection(k_ind_2.as_prefixed_keys()), set())

        self.assertEqual(k_gd_1.glassdoor_jl, "100923456789")
        self.assertEqual(k_gd_2.glassdoor_jl, "100923456789")
        self.assertIn("glassdoor_jl:100923456789", k_gd_1.as_prefixed_keys())
        self.assertIn("glassdoor_jl:100923456789", k_gd_2.as_prefixed_keys())

    def test_cross_board_key_preserves_levels_without_collision_and_strips_modality(self):
        # N1 vs N2 vs N3 must NEVER collide
        k_n1 = dedup_store.extract_dedup_keys("https://a.gupy.io/jobs/1", company="Dock", title="Analista de Suporte N1")
        k_n2 = dedup_store.extract_dedup_keys("https://a.gupy.io/jobs/2", company="Dock", title="Analista de Suporte N2")
        k_n3 = dedup_store.extract_dedup_keys("https://a.gupy.io/jobs/3", company="Dock", title="Analista de Suporte N3")

        self.assertEqual(k_n1.cross_board_key, "dock|analista de suporte n1")
        self.assertEqual(k_n2.cross_board_key, "dock|analista de suporte n2")
        self.assertEqual(k_n3.cross_board_key, "dock|analista de suporte n3")
        self.assertEqual(len({k_n1.cross_board_key, k_n2.cross_board_key, k_n3.cross_board_key}), 3)

        # Same role across LinkedIn and Gupy with modality/contract noise MUST match
        k_li = dedup_store.extract_dedup_keys(
            {
                "url": "https://www.linkedin.com/jobs/view/4496777622",
                "company": "Empresa X Ltda.",
                "title": "Vaga Analista de Suporte N2 (100% Remoto - CLT)",
            }
        )
        k_gupy = dedup_store.extract_dedup_keys(
            {
                "url": "https://empresax.gupy.io/jobs/123456",
                "company": "Empresa X",
                "title": "Analista de Suporte N2 — Home Office | PJ",
            }
        )
        self.assertEqual(k_li.cross_board_key, "empresa x|analista de suporte n2")
        self.assertEqual(k_li.cross_board_key, k_gupy.cross_board_key)
        self.assertIn("cross_board_key:empresa x|analista de suporte n2", k_li.as_prefixed_keys())

        # L1/L2/L3, Jr/Pl/Sr, Especialista/Supervisor/Coordenador, I/II/III must remain distinct
        distinct_titles = [
            "Analista de Suporte L1",
            "Analista de Suporte L2",
            "Analista de Suporte L3",
            "Analista de Suporte Jr",
            "Analista de Suporte Pl",
            "Analista de Suporte Sr",
            "Analista de Suporte Especialista",
            "Analista de Suporte Supervisor",
            "Analista de Suporte Coordenador",
            "Analista de Suporte I",
            "Analista de Suporte II",
            "Analista de Suporte III",
        ]
        keys_seen = [
            dedup_store.extract_dedup_keys("https://x.com/1", company="Empresa Y", title=t).cross_board_key
            for t in distinct_titles
        ]
        self.assertEqual(len(set(keys_seen)), len(distinct_titles), f"Colisão inesperada: {keys_seen}")

        # Jr == Júnior, Pl == Pleno, Sr == Sênior (mesmo nível, grafias equivalentes)
        k_jr = dedup_store.extract_dedup_keys("https://x.com/1", company="Empresa Y", title="Analista de Suporte Jr.")
        k_junior = dedup_store.extract_dedup_keys("https://x.com/2", company="Empresa Y", title="Analista de Suporte Júnior")
        self.assertEqual(k_jr.cross_board_key, k_junior.cross_board_key)

        k_sr = dedup_store.extract_dedup_keys("https://x.com/3", company="Empresa Y", title="Analista de Suporte Sr (Híbrido)")
        k_senior = dedup_store.extract_dedup_keys("https://x.com/4", company="Empresa Y", title="Analista de Suporte Sênior - Presencial")
        self.assertEqual(k_sr.cross_board_key, k_senior.cross_board_key)

        # Missing company or title produces empty cross_board_key
        k_no_company = dedup_store.extract_dedup_keys("https://x.com/5", company="", title="Suporte N2")
        self.assertEqual(k_no_company.cross_board_key, "")


class RadarStoreSchemaTests(unittest.TestCase):
    def test_file_store_initializes_wal_foreign_keys_and_idempotent_tables(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "nested" / "radar_test.sqlite3"
            with dedup_store.RadarStore(db_path) as store:
                journal_mode = store.conn.execute("PRAGMA journal_mode;").fetchone()[0].lower()
                fk_enabled = store.conn.execute("PRAGMA foreign_keys;").fetchone()[0]
                tables = {
                    row[0]
                    for row in store.conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
                views = {
                    row[0]
                    for row in store.conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='view'"
                    ).fetchall()
                }
                self.assertEqual(journal_mode, "wal")
                self.assertEqual(fk_enabled, 1)
                for expected in ("seen_urls", "job_history", "jobs_fts", "gate_audit_log", "applications"):
                    self.assertIn(expected, tables)
                self.assertIn("seen_keys", views)

            # Reopening the same DB must be completely idempotent
            with dedup_store.RadarStore(db_path) as store2:
                self.assertTrue(store2.enabled)
                self.assertEqual(store2.stats()["seen_urls"], 0)
                self.assertEqual(store2.stats()["seen_keys"], 0)

    def test_init_closes_sqlite_connection_if_schema_setup_fails(self):
        created_conns: list[sqlite3.Connection] = []
        real_connect = sqlite3.connect

        def tracking_connect(*args, **kwargs):
            conn = real_connect(*args, **kwargs)
            created_conns.append(conn)
            return conn

        with mock.patch("dedup_store.sqlite3.connect", side_effect=tracking_connect):
            with mock.patch.object(
                dedup_store.RadarStore,
                "_configure_and_init_schema",
                side_effect=RuntimeError("DDL failure simulated"),
            ):
                with self.assertRaises(RuntimeError):
                    dedup_store.RadarStore(":memory:")

        self.assertEqual(len(created_conns), 1)
        with self.assertRaises(sqlite3.ProgrammingError):
            # Conexão fechada deve lançar ProgrammingError ao tentar executar SQL
            created_conns[0].execute("SELECT 1")

    def test_in_memory_and_disabled_modes_for_ci(self):
        with dedup_store.RadarStore(":memory:") as mem_store:
            self.assertTrue(mem_store.enabled)
            fk_enabled = mem_store.conn.execute("PRAGMA foreign_keys;").fetchone()[0]
            self.assertEqual(fk_enabled, 1)
            self.assertFalse(mem_store.is_seen("https://empresa.gupy.io/jobs/12345"))

        with dedup_store.RadarStore(None) as disabled_store:
            self.assertFalse(disabled_store.enabled)
            self.assertIsNone(disabled_store.conn)
            self.assertFalse(disabled_store.is_seen("https://empresa.gupy.io/jobs/12345"))
            self.assertEqual(disabled_store.is_seen_or_blacklisted("https://empresa.gupy.io/jobs/12345"), (False, ""))
            self.assertEqual(disabled_store.stats()["seen_keys"], 0)


class BootstrapBlacklistTests(unittest.TestCase):
    def test_bootstrap_is_idempotent_cross_matches_gupy_ids_and_imports_5000_urls_under_1s(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            blacklist_path = tmp_dir / "master_blacklist_urls.json"
            seen_path = tmp_dir / "all_seen_urls.json"

            urls_blacklist = [
                "https://darede.gupy.io/job/eyJqb2JJZCI6MTI3NDA3MDksInNvdXJjZSI6Im1jcF9jYW5kaWRhdGUifQ==?jobBoardSource=mcp_candidate",
                "https://www.linkedin.com/jobs/view/4496777622/?trk=public",
            ] + [f"https://empresa{i % 25}.gupy.io/jobs/{100000 + i}?utm_source=feed" for i in range(3000)]

            urls_seen = [
                "https://empresa0.gupy.io/jobs/100000",  # overlap with blacklist
                "https://fintech.inhire.app/vagas/550e8400-e29b-41d4-a716-446655440000/suporte-n2",
            ] + [f"https://boards.greenhouse.io/board{i % 10}/jobs/{500000 + i}" for i in range(2000)]

            blacklist_path.write_text(json.dumps(urls_blacklist), encoding="utf-8")
            seen_path.write_text(json.dumps(urls_seen), encoding="utf-8")

            with dedup_store.RadarStore(tmp_dir / "radar.sqlite3") as store:
                t0 = time.perf_counter()
                first = store.bootstrap_historical_lists(blacklist_path, seen_path)
                elapsed = time.perf_counter() - t0

                self.assertLess(elapsed, 1.0, f"Bootstrap de 5000+ URLs demorou {elapsed:.3f}s (limite 1.0s)")
                self.assertEqual(first["files_processed"], 2)
                self.assertEqual(first["urls_read"], len(urls_blacklist) + len(urls_seen))
                self.assertGreater(first["keys_inserted"], 5000)

                # Direct Gupy URL matches MCP Base64 URL imported from blacklist!
                seen_direct, reason_direct = store.is_seen_or_blacklisted("https://darede.gupy.io/jobs/12740709")
                self.assertTrue(seen_direct)
                self.assertIn("gupy_id:12740709", reason_direct)
                self.assertTrue(store.is_seen("https://www.linkedin.com/jobs/search/?currentJobId=4496777622"))
                self.assertTrue(
                    store.is_seen("https://api.inhire.app/job-posts/public/pages/550e8400-e29b-41d4-a716-446655440000")
                )
                self.assertFalse(store.is_seen("https://novaempresa.gupy.io/jobs/99999999"))

                # Second execution is strictly idempotent
                count_before = store.stats()["seen_keys"]
                second = store.bootstrap_blacklists([blacklist_path, seen_path])
                self.assertEqual(second["keys_inserted"], 0)
                self.assertEqual(store.stats()["seen_keys"], count_before)

    def test_bootstrap_rejects_unrelated_instagram_and_non_url_json_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            insta_path = tmp_dir / "historico_interacoes.json"
            insta_path.write_text(
                json.dumps([{"usuario": "conta_exemplo", "acao": "like", "timestamp": "2026-01-01"}]),
                encoding="utf-8",
            )
            dict_path = tmp_dir / "random_object.json"
            dict_path.write_text(json.dumps({"not": "a list"}), encoding="utf-8")

            non_url_list_path = tmp_dir / "bad_strings.json"
            non_url_list_path.write_text(json.dumps(["usuario_1", "usuario_2"]), encoding="utf-8")

            valid_path = tmp_dir / "master_blacklist_urls.json"
            valid_path.write_text(json.dumps(["https://empresa.gupy.io/jobs/77777"]), encoding="utf-8")

            with dedup_store.RadarStore(":memory:") as store:
                with self.assertRaises(ValueError):
                    store.bootstrap_blacklists([insta_path])
                with self.assertRaises(ValueError):
                    store.bootstrap_blacklists([dict_path])
                with self.assertRaises(ValueError):
                    store.bootstrap_blacklists([non_url_list_path])

                # Non-strict mode skips bad files cleanly while importing valid URL lists
                summary = store.bootstrap_blacklists(
                    [insta_path, dict_path, non_url_list_path, valid_path],
                    strict=False,
                )
                self.assertEqual(summary["files_processed"], 1)
                self.assertEqual(len(summary["rejected_files"]), 3)
                self.assertTrue(store.is_seen("https://empresa.gupy.io/jobs/77777"))

    def test_bootstrap_rejects_suspicious_parent_dirs_symlink_targets_and_oversized_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            # 1. Diretório pai suspeito (ex.: secrets/urls.json, instagram/urls.json)
            secret_dir = tmp_dir / "secrets"
            secret_dir.mkdir()
            secret_urls = secret_dir / "urls.json"
            secret_urls.write_text(json.dumps(["https://empresa.gupy.io/jobs/1"]), encoding="utf-8")

            # 2. Alvo resolvido de symlink apontando para arquivo suspeito
            safe_alias = tmp_dir / "lista_segura.json"
            safe_alias.write_text(json.dumps(["https://empresa.gupy.io/jobs/2"]), encoding="utf-8")
            suspicious_target = tmp_dir / "historico_interacoes.json"
            suspicious_target.write_text(json.dumps(["https://empresa.gupy.io/jobs/2"]), encoding="utf-8")

            # 3. Arquivo excedendo MAX_BLACKLIST_BYTES
            oversized = tmp_dir / "huge_blacklist.json"
            oversized.write_text(json.dumps(["https://empresa.gupy.io/jobs/3"] * 10), encoding="utf-8")

            with dedup_store.RadarStore(":memory:") as store:
                with self.assertRaises(ValueError):
                    store.bootstrap_blacklists([secret_urls])

                # Simula resolução de symlink para alvo suspeito (determinístico em Windows sem privilégios elevados)
                with mock.patch.object(Path, "resolve", return_value=suspicious_target):
                    with self.assertRaises(ValueError):
                        store.bootstrap_blacklists([safe_alias])

                # Limite de bytes verificado antes de carregar o arquivo
                with mock.patch.object(dedup_store, "MAX_BLACKLIST_BYTES", 32):
                    with self.assertRaises(ValueError):
                        store.bootstrap_blacklists([oversized])

    def test_bootstrap_tolerates_sparse_truncated_historical_urls_and_double_scheme(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            hist_path = tmp_dir / "master_blacklist_urls.json"
            urls = [
                "https://empresa1.gupy.io/jobs/11111",
                "https://empresa2.gupy.io/jobs/22222",
                "https://empresa3.gupy.io/jobs/33333",
                "https://empresa4.gupy.io/jobs/44444",
                "https://empresa5.gupy.io/jobs/55555",
                "https://empresa6.gupy.io/jobs/66666",
                "https://empresa7.gupy.io/jobs/77777",
                "https://empresa8.gupy.io/jobs/88888",
                "https://https://dasatecnologia.gupy.io/eyJzb3VyY2UiOiJndXB5X3BvcnRhbCJ9.gupy.io/job/eyJqb2JJZCI6MTIyMDIxMjMsInNvdXJjZSI6Imd1cHlfcG9ydGFsIn0=?jobBoardSource=gupy_portal",
                "https://f",
                "https://verte",
            ]
            hist_path.write_text(json.dumps(urls), encoding="utf-8")

            with dedup_store.RadarStore(":memory:") as store:
                summary = store.bootstrap_blacklists([hist_path])
                self.assertEqual(summary["files_processed"], 1)
                self.assertEqual(summary["urls_read"], 9)
                self.assertEqual(summary["skipped_invalid_entries"], 2)
                self.assertTrue(store.is_seen("https://dasatecnologia.gupy.io/jobs/12202123"))
                self.assertTrue(store.is_seen("https://empresa1.gupy.io/jobs/11111"))



class BatchDeduplicationTests(unittest.TestCase):
    def test_deduplicate_jobs_eliminates_intra_batch_duplicates_and_keeps_best_version(self):
        # 5 copies of DocuSign (same cross-board / URL variations) + Gupy MCP vs LinkedIn + distinct N1 vs N2
        docusign_copies = [
            {
                "title": "Application Support Engineer N2 (100% Remoto)",
                "company": "DocuSign",
                "url": "https://boards.greenhouse.io/docusign/jobs/1001?utm_source=a",
                "description": "Short text",
                "liveness_status": "unknown",
            },
            {
                "title": "Application Support Engineer N2",
                "company": "DocuSign",
                "url": "https://job-boards.greenhouse.io/docusign/jobs/1001",
                "description": "Very long description on a dead link " * 40,
                "liveness_status": "dead_http_404",
            },
            {
                "title": "Application Support Engineer N2 - CLT",
                "company": "DocuSign",
                "url": "https://www.linkedin.com/jobs/view/888111222",
                "description": "Alive medium description for support N2 role",
                "liveness_status": "alive",
            },
            {
                "title": "Application Support Engineer N2 (Home Office)",
                "company": "DocuSign",
                "url": "https://docusign.gupy.io/jobs/555111",
                "description": "Alive COMPLETE description with SQL, APIs REST, Splunk, Datadog, RCA and ITIL " * 5,
                "liveness_status": "alive",
            },
            {
                "title": "Application Support Engineer N2",
                "company": "DocuSign",
                "url": "https://boards.greenhouse.io/docusign/jobs/1001/",
                "description": "",
                "liveness_status": "unknown",
            },
        ]

        gupy_mcp = {
            "title": "Analista de Suporte N2",
            "company": "Darede",
            "url": "https://darede.gupy.io/job/eyJqb2JJZCI6MTI3NDA3MDksInNvdXJjZSI6Im1jcF9jYW5kaWRhdGUifQ==",
            "description": "Short",
            "liveness_status": "unknown",
        }
        gupy_direct = {
            "title": "Analista de Suporte N2 (100% Remoto)",
            "company": "Darede",
            "url": "https://darede.gupy.io/jobs/12740709",
            "description": "Descrição completa de Suporte N2 na Darede com SQL e APIs REST",
            "liveness_status": "alive",
        }
        darede_n1 = {
            "title": "Analista de Suporte N1",
            "company": "Darede",
            "url": "https://darede.gupy.io/jobs/12740710",
            "description": "Vaga distinta nível N1",
            "liveness_status": "alive",
        }

        batch = docusign_copies + [gupy_mcp, gupy_direct, darede_n1]
        deduped = dedup_store.deduplicate_jobs(batch, check_store=False)

        self.assertEqual(len(deduped), 3)
        # DocuSign winner must be the alive one with longest description (copy index 3)
        self.assertEqual(deduped[0]["url"], "https://docusign.gupy.io/jobs/555111")
        # Darede N2 winner must be the alive direct URL with full description
        self.assertEqual(deduped[1]["url"], "https://darede.gupy.io/jobs/12740709")
        # Darede N1 MUST NOT collide with Darede N2
        self.assertEqual(deduped[2]["url"], "https://darede.gupy.io/jobs/12740710")

    def test_deduplicate_jobs_checks_store_and_filters_transitive_cross_board_matches(self):
        with tempfile.TemporaryDirectory() as tmp:
            bl_path = Path(tmp) / "master_blacklist_urls.json"
            bl_path.write_text(
                json.dumps(["https://darede.gupy.io/jobs/12740709"]),
                encoding="utf-8",
            )
            with dedup_store.RadarStore(Path(tmp) / "radar.sqlite3") as store:
                store.bootstrap_blacklists([bl_path])
                jobs = [
                    {
                        "title": "Analista de Suporte N2",
                        "company": "Darede",
                        "url": "https://darede.gupy.io/job/eyJqb2JJZCI6MTI3NDA3MDksInNvdXJjZSI6Im1jcF9jYW5kaWRhdGUifQ==",
                        "description": "Gupy MCP copy",
                    },
                    {
                        "title": "Analista de Suporte N2 (100% Remoto)",
                        "company": "Darede",
                        "url": "https://www.linkedin.com/jobs/view/4496777622",
                        "description": "LinkedIn cross-board copy of blacklisted Darede N2",
                    },
                    {
                        "title": "Analista de Suporte N2",
                        "company": "Fintech Nova",
                        "url": "https://fintechnova.gupy.io/jobs/9990001",
                        "description": "Vaga inédita elegível",
                    },
                ]

                filtered = store.deduplicate_jobs(jobs, check_store=True)
                self.assertEqual(len(filtered), 1)
                self.assertEqual(filtered[0]["company"], "Fintech Nova")

                # check_store=False skips DB check and only deduplicates intra-batch (Darede cluster + Fintech Nova)
                intra_only = store.deduplicate_jobs(jobs, check_store=False)
                self.assertEqual(len(intra_only), 2)

    def test_deduplicate_jobs_tracks_reposts_when_blocked_by_cross_board_key_with_new_url_or_pub(self):
        with tempfile.TemporaryDirectory() as tmp:
            with dedup_store.RadarStore(Path(tmp) / "radar.sqlite3") as store:
                # Execução 1: vaga original salva em job_history (2026-11-10)
                job_run1 = {
                    "title": "Analista de Suporte N2 - Cartões",
                    "company": "Fintech Repost",
                    "url": "https://fintechrepost.gupy.io/jobs/10001",
                    "published_date": "2026-11-10",
                    "description": "Descrição completa da vaga de suporte N2 em cartões e SQL/Oracle.",
                    "score": 86,
                    "track_winner": "A",
                }
                saved = store.record_job_observation(
                    job_run1,
                    decision="recommended",
                    score=86,
                    track_winner="A",
                    seen_at="2026-11-11T10:00:00-03:00",
                )
                self.assertFalse(saved["is_repost"])

                # Re-leitura idêntica (mesma URL + mesma data) bloqueia mas NÃO incrementa repost
                same_batch = [dict(job_run1)]
                out_same = dedup_store.deduplicate_jobs(same_batch, store=store, check_store=True)
                self.assertEqual(out_same, [])
                after_same = store.get_job(saved["job_key"])
                self.assertEqual(after_same["seen_count"], 1)
                self.assertEqual(after_same["repost_count"], 1)
                self.assertFalse(after_same["is_repost"])

                # Execução 2 (26 dias depois): mesma empresa/cargo com NOVA URL e data mais recente
                job_run2 = {
                    "title": "Analista de Suporte N2 - Cartões (100% Remoto)",
                    "company": "Fintech Repost",
                    "url": "https://www.linkedin.com/jobs/view/9988776655",
                    "published_date": "2026-12-06",
                    "description": "",
                    "score": 40,  # pré-score curto não deve sobrescrever last_score=86 consolidado
                }
                out_run2 = dedup_store.deduplicate_jobs([job_run2], store=store, check_store=True)
                self.assertEqual(out_run2, [])

                updated = store.get_job(saved["job_key"])
                self.assertEqual(updated["first_seen_at"], "2026-11-11T10:00:00-03:00")
                self.assertEqual(updated["first_published_at"], "2026-11-10")
                self.assertEqual(updated["last_published_at"], "2026-12-06")
                self.assertEqual(updated["seen_count"], 2)
                self.assertEqual(updated["repost_count"], 2)
                self.assertEqual(updated["distinct_url_count"], 2)
                self.assertTrue(updated["is_repost"])
                self.assertEqual(updated["last_score"], 86)

                flagged = store.list_reposts(only_flagged=True)
                self.assertEqual(len(flagged), 1)
                self.assertEqual(flagged[0]["job_key"], saved["job_key"])

                # track_reposts=False não registra nova observação
                job_run3 = {
                    "title": "Analista de Suporte N2 - Cartões",
                    "company": "Fintech Repost",
                    "url": "https://fintechrepost.gupy.io/jobs/30003",
                    "published_date": "2026-12-07",
                }
                out_run3 = dedup_store.deduplicate_jobs(
                    [job_run3], store=store, check_store=True, track_reposts=False
                )
                self.assertEqual(out_run3, [])
                self.assertEqual(store.get_job(saved["job_key"])["repost_count"], 2)


class ObservationRepostAndCrmTests(unittest.TestCase):
    def test_record_job_observation_tracks_reposts_preserving_first_seen_and_first_published(self):
        with tempfile.TemporaryDirectory() as tmp:
            with dedup_store.RadarStore(Path(tmp) / "radar.sqlite3") as store:
                job_run1 = {
                    "title": "Analista de Suporte N2 — Operações de Cartões",
                    "company": "Fintech Alfa",
                    "url": "https://fintechalfa.gupy.io/jobs/10001",
                    "source": "gupy",
                    "section": "remoto_br",
                    "work_model": "remote",
                    "city": "Brasil",
                    "published_date": "2026-11-10",
                    "description": "Sustentação N2 com SQL, Oracle, APIs REST, Splunk e ISO 8583.",
                    "reasons": ["Trilha A", "Cartões e Pagamentos"],
                    "liveness_status": "alive",
                }
                obs1 = store.record_job_observation(
                    job_run1,
                    decision="recommended",
                    score=84,
                    track_winner="A",
                    seen_at="2026-11-11T10:00:00-03:00",
                )
                self.assertEqual(obs1["first_published_at"], "2026-11-10")
                self.assertEqual(obs1["first_seen_at"], "2026-11-11T10:00:00-03:00")
                self.assertEqual(obs1["seen_count"], 1)
                self.assertEqual(obs1["repost_count"], 1)
                self.assertFalse(obs1["is_repost"])
                self.assertTrue(store.is_seen(job_run1))

                # Re-observing exact same URL & same published_date must NOT increment repost_count
                obs1_repeat = store.record_job_observation(
                    job_run1,
                    decision="recommended",
                    score=84,
                    track_winner="A",
                    seen_at="2026-11-12T10:00:00-03:00",
                )
                self.assertEqual(obs1_repeat["first_seen_at"], "2026-11-11T10:00:00-03:00")
                self.assertEqual(obs1_repeat["first_published_at"], "2026-11-10")
                self.assertEqual(obs1_repeat["seen_count"], 2)
                self.assertEqual(obs1_repeat["repost_count"], 1)
                self.assertFalse(obs1_repeat["is_repost"])

                # Run 2 (26 days later, new URL, same cross_board_key): ADD-04 Cenário 1!
                job_run2 = {
                    "title": "Analista de Suporte N2 — Operações de Cartões (100% Remoto)",
                    "company": "Fintech Alfa",
                    "url": "https://www.linkedin.com/jobs/view/4496777622",
                    "source": "linkedin",
                    "section": "remoto_br",
                    "work_model": "remote",
                    "city": "Brasil",
                    "published_date": "2026-12-06",
                    "description": "",  # shorter description must NOT clobber richer stored description
                    "liveness_status": "alive",
                }
                obs2 = store.record_job_observation(
                    job_run2,
                    decision="recommended",
                    score=86,
                    track_winner="A",
                    seen_at="2026-12-07T09:00:00-03:00",
                )
                self.assertEqual(obs2["job_key"], obs1["job_key"])
                self.assertEqual(obs2["first_seen_at"], "2026-11-11T10:00:00-03:00")
                self.assertEqual(obs2["last_seen_at"], "2026-12-07T09:00:00-03:00")
                self.assertEqual(obs2["first_published_at"], "2026-11-10")
                self.assertEqual(obs2["last_published_at"], "2026-12-06")
                self.assertEqual(obs2["repost_count"], 2)
                self.assertEqual(obs2["distinct_url_count"], 2)
                self.assertTrue(obs2["is_repost"])
                self.assertIn("ISO 8583", obs2["description"])

                reposts = store.list_reposts(min_seen_count=2)
                self.assertEqual(len(reposts), 1)
                self.assertEqual(reposts[0]["job_key"], obs1["job_key"])
                self.assertTrue(reposts[0]["is_repost"])

    def test_fts5_search_gate_audit_and_crm_applications_workflow(self):
        class _FakeViolation:
            def __init__(self, rule_id, reason, span):
                self.rule_id = rule_id
                self.reason = reason
                self.span = span

        class _FakeGateResult:
            def __init__(self, violations):
                self.passed = False
                self.violations = violations

        with tempfile.TemporaryDirectory() as tmp:
            with dedup_store.RadarStore(Path(tmp) / "radar.sqlite3") as store:
                job_ok = {
                    "title": "Especialista em Sustentação de Sistemas N2/N3",
                    "company": "Pagamentos Beta",
                    "url": "https://pagamentosbeta.gupy.io/jobs/70001",
                    "section": "remoto_br",
                    "published_date": "2026-12-05",
                    "description": "Investigação de incidentes críticos com SQL, Oracle, APIs REST e conciliação de cartões.",
                    "reasons": ["Trilha B", "Sustentação N2/N3"],
                    "score": 88,
                    "track_winner": "B",
                }
                saved = store.upsert_job(job_ok, seen_at="2026-12-06T12:00:00-03:00")
                # Upsert again to ensure FTS5 has NO duplicate entries
                store.upsert_job(job_ok, seen_at="2026-12-07T12:00:00-03:00")

                # Accent-insensitive FTS5 search
                hits_accent = store.search_fts("sustentacao conciliacao cartoes")
                self.assertEqual(len(hits_accent), 1)
                self.assertEqual(hits_accent[0]["job_key"], saved["job_key"])

                # Query with special FTS punctuation must not crash
                hits_punct = store.search_fts("N2/N3")
                self.assertEqual(len(hits_punct), 1)

                # Record gate rejection via design.md seam + record_job_observation seam
                job_blocked = {
                    "title": "Analista de Suporte N2",
                    "company": "Consultoria Gama",
                    "url": "https://consultoriagama.gupy.io/jobs/70002",
                    "published_date": "2026-12-06",
                    "description": "Oportunidade híbrida em São Paulo 3x por semana.",
                }
                keys_blocked = dedup_store.extract_dedup_keys(job_blocked)
                gate_res = _FakeGateResult(
                    [
                        _FakeViolation(
                            "hc_modalidade_inelegivel",
                            "Falso remoto exigindo modelo híbrido em São Paulo",
                            "Oportunidade híbrida em São Paulo 3x por semana",
                        )
                    ]
                )
                store.record_gate_rejection(
                    job_blocked,
                    keys_blocked,
                    gate_res,
                    rejected_at="2026-12-07T13:00:00-03:00",
                )
                rejections = store.list_gate_rejections(rule_id="hc_modalidade_inelegivel")
                self.assertEqual(len(rejections), 1)
                self.assertEqual(rejections[0]["span"], "Oportunidade híbrida em São Paulo 3x por semana")

                # CRM applications table (ready for T14)
                app = store.set_application_status(
                    saved["job_key"],
                    status="aplicada",
                    track_used="B",
                    note="Enviado via Gupy",
                )
                self.assertEqual(app["status"], "aplicada")
                self.assertEqual(app["track_used"], "B")

                applied = store.list_applications(status="aplicada")
                self.assertEqual(len(applied), 1)
                self.assertEqual(applied[0]["job_key"], saved["job_key"])
                self.assertEqual(applied[0]["note"], "Enviado via Gupy")

                # Invalid status or invalid track or unknown job_key rejected cleanly
                with self.assertRaises(ValueError):
                    store.set_application_status(saved["job_key"], status="invalido")
                with self.assertRaises(ValueError):
                    store.set_application_status(saved["job_key"], status="salva", track_used="Z")
                with self.assertRaises(sqlite3.IntegrityError):
                    store.set_application_status("job_key_inexistente", status="salva")

    def test_repost_triggers_on_three_distinct_urls_and_in_place_republish_and_disabled_store_ops(self):
        with dedup_store.RadarStore(":memory:") as store:
            # 3 distinct URLs within 10 days -> seen_count >= 3 + distinct_url_count >= 2 => is_repost=True
            for idx, url in enumerate(
                (
                    "https://br.indeed.com/viewjob?jk=1111aaaa2222bbbb",
                    "https://br.indeed.com/viewjob?jk=3333cccc4444dddd",
                    "https://br.indeed.com/viewjob?jk=5555eeee6666ffff",
                ),
                start=1,
            ):
                obs = store.record_job_observation(
                    {
                        "title": "Analista de Suporte N2",
                        "company": "Empresa Repost",
                        "url": url,
                        "published_date": f"2026-12-0{idx}",
                        "description": "Atendimento N2 com SQL e APIs",
                    },
                    seen_at=f"2026-12-0{idx}T10:00:00-03:00",
                )
            self.assertEqual(obs["first_published_at"], "2026-12-01")
            self.assertEqual(obs["last_published_at"], "2026-12-03")
            self.assertEqual(obs["distinct_url_count"], 3)
            self.assertEqual(obs["repost_count"], 3)
            self.assertTrue(obs["is_repost"])

            # Weird FTS queries must degrade safely without throwing sqlite3.OperationalError
            self.assertEqual(store.search_fts("***"), [])
            self.assertEqual(store.search_fts("OR"), [])

        # Disabled store supports full API surface safely for CI without touching disk
        with dedup_store.RadarStore(None) as disabled:
            obs_ci = disabled.record_job_observation(
                {"title": "Suporte N2", "company": "CI Corp", "url": "https://cicorp.gupy.io/jobs/1"},
                decision="recommended",
                score=80,
                track_winner="C",
            )
            self.assertEqual(obs_ci["job_key"], "ci corp|suporte n2")
            self.assertEqual(disabled.search_fts("suporte"), [])
            self.assertEqual(disabled.list_reposts(), [])
            self.assertEqual(disabled.list_applications(), [])
            self.assertEqual(disabled.list_gate_rejections(), [])
            deduped_ci = disabled.deduplicate_jobs(
                [
                    {"title": "Suporte N2", "company": "CI Corp", "url": "https://cicorp.gupy.io/jobs/1", "description": "a"},
                    {"title": "Suporte N2 (100% Remoto)", "company": "CI Corp", "url": "https://cicorp.gupy.io/jobs/1/", "description": "longer description"},
                ],
                check_store=True,
            )
            self.assertEqual(len(deduped_ci), 1)
            self.assertEqual(deduped_ci[0]["description"], "longer description")

    def test_search_fts_sanitizes_operators_by_default_and_query_methods_clamp_limits(self):
        with dedup_store.RadarStore(":memory:") as store:
            j1 = store.record_job_observation(
                {
                    "title": "Analista de Suporte Oracle",
                    "company": "Empresa Um",
                    "url": "https://um.gupy.io/jobs/1",
                    "description": "Sustentação N2 com banco Oracle e APIs REST.",
                },
                seen_at="2026-12-01T10:00:00-03:00",
            )
            j2 = store.record_job_observation(
                {
                    "title": "Analista de Suporte MySQL",
                    "company": "Empresa Dois",
                    "url": "https://dois.gupy.io/jobs/2",
                    "description": "Sustentação N2 com banco MySQL e APIs REST.",
                },
                seen_at="2026-12-02T10:00:00-03:00",
            )
            store.set_application_status(j1["job_key"], status="salva")
            store.set_application_status(j2["job_key"], status="salva")

            # Por padrão (raw_fts=False), operadores FTS5 (NOT, prefix *, column filter) são neutralizados
            self.assertEqual(store.search_fts("Suporte NOT Oracle"), [])
            self.assertEqual(store.search_fts("Orac*"), [])
            # Com raw_fts=True, operador explícito funciona
            raw_not = store.search_fts("Suporte NOT Oracle", raw_fts=True)
            self.assertEqual([row["job_key"] for row in raw_not], [j2["job_key"]])

            # limit=-1 (que no SQLite significaria ilimitado!) ou 0 é clampado para 1
            self.assertEqual(len(store.search_fts("Suporte", limit=-1)), 1)
            self.assertEqual(len(store.search_fts("Suporte", limit=0)), 1)
            self.assertEqual(len(store.list_applications(limit=-1)), 1)
            self.assertEqual(len(store.list_applications(limit=0)), 1)
            self.assertEqual(len(store.list_reposts(min_seen_count=1, limit=-1)), 1)

            store.record_gate_rejection(
                {"title": "Dev Java 1", "company": "A", "url": "https://a.gupy.io/jobs/91"},
                gate_result=[{"rule_id": "hc_dev_producao", "reason": "Dev", "span": "Java"}],
            )
            store.record_gate_rejection(
                {"title": "Dev Java 2", "company": "B", "url": "https://b.gupy.io/jobs/92"},
                gate_result=[{"rule_id": "hc_dev_producao", "reason": "Dev", "span": "Java"}],
            )
            self.assertEqual(len(store.list_gate_rejections(limit=-1)), 1)
            self.assertEqual(len(store.list_gate_rejections(limit=0)), 1)
            # Limite máximo superior (1000) aceito sem erro
            self.assertEqual(len(store.list_gate_rejections(limit=99999)), 2)

    def test_deterministic_repost_preserves_previous_hybrid_evaluation_and_respects_override_conditions(self):
        base_desc = (
            "Atuação 100% remota em suporte N2 de operações de cartões, SQL, Oracle, "
            "APIs REST, Webhooks, Splunk, Datadog, RCA e ITIL v3."
        )
        with dedup_store.RadarStore(":memory:") as store:
            initial = store.record_job_observation(
                {
                    "title": "Analista de Suporte N2 - Cartões",
                    "company": "HybridPersistCo",
                    "url": "https://hybridpersist.gupy.io/jobs/10001",
                    "published_date": "2026-12-01",
                    "description": base_desc,
                    "score_method": "radar_v3_hybrid",
                    "reasons": ["Trilha A (88%)", "Evidência híbrida comprovada"],
                },
                decision="recommended",
                score=88,
                track_winner="A",
                seen_at="2026-12-01T10:00:00-03:00",
            )
            self.assertEqual(initial["last_score"], 88)
            self.assertEqual(initial["score_method"], "radar_v3_hybrid")
            self.assertEqual(initial["track_winner"], "A")
            self.assertEqual(initial["decision"], "recommended")

            # 1. Repost/atualização determinística com descrição sem crescimento > 200 chars preserva tudo do híbrido
            det_repost = store.record_job_observation(
                {
                    "title": "Analista de Suporte N2 - Cartões (Remoto)",
                    "company": "HybridPersistCo",
                    "url": "https://hybridpersist.gupy.io/jobs/10002",
                    "published_date": "2026-12-04",
                    "description": base_desc + " Extra curto.",
                    "score_method": "radar_v3_deterministic",
                    "reasons": ["Razão determinística"],
                },
                decision="below_min_score",
                score=61,
                track_winner="B",
                seen_at="2026-12-04T10:00:00-03:00",
            )
            self.assertEqual(det_repost["job_key"], initial["job_key"])
            self.assertEqual(det_repost["last_score"], 88)
            self.assertEqual(det_repost["score_method"], "radar_v3_hybrid")
            self.assertEqual(det_repost["track_winner"], "A")
            self.assertEqual(det_repost["reasons"], "Trilha A (88%) | Evidência híbrida comprovada")
            self.assertEqual(det_repost["decision"], "recommended")

            # 2. decision == "gate_rejected" sobrescreve apenas decision mantendo score/método/trilha/reasons híbridos
            gate_update = store.record_job_observation(
                {
                    "title": "Analista de Suporte N2 - Cartões",
                    "company": "HybridPersistCo",
                    "url": "https://hybridpersist.gupy.io/jobs/10002",
                    "published_date": "2026-12-04",
                    "description": base_desc,
                    "score_method": "radar_v3_deterministic",
                    "reasons": ["Razão gate"],
                },
                decision="gate_rejected",
                score=50,
                track_winner="C",
                seen_at="2026-12-05T10:00:00-03:00",
            )
            self.assertEqual(gate_update["decision"], "gate_rejected")
            self.assertEqual(gate_update["last_score"], 88)
            self.assertEqual(gate_update["score_method"], "radar_v3_hybrid")
            self.assertEqual(gate_update["track_winner"], "A")
            self.assertEqual(gate_update["reasons"], "Trilha A (88%) | Evidência híbrida comprovada")

            # 3. Novo payload radar_v3_hybrid atualiza avaliação
            hybrid_update = store.record_job_observation(
                {
                    "title": "Analista de Suporte N2 - Cartões",
                    "company": "HybridPersistCo",
                    "url": "https://hybridpersist.gupy.io/jobs/10003",
                    "published_date": "2026-12-06",
                    "description": base_desc,
                    "score_method": "radar_v3_hybrid",
                    "reasons": ["Nova análise híbrida Trilha C"],
                },
                decision="recommended",
                score=91,
                track_winner="C",
                seen_at="2026-12-06T10:00:00-03:00",
            )
            self.assertEqual(hybrid_update["last_score"], 91)
            self.assertEqual(hybrid_update["score_method"], "radar_v3_hybrid")
            self.assertEqual(hybrid_update["track_winner"], "C")
            self.assertEqual(hybrid_update["reasons"], "Nova análise híbrida Trilha C")
            self.assertEqual(hybrid_update["decision"], "recommended")

            # 4. Descrição que cresceu > 200 chars permite atualização determinística
            grown_desc = base_desc + (" Detalhamento adicional de requisitos técnicos." * 6)
            self.assertGreater(len(grown_desc), len(base_desc) + 200)
            grown_update = store.record_job_observation(
                {
                    "title": "Analista de Suporte N2 - Cartões",
                    "company": "HybridPersistCo",
                    "url": "https://hybridpersist.gupy.io/jobs/10004",
                    "published_date": "2026-12-07",
                    "description": grown_desc,
                    "score_method": "radar_v3_deterministic",
                    "reasons": ["Reavaliada após crescimento de descrição"],
                },
                decision="below_min_score",
                score=65,
                track_winner="B",
                seen_at="2026-12-07T10:00:00-03:00",
            )
            self.assertEqual(grown_update["last_score"], 65)
            self.assertEqual(grown_update["score_method"], "radar_v3_deterministic")
            self.assertEqual(grown_update["track_winner"], "B")
            self.assertEqual(grown_update["reasons"], "Reavaliada após crescimento de descrição")
            self.assertEqual(grown_update["decision"], "below_min_score")

    def test_backfill_eligible_keys_candidates_dedup_and_observation_preserve_counters(self):
        long_desc = (
            "Atuação 100% remota em suporte N2 de operações de cartões, SQL, Oracle, "
            "APIs REST, Webhooks, Splunk, Datadog, RCA, ITIL e meios de pagamento."
        )
        self.assertGreaterEqual(len(long_desc), 120)

        with dedup_store.RadarStore(":memory:") as store:
            # 1. below_min_score com descrição vazia -> elegível ao backfill
            below_empty = {
                "title": "Analista de Suporte N2 - Cartões",
                "company": "BackfillCo",
                "url": "https://backfillco.gupy.io/jobs/101",
                "source": "gupy",
                "section": "remoto_br",
                "work_model": "remote",
                "city": "Brasil",
                "published_date": "2026-12-05T10:00:00-03:00",
                "description": "",
                "score_method": "radar_v3_deterministic",
                "reasons": ["Descrição curta"],
            }
            saved_empty = store.record_job_observation(
                below_empty,
                decision="below_min_score",
                score=42,
                track_winner="A",
                seen_at="2026-12-05T12:00:00-03:00",
            )

            # 2. below_min_score antiga fora do cutoff -> não deve aparecer com cutoff recente
            below_old = {
                "title": "Analista de Suporte N2 - Legado",
                "company": "OldBackfillCo",
                "url": "https://oldbackfill.gupy.io/jobs/102",
                "source": "gupy",
                "section": "remoto_br",
                "work_model": "remote",
                "city": "Brasil",
                "published_date": "2026-11-20T10:00:00-03:00",
                "description": "curta",
                "score_method": "radar_v3_deterministic",
            }
            store.record_job_observation(
                below_old,
                decision="below_min_score",
                score=35,
                track_winner="A",
                seen_at="2026-11-20T12:00:00-03:00",
            )

            # 3. recommended (mesmo com desc vazia) e below_min_score com desc >= 120 -> NÃO elegíveis
            rec_job = {
                "title": "Analista de Suporte N2",
                "company": "AlreadyRecCo",
                "url": "https://alreadyrec.gupy.io/jobs/103",
                "published_date": "2026-12-05T10:00:00-03:00",
                "description": "",
            }
            store.record_job_observation(
                rec_job,
                decision="recommended",
                score=82,
                track_winner="A",
                seen_at="2026-12-05T12:00:00-03:00",
            )
            below_full = {
                "title": "Analista de Suporte N2",
                "company": "AlreadyFullDescCo",
                "url": "https://alreadyfull.gupy.io/jobs/104",
                "published_date": "2026-12-05T10:00:00-03:00",
                "description": long_desc,
            }
            store.record_job_observation(
                below_full,
                decision="below_min_score",
                score=55,
                track_winner="B",
                seen_at="2026-12-05T12:00:00-03:00",
            )

            # find_backfill_eligible_keys
            all_pkeys = (
                list(dedup_store.extract_dedup_keys(below_empty).as_prefixed_keys())
                + list(dedup_store.extract_dedup_keys(rec_job).as_prefixed_keys())
                + list(dedup_store.extract_dedup_keys(below_full).as_prefixed_keys())
            )
            eligible_keys = store.find_backfill_eligible_keys(all_pkeys, min_description_chars=120)
            self.assertEqual(
                eligible_keys,
                set(dedup_store.extract_dedup_keys(below_empty).as_prefixed_keys()),
            )

            # list_backfill_candidates com cutoff
            cands = store.list_backfill_candidates(
                min_description_chars=120,
                cutoff_iso="2026-12-01T00:00:00-03:00",
            )
            self.assertEqual(len(cands), 1)
            self.assertEqual(cands[0]["job_key"], saved_empty["job_key"])
            self.assertEqual(cands[0]["url"], "https://backfillco.gupy.io/jobs/101")
            self.assertTrue(cands[0]["_backfill_candidate"])
            self.assertEqual(cands[0]["published_at"], "2026-12-05T10:00:00-03:00")

            # deduplicate_jobs com backfill_out envia below_empty para backfill_out sem inflar repost
            backfill_out: list[dict] = []
            batch = [
                dict(below_empty),
                {
                    "title": "Analista de Suporte N2",
                    "company": "AlreadyRecCo",
                    "url": "https://alreadyrec.gupy.io/jobs/999",
                    "published_date": "2026-12-06T10:00:00-03:00",
                    "description": "",
                },
            ]
            deduped = dedup_store.deduplicate_jobs(
                batch,
                store=store,
                check_store=True,
                track_reposts=True,
                backfill_out=backfill_out,
                backfill_min_desc_chars=120,
            )
            self.assertEqual(deduped, [])
            self.assertEqual(len(backfill_out), 1)
            self.assertTrue(backfill_out[0]["_backfill_candidate"])
            self.assertEqual(backfill_out[0]["company"], "BackfillCo")
            self.assertEqual(store.get_job(saved_empty["job_key"])["seen_count"], 1)
            self.assertEqual(store.get_job(saved_empty["job_key"])["repost_count"], 1)

            # record_job_observation com descrição >= 120 / is_backfill=True preserva seen_count/repost_count/is_repost
            promoted_job = dict(backfill_out[0])
            promoted_job["description"] = long_desc
            promoted_job["score_method"] = "radar_v3_hybrid"
            promoted_job["reasons"] = ["Promovida após backfill"]
            promoted_job["liveness_status"] = "alive"
            updated = store.record_job_observation(
                promoted_job,
                decision="recommended",
                score=85,
                track_winner="A",
                seen_at="2026-12-06T10:00:00-03:00",
                is_backfill=True,
            )
            self.assertEqual(updated["seen_count"], 1)
            self.assertEqual(updated["repost_count"], 1)
            self.assertFalse(updated["is_repost"])
            self.assertEqual(updated["decision"], "recommended")
            self.assertEqual(updated["last_score"], 85)
            self.assertEqual(updated["score_method"], "radar_v3_hybrid")
            self.assertEqual(updated["track_winner"], "A")
            self.assertEqual(updated["liveness_status"], "alive")
            self.assertEqual(updated["description"], long_desc)

    def test_reentry_rules_version_upgrade_fallback_terminal_and_mixed_cluster(self):
        import sqlite3

        long_desc = (
            "Atuacao 100% remota em sustentacao de aplicacoes criticas, SQL Oracle, "
            "APIs REST, Webhooks, Splunk, Datadog, RCA, ITIL v3 e incidentes em producao."
        )
        self.assertGreaterEqual(len(long_desc), 120)

        with tempfile.TemporaryDirectory() as tmpdir:
            legacy_db = Path(tmpdir) / "legacy.sqlite3"
            # Simula banco legado sem coluna scoring_version
            raw_conn = sqlite3.connect(str(legacy_db))
            raw_conn.executescript(
                dedup_store._SCHEMA_SQL.replace(
                    ",\n    scoring_version TEXT NOT NULL DEFAULT 'legacy_pre_20261223'\n",
                    "\n",
                )
            )
            raw_conn.execute(
                """
                INSERT INTO job_history (
                    job_key, url_norm, raw_url, title, company, source, section,
                    work_model, city, description, reasons, decision,
                    first_published_at, last_published_at, first_seen_at, last_seen_at,
                    seen_count, repost_count, distinct_url_count, seen_urls_json,
                    is_repost, last_score, score_method, track_winner, liveness_status
                ) VALUES (
                    'legacy:1', 'https://legacy.gupy.io/jobs/1', 'https://legacy.gupy.io/jobs/1',
                    'Incident Manager', 'LegacyCapCo', 'gupy', 'remoto_br',
                    'remote', 'Brasil', ?, '', 'below_min_score',
                    '2026-12-20T10:00:00-03:00', '2026-12-20T10:00:00-03:00',
                    '2026-12-20T12:00:00-03:00', '2026-12-20T12:00:00-03:00',
                    1, 1, 1, '["https://legacy.gupy.io/jobs/1"]',
                    0, 45, 'radar_v3_deterministic', 'A', 'cached'
                )
                """,
                (long_desc,),
            )
            raw_conn.execute(
                """
                INSERT INTO seen_urls (
                    key_type, key_value, prefixed_key, job_key, origin, raw_url, first_seen_at
                ) VALUES (
                    'url_norm', 'https://legacy.gupy.io/jobs/1',
                    'url_norm:https://legacy.gupy.io/jobs/1',
                    'legacy:1', 'pipeline_run', 'https://legacy.gupy.io/jobs/1',
                    '2026-12-20T12:00:00-03:00'
                )
                """
            )
            raw_conn.commit()
            raw_conn.close()

            with dedup_store.RadarStore(legacy_db) as store:
                cols = {
                    row[1] for row in store.conn.execute("PRAGMA table_info(job_history)").fetchall()
                }
                self.assertIn("scoring_version", cols)
                migrated_legacy = store.get_job("legacy:1")
                self.assertEqual(migrated_legacy["scoring_version"], dedup_store.LEGACY_SCORING_VERSION)

                # Fallback Gemini com >=120 chars sob versao atual -> DEVE reentrar
                fallback_job = {
                    "title": "Analista de Suporte N2",
                    "company": "FallbackCo",
                    "url": "https://fallback.gupy.io/jobs/2",
                    "published_date": "2026-12-21T10:00:00-03:00",
                    "description": long_desc,
                    "score_method": "radar_v3_deterministic",
                }
                saved_fb = store.record_job_observation(
                    fallback_job,
                    decision="semantic_api_fallback",
                    score=64,
                    track_winner="A",
                    seen_at="2026-12-21T12:00:00-03:00",
                )

                # Gate rejected sob versao atual com >=120 chars -> NAO reentra
                gate_current = {
                    "title": "Estagio Suporte",
                    "company": "GateCurrCo",
                    "url": "https://gatecurr.gupy.io/jobs/3",
                    "published_date": "2026-12-21T10:00:00-03:00",
                    "description": long_desc,
                }
                store.record_job_observation(
                    gate_current,
                    decision="gate_rejected",
                    score=0,
                    track_winner="A",
                    seen_at="2026-12-21T12:00:00-03:00",
                )

                # 404 morto mesmo legado -> NUNCA reentra
                dead_job = {
                    "title": "Incident Manager",
                    "company": "Dead404Co",
                    "url": "https://dead404.gupy.io/jobs/4",
                    "published_date": "2026-12-21T10:00:00-03:00",
                    "description": "",
                    "liveness_status": "dead_http_404",
                }
                store.record_job_observation(
                    dead_job,
                    decision="below_min_score",
                    score=0,
                    track_winner="A",
                    seen_at="2026-12-21T12:00:00-03:00",
                )
                store.conn.execute(
                    "UPDATE job_history SET scoring_version = ? WHERE company = 'Dead404Co'",
                    (dedup_store.LEGACY_SCORING_VERSION,),
                )
                store.conn.commit()

                # Recommended e presented_* mesmo legados -> NUNCA reentram
                rec_job = {
                    "title": "Analista de Suporte N2",
                    "company": "RecLegacyCo",
                    "url": "https://reclegacy.gupy.io/jobs/5",
                    "published_date": "2026-12-21T10:00:00-03:00",
                    "description": "",
                }
                store.record_job_observation(
                    rec_job,
                    decision="recommended",
                    score=88,
                    track_winner="A",
                    seen_at="2026-12-21T12:00:00-03:00",
                )
                presented_job = {
                    "title": "Analista de Suporte N2",
                    "company": "PresentedLegacyCo",
                    "url": "https://presented.gupy.io/jobs/6",
                    "published_date": "2026-12-21T10:00:00-03:00",
                    "description": "",
                }
                store.record_job_observation(
                    presented_job,
                    decision="presented_radar_tatico_7d",
                    score=82,
                    track_winner="A",
                    seen_at="2026-12-21T12:00:00-03:00",
                )
                store.conn.execute(
                    "UPDATE job_history SET scoring_version = ? WHERE company IN ('RecLegacyCo', 'PresentedLegacyCo')",
                    (dedup_store.LEGACY_SCORING_VERSION,),
                )
                store.conn.commit()

                # Cluster backfill multi-membro: membro B com nova URL + cross_board_key de legacy:1
                # nao deve incrementar repost/seen_count em LegacyCapCo
                secondary_member = {
                    "title": "Incident Manager",
                    "company": "LegacyCapCo",
                    "url": "https://himalayas.app/companies/legacycapco/jobs/incident-manager",
                    "published_date": "2026-12-22T10:00:00-03:00",
                    "description": "",
                }
                primary_member = {
                    "title": "Incident Manager",
                    "company": "LegacyCapCo",
                    "url": "https://legacy.gupy.io/jobs/1",
                    "published_date": "2026-12-20T10:00:00-03:00",
                    "description": long_desc,
                }
                backfill_out: list[dict] = []
                deduped = dedup_store.deduplicate_jobs(
                    [primary_member, secondary_member, fallback_job, gate_current, dead_job, rec_job, presented_job],
                    store=store,
                    check_store=True,
                    track_reposts=True,
                    backfill_out=backfill_out,
                    backfill_min_desc_chars=120,
                )
                self.assertEqual(deduped, [])
                self.assertEqual({j["company"] for j in backfill_out}, {"LegacyCapCo", "FallbackCo"})
                # Nenhum incremento de repost para nenhum membro do cluster de LegacyCapCo
                self.assertEqual(store.get_job("legacy:1")["seen_count"], 1)
                self.assertEqual(store.get_job("legacy:1")["repost_count"], 1)

                cands = store.list_backfill_candidates(min_description_chars=120)
                self.assertEqual({c["company"] for c in cands}, {"LegacyCapCo", "FallbackCo"})
                reasons_by_cmp = {c["company"]: c["_reentry_reason"] for c in cands}
                self.assertEqual(reasons_by_cmp["LegacyCapCo"], "rule_upgrade")
                self.assertEqual(reasons_by_cmp["FallbackCo"], "semantic_api_fallback")

                # Apos reprocessamento sob versao atual, deixa de reentrar (idempotente)
                updated_fb = store.record_job_observation(
                    fallback_job,
                    decision="below_min_score",
                    score=65,
                    track_winner="A",
                    seen_at="2026-12-22T12:00:00-03:00",
                    is_backfill=True,
                )
                self.assertEqual(updated_fb["scoring_version"], dedup_store.CURRENT_SCORING_VERSION)
                self.assertEqual(updated_fb["seen_count"], 1)
                self.assertEqual(
                    store.find_backfill_eligible_keys(
                        dedup_store.extract_dedup_keys(fallback_job).as_prefixed_keys()
                    ),
                    set(),
                )
                self.assertEqual(
                    saved_fb["job_key"],
                    updated_fb["job_key"],
                )

    def test_applications_terminal_statuses_awaiting_ai_limits_and_codex_cluster_guard(self):
        long_desc = (
            "Atuacao 100% remota em sustentacao de aplicacoes criticas, SQL Oracle, "
            "APIs REST, Webhooks, Splunk, Datadog, RCA, ITIL v3 e incidentes em producao."
        )
        ref_now = "2026-12-07T14:00:00-03:00"

        with dedup_store.RadarStore(":memory:") as store:
            # Item 3: aplicadas, entrevistas e descartadas NUNCA voltam; 'salva' segue regra normal
            def _seed(company: str, url: str, decision: str = "below_min_score", app_status: str | None = None, desc: str = "", pub: str = "2026-12-05T10:00:00-03:00", seen: str = "2026-12-05T12:00:00-03:00"):
                job = {
                    "title": "Analista de Suporte N2",
                    "company": company,
                    "url": url,
                    "published_date": pub,
                    "description": desc,
                }
                saved = store.record_job_observation(
                    job,
                    decision=decision,
                    score=62 if decision == "awaiting_ai" else 42,
                    track_winner="A",
                    seen_at=seen,
                )
                if app_status:
                    store.set_application_status(saved["job_key"], app_status, updated_at=seen)
                return job, saved

            j_app, _ = _seed("AppliedCo", "https://applied.gupy.io/jobs/1", decision="awaiting_ai", app_status="aplicada", desc=long_desc)
            j_ent, _ = _seed("InterviewCo", "https://interview.gupy.io/jobs/2", decision="semantic_api_fallback", app_status="entrevista", desc=long_desc)
            j_disc, _ = _seed("DiscardedCo", "https://discarded.gupy.io/jobs/3", decision="below_min_score", app_status="descartada", desc="")
            j_saved, saved_salva = _seed("SavedCo", "https://saved.gupy.io/jobs/4", decision="awaiting_ai", app_status="salva", desc=long_desc)

            # Cap de idade (> 14 dias) e tentativas (>= 3) para awaiting_ai
            j_old_wait, _ = _seed(
                "OldWaitCo",
                "https://oldwait.gupy.io/jobs/5",
                decision="awaiting_ai",
                desc=long_desc,
                pub="2026-11-15T10:00:00-03:00",
                seen="2026-12-05T12:00:00-03:00",
            )
            j_max_att, saved_max_att = _seed("MaxAttCo", "https://maxatt.gupy.io/jobs/6", decision="awaiting_ai", desc=long_desc)
            store.conn.execute(
                "UPDATE job_history SET reentry_attempts = ? WHERE job_key = ?",
                (dedup_store.MAX_AWAITING_AI_ATTEMPTS, saved_max_att["job_key"]),
            )
            store.conn.commit()

            all_pkeys = []
            for item in (j_app, j_ent, j_disc, j_saved, j_old_wait, j_max_att):
                all_pkeys.extend(dedup_store.extract_dedup_keys(item).as_prefixed_keys())

            eligible = store.find_backfill_eligible_keys(all_pkeys, min_description_chars=120, reference_now=ref_now)
            self.assertEqual(
                eligible,
                set(dedup_store.extract_dedup_keys(j_saved).as_prefixed_keys()),
            )
            cands = store.list_backfill_candidates(min_description_chars=120, reference_now=ref_now)
            self.assertEqual([c["company"] for c in cands], ["SavedCo"])
            self.assertEqual(cands[0]["_reentry_reason"], "awaiting_ai")

            # Codex #2161: cluster com outra URL ja recomendada nao pode reentrar via alias below_min_score
            alias_below = {
                "title": "Incident Manager",
                "company": "CrossBoardCo",
                "url": "https://himalayas.app/companies/crossboardco/jobs/incident-manager",
                "published_date": "2026-12-05T10:00:00-03:00",
                "description": "",
            }
            store.record_job_observation(
                alias_below,
                decision="below_min_score",
                score=40,
                track_winner="A",
                seen_at="2026-12-05T12:00:00-03:00",
            )
            canonical_rec = {
                "title": "Incident Manager",
                "company": "CrossBoardCo",
                "url": "https://crossboardco.gupy.io/jobs/777",
                "published_date": "2026-12-06T10:00:00-03:00",
                "description": long_desc,
            }
            store.record_job_observation(
                canonical_rec,
                decision="recommended",
                score=86,
                track_winner="A",
                seen_at="2026-12-06T12:00:00-03:00",
            )
            # Mesmo que um lote traga [alias_below, canonical_rec] compartilhando cross_board_key,
            # find_terminal_keys bloqueia o backfill do cluster inteiro
            backfill_cluster: list[dict] = []
            deduped = dedup_store.deduplicate_jobs(
                [alias_below, canonical_rec, j_app, j_disc, j_ent],
                store=store,
                check_store=True,
                track_reposts=True,
                backfill_out=backfill_cluster,
                reference_now=ref_now,
            )
            self.assertEqual(deduped, [])
            self.assertEqual(backfill_cluster, [])

            # reentry_attempts so sobe com avaliacao real da IA (0 -> 0 -> 1 -> 2 -> 3); last_seen_at preservado em backfill
            real_wait = {
                "title": "Analista de Suporte N2",
                "company": "RealWaitCo",
                "url": "https://realwait.gupy.io/jobs/888",
                "published_date": "2026-12-06T10:00:00-03:00",
                "description": long_desc,
            }
            rw0 = store.record_job_observation(
                real_wait,
                decision="awaiting_ai",
                score=62,
                track_winner="A",
                seen_at="2026-12-06T12:00:00-03:00",
            )
            self.assertEqual(rw0["reentry_attempts"], 0)
            for round_idx, (ai_evaluated, expected_attempts) in enumerate(
                ((False, 0), (False, 0), (True, 1), (True, 2), (True, 3)), 1
            ):
                self.assertTrue(
                    bool(
                        store.find_backfill_eligible_keys(
                            dedup_store.extract_dedup_keys(real_wait).as_prefixed_keys(),
                            reference_now=ref_now,
                        )
                    )
                )
                rw_next = store.record_job_observation(
                    real_wait,
                    decision="awaiting_ai",
                    score=62,
                    track_winner="A",
                    seen_at=f"2026-12-07T1{round_idx}:00:00-03:00",
                    is_backfill=True,
                    ai_evaluated=ai_evaluated,
                )
                self.assertEqual(rw_next["reentry_attempts"], expected_attempts)
                self.assertEqual(rw_next["last_seen_at"], "2026-12-06T12:00:00-03:00")
            self.assertEqual(
                store.find_backfill_eligible_keys(
                    dedup_store.extract_dedup_keys(real_wait).as_prefixed_keys(),
                    reference_now=ref_now,
                ),
                set(),
            )


    def test_exhausted_awaiting_ai_cannot_borrow_eligibility_from_same_company_title(self):
        ref_now = "2026-12-07T14:00:00-03:00"
        desc = "Atuacao remota em sustentacao de aplicacoes, SQL Oracle, APIs REST, Splunk, ITIL e incidentes. " * 2

        def _job(job_id: int, title: str, pub: str) -> dict:
            return {
                "title": title,
                "company": "MesmaCo",
                "url": f"https://mesmaco.gupy.io/jobs/{job_id}",
                "published_date": pub,
                "description": desc,
            }

        recent, old = "2026-12-05T10:00:00-03:00", "2026-11-15T10:00:00-03:00"
        for label, pub, attempts in (
            ("tentativas", recent, dedup_store.MAX_AWAITING_AI_ATTEMPTS),
            ("idade", old, 0),
        ):
            with self.subTest(limite=label), dedup_store.RadarStore(":memory:") as store:
                eligible = _job(123, "Analista Funcional", recent)
                blocked = _job(456, "Analista de Processos", pub)
                for job in (eligible, blocked):
                    saved = store.record_job_observation(
                        job, decision="awaiting_ai", score=62, track_winner="A", seen_at="2026-12-05T12:00:00-03:00"
                    )
                store.conn.execute(
                    "UPDATE job_history SET reentry_attempts = ? WHERE job_key = ?", (attempts, saved["job_key"])
                )
                store.conn.commit()

                def _dedup(batch: list[dict]) -> list[str]:
                    backfill: list[dict] = []
                    fresh = dedup_store.deduplicate_jobs(
                        batch, store=store, backfill_out=backfill, reference_now=ref_now
                    )
                    self.assertEqual(fresh, [])
                    return [job["url"] for job in backfill]

                borrowed = {**blocked, "title": eligible["title"]}
                # Mesmo lote: so a elegivel volta, ainda que a esgotada tenha descricao melhor
                self.assertEqual(_dedup([{**borrowed, "description": desc * 2}, eligible]), [eligible["url"]])
                # Sozinha com titulo emprestado: continua bloqueada
                self.assertEqual(_dedup([borrowed]), [])
                # O historico da elegivel nao foi sobrescrito pela esgotada
                self.assertEqual(
                    [c["url"] for c in store.list_backfill_candidates(reference_now=ref_now)], [eligible["url"]]
                )
                # Esgotada com URL nova e o proprio titulo tambem nao volta
                self.assertEqual(_dedup([{**blocked, "url": "https://mesmaco.gupy.io/jobs/789"}]), [])
                # Republicacao legitima da elegivel em outra URL continua valendo
                self.assertEqual(
                    _dedup([{**eligible, "url": "https://mesmaco.gupy.io/jobs/999"}]),
                    ["https://mesmaco.gupy.io/jobs/999"],
                )

    def test_indeed_401_liveness_unverified_reentry_skips_already_hybrid_evaluated_on_current_version(self):
        ref_now = "2026-12-29T12:00:00-03:00"
        desc = (
            "Atuacao 100% remota em sustentacao de sistemas criticos, suporte tecnico N2/N3, "
            "SQL/Oracle, APIs REST, gestao de incidentes e ITIL. "
        ) * 20

        with dedup_store.RadarStore(":memory:") as store:
            det_job = {
                "title": "Pessoa Gerente de Operacoes | Suporte e Projetos",
                "company": "Way2TestCo",
                "url": "https://br.indeed.com/viewjob?jk=aaaa111122223333",
                "source": "jobspy_indeed",
                "published_date": "2026-12-28T12:00:00-03:00",
                "description": desc,
                "score_method": "radar_v3_deterministic",
                "liveness_status": "unknown",
            }
            hybrid_current = {
                "title": "Analista de Suporte N2 - Cartoes",
                "company": "HybridIndeedCo",
                "url": "https://br.indeed.com/viewjob?jk=bbbb111122223333",
                "source": "jobspy_indeed",
                "published_date": "2026-12-28T12:00:00-03:00",
                "description": desc,
                "score_method": "radar_v3_hybrid",
                "liveness_status": "unknown",
            }
            hybrid_old_ver = {
                "title": "Analista de Sustentacao Pleno",
                "company": "OldVerIndeedCo",
                "url": "https://br.indeed.com/viewjob?jk=cccc111122223333",
                "source": "jobspy_indeed",
                "published_date": "2026-12-28T12:00:00-03:00",
                "description": desc,
                "score_method": "radar_v3_hybrid",
                "liveness_status": "unknown",
            }

            store.record_job_observation(
                det_job,
                decision="liveness_unverified",
                score=80,
                track_winner="C",
                seen_at="2026-12-28T21:57:00-03:00",
            )
            store.record_job_observation(
                hybrid_current,
                decision="liveness_unverified",
                score=78,
                track_winner="A",
                seen_at="2026-12-28T21:57:00-03:00",
                ai_evaluated=True,
            )
            saved_old = store.record_job_observation(
                hybrid_old_ver,
                decision="liveness_unverified",
                score=76,
                track_winner="B",
                seen_at="2026-12-28T21:57:00-03:00",
                ai_evaluated=True,
            )
            store.conn.execute(
                "UPDATE job_history SET scoring_version = 'old-scoring-version' WHERE job_key = ?",
                (saved_old["job_key"],),
            )
            store.conn.commit()

            det_keys = dedup_store.extract_dedup_keys(det_job).as_prefixed_keys()
            hyb_keys = dedup_store.extract_dedup_keys(hybrid_current).as_prefixed_keys()
            old_keys = dedup_store.extract_dedup_keys(hybrid_old_ver).as_prefixed_keys()

            eligible_keys = store.find_backfill_eligible_keys(
                [*det_keys, *hyb_keys, *old_keys],
                reference_now=ref_now,
            )
            self.assertTrue(eligible_keys & set(det_keys))
            self.assertFalse(eligible_keys & set(hyb_keys))
            self.assertTrue(eligible_keys & set(old_keys))

            cand_urls = {c["url"] for c in store.list_backfill_candidates(reference_now=ref_now)}
            self.assertEqual(cand_urls, {det_job["url"], hybrid_old_ver["url"]})

            # Caso cv_fact_verification_failed: IA respondeu (ai_evaluated=True), mas score_method ficou deterministico
            sanitized_job = {
                "title": "Analista de Suporte N2 - Operacoes",
                "company": "SanitizedIndeedCo",
                "url": "https://br.indeed.com/viewjob?jk=dddd111122223333",
                "source": "jobspy_indeed",
                "published_date": "2026-12-28T12:00:00-03:00",
                "description": desc,
                "score_method": "radar_v3_deterministic",
                "liveness_status": "unknown",
            }
            store.record_job_observation(
                sanitized_job,
                decision="liveness_unverified",
                score=77,
                track_winner="A",
                seen_at="2026-12-28T21:57:00-03:00",
                ai_evaluated=True,
            )
            san_keys = dedup_store.extract_dedup_keys(sanitized_job).as_prefixed_keys()
            self.assertFalse(store.find_backfill_eligible_keys(san_keys, reference_now=ref_now) & set(san_keys))
            self.assertNotIn(sanitized_job["url"], {c["url"] for c in store.list_backfill_candidates(reference_now=ref_now)})


if __name__ == "__main__":
    unittest.main()
