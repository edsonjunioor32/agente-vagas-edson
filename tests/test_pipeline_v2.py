import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import pipeline_v2
import profile_loader
import semantic_evaluator

BR_TZ = timezone(timedelta(hours=-3))
REF_NOW = datetime(2026, 12, 7, 14, 0, 0, tzinfo=BR_TZ)
EXAMPLE_PROFILE_PATH = ROOT / "config" / "perfil.example.json"

STRONG_REMOTE_DESC = (
    "Atuacao 100% remota no Brasil como Analista de Suporte N2 em Operacoes de Cartoes "
    "e Meios de Pagamento (BaaS). Investigacao de incidentes em autorizacao, captura, "
    "clearing, conciliacao Visa/Mastercard/Elo, SQL e Oracle, APIs REST e Webhooks, "
    "Splunk, Datadog, RCA, GMUD, ITIL v3 e Jira."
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


if __name__ == "__main__":
    unittest.main()
