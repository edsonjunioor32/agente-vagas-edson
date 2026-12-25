import contextlib
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"
TESTS_DIR = ROOT / "tests"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

import dedup_store
import description_cache
import enrichment
import pipeline_v2
import profile_loader
import scoring_v3
import semantic_evaluator
import test_repo_privacy

BR_TZ = timezone(timedelta(hours=-3))
REF_NOW = datetime(2026, 12, 7, 14, 0, 0, tzinfo=BR_TZ)
EXAMPLE_PROFILE_PATH = ROOT / "config" / "perfil.example.json"

STRONG_REMOTE_DESC = (
    "Atuacao 100% remota no Brasil como Analista de Suporte N2 em Operacoes de Cartoes "
    "e Meios de Pagamento (BaaS). Investigacao de incidentes em autorizacao, captura, "
    "clearing, conciliacao Visa/Mastercard/Elo, SQL e Oracle, APIs REST e Webhooks, "
    "Splunk, Datadog, RCA, GMUD, ITIL v3 e Jira. "
    + ("Processo estruturado com documentacao tecnica e rituais operacionais padrao. " * 22)
)


def _sample_snapshot() -> list[dict]:
    return [
        {
            "id": "job-1",
            "title": "Analista de Suporte N2 - Operacoes de Cartoes",
            "company": "FintechWorkers",
            "url": "https://fintechworkers.gupy.io/jobs/10001",
            "source": "gupy",
            "work_model": "remote",
            "city": "Brasil",
            "country": "BR",
            "market": "BR",
            "published_date": "2026-12-06T10:00:00-03:00",
            "description": STRONG_REMOTE_DESC,
            "skills": ["SQL", "Oracle", "APIs REST", "Splunk", "ITIL"],
        }
    ]


class TestPipelineV2SemanticWorkersAndTelemetry(unittest.TestCase):
    def test_cli_arg_parser_supports_semantic_workers(self):
        parser = pipeline_v2.build_arg_parser()
        default_args = parser.parse_args([])
        self.assertIsNone(default_args.semantic_workers)

        custom_args = parser.parse_args(["--semantic-workers", "3"])
        self.assertEqual(custom_args.semantic_workers, 3)

    def test_semantic_workers_defaults_env_range_and_forwards_when_supported(self):
        profile = profile_loader.load_profile(EXAMPLE_PROFILE_PATH)
        seen_workers: list[int | None] = []

        def fake_eval_with_workers(
            finalists,
            prof,
            limit=20,
            model=None,
            enabled=True,
            client=None,
            *,
            workers=4,
        ):
            seen_workers.append(workers)
            return finalists

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            with mock.patch.object(
                semantic_evaluator,
                "evaluate_finalists_gemini",
                new=fake_eval_with_workers,
            ):
                # 1. Default sem env e sem argumento -> 4
                with mock.patch.dict(os.environ, {}, clear=False):
                    os.environ.pop("SEMANTIC_WORKERS", None)
                    pipeline_v2.run_pipeline_v3(
                        snapshot=_sample_snapshot(),
                        profile=profile,
                        output_dir=tmp / "out_default",
                        now=REF_NOW,
                        enable_enrichment=False,
                        enable_semantic=False,
                    )

                # 2. Via env SEMANTIC_WORKERS=2
                with mock.patch.dict(os.environ, {"SEMANTIC_WORKERS": "2"}, clear=False):
                    pipeline_v2.run_pipeline_v3(
                        snapshot=_sample_snapshot(),
                        profile=profile,
                        output_dir=tmp / "out_env",
                        now=REF_NOW,
                        enable_enrichment=False,
                        enable_semantic=False,
                    )

                # 3. Override explicito prevalece sobre env
                with mock.patch.dict(os.environ, {"SEMANTIC_WORKERS": "2"}, clear=False):
                    pipeline_v2.run_pipeline_v3(
                        snapshot=_sample_snapshot(),
                        profile=profile,
                        output_dir=tmp / "out_explicit",
                        now=REF_NOW,
                        enable_enrichment=False,
                        enable_semantic=False,
                        semantic_workers=6,
                    )

                # 4. Fora do intervalo 1..6 deve levantar ValueError
                for invalid in (0, 7):
                    with self.assertRaises(ValueError):
                        pipeline_v2.run_pipeline_v3(
                            snapshot=_sample_snapshot(),
                            profile=profile,
                            output_dir=tmp / f"out_bad_{invalid}",
                            now=REF_NOW,
                            enable_enrichment=False,
                            enable_semantic=False,
                            semantic_workers=invalid,
                        )

        self.assertEqual(seen_workers, [4, 2, 6])

    def test_semantic_workers_is_omitted_gracefully_for_legacy_evaluator_signature(self):
        profile = profile_loader.load_profile(EXAMPLE_PROFILE_PATH)
        called = {"count": 0}

        def legacy_eval(finalists, prof, limit=20, model=None, enabled=True, client=None):
            called["count"] += 1
            return finalists

        with tempfile.TemporaryDirectory() as tmpdir:
            with mock.patch.object(
                semantic_evaluator,
                "evaluate_finalists_gemini",
                new=legacy_eval,
            ):
                payload = pipeline_v2.run_pipeline_v3(
                    snapshot=_sample_snapshot(),
                    profile=profile,
                    output_dir=Path(tmpdir) / "out_legacy",
                    now=REF_NOW,
                    enable_enrichment=False,
                    enable_semantic=False,
                    semantic_workers=3,
                )

        self.assertEqual(called["count"], 1)
        self.assertEqual(payload["count"], 1)

    def test_elapsed_seconds_recorded_in_payload_markdown_and_stdout_and_main_forwards_workers(self):
        profile = profile_loader.load_profile(EXAMPLE_PROFILE_PATH)
        stdout_buf = io.StringIO()

        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir) / "out_elapsed"
            with contextlib.redirect_stdout(stdout_buf):
                payload = pipeline_v2.run_pipeline_v3(
                    snapshot=_sample_snapshot(),
                    profile=profile,
                    output_dir=out_dir,
                    now=REF_NOW,
                    enable_enrichment=False,
                    enable_semantic=False,
                    semantic_workers=3,
                )

            self.assertIn("elapsed_seconds", payload)
            self.assertIsInstance(payload["elapsed_seconds"], float)
            self.assertGreaterEqual(payload["elapsed_seconds"], 0.0)

            reloaded = json.loads((out_dir / "vagas_ranqueadas.json").read_text(encoding="utf-8"))
            self.assertEqual(reloaded["elapsed_seconds"], payload["elapsed_seconds"])

            resumo_md = (out_dir / "resumo.md").read_text(encoding="utf-8")
            self.assertIn("Tempo de execução:", resumo_md)
            self.assertIn("elapsed_seconds=", stdout_buf.getvalue())

        # Verifica que main() repassa --semantic-workers para run_pipeline_v3
        with mock.patch.object(pipeline_v2, "run_pipeline_v3", return_value={}) as spy_run:
            code = pipeline_v2.main(["--semantic-workers", "5", "--no-enrich", "--no-llm"])
        self.assertEqual(code, 0)
        spy_run.assert_called_once()
        self.assertEqual(spy_run.call_args.kwargs.get("semantic_workers"), 5)


class TestVerifyCachedFinalistsLiveness(unittest.TestCase):
    def test_returns_zeroed_stats_when_no_cached_jobs_in_limit(self):
        jobs = [
            {
                "title": "Already Alive",
                "url": "https://example.com/jobs/1",
                "liveness_status": "alive",
                "description": STRONG_REMOTE_DESC,
            },
            {
                "title": "Beyond Limit Cached",
                "url": "https://example.com/jobs/2",
                "liveness_status": "cached",
                "description": STRONG_REMOTE_DESC,
            },
        ]
        with mock.patch.object(enrichment, "fetch_job_description") as spy_fetch:
            stats = enrichment.verify_cached_finalists_liveness(jobs, limit=1, workers=2)
        spy_fetch.assert_not_called()
        self.assertEqual(
            stats,
            {"checked": 0, "alive": 0, "dead_404": 0, "dead_soft_404": 0, "unchanged_cached": 0},
        )

    def test_handles_alive_longer_spa_dead_404_soft_404_and_preserves_403_cache(self):
        longer_desc = (
            STRONG_REMOTE_DESC
            + " Experiencia adicional com investigacao de logs em Datadog, Kibana, "
            + "automacao de runbooks, gestao de crises e comunicacao com bancos parceiros."
        )
        jobs = [
            {
                "title": "Alive Longer",
                "url": "https://example.com/jobs/alive-longer",
                "liveness_status": "cached",
                "enrichment_status": "enriched",
                "enrichment_method": "local-db",
                "enrichment_attempts": 1,
                "description": STRONG_REMOTE_DESC,
                "description_length": len(STRONG_REMOTE_DESC),
            },
            {
                "title": "Alive SPA 200",
                "url": "https://example.com/jobs/alive-spa",
                "liveness_status": "cached",
                "enrichment_status": "enriched",
                "enrichment_method": "local-db",
                "enrichment_attempts": 1,
                "description": STRONG_REMOTE_DESC,
                "description_length": len(STRONG_REMOTE_DESC),
            },
            {
                "title": "Dead 404",
                "url": "https://example.com/jobs/dead-404",
                "liveness_status": "cached",
                "enrichment_status": "enriched",
                "enrichment_method": "local-db",
                "enrichment_attempts": 0,
                "description": STRONG_REMOTE_DESC,
                "description_length": len(STRONG_REMOTE_DESC),
            },
            {
                "title": "Dead Soft 404",
                "url": "https://example.com/jobs/dead-soft-404",
                "liveness_status": "cached",
                "enrichment_status": "enriched",
                "enrichment_method": "local-db",
                "enrichment_attempts": 1,
                "description": STRONG_REMOTE_DESC,
                "description_length": len(STRONG_REMOTE_DESC),
            },
            {
                "title": "Transient 403",
                "url": "https://example.com/jobs/transient-403",
                "liveness_status": "cached",
                "enrichment_status": "enriched",
                "enrichment_method": "local-db",
                "enrichment_attempts": 1,
                "description": STRONG_REMOTE_DESC,
                "description_length": len(STRONG_REMOTE_DESC),
            },
            {
                "title": "Transient Timeout",
                "url": "https://example.com/jobs/transient-timeout",
                "liveness_status": "cached",
                "enrichment_status": "enriched",
                "enrichment_method": "local-db",
                "enrichment_attempts": 1,
                "description": STRONG_REMOTE_DESC,
                "description_length": len(STRONG_REMOTE_DESC),
            },
            {
                "title": "Not Cached Skipped",
                "url": "https://example.com/jobs/already-alive",
                "liveness_status": "alive",
                "enrichment_status": "enriched",
                "enrichment_method": "json-ld",
                "enrichment_attempts": 1,
                "description": STRONG_REMOTE_DESC,
            },
        ]

        def fake_fetch(url, timeout=10, max_bytes=2500000):
            if "alive-longer" in url:
                return enrichment._make_fetch_result(
                    status="enriched",
                    method="json-ld",
                    description=longer_desc,
                    http_status=200,
                    liveness_status="alive",
                )
            if "alive-spa" in url:
                return enrichment._make_fetch_result(
                    status="not_available",
                    method="",
                    error="descricao util nao encontrada",
                    description="",
                    http_status=200,
                    liveness_status="unknown",
                )
            if "dead-404" in url:
                return enrichment._make_fetch_result(
                    status="closed_http_404",
                    method="",
                    error="HTTP 404: Not Found",
                    description="",
                    http_status=404,
                    liveness_status="dead_http_404",
                    liveness_span="HTTP 404",
                    liveness_reason="HTTP 404",
                )
            if "dead-soft-404" in url:
                return enrichment._make_fetch_result(
                    status="closed_soft_404",
                    method="",
                    error="soft-404: Esta vaga nao esta mais disponivel",
                    description="",
                    http_status=200,
                    liveness_status="dead_soft_404",
                    liveness_span="Esta vaga nao esta mais disponivel",
                    liveness_reason="soft_404: Esta vaga nao esta mais disponivel",
                )
            if "transient-403" in url:
                return enrichment._make_fetch_result(
                    status="error",
                    method="",
                    error="HTTPError: HTTP Error 403: Forbidden",
                    description="",
                    http_status=403,
                    liveness_status="unknown",
                    liveness_reason="HTTP 403",
                )
            if "transient-timeout" in url:
                raise TimeoutError("timed out")
            raise AssertionError(f"URL inesperada: {url}")

        rescored: list[str] = []

        def spy_score(job, prof):
            rescored.append(job["title"])
            return 92, ["rescored_after_live_longer_desc"]

        with mock.patch.object(enrichment, "fetch_job_description", side_effect=fake_fetch):
            stats = enrichment.verify_cached_finalists_liveness(
                jobs,
                score_fn=spy_score,
                limit=20,
                workers=2,
                profile={"versao_schema": "1.0.0"},
            )

        self.assertEqual(
            stats,
            {
                "checked": 6,
                "alive": 2,
                "dead_404": 1,
                "dead_soft_404": 1,
                "unchanged_cached": 2,
            },
        )

        # 1. Alive com descricao maior atualiza descricao, enrichment_method e re-pontua
        self.assertEqual(jobs[0]["liveness_status"], "alive")
        self.assertEqual(jobs[0]["http_status"], 200)
        self.assertIs(jobs[0]["is_active"], True)
        self.assertEqual(jobs[0]["description"], longer_desc)
        self.assertEqual(jobs[0]["description_length"], len(longer_desc))
        self.assertEqual(jobs[0]["enrichment_method"], "json-ld")
        self.assertEqual(jobs[0]["score"], 92)
        self.assertEqual(rescored, ["Alive Longer"])

        # 2. SPA HTTP 200 marca alive preservando descricao e enrichment_method do cache
        self.assertEqual(jobs[1]["liveness_status"], "alive")
        self.assertEqual(jobs[1]["http_status"], 200)
        self.assertIs(jobs[1]["is_active"], True)
        self.assertEqual(jobs[1]["description"], STRONG_REMOTE_DESC)
        self.assertEqual(jobs[1]["enrichment_method"], "local-db")

        # 3. Dead HTTP 404 atualiza liveness/enrichment e garante contagem em summarize_enrichment
        self.assertEqual(jobs[2]["liveness_status"], "dead_http_404")
        self.assertEqual(jobs[2]["enrichment_status"], "closed_http_404")
        self.assertEqual(jobs[2]["http_status"], 404)
        self.assertIs(jobs[2]["is_active"], False)
        self.assertEqual(jobs[2]["liveness_span"], "HTTP 404")
        self.assertEqual(jobs[2]["enrichment_attempts"], 1)

        # 4. Dead Soft-404 atualiza liveness/enrichment
        self.assertEqual(jobs[3]["liveness_status"], "dead_soft_404")
        self.assertEqual(jobs[3]["enrichment_status"], "closed_soft_404")
        self.assertIs(jobs[3]["is_active"], False)
        self.assertIn("nao esta mais disponivel", jobs[3]["liveness_span"])

        # 5. HTTP 403 preserva integralmente cache (description, enrichment_status, liveness_status)
        self.assertEqual(jobs[4]["liveness_status"], "cached")
        self.assertEqual(jobs[4]["enrichment_status"], "enriched")
        self.assertEqual(jobs[4]["description"], STRONG_REMOTE_DESC)
        self.assertEqual(jobs[4]["http_status"], 403)

        # 6. Timeout preserva integralmente cache sem sobrescrever http_status
        self.assertEqual(jobs[5]["liveness_status"], "cached")
        self.assertEqual(jobs[5]["enrichment_status"], "enriched")
        self.assertEqual(jobs[5]["description"], STRONG_REMOTE_DESC)
        self.assertNotIn("http_status", jobs[5])

        summary = enrichment.summarize_enrichment(jobs)
        self.assertEqual(summary["dead_404"], 1)
        self.assertEqual(summary["dead_soft_404"], 1)


class TestPipelineV2DescriptionCacheWiring(unittest.TestCase):
    def test_cli_arg_parser_and_main_forward_descriptions_db(self):
        parser = pipeline_v2.build_arg_parser()
        default_args = parser.parse_args([])
        self.assertIsNone(default_args.descriptions_db)

        custom_args = parser.parse_args(["--descriptions-db", "local_descriptions.sqlite"])
        self.assertEqual(custom_args.descriptions_db, "local_descriptions.sqlite")

        with mock.patch.object(pipeline_v2, "run_pipeline_v3", return_value={}) as spy_run:
            code = pipeline_v2.main(
                ["--descriptions-db", "local_descriptions.sqlite", "--no-enrich", "--no-llm"]
            )
        self.assertEqual(code, 0)
        spy_run.assert_called_once()
        self.assertEqual(
            spy_run.call_args.kwargs.get("descriptions_db"),
            "local_descriptions.sqlite",
        )

    def test_disabled_descriptions_db_preserves_backwards_compatible_payload(self):
        profile = profile_loader.load_profile(EXAMPLE_PROFILE_PATH)
        with tempfile.TemporaryDirectory() as tmpdir:
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("RADAR_DESCRIPTIONS_DB", None)
                with (
                    mock.patch.object(description_cache, "hydrate_jobs_from_description_db") as spy_hydrate,
                    mock.patch.object(description_cache, "rescue_unclassified_jobs_via_fts") as spy_rescue,
                    mock.patch.object(enrichment, "verify_cached_finalists_liveness") as spy_live,
                ):
                    payload = pipeline_v2.run_pipeline_v3(
                        snapshot=_sample_snapshot(),
                        profile=profile,
                        output_dir=Path(tmpdir) / "out_disabled",
                        now=REF_NOW,
                        enable_enrichment=False,
                        enable_semantic=False,
                    )

        spy_hydrate.assert_not_called()
        spy_rescue.assert_not_called()
        spy_live.assert_not_called()
        self.assertNotIn("description_cache", payload)

    def test_ingest_collect_unclassified_keeps_only_in_window_jobs(self):
        profile = profile_loader.load_profile(EXAMPLE_PROFILE_PATH)
        raw_jobs = [
            {
                "title": "Analista de Suporte N2 Sem Modelo",
                "company": "Empresa Ambigua",
                "url": "https://empresaambigua.gupy.io/jobs/501",
                "source": "gupy",
                "work_model": "",
                "city": "",
                "country": "BR",
                "market": "BR",
                "published_date": "2026-12-06T12:00:00-03:00",
                "description": "",
            },
            {
                "title": "Analista de Suporte Antiga",
                "company": "Empresa Antiga",
                "url": "https://empresaantiga.gupy.io/jobs/502",
                "source": "gupy",
                "work_model": "",
                "city": "",
                "country": "BR",
                "market": "BR",
                "published_date": "2026-11-01T12:00:00-03:00",
                "description": "",
            },
        ]
        unclassified: list[dict] = []
        candidates = pipeline_v2._ingest_and_prescore_candidates(
            raw_jobs,
            profile,
            REF_NOW,
            7,
            collect_unclassified=unclassified,
        )
        self.assertEqual(candidates, [])
        self.assertEqual(len(unclassified), 1)
        self.assertEqual(unclassified[0]["title"], "Analista de Suporte N2 Sem Modelo")
        self.assertTrue(unclassified[0]["published_at_br"])
        self.assertEqual(unclassified[0]["liveness_status"], "unknown")
        self.assertEqual(unclassified[0]["enrichment_status"], "not_attempted")

    def test_run_pipeline_v3_end_to_end_cache_rescue_hydration_http_skip_and_liveness(self):
        profile = profile_loader.load_profile(EXAMPLE_PROFILE_PATH)
        raw_snapshot = [
            {
                "id": "alive-1",
                "title": "Analista de Suporte N2 - Cartoes Alive",
                "company": "PayOne",
                "url": "https://payone.gupy.io/jobs/20001",
                "source": "gupy",
                "work_model": "remote",
                "city": "Brasil",
                "country": "BR",
                "market": "BR",
                "published_date": "2026-12-06T10:00:00-03:00",
                "description": "",
            },
            {
                "id": "dead-2",
                "title": "Analista de Suporte N2 - Cartoes Dead",
                "company": "PayTwo",
                "url": "https://paytwo.gupy.io/jobs/20002",
                "source": "gupy",
                "work_model": "remote",
                "city": "Brasil",
                "country": "BR",
                "market": "BR",
                "published_date": "2026-12-06T10:00:00-03:00",
                "description": "",
            },
            {
                "id": "blocked-403",
                "title": "Analista de Suporte N2 - Cartoes 403",
                "company": "PayThree",
                "url": "https://paythree.gupy.io/jobs/20003",
                "source": "gupy",
                "work_model": "remote",
                "city": "Brasil",
                "country": "BR",
                "market": "BR",
                "published_date": "2026-12-06T10:00:00-03:00",
                "description": "",
            },
            {
                "id": "uncached-4",
                "title": "Analista de Suporte N2 - Sem Cache",
                "company": "PayFour",
                "url": "https://payfour.gupy.io/jobs/20004",
                "source": "gupy",
                "work_model": "remote",
                "city": "Brasil",
                "country": "BR",
                "market": "BR",
                "published_date": "2026-12-06T10:00:00-03:00",
                "description": "",
            },
            {
                "id": "unclassified-5",
                "title": "Analista de Suporte N2 - Resgatada FTS",
                "company": "PayFive",
                "url": "https://payfive.gupy.io/jobs/20005",
                "source": "gupy",
                "work_model": "",
                "city": "",
                "country": "BR",
                "market": "BR",
                "published_date": "2026-12-06T10:00:00-03:00",
                "description": "",
            },
        ]

        seen_http_enrich_urls: list[str] = []

        def fake_rescue(unclassified_jobs, db_path, *, profile=None, local_cities=(), **kwargs):
            rescued = []
            for job in unclassified_jobs:
                if "20005" in job["url"]:
                    job["section"] = "remoto_br"
                    job["work_model"] = "remote"
                    job["description"] = STRONG_REMOTE_DESC
                    job["description_length"] = len(STRONG_REMOTE_DESC)
                    job["enrichment_status"] = "enriched"
                    job["enrichment_method"] = "local-db-fts"
                    job["enrichment_attempts"] = 1
                    job["liveness_status"] = "cached"
                    rescued.append(job)
            return rescued, {
                "enabled": True,
                "available": True,
                "fts_hits": 1,
                "rescued_remoto_br": len(rescued),
                "rescued_grande_joao_pessoa": 0,
                "rescued_total": len(rescued),
                "elapsed_seconds": 0.012,
                "error": "",
            }

        def fake_hydrate(jobs, db_path, *, score_fn=None, profile=None, **kwargs):
            hydrated = 0
            for job in jobs:
                if any(tag in job["url"] for tag in ("20001", "20002", "20003")):
                    job["description"] = STRONG_REMOTE_DESC
                    job["description_length"] = len(STRONG_REMOTE_DESC)
                    job["enrichment_status"] = "enriched"
                    job["enrichment_method"] = "local-db"
                    job["enrichment_attempts"] = 1
                    job["liveness_status"] = "cached"
                    if score_fn is not None:
                        score_fn(job, profile)
                    hydrated += 1
            return {
                "enabled": True,
                "available": True,
                "scanned_targets": len(jobs),
                "matched": hydrated,
                "hydrated": hydrated,
                "marked_dead": 0,
                "collector_cache_hits": 1,
                "elapsed_seconds": 0.025,
                "error": f"warning transient on {db_path}",
            }

        def fake_enrich_jobs(jobs, score_fn, **kwargs):
            for job in jobs:
                seen_http_enrich_urls.append(job["url"])
                job["enrichment_attempts"] = int(job.get("enrichment_attempts") or 0) + 1
                job["description"] = STRONG_REMOTE_DESC
                job["description_length"] = len(STRONG_REMOTE_DESC)
                job["enrichment_status"] = "enriched"
                job["enrichment_method"] = "json-ld"
                job["liveness_status"] = "alive"
                job["is_active"] = True
                if score_fn is not None:
                    score_fn(job, kwargs.get("profile"))
            return enrichment.summarize_enrichment(jobs)

        def fake_fetch_liveness(url, timeout=10, max_bytes=2500000):
            if "20002" in url:
                return enrichment._make_fetch_result(
                    status="closed_http_404",
                    method="",
                    error="HTTP 404: Not Found",
                    description="",
                    http_status=404,
                    liveness_status="dead_http_404",
                    liveness_span="HTTP 404",
                    liveness_reason="HTTP 404",
                )
            if "20003" in url:
                return enrichment._make_fetch_result(
                    status="error",
                    method="",
                    error="HTTPError: HTTP Error 403: Forbidden",
                    description="",
                    http_status=403,
                    liveness_status="unknown",
                    liveness_reason="HTTP 403",
                )
            return enrichment._make_fetch_result(
                status="enriched",
                method="json-ld",
                description=STRONG_REMOTE_DESC,
                http_status=200,
                liveness_status="alive",
            )

        stdout_buf = io.StringIO()
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            fake_desc_db = tmp / "collected_descriptions.sqlite"
            fake_desc_db.write_bytes(b"")
            radar_db = tmp / "radar_store.sqlite3"
            out_dir = tmp / "out_cache"

            with (
                mock.patch.dict(
                    os.environ,
                    {"RADAR_DESCRIPTIONS_DB": str(fake_desc_db)},
                    clear=False,
                ),
                mock.patch.object(
                    description_cache,
                    "rescue_unclassified_jobs_via_fts",
                    side_effect=fake_rescue,
                ),
                mock.patch.object(
                    description_cache,
                    "hydrate_jobs_from_description_db",
                    side_effect=fake_hydrate,
                ),
                mock.patch.object(enrichment, "enrich_jobs", side_effect=fake_enrich_jobs),
                mock.patch.object(
                    enrichment,
                    "fetch_job_description",
                    side_effect=fake_fetch_liveness,
                ),
                contextlib.redirect_stdout(stdout_buf),
            ):
                payload = pipeline_v2.run_pipeline_v3(
                    snapshot=raw_snapshot,
                    profile=profile,
                    output_dir=out_dir,
                    now=REF_NOW,
                    min_score=50,
                    enable_enrichment=True,
                    enable_semantic=False,
                    db_path=radar_db,
                    persist_observations=True,
                )

            # 1. Nenhuma vaga hidratada via local-db/local-db-fts desperdicou quota HTTP em enrich_jobs
            self.assertEqual(set(seen_http_enrich_urls), {"https://payfour.gupy.io/jobs/20004"})

            # 2. Vaga 20002 (HTTP 404 na verificacao de finalistas) foi removida e contabilizada;
            #    Vaga 20003 (cached + HTTP 403) preserva cache intacto e fica retida em unverified_live_jobs
            final_urls = {job["url"] for job in payload["jobs"]}
            self.assertNotIn("https://paytwo.gupy.io/jobs/20002", final_urls)
            self.assertEqual(
                final_urls,
                {
                    "https://payone.gupy.io/jobs/20001",
                    "https://payfour.gupy.io/jobs/20004",
                    "https://payfive.gupy.io/jobs/20005",
                },
            )

            jobs_by_url = {job["url"]: job for job in payload["jobs"]}
            self.assertEqual(jobs_by_url["https://payone.gupy.io/jobs/20001"]["liveness_status"], "alive")
            self.assertEqual(jobs_by_url["https://payfive.gupy.io/jobs/20005"]["liveness_status"], "alive")
            # 403 preservou cache intacto sem entrega silenciosa no ranking principal
            unverified_by_url = {job["url"]: job for job in (payload.get("unverified_live_jobs") or [])}
            self.assertIn("https://paythree.gupy.io/jobs/20003", unverified_by_url)
            self.assertEqual(unverified_by_url["https://paythree.gupy.io/jobs/20003"]["liveness_status"], "cached")
            self.assertEqual(
                unverified_by_url["https://paythree.gupy.io/jobs/20003"]["description"],
                STRONG_REMOTE_DESC,
            )

            # 3. Hard Gate, enrichment_stats e gate_audit_log refletem a finalista morta
            self.assertEqual(payload["hard_gate"]["blocked"], 1)
            self.assertEqual(payload["hard_gate"]["by_rule"].get("hc_vaga_inativa"), 1)
            self.assertEqual(payload["enrichment"]["dead_404"], 1)

            store = dedup_store.RadarStore(radar_db)
            try:
                cur = store.conn.execute(
                    "SELECT rule_id, url_norm FROM gate_audit_log WHERE rule_id = 'hc_vaga_inativa'"
                )
                rows = cur.fetchall()
            finally:
                store.close()
            self.assertEqual(len(rows), 1)
            self.assertIn("paytwo.gupy.io/jobs/20002", rows[0][1])

            # 4. Payload description_cache tem metricas completas e ZERO caminhos locais do host
            dc_stats = payload["description_cache"]
            self.assertTrue(dc_stats["enabled"])
            self.assertTrue(dc_stats["available"])
            self.assertEqual(dc_stats["hydrated"], 3)
            self.assertEqual(dc_stats["rescued_total"], 1)
            self.assertEqual(dc_stats["rescued_remoto_br"], 1)
            self.assertEqual(dc_stats["finalists_checked"], 4)
            self.assertEqual(dc_stats["finalists_alive"], 2)
            self.assertEqual(dc_stats["finalists_dead_404"], 1)
            self.assertEqual(dc_stats["finalists_unchanged_cached"], 1)
            self.assertNotIn(str(fake_desc_db), json.dumps(dc_stats))
            self.assertIn("<db>", dc_stats["error"])

            resumo_md = (out_dir / "resumo.md").read_text(encoding="utf-8")
            self.assertIn("Cache local de descrições:", resumo_md)
            self.assertIn("description_cache hydrated=3, rescued=1, liveness_checked=4", stdout_buf.getvalue())

    def test_no_enrich_keeps_local_db_offline_without_live_http_liveness_checks(self):
        profile = profile_loader.load_profile(EXAMPLE_PROFILE_PATH)
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            fake_desc_db = tmp / "offline_cache.sqlite"
            fake_desc_db.write_bytes(b"")

            def fake_hydrate(jobs, db_path, *, score_fn=None, profile=None, **kwargs):
                for job in jobs:
                    job["enrichment_status"] = "enriched"
                    job["enrichment_method"] = "local-db"
                    job["enrichment_attempts"] = 1
                    job["liveness_status"] = "cached"
                return {
                    "enabled": True,
                    "available": True,
                    "scanned_targets": len(jobs),
                    "matched": len(jobs),
                    "hydrated": len(jobs),
                    "marked_dead": 0,
                    "collector_cache_hits": 0,
                    "elapsed_seconds": 0.005,
                    "error": "",
                }

            with (
                mock.patch.object(
                    description_cache,
                    "rescue_unclassified_jobs_via_fts",
                    return_value=(
                        [],
                        {
                            "enabled": True,
                            "available": True,
                            "fts_hits": 0,
                            "rescued_remoto_br": 0,
                            "rescued_grande_joao_pessoa": 0,
                            "rescued_total": 0,
                            "elapsed_seconds": 0.002,
                            "error": "",
                        },
                    ),
                ),
                mock.patch.object(
                    description_cache,
                    "hydrate_jobs_from_description_db",
                    side_effect=fake_hydrate,
                ),
                mock.patch.object(enrichment, "enrich_jobs") as spy_enrich,
                mock.patch.object(enrichment, "verify_cached_finalists_liveness") as spy_live,
            ):
                payload = pipeline_v2.run_pipeline_v3(
                    snapshot=_sample_snapshot(),
                    profile=profile,
                    output_dir=tmp / "out_offline",
                    now=REF_NOW,
                    enable_enrichment=False,
                    enable_semantic=False,
                    descriptions_db=fake_desc_db,
                )

        spy_enrich.assert_not_called()
        spy_live.assert_not_called()
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["description_cache"]["hydrated"], 1)
        self.assertEqual(payload["description_cache"]["finalists_checked"], 0)


_REAL_CACHE_SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
CREATE TABLE job_descriptions (
    job_uid TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    native_id TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    company TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    description_sha256 TEXT NOT NULL DEFAULT '',
    content_kind TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    http_status INTEGER,
    error TEXT NOT NULL DEFAULT '',
    attempts INTEGER NOT NULL DEFAULT 0,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    checked_at TEXT NOT NULL DEFAULT '',
    fetched_at TEXT NOT NULL DEFAULT '',
    next_attempt_at TEXT NOT NULL DEFAULT '',
    parser_version TEXT NOT NULL DEFAULT ''
);
CREATE VIRTUAL TABLE job_descriptions_fts USING fts5(
    job_uid UNINDEXED,
    source,
    title,
    company,
    description,
    url UNINDEXED
);
"""

LOCAL_JP_DESC = (
    "Atuacao presencial em Joao Pessoa - PB como Analista de Suporte Tecnico N2 "
    "em sistemas corporativos. Diagnostico de incidentes, consultas SQL, analise "
    "de logs, documentacao de chamados no Jira e atendimento tecnico."
)


def _create_real_descriptions_db(db_path: Path, rows: list[dict]) -> None:
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(_REAL_CACHE_SCHEMA_SQL)
        for row in rows:
            fetched_at = row.get("fetched_at", "2026-12-07T10:00:00Z")
            conn.execute(
                """
                INSERT INTO job_descriptions (
                    job_uid, source, native_id, title, company, url,
                    description, description_sha256, content_kind, status,
                    http_status, error, attempts, first_seen_at, last_seen_at,
                    checked_at, fetched_at, next_attempt_at, parser_version
                ) VALUES (?, ?, ?, ?, ?, ?, ?, '', ?, ?, ?, '', 1, ?, ?, ?, ?, '', '1')
                """,
                (
                    row["job_uid"],
                    row.get("source", "gupy"),
                    row.get("native_id", ""),
                    row.get("title", "Analista de Suporte N2"),
                    row.get("company", "Empresa Demo"),
                    row["url"],
                    row.get("description", ""),
                    row.get("content_kind", "json-ld"),
                    row.get("status", "fetched"),
                    row.get("http_status", 200),
                    fetched_at,
                    fetched_at,
                    fetched_at,
                    fetched_at,
                ),
            )
            if row.get("index_fts"):
                conn.execute(
                    """
                    INSERT INTO job_descriptions_fts (job_uid, source, title, company, description, url)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        row["job_uid"],
                        row.get("source", "gupy"),
                        row.get("title", "Analista de Suporte N2"),
                        row.get("company", "Empresa Demo"),
                        row.get("description", ""),
                        row["url"],
                    ),
                )
        conn.commit()
    finally:
        conn.close()


class TestPipelineV2DescriptionCacheRealSQLiteE2E(unittest.TestCase):
    def test_real_sqlite_wal_fts5_hydration_rescue_http_skip_and_liveness(self):
        profile = profile_loader.load_profile(EXAMPLE_PROFILE_PATH)
        raw_snapshot = [
            {
                "id": "30001",
                "title": "Analista de Suporte N2 - Cartoes Hidratada",
                "company": "FintechAlpha",
                "url": "https://fintechalpha.gupy.io/jobs/30001",
                "source": "gupy",
                "work_model": "remote",
                "city": "Brasil",
                "country": "BR",
                "market": "BR",
                "published_date": "2026-12-06T12:00:00-03:00",
                "description": "",
            },
            {
                "id": "30002",
                "title": "Analista de Suporte N2 - Morta No Cache",
                "company": "FintechBeta",
                "url": "https://fintechbeta.gupy.io/jobs/30002",
                "source": "gupy",
                "work_model": "remote",
                "city": "Brasil",
                "country": "BR",
                "market": "BR",
                "published_date": "2026-12-06T12:00:00-03:00",
                "description": "",
            },
            {
                "id": "30003",
                "title": "Analista de Suporte N2 - Sem Modelo Resgatada FTS5",
                "company": "FintechGamma",
                "url": "https://fintechgamma.gupy.io/jobs/30003",
                "source": "gupy",
                "work_model": "",
                "city": "",
                "country": "BR",
                "market": "BR",
                "published_date": "2026-12-06T12:00:00-03:00",
                "description": "",
            },
            {
                "id": "30004",
                "title": "Analista de Suporte N2 - Nao Cacheada HTTP",
                "company": "FintechDelta",
                "url": "https://fintechdelta.gupy.io/jobs/30004",
                "source": "gupy",
                "work_model": "remote",
                "city": "Brasil",
                "country": "BR",
                "market": "BR",
                "published_date": "2026-12-06T12:00:00-03:00",
                "description": "",
            },
        ]

        enrich_batch_urls: list[str] = []
        real_enrich_jobs = enrichment.enrich_jobs

        def spy_enrich_jobs(jobs, *args, **kwargs):
            for job in jobs:
                enrich_batch_urls.append(job["url"])
            return real_enrich_jobs(jobs, *args, **kwargs)

        def fake_fetch(url, timeout=10, max_bytes=2500000):
            if "30004" in url:
                return enrichment._make_fetch_result(
                    status="enriched",
                    method="json-ld",
                    description=STRONG_REMOTE_DESC,
                    http_status=200,
                    liveness_status="alive",
                )
            if "30001" in url or "30003" in url:
                return enrichment._make_fetch_result(
                    status="not_available",
                    method="",
                    description="",
                    http_status=200,
                    liveness_status="unknown",
                )
            raise AssertionError(f"Nao deveria fazer HTTP para URL morta no cache: {url}")

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            db_path = tmp / "real_descriptions.sqlite3"
            _create_real_descriptions_db(
                db_path,
                [
                    {
                        "job_uid": "gupy:30001",
                        "native_id": "30001",
                        "url": "https://fintechalpha.gupy.io/jobs/30001",
                        "title": "Analista de Suporte N2 - Cartoes Hidratada",
                        "company": "FintechAlpha",
                        "description": STRONG_REMOTE_DESC,
                        "content_kind": "json-ld",
                        "status": "fetched",
                        "http_status": 200,
                    },
                    {
                        "job_uid": "gupy:30002",
                        "native_id": "30002",
                        "url": "https://fintechbeta.gupy.io/jobs/30002",
                        "title": "Analista de Suporte N2 - Morta No Cache",
                        "company": "FintechBeta",
                        "description": "",
                        "status": "http_404",
                        "http_status": 404,
                    },
                    {
                        "job_uid": "gupy:30003",
                        "native_id": "30003",
                        "url": "https://fintechgamma.gupy.io/jobs/30003",
                        "title": "Analista de Suporte N2 - Sem Modelo Resgatada FTS5",
                        "company": "FintechGamma",
                        "description": STRONG_REMOTE_DESC,
                        "content_kind": "html-text",
                        "status": "fetched",
                        "http_status": 200,
                        "index_fts": True,
                    },
                ],
            )

            with (
                mock.patch.object(enrichment, "enrich_jobs", side_effect=spy_enrich_jobs),
                mock.patch.object(enrichment, "fetch_job_description", side_effect=fake_fetch),
            ):
                payload = pipeline_v2.run_pipeline_v3(
                    snapshot=raw_snapshot,
                    profile=profile,
                    output_dir=tmp / "out_real_sqlite",
                    now=REF_NOW,
                    min_score=50,
                    enable_enrichment=True,
                    enable_semantic=False,
                    descriptions_db=db_path,
                )

        # Somente a vaga nao cacheada entrou no enrich_jobs HTTP
        self.assertEqual(set(enrich_batch_urls), {"https://fintechdelta.gupy.io/jobs/30004"})

        jobs_by_url = {job["url"]: job for job in payload["jobs"]}
        self.assertEqual(
            set(jobs_by_url.keys()),
            {
                "https://fintechalpha.gupy.io/jobs/30001",
                "https://fintechgamma.gupy.io/jobs/30003",
                "https://fintechdelta.gupy.io/jobs/30004",
            },
        )
        self.assertEqual(jobs_by_url["https://fintechalpha.gupy.io/jobs/30001"]["enrichment_method"], "local-db:json-ld")
        self.assertEqual(jobs_by_url["https://fintechalpha.gupy.io/jobs/30001"]["liveness_status"], "alive")
        self.assertEqual(
            jobs_by_url["https://fintechgamma.gupy.io/jobs/30003"]["enrichment_method"],
            "local-db:fts5-rescue",
        )
        self.assertEqual(jobs_by_url["https://fintechgamma.gupy.io/jobs/30003"]["liveness_status"], "alive")

        self.assertEqual(payload["hard_gate"]["blocked"], 1)
        self.assertEqual(payload["hard_gate"]["by_rule"].get("hc_vaga_inativa"), 1)

        dc = payload["description_cache"]
        self.assertTrue(dc["enabled"])
        self.assertTrue(dc["available"])
        self.assertEqual(dc["hydrated"], 1)
        self.assertEqual(dc["marked_dead"], 1)
        self.assertEqual(dc["rescued_total"], 1)
        self.assertEqual(dc["rescued_remoto_br"], 1)
        self.assertEqual(dc["finalists_checked"], 2)
        self.assertEqual(dc["finalists_alive"], 2)
        self.assertEqual(dc["error"], "")

    def test_real_missing_and_corrupt_db_fail_open_without_host_path_leaks(self):
        profile = profile_loader.load_profile(EXAMPLE_PROFILE_PATH)
        snapshot_empty_desc = [
            {
                "id": "31001",
                "title": "Analista de Suporte N2 - Fallback HTTP",
                "company": "FintechFallback",
                "url": "https://fintechfallback.gupy.io/jobs/31001",
                "source": "gupy",
                "work_model": "remote",
                "city": "Brasil",
                "country": "BR",
                "market": "BR",
                "published_date": "2026-12-06T12:00:00-03:00",
                "description": "",
            }
        ]

        def fake_fetch_http(url, timeout=10, max_bytes=2500000):
            return enrichment._make_fetch_result(
                status="enriched",
                method="json-ld",
                description=STRONG_REMOTE_DESC,
                http_status=200,
                liveness_status="alive",
            )

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            missing_db = tmp / "never_created_cache.sqlite3"
            corrupt_db = tmp / "corrupt_cache.sqlite3"
            corrupt_db.write_bytes(b"NOT A SQLITE DATABASE HEADER 1234567890")

            for case_name, target_db in (("missing", missing_db), ("corrupt", corrupt_db)):
                with self.subTest(case=case_name):
                    with mock.patch.object(
                        enrichment,
                        "fetch_job_description",
                        side_effect=fake_fetch_http,
                    ):
                        payload = pipeline_v2.run_pipeline_v3(
                            snapshot=[dict(snapshot_empty_desc[0])],
                            profile=profile,
                            output_dir=tmp / f"out_{case_name}",
                            now=REF_NOW,
                            min_score=50,
                            enable_enrichment=True,
                            enable_semantic=False,
                            descriptions_db=target_db,
                        )

                    self.assertEqual(payload["count"], 1)
                    self.assertEqual(payload["jobs"][0]["enrichment_status"], "enriched")
                    self.assertEqual(payload["jobs"][0]["liveness_status"], "alive")

                    dc = payload["description_cache"]
                    self.assertTrue(dc["enabled"])
                    self.assertFalse(dc["available"])
                    self.assertTrue(dc["error"])

                    serialized = json.dumps(payload, ensure_ascii=False)
                    self.assertNotIn(str(tmp), serialized)
                    self.assertNotIn(str(target_db), serialized)
                    self.assertEqual(
                        test_repo_privacy.scan_text_for_privacy_leaks(
                            serialized,
                            rel_path="output/vagas_ranqueadas.json",
                        ),
                        [],
                    )

            # Modo read-only nunca cria arquivo ausente
            self.assertFalse(missing_db.exists())

    def test_live_desc_growth_re_gates_before_scoring_updates_method_and_audits_rejection(self):
        profile = profile_loader.load_profile(EXAMPLE_PROFILE_PATH)
        raw_snapshot = [
            {
                "id": "40001",
                "title": "Analista de Suporte N2 - Cresce Com Bloqueio",
                "company": "PayBlocked",
                "url": "https://payblocked.gupy.io/jobs/40001",
                "source": "gupy",
                "work_model": "remote",
                "city": "Brasil",
                "country": "BR",
                "market": "BR",
                "published_date": "2026-12-06T12:00:00-03:00",
                "description": "",
            },
            {
                "id": "40002",
                "title": "Analista de Suporte N2 - Cresce Elegivel",
                "company": "PayClean",
                "url": "https://payclean.gupy.io/jobs/40002",
                "source": "gupy",
                "work_model": "remote",
                "city": "Brasil",
                "country": "BR",
                "market": "BR",
                "published_date": "2026-12-06T12:00:00-03:00",
                "description": "",
            },
        ]

        grown_blocked_desc = (
            STRONG_REMOTE_DESC
            + " Requisitos obrigatorios: Ingles fluente obrigatorio para reunioes diarias em ingles "
            + "e atuacao hibrida 3x por semana em Sao Paulo."
        )
        grown_clean_desc = (
            STRONG_REMOTE_DESC
            + " Diferenciais: vivencia em sustentacao de sistemas de cartoes, APIs REST, "
            + "SQL Oracle, observabilidade Datadog, Splunk, incidentes P1 e runbooks."
        )

        scored_calls: list[tuple[str, int]] = []
        real_score_fn = scoring_v3.score_deterministic_v3

        def spy_score(job, prof=None):
            scored_calls.append((str(job.get("url") or ""), len(str(job.get("description") or ""))))
            return real_score_fn(job, prof)

        def fake_fetch(url, timeout=10, max_bytes=2500000):
            if "40001" in url:
                return enrichment._make_fetch_result(
                    status="enriched",
                    method="greenhouse-api",
                    description=grown_blocked_desc,
                    http_status=200,
                    liveness_status="alive",
                )
            if "40002" in url:
                return enrichment._make_fetch_result(
                    status="enriched",
                    method="html-text",
                    description=grown_clean_desc,
                    http_status=200,
                    liveness_status="alive",
                )
            raise AssertionError(f"URL inesperada: {url}")

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            db_path = tmp / "growth_cache.sqlite3"
            radar_db = tmp / "radar_audit.sqlite3"
            _create_real_descriptions_db(
                db_path,
                [
                    {
                        "job_uid": "gupy:40001",
                        "native_id": "40001",
                        "url": "https://payblocked.gupy.io/jobs/40001",
                        "description": STRONG_REMOTE_DESC,
                        "content_kind": "json-ld",
                        "status": "fetched",
                    },
                    {
                        "job_uid": "gupy:40002",
                        "native_id": "40002",
                        "url": "https://payclean.gupy.io/jobs/40002",
                        "description": STRONG_REMOTE_DESC,
                        "content_kind": "json-ld",
                        "status": "fetched",
                    },
                ],
            )

            with (
                mock.patch.object(scoring_v3, "score_deterministic_v3", side_effect=spy_score),
                mock.patch.object(enrichment, "fetch_job_description", side_effect=fake_fetch),
            ):
                payload = pipeline_v2.run_pipeline_v3(
                    snapshot=raw_snapshot,
                    profile=profile,
                    output_dir=tmp / "out_growth",
                    now=REF_NOW,
                    min_score=50,
                    enable_enrichment=True,
                    enable_semantic=False,
                    descriptions_db=db_path,
                    db_path=radar_db,
                    persist_observations=True,
                )

            # 1. Vaga 40001 rejeitada pelo re-gate e NUNCA re-pontuada com o texto maior
            self.assertEqual([job["url"] for job in payload["jobs"]], ["https://payclean.gupy.io/jobs/40002"])
            blocked_scored_lens = [
                desc_len for url, desc_len in scored_calls if "40001" in url
            ]
            self.assertNotIn(len(grown_blocked_desc), blocked_scored_lens)

            # 2. Vaga 40002 passou re-gate, foi re-pontuada com texto maior e atualizou enrichment_method
            clean_scored_lens = [
                desc_len for url, desc_len in scored_calls if "40002" in url
            ]
            self.assertIn(len(grown_clean_desc), clean_scored_lens)
            self.assertEqual(payload["jobs"][0]["enrichment_method"], "html-text")
            self.assertEqual(payload["jobs"][0]["description_length"], len(grown_clean_desc))

            # 3. Hard Gate e gate_audit_log registram rejeicao da 40001
            self.assertEqual(payload["hard_gate"]["blocked"], 1)
            store = dedup_store.RadarStore(radar_db)
            try:
                rows = store.conn.execute(
                    "SELECT rule_id, url_norm FROM gate_audit_log"
                ).fetchall()
            finally:
                store.close()
            self.assertGreaterEqual(len(rows), 1)
            self.assertTrue(any("payblocked.gupy.io/jobs/40001" in r[1] for r in rows))

    def test_section_aware_finalist_liveness_and_bounded_replenishment_pass(self):
        profile = profile_loader.load_profile(EXAMPLE_PROFILE_PATH)
        raw_snapshot: list[dict] = []
        db_rows: list[dict] = []

        # 22 vagas remoto_br de score alto (50001..50022), com datas decrescentes para ordenacao deterministica
        for i in range(1, 23):
            pub_dt = (REF_NOW - timedelta(hours=i)).isoformat()
            url = f"https://remoto{i:02d}.gupy.io/jobs/{50000 + i}"
            raw_snapshot.append(
                {
                    "id": str(50000 + i),
                    "title": f"Analista de Suporte N2 Cartoes #{i:02d}",
                    "company": f"PayRemote{i:02d}",
                    "url": url,
                    "source": "gupy",
                    "work_model": "remote",
                    "city": "Brasil",
                    "country": "BR",
                    "market": "BR",
                    "published_date": pub_dt,
                    "description": "",
                }
            )
            db_rows.append(
                {
                    "job_uid": f"gupy:{50000 + i}",
                    "native_id": str(50000 + i),
                    "url": url,
                    "description": STRONG_REMOTE_DESC,
                    "content_kind": "json-ld",
                    "status": "fetched",
                }
            )

        # 2 vagas grande_joao_pessoa com score menor que as 22 remotas
        for j in range(1, 3):
            pub_dt = (REF_NOW - timedelta(hours=30 + j)).isoformat()
            url = f"https://localjp{j}.gupy.io/jobs/{60000 + j}"
            raw_snapshot.append(
                {
                    "id": str(60000 + j),
                    "title": f"Analista de Suporte Tecnico N2 Local #{j}",
                    "company": f"EmpresaJP{j}",
                    "url": url,
                    "source": "gupy",
                    "work_model": "presencial",
                    "city": "Joao Pessoa - PB",
                    "country": "BR",
                    "market": "BR",
                    "published_date": pub_dt,
                    "description": "",
                }
            )
            db_rows.append(
                {
                    "job_uid": f"gupy:{60000 + j}",
                    "native_id": str(60000 + j),
                    "url": url,
                    "description": LOCAL_JP_DESC,
                    "content_kind": "json-ld",
                    "status": "fetched",
                }
            )

        checked_urls: list[str] = []

        def fake_fetch(url, timeout=10, max_bytes=2500000):
            checked_urls.append(url)
            if "/50001" in url or "/50002" in url:
                return enrichment._make_fetch_result(
                    status="closed_http_404",
                    method="",
                    error="HTTP 404: Not Found",
                    description="",
                    http_status=404,
                    liveness_status="dead_http_404",
                    liveness_span="HTTP 404",
                    liveness_reason="HTTP 404",
                )
            return enrichment._make_fetch_result(
                status="not_available",
                method="",
                description="",
                http_status=200,
                liveness_status="unknown",
            )

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            db_path = tmp / "replenish_cache.sqlite3"
            _create_real_descriptions_db(db_path, db_rows)

            with mock.patch.object(enrichment, "fetch_job_description", side_effect=fake_fetch):
                payload = pipeline_v2.run_pipeline_v3(
                    snapshot=raw_snapshot,
                    profile=profile,
                    output_dir=tmp / "out_replenish",
                    now=REF_NOW,
                    min_score=40,
                    semantic_limit=20,
                    enable_enrichment=True,
                    enable_semantic=False,
                    descriptions_db=db_path,
                )

        # 1. Ambas as vagas locais de Grande Joao Pessoa foram verificadas apesar das 22 remotas de score maior
        self.assertIn("https://localjp1.gupy.io/jobs/60001", checked_urls)
        self.assertIn("https://localjp2.gupy.io/jobs/60002", checked_urls)

        # 2. As remotas promovidas apos os 404 (#19..#22) foram verificadas no replenishment pass
        for promoted in (50019, 50020, 50021, 50022):
            self.assertTrue(
                any(f"/{promoted}" in u for u in checked_urls),
                f"Finalista promovida {promoted} nao foi verificada no replenishment pass",
            )

        # 3. Nenhuma URL verificada em duplicidade; metricas acumuladas corretamente
        self.assertEqual(len(checked_urls), len(set(checked_urls)))
        self.assertEqual(len(checked_urls), 24)

        dc = payload["description_cache"]
        self.assertEqual(dc["finalists_checked"], 24)
        self.assertEqual(dc["finalists_alive"], 22)
        self.assertEqual(dc["finalists_dead_404"], 2)
        self.assertEqual(payload["hard_gate"]["by_rule"].get("hc_vaga_inativa"), 2)
        self.assertEqual(payload["enrichment"]["dead_404"], 2)

        final_urls = {job["url"] for job in payload["jobs"]}
        self.assertNotIn("https://remoto01.gupy.io/jobs/50001", final_urls)
        self.assertNotIn("https://remoto02.gupy.io/jobs/50002", final_urls)
        self.assertIn("https://localjp1.gupy.io/jobs/60001", final_urls)
        self.assertIn("https://remoto22.gupy.io/jobs/50022", final_urls)


if __name__ == "__main__":
    unittest.main()
