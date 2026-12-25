import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import dedup_store
import hard_gate
import pipeline_v2

BR_TZ = timezone(timedelta(hours=-3))
REF_NOW = datetime(2026, 12, 7, 14, 0, 0, tzinfo=BR_TZ)
EXAMPLE_PROFILE_PATH = ROOT / "config" / "perfil.example.json"

STRONG_REMOTE_DESC = (
    "Atuacao 100% remota no Brasil como Analista de Suporte N2 em Operacoes de Cartoes "
    "e Meios de Pagamento (BaaS). Investigacao de incidentes em autorizacao, clearing, "
    "conciliacao, consultas SQL em Oracle, testes de APIs REST e Webhooks via Postman, "
    "logs em Splunk e Datadog, RCA, GMUD, ITIL v3 e atendimento no Jira e Zendesk. "
    + ("Processo estruturado com documentacao tecnica e rituais operacionais padrao. " * 22)
)


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    import crm_cli

    out_buf = io.StringIO()
    err_buf = io.StringIO()
    with redirect_stdout(out_buf), redirect_stderr(err_buf):
        rc = crm_cli.main(argv)
    return rc, out_buf.getvalue(), err_buf.getvalue()


def _seed_sample_store(db_path: Path) -> dict[str, str]:
    """Popula um banco temporario com vagas, repostagens, rejeicoes do gate e candidaturas."""
    with dedup_store.RadarStore(db_path) as store:
        job_cards = {
            "title": "Analista de Suporte N2 - Cartoes",
            "company": "FintechPay",
            "url": "https://fintechpay.gupy.io/jobs/9876543/?utm_source=linkedin",
            "source": "gupy",
            "section": "remoto_br",
            "work_model": "remote",
            "city": "Brasil",
            "published_date": "2026-11-10",
            "description": STRONG_REMOTE_DESC,
            "liveness_status": "alive",
            "score": 86,
            "score_method": "radar_v3_deterministic",
            "track_winner": "A",
            "reasons": ["Trilha A", "Cartoes e SQL/Oracle"],
        }
        rec1 = store.record_job_observation(
            job_cards,
            decision="recommended",
            score=86,
            track_winner="A",
            seen_at="2026-11-11T10:00:00-03:00",
        )
        # Reaparecimento > 21 dias depois em nova URL -> marca is_repost=True
        job_cards_repost = dict(job_cards)
        job_cards_repost["url"] = "https://www.linkedin.com/jobs/view/4012345678/"
        job_cards_repost["published_date"] = "2026-12-06"
        store.record_job_observation(
            job_cards_repost,
            decision="recommended",
            score=88,
            track_winner="A",
            seen_at="2026-12-06T12:00:00-03:00",
        )

        job_sust = {
            "title": "Analista de Sustentacao de Sistemas Pleno",
            "company": "BankCore",
            "url": "https://bankcore.gupy.io/jobs/5551112",
            "source": "gupy",
            "section": "remoto_br",
            "work_model": "remote",
            "city": "Brasil",
            "published_date": "2026-12-05",
            "description": "Sustentacao de sistemas criticos com SQL, Oracle, APIs REST e Datadog.",
            "liveness_status": "alive",
            "score": 81,
            "score_method": "radar_v3_deterministic",
            "track_winner": "B",
            "reasons": ["Trilha B", "Sustentacao N2"],
        }
        rec2 = store.record_job_observation(
            job_sust,
            decision="recommended",
            score=81,
            track_winner="B",
            seen_at="2026-12-05T14:00:00-03:00",
        )
        # Segunda visualizacao sem repost flag (mesma URL, mesma data) -> seen_count=2, is_repost=False
        store.record_job_observation(
            job_sust,
            decision="recommended",
            score=81,
            track_winner="B",
            seen_at="2026-12-06T14:00:00-03:00",
        )

        # Rejeicoes do Hard Gate
        gate_job_1 = {
            "title": "Analista de Suporte N2",
            "company": "NTConsult",
            "url": "https://ntconsult.gupy.io/jobs/5550003",
            "section": "remoto_br",
        }
        gate_res_1 = hard_gate.GateResult(
            passed=False,
            violations=(
                hard_gate.GateViolation(
                    rule_id="hc_modalidade_inelegivel",
                    reason="Vaga marcada como remota exige atuacao hibrida fora da Grande Joao Pessoa",
                    span="oportunidade hibrida em Sao Paulo",
                ),
            ),
        )
        store.record_gate_rejection(
            gate_job_1,
            gate_result=gate_res_1,
            rejected_at="2026-12-06T11:00:00-03:00",
        )

        gate_job_2 = {
            "title": "Application Support Analyst",
            "company": "GlobalPay",
            "url": "https://globalpay.gupy.io/jobs/5550006",
            "section": "remoto_br",
        }
        gate_res_2 = hard_gate.GateResult(
            passed=False,
            violations=(
                hard_gate.GateViolation(
                    rule_id="hc_idioma_obrigatorio",
                    reason="Exige ingles avancado obrigatorio",
                    span="Ingles avancado para reunioes diarias",
                ),
            ),
        )
        store.record_gate_rejection(
            gate_job_2,
            gate_result=gate_res_2,
            rejected_at="2026-12-06T12:00:00-03:00",
        )

        return {
            "cards_key": rec1["job_key"],
            "sust_key": rec2["job_key"],
        }


class ConnectorsOrchestratorTests(unittest.TestCase):
    def test_available_connectors_constant_has_all_five_connectors(self):
        import connectors

        self.assertEqual(
            connectors.AVAILABLE_CONNECTORS,
            ("gupy_mcp", "jobspy", "devops_brasil", "ats_watchlist", "remotar"),
        )

    def test_collect_local_connector_jobs_runs_all_when_none_or_all(self):
        import connectors
        from connectors.ats_watchlist import WatchlistResult
        from connectors.base import ConnectorResult
        from connectors.remotar import RemotarResult

        calls: list[str] = []

        def _job(source: str, idx: int) -> dict:
            return {
                "title": f"Analista de Suporte N2 {idx}",
                "company": f"Co{idx}",
                "url": f"https://example{idx}.com/jobs/{idx}",
                "source": source,
                "work_model": "remote",
                "city": "Brasil",
                "country": "BR",
                "market": "BR",
                "published_date": "2026-12-06",
                "description": STRONG_REMOTE_DESC,
            }

        overrides = {
            "gupy_mcp": lambda: (calls.append("gupy_mcp") or ConnectorResult("gupy_mcp", [_job("gupy_mcp", 1)], [], 1, 0)),
            "jobspy": lambda: (calls.append("jobspy") or ConnectorResult("jobspy", [_job("jobspy_linkedin", 2)], [], 1, 0)),
            "devops_brasil": lambda: (calls.append("devops_brasil") or ConnectorResult("github_devops_brasil", [_job("github_devops_brasil", 3)], [], 1, 0)),
            "ats_watchlist": lambda: (calls.append("ats_watchlist") or WatchlistResult(jobs=[_job("inhire", 4)], fetched_count=1)),
            "remotar": lambda: (calls.append("remotar") or RemotarResult(jobs=[_job("remotar", 5)], fetched_count=1)),
        }

        jobs_none, summary_none = connectors.collect_local_connector_jobs(
            None,
            runner_overrides=overrides,
        )
        self.assertEqual(calls, list(connectors.AVAILABLE_CONNECTORS))
        self.assertEqual(len(jobs_none), 5)
        self.assertEqual(summary_none["connectors_total"], 5)
        self.assertEqual(summary_none["connectors_ok"], 5)
        self.assertEqual(summary_none["connectors_failed"], 0)
        self.assertEqual(summary_none["total_jobs"], 5)
        for name in connectors.AVAILABLE_CONNECTORS:
            self.assertIn(name, summary_none["by_connector"])
            self.assertTrue(summary_none["by_connector"][name]["ok"])

        calls.clear()
        jobs_all, summary_all = connectors.collect_local_connector_jobs(
            ["all"],
            runner_overrides=overrides,
        )
        self.assertEqual(calls, list(connectors.AVAILABLE_CONNECTORS))
        self.assertEqual(len(jobs_all), 5)
        self.assertEqual(summary_all["connectors_ok"], 5)

    def test_collect_local_connector_jobs_subset_and_unknown_name_raises_value_error(self):
        import connectors
        from connectors.base import ConnectorResult

        overrides = {
            "devops_brasil": lambda: ConnectorResult("devops_brasil", [{"title": "Suporte N2", "url": "https://a.com/1"}], [], 1, 0),
            "remotar": lambda: ConnectorResult("remotar", [{"title": "Sustentacao N2", "url": "https://b.com/2"}], [], 1, 0),
            "ats_watchlist": lambda: ConnectorResult("ats_watchlist", [], [], 0, 0),
        }
        jobs, summary = connectors.collect_local_connector_jobs(
            ["devops_brasil", "remotar", "ats_watchlist"],
            runner_overrides=overrides,
        )
        self.assertEqual(len(jobs), 2)
        self.assertEqual(summary["connectors_total"], 3)
        self.assertEqual(set(summary["by_connector"].keys()), {"devops_brasil", "remotar", "ats_watchlist"})

        with self.assertRaises(ValueError) as ctx:
            connectors.collect_local_connector_jobs(["devops_brasil", "conector_inexistente"])
        self.assertIn("conector_inexistente", str(ctx.exception))

    def test_collect_local_connector_jobs_isolates_connector_exceptions(self):
        import connectors
        from connectors.base import ConnectorResult

        synthetic_secret = "gh" + "p_TESTFAKE1234567890ABCDEF"

        def _boom():
            raise RuntimeError(f"Timeout com Bearer {synthetic_secret}")

        overrides = {
            "devops_brasil": _boom,
            "remotar": lambda: ConnectorResult(
                "remotar",
                [{"title": "Analista de Suporte N2", "url": "https://remotar.com.br/job/1"}],
                [],
                1,
                0,
            ),
        }
        jobs, summary = connectors.collect_local_connector_jobs(
            ["devops_brasil", "remotar"],
            runner_overrides=overrides,
        )
        self.assertEqual(len(jobs), 1)
        self.assertEqual(summary["connectors_total"], 2)
        self.assertEqual(summary["connectors_ok"], 1)
        self.assertEqual(summary["connectors_failed"], 1)
        self.assertFalse(summary["by_connector"]["devops_brasil"]["ok"])
        self.assertTrue(summary["by_connector"]["remotar"]["ok"])
        self.assertNotIn(synthetic_secret, " ".join(summary["errors"]))

    def test_collect_local_connector_jobs_default_runners_delegate_to_real_modules(self):
        import connectors
        from connectors.ats_watchlist import WatchlistResult
        from connectors.base import ConnectorResult
        from connectors.remotar import RemotarResult

        fake_opener = object()
        with (
            mock.patch(
                "connectors.gupy_mcp_adapter.fetch_gupy_mcp_jobs",
                return_value=ConnectorResult("gupy_mcp", [{"title": "J1", "url": "https://a.com/1"}], [], 1, 0),
            ) as m_gupy,
            mock.patch(
                "connectors.jobspy_adapter.fetch_jobspy_jobs",
                return_value=ConnectorResult("jobspy", [{"title": "J2", "url": "https://a.com/2"}], [], 1, 0),
            ) as m_jobspy,
            mock.patch(
                "connectors.github_devops_brasil.fetch_devops_brasil_jobs",
                return_value=ConnectorResult("github_devops_brasil", [{"title": "J3", "url": "https://a.com/3"}], [], 1, 0),
            ) as m_gh,
            mock.patch(
                "connectors.ats_watchlist.fetch_watchlist_jobs",
                return_value=WatchlistResult(jobs=[{"title": "J4", "url": "https://a.com/4"}], fetched_count=1),
            ) as m_ats,
            mock.patch(
                "connectors.remotar.fetch_remotar_jobs",
                return_value=RemotarResult(jobs=[{"title": "J5", "url": "https://a.com/5"}], fetched_count=1),
            ) as m_rem,
        ):
            jobs, summary = connectors.collect_local_connector_jobs(
                "all",
                watchlist_path="config/watchlist.example.json",
                timeout=9,
                opener=fake_opener,
                queries=["Suporte N2"],
            )

        self.assertEqual(len(jobs), 5)
        self.assertEqual(summary["connectors_ok"], 5)
        self.assertEqual(summary["enabled"], list(connectors.AVAILABLE_CONNECTORS))
        m_gupy.assert_called_once_with(queries=["Suporte N2"], timeout=9, opener=fake_opener)
        m_jobspy.assert_called_once_with(queries=["Suporte N2"], hours_old=168)
        m_gh.assert_called_once_with(timeout=9, opener=fake_opener)
        m_ats.assert_called_once_with(explicit_path="config/watchlist.example.json", timeout=9, opener=fake_opener)
        m_rem.assert_called_once_with(queries=["Suporte N2"], timeout=9, opener=fake_opener)

    def test_parse_connector_selection_resolves_aliases_deduplicates_and_rejects_empty(self):
        import connectors

        self.assertEqual(connectors.CONNECTOR_ALIASES.get("watchlist"), "ats_watchlist")
        self.assertEqual(
            connectors.parse_connector_selection("gupy_mcp,jobspy,watchlist,devops_brasil,remotar"),
            ["gupy_mcp", "jobspy", "ats_watchlist", "devops_brasil", "remotar"],
        )
        self.assertEqual(
            connectors.parse_connector_selection("watchlist,ats_watchlist,remotar"),
            ["ats_watchlist", "remotar"],
        )
        self.assertEqual(
            connectors.parse_connector_selection("ats_watchlist,watchlist"),
            ["ats_watchlist"],
        )
        self.assertEqual(
            connectors.parse_connector_selection(None),
            list(connectors.AVAILABLE_CONNECTORS),
        )
        for empty_input in ("", "   ", " , ", " , , ", []):
            with self.subTest(empty_input=empty_input):
                with self.assertRaises(ValueError) as ctx:
                    connectors.parse_connector_selection(empty_input)
                self.assertIn("--connectors", str(ctx.exception))

    def test_collect_local_connector_jobs_propagates_max_age_days_and_watchlist_alias(self):
        import connectors
        from connectors.ats_watchlist import WatchlistResult
        from connectors.base import ConnectorResult

        with (
            mock.patch(
                "connectors.jobspy_adapter.fetch_jobspy_jobs",
                return_value=ConnectorResult("jobspy", [], [], 0, 0),
            ) as m_jobspy,
            mock.patch(
                "connectors.ats_watchlist.fetch_watchlist_jobs",
                return_value=WatchlistResult(jobs=[], fetched_count=0),
            ) as m_ats,
        ):
            _, summary = connectors.collect_local_connector_jobs(
                "jobspy,watchlist",
                watchlist_path="config/watchlist.example.json",
                timeout=8,
                max_age_days=14,
            )

        self.assertEqual(summary["enabled"], ["jobspy", "ats_watchlist"])
        m_jobspy.assert_called_once_with(queries=None, hours_old=336)
        m_ats.assert_called_once_with(explicit_path="config/watchlist.example.json", timeout=8, opener=None)

        with mock.patch(
            "connectors.jobspy_adapter.fetch_jobspy_jobs",
            return_value=ConnectorResult("jobspy", [], [], 0, 0),
        ) as m_jobspy_floor:
            connectors.collect_local_connector_jobs("jobspy", max_age_days=0)
        m_jobspy_floor.assert_called_once_with(queries=None, hours_old=24)


class PipelineV2LocalConnectorsWiringTests(unittest.TestCase):
    def _base_snapshot(self) -> list[dict]:
        return [
            {
                "title": "Analista de Suporte N2 - Cartoes",
                "company": "BaseSnapCo",
                "url": "https://basesnap.gupy.io/jobs/1001",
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

    def test_arg_parser_exposes_opt_in_local_connectors_flags_off_by_default(self):
        parser = pipeline_v2.build_arg_parser()
        default_args = parser.parse_args([])
        self.assertFalse(default_args.local_connectors)
        self.assertIsNone(default_args.connectors)
        self.assertIsNone(default_args.watchlist)

        custom_args = parser.parse_args([
            "--local-connectors",
            "--connectors",
            "devops_brasil,remotar,ats_watchlist",
            "--watchlist",
            "config/watchlist.example.json",
        ])
        self.assertTrue(custom_args.local_connectors)
        self.assertEqual(custom_args.connectors, "devops_brasil,remotar,ats_watchlist")
        self.assertEqual(custom_args.watchlist, "config/watchlist.example.json")

    def test_run_pipeline_v3_does_not_call_local_connectors_by_default(self):
        collector = mock.Mock()
        with tempfile.TemporaryDirectory() as tmpdir:
            payload = pipeline_v2.run_pipeline_v3(
                snapshot=self._base_snapshot(),
                profile_path=EXAMPLE_PROFILE_PATH,
                output_dir=Path(tmpdir) / "out",
                now=REF_NOW,
                enable_enrichment=False,
                enable_semantic=False,
                connector_collector=collector,
            )
        collector.assert_not_called()
        self.assertNotIn("connectors", payload)
        self.assertEqual(payload["count"], 1)

    def test_run_pipeline_v3_merges_local_connector_jobs_and_emits_connectors_summary(self):
        connector_job = {
            "title": "Analista de Sustentacao de Aplicacoes N2",
            "company": "RemotarFintech",
            "url": "https://remotar.com.br/job/77777",
            "source": "remotar",
            "work_model": "remote",
            "city": "Brasil",
            "country": "BR",
            "market": "BR",
            "published_date": "2026-12-06T11:00:00-03:00",
            "description": STRONG_REMOTE_DESC,
            "skills": ["SQL", "Oracle", "APIs REST", "Datadog", "ITIL"],
        }
        fake_summary = {
            "enabled": ["remotar", "ats_watchlist"],
            "connectors_total": 2,
            "connectors_ok": 2,
            "connectors_failed": 0,
            "total_jobs": 1,
            "fetched_count": 1,
            "skipped_count": 0,
            "errors": [],
            "by_connector": {
                "remotar": {"ok": True, "jobs": 1, "fetched_count": 1, "skipped_count": 0, "errors": []},
                "ats_watchlist": {"ok": True, "jobs": 0, "fetched_count": 0, "skipped_count": 0, "errors": []},
            },
        }
        collector = mock.Mock(return_value=([connector_job], fake_summary))

        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir) / "out"
            payload = pipeline_v2.run_pipeline_v3(
                snapshot=self._base_snapshot(),
                profile_path=EXAMPLE_PROFILE_PATH,
                output_dir=out_dir,
                now=REF_NOW,
                enable_enrichment=False,
                enable_semantic=False,
                local_connectors=True,
                connectors=["remotar", "ats_watchlist"],
                watchlist_path="config/watchlist.example.json",
                connector_collector=collector,
            )
            reloaded = json.loads((out_dir / "vagas_ranqueadas.json").read_text(encoding="utf-8"))

        collector.assert_called_once()
        call_args, call_kwargs = collector.call_args
        self.assertEqual(call_args[0], ["remotar", "ats_watchlist"])
        self.assertEqual(call_kwargs["watchlist_path"], "config/watchlist.example.json")
        self.assertIn("connectors", payload)
        self.assertEqual(payload["connectors"]["total_jobs"], 1)
        self.assertEqual(reloaded["connectors"]["connectors_total"], 2)
        urls = {j["url"] for j in payload["jobs"]}
        self.assertIn("https://basesnap.gupy.io/jobs/1001", urls)
        self.assertIn("https://remotar.com.br/job/77777", urls)

    def test_main_enables_local_connectors_when_connectors_flag_provided(self):
        with mock.patch("pipeline_v2.run_pipeline_v3") as run_mock:
            rc = pipeline_v2.main([
                "--connectors",
                "devops_brasil,remotar",
                "--watchlist",
                "config/watchlist.example.json",
                "--no-enrich",
                "--no-llm",
            ])
        self.assertEqual(rc, 0)
        run_mock.assert_called_once()
        kwargs = run_mock.call_args.kwargs
        self.assertTrue(kwargs["local_connectors"])
        self.assertEqual(kwargs["connectors"], ["devops_brasil", "remotar"])
        self.assertEqual(kwargs["watchlist_path"], "config/watchlist.example.json")

    def test_main_keeps_local_connectors_disabled_by_default_and_supports_flag_only(self):
        with mock.patch("pipeline_v2.run_pipeline_v3") as run_mock:
            rc_default = pipeline_v2.main(["--no-enrich", "--no-llm"])
        self.assertEqual(rc_default, 0)
        self.assertFalse(run_mock.call_args.kwargs["local_connectors"])
        self.assertIsNone(run_mock.call_args.kwargs["connectors"])

        with mock.patch("pipeline_v2.run_pipeline_v3") as run_mock_on:
            rc_on = pipeline_v2.main(["--local-connectors", "--no-enrich", "--no-llm"])
        self.assertEqual(rc_on, 0)
        self.assertTrue(run_mock_on.call_args.kwargs["local_connectors"])
        self.assertIsNone(run_mock_on.call_args.kwargs["connectors"])

    def test_resolve_local_connectors_flag_reads_env_and_cli_precedence(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ENABLE_LOCAL_CONNECTORS", None)
            self.assertFalse(pipeline_v2._resolve_local_connectors_flag(False, None))
            self.assertTrue(pipeline_v2._resolve_local_connectors_flag(True, None))
            self.assertTrue(pipeline_v2._resolve_local_connectors_flag(False, "remotar"))
            self.assertTrue(pipeline_v2._resolve_local_connectors_flag(False, ""))

        for truthy in ("true", "TRUE", "1", "yes", "Yes"):
            with self.subTest(env=truthy):
                with mock.patch.dict(os.environ, {"ENABLE_LOCAL_CONNECTORS": truthy}, clear=False):
                    self.assertTrue(pipeline_v2._resolve_local_connectors_flag(False, None))

        for falsy in ("false", "FALSE", "0", "no", ""):
            with self.subTest(env=falsy):
                with mock.patch.dict(os.environ, {"ENABLE_LOCAL_CONNECTORS": falsy}, clear=False):
                    self.assertFalse(pipeline_v2._resolve_local_connectors_flag(False, None))
                    self.assertTrue(pipeline_v2._resolve_local_connectors_flag(True, None))
                    self.assertTrue(pipeline_v2._resolve_local_connectors_flag(False, "watchlist"))

    def test_main_reads_enable_local_connectors_env_and_validates_connectors_cli(self):
        with mock.patch.dict(os.environ, {"ENABLE_LOCAL_CONNECTORS": "true"}, clear=False):
            with mock.patch("pipeline_v2.run_pipeline_v3") as run_mock:
                rc = pipeline_v2.main(["--no-enrich", "--no-llm"])
            self.assertEqual(rc, 0)
            self.assertTrue(run_mock.call_args.kwargs["local_connectors"])
            self.assertIsNone(run_mock.call_args.kwargs["connectors"])

        with mock.patch.dict(os.environ, {"ENABLE_LOCAL_CONNECTORS": "false"}, clear=False):
            with mock.patch("pipeline_v2.run_pipeline_v3") as run_mock_alias:
                rc_alias = pipeline_v2.main(["--connectors", "watchlist,remotar", "--no-enrich", "--no-llm"])
            self.assertEqual(rc_alias, 0)
            self.assertTrue(run_mock_alias.call_args.kwargs["local_connectors"])
            self.assertEqual(run_mock_alias.call_args.kwargs["connectors"], ["ats_watchlist", "remotar"])

            for bad_connectors in ("", " , "):
                with self.subTest(bad_connectors=bad_connectors):
                    with mock.patch("pipeline_v2.run_pipeline_v3") as run_mock_bad:
                        with self.assertRaises(ValueError):
                            pipeline_v2.main(["--connectors", bad_connectors, "--no-enrich", "--no-llm"])
                        run_mock_bad.assert_not_called()

    def test_run_pipeline_v3_connectors_arg_enables_collection_propagates_max_age_days_and_rejects_empty(self):
        fake_summary = {
            "enabled": ["ats_watchlist"],
            "connectors_total": 1,
            "connectors_ok": 1,
            "connectors_failed": 0,
            "total_jobs": 0,
            "fetched_count": 0,
            "skipped_count": 0,
            "errors": [],
            "by_connector": {
                "ats_watchlist": {"ok": True, "jobs": 0, "fetched_count": 0, "skipped_count": 0, "errors": []},
            },
        }
        collector = mock.Mock(return_value=([], fake_summary))

        with tempfile.TemporaryDirectory() as tmpdir:
            payload = pipeline_v2.run_pipeline_v3(
                snapshot=self._base_snapshot(),
                profile_path=EXAMPLE_PROFILE_PATH,
                output_dir=Path(tmpdir) / "out",
                now=REF_NOW,
                max_age_days=14,
                enable_enrichment=False,
                enable_semantic=False,
                connectors=["watchlist"],
                connector_collector=collector,
            )

        collector.assert_called_once()
        self.assertEqual(collector.call_args.args[0], ["ats_watchlist"])
        self.assertEqual(collector.call_args.kwargs["max_age_days"], 14)
        self.assertIn("connectors", payload)

        # String vazia explicita falha com ValueError sem acionar collector
        collector.reset_mock()
        with tempfile.TemporaryDirectory() as tmpdir:
            with self.assertRaises(ValueError):
                pipeline_v2.run_pipeline_v3(
                    snapshot=self._base_snapshot(),
                    profile_path=EXAMPLE_PROFILE_PATH,
                    output_dir=Path(tmpdir) / "out_empty",
                    now=REF_NOW,
                    enable_enrichment=False,
                    enable_semantic=False,
                    connectors="",
                    connector_collector=collector,
                )
        collector.assert_not_called()

        # Env ENABLE_LOCAL_CONNECTORS=true ativa coleta quando local_connectors/connectors nao sao informados
        collector.reset_mock()
        with tempfile.TemporaryDirectory() as tmpdir:
            with mock.patch.dict(os.environ, {"ENABLE_LOCAL_CONNECTORS": "true"}, clear=False):
                pipeline_v2.run_pipeline_v3(
                    snapshot=self._base_snapshot(),
                    profile_path=EXAMPLE_PROFILE_PATH,
                    output_dir=Path(tmpdir) / "out_env_on",
                    now=REF_NOW,
                    enable_enrichment=False,
                    enable_semantic=False,
                    connector_collector=collector,
                )
        collector.assert_called_once()
        self.assertIsNone(collector.call_args.args[0])
        self.assertEqual(collector.call_args.kwargs["max_age_days"], 7)

    def test_e2e_real_local_connector_collector_dedups_blocks_hard_gate_and_scores_eligible(self):
        class _FakeHTTPResponse:
            def __init__(self, body: bytes, status: int = 200):
                self._body = body
                self.status = status
                self.headers = {"Content-Type": "application/json; charset=utf-8"}

            def read(self, amt: int = -1) -> bytes:
                if amt is None or amt < 0:
                    return self._body
                return self._body[:amt]

            def getcode(self) -> int:
                return self.status

            def close(self) -> None:
                return None

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

        remotar_api_payload = {
            "data": [
                {
                    "id": "dup-1001",
                    "title": "Analista de Suporte N2 - Cartoes",
                    "company": {"name": "BaseSnapCo"},
                    "externalLink": "https://basesnap.gupy.io/jobs/1001?utm_source=mcp",
                    "workModel": "remote",
                    "location": "Brasil",
                    "country": "BR",
                    "isRemote": True,
                    "publishedAt": "2026-12-06T10:30:00-03:00",
                    "description": STRONG_REMOTE_DESC,
                    "tags": ["SQL", "Oracle", "APIs REST", "Splunk", "ITIL"],
                },
                {
                    "id": "eng-88801",
                    "title": "Analista de Suporte N2 - Meios de Pagamento",
                    "company": {"name": "GlobalEnglishPay"},
                    "externalLink": "https://remotar.com.br/job/88801/suporte-n2-global",
                    "workModel": "remote",
                    "location": "Brasil",
                    "country": "BR",
                    "isRemote": True,
                    "publishedAt": "2026-12-06T11:00:00-03:00",
                    "description": (
                        "Requisitos obrigatorios: Ingles fluente obrigatorio para reunioes diarias "
                        "com o time global. " + STRONG_REMOTE_DESC
                    ),
                    "tags": ["SQL", "Oracle", "APIs REST", "Splunk"],
                },
                {
                    "id": "good-88802",
                    "title": "Analista de Suporte N2 - Operacoes de Cartoes",
                    "company": {"name": "RemotarPayBR"},
                    "externalLink": "https://remotar.com.br/job/88802/suporte-n2-cartoes-br",
                    "workModel": "remote",
                    "location": "Brasil",
                    "country": "BR",
                    "isRemote": True,
                    "publishedAt": "2026-12-06T12:00:00-03:00",
                    "description": STRONG_REMOTE_DESC,
                    "tags": ["SQL", "Oracle", "APIs REST", "Splunk", "Datadog", "ITIL"],
                },
            ]
        }
        payload_bytes = json.dumps(remotar_api_payload, ensure_ascii=False).encode("utf-8")

        def _fake_urlopen(req, timeout=12):
            return _FakeHTTPResponse(payload_bytes, status=200)

        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir) / "out_e2e_real"
            with mock.patch("enrichment.safe_urlopen", side_effect=_fake_urlopen):
                # Usa connectors.collect_local_connector_jobs REAL (sem mock de connector_collector!)
                payload = pipeline_v2.run_pipeline_v3(
                    snapshot=self._base_snapshot(),
                    profile_path=EXAMPLE_PROFILE_PATH,
                    output_dir=out_dir,
                    now=REF_NOW,
                    min_score=70,
                    enable_enrichment=False,
                    enable_semantic=False,
                    connectors="remotar",
                )

        self.assertIn("connectors", payload)
        self.assertEqual(payload["connectors"]["enabled"], ["remotar"])
        self.assertEqual(payload["connectors"]["connectors_ok"], 1)
        self.assertEqual(payload["connectors"]["total_jobs"], 3)

        # Duplicata (?utm_source=mcp) foi deduplicada contra a vaga 1001 do snapshot
        urls = [job["url"] for job in payload["jobs"]]
        self.assertEqual(len(urls), 2)
        self.assertIn("https://basesnap.gupy.io/jobs/1001", urls)
        self.assertIn("https://remotar.com.br/job/88802/suporte-n2-cartoes-br", urls)
        self.assertNotIn("https://basesnap.gupy.io/jobs/1001?utm_source=mcp", urls)

        # Vaga com ingles fluente foi bloqueada pelo Hard Gate
        self.assertNotIn("https://remotar.com.br/job/88801/suporte-n2-global", urls)
        self.assertGreaterEqual(payload["hard_gate"]["blocked"], 1)
        self.assertIn("hc_idioma_obrigatorio", payload["hard_gate"]["by_rule"])

        # Vaga boa PT-BR foi pontuada >= 70%
        remotar_job = next(j for j in payload["jobs"] if j["company"] == "RemotarPayBR")
        self.assertGreaterEqual(remotar_job["score"], 70)
        self.assertEqual(remotar_job["section"], "remoto_br")


class CrmCliTests(unittest.TestCase):
    def test_bootstrap_imports_lists_idempotently_and_supports_json_and_flags(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            db_path = tmp / "radar.sqlite3"
            bl_path = tmp / "master_blacklist_urls.json"
            seen_path = tmp / "all_seen_urls.json"
            bl_path.write_text(
                json.dumps([
                    "https://empresa.gupy.io/jobs/123456/?utm_source=x",
                    "https://www.linkedin.com/jobs/view/99887766/",
                ]),
                encoding="utf-8",
            )
            seen_path.write_text(
                json.dumps([
                    "https://empresa.gupy.io/jobs/123456",
                    "https://outro.inhire.app/vagas/123e4567-e89b-12d3-a456-426614174000",
                ]),
                encoding="utf-8",
            )

            rc1, out1, err1 = _run_cli([
                "--db-path",
                str(db_path),
                "--json",
                "bootstrap",
                "--blacklist",
                str(bl_path),
                "--seen",
                str(seen_path),
            ])
            self.assertEqual(rc1, 0, err1)
            data1 = json.loads(out1)
            self.assertEqual(data1["files_processed"], 2)
            self.assertEqual(data1["urls_read"], 4)
            self.assertEqual(data1["skipped_invalid_entries"], 0)
            self.assertGreater(data1["keys_inserted"], 0)

            # 2a execucao idempotente em modo PT-BR
            rc2, out2, err2 = _run_cli([
                "--db-path",
                str(db_path),
                "bootstrap",
                "--blacklist",
                str(bl_path),
                "--seen",
                str(seen_path),
            ])
            self.assertEqual(rc2, 0, err2)
            self.assertIn("files_processed", out2)
            self.assertIn("keys_inserted", out2)

            # --missing-ok com arquivo ausente nao falha
            rc3, out3, err3 = _run_cli([
                "--db-path",
                str(db_path),
                "--json",
                "bootstrap",
                "--blacklist",
                str(tmp / "nao_existe.json"),
                "--missing-ok",
            ])
            self.assertEqual(rc3, 0, err3)
            self.assertEqual(json.loads(out3)["files_processed"], 0)

            # --non-strict rejeita arquivo invalido sem derrubar
            bad_path = tmp / "bad_blacklist.json"
            bad_path.write_text('{"nao": "eh_lista"}', encoding="utf-8")
            rc4, out4, err4 = _run_cli([
                "--db-path",
                str(db_path),
                "--json",
                "bootstrap",
                "--blacklist",
                str(bad_path),
                "--non-strict",
            ])
            self.assertEqual(rc4, 0, err4)
            self.assertEqual(len(json.loads(out4)["rejected_files"]), 1)

            # Sem --blacklist nem --seen -> erro claro com exit code != 0
            rc_err, _, err_msg = _run_cli(["--db-path", str(db_path), "bootstrap"])
            self.assertNotEqual(rc_err, 0)
            self.assertTrue(err_msg.strip())

    def test_search_subcommand_json_human_raw_fts_and_limit_clamp(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "radar.sqlite3"
            _seed_sample_store(db_path)

            rc, out, err = _run_cli([
                "--db-path",
                str(db_path),
                "--json",
                "search",
                "Cartoes",
                "--limit",
                "5000",
            ])
            self.assertEqual(rc, 0, err)
            payload = json.loads(out)
            self.assertEqual(payload["limit"], 1000)
            self.assertEqual(payload["count"], 1)
            row = payload["results"][0]
            for field in ("job_key", "title", "company", "last_score", "track_winner", "liveness_status", "url_norm"):
                self.assertIn(field, row)
            self.assertEqual(row["company"], "FintechPay")
            self.assertEqual(row["track_winner"], "A")

            # Modo legivel PT-BR e --raw-fts + --json apos subcomando
            rc_human, out_human, err_human = _run_cli([
                "--db",
                str(db_path),
                "search",
                "Sustentacao",
                "--limit",
                "0",
            ])
            self.assertEqual(rc_human, 0, err_human)
            self.assertIn("BankCore", out_human)
            self.assertIn("https://bankcore.gupy.io/jobs/5551112", out_human)

            rc_raw, out_raw, err_raw = _run_cli([
                "search",
                "title:Cartoes OR company:BankCore",
                "--raw-fts",
                "--db-path",
                str(db_path),
                "--json",
            ])
            self.assertEqual(rc_raw, 0, err_raw)
            self.assertGreaterEqual(json.loads(out_raw)["count"], 2)

    def test_set_status_and_list_subcommands_and_error_validation(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "radar.sqlite3"
            keys = _seed_sample_store(db_path)

            rc_set, out_set, err_set = _run_cli([
                "--db",
                str(db_path),
                "set-status",
                keys["cards_key"],
                "aplicada",
                "--track",
                "A",
                "--note",
                "Enviado via Gupy",
                "--json",
            ])
            self.assertEqual(rc_set, 0, err_set)
            saved = json.loads(out_set)
            self.assertEqual(saved["job_key"], keys["cards_key"])
            self.assertEqual(saved["status"], "aplicada")
            self.assertEqual(saved["track_used"], "A")
            self.assertEqual(saved["note"], "Enviado via Gupy")

            # Segunda vaga salva
            rc_set2, _, err_set2 = _run_cli([
                "--db-path",
                str(db_path),
                "set-status",
                keys["sust_key"],
                "salva",
                "--track",
                "B",
            ])
            self.assertEqual(rc_set2, 0, err_set2)

            # list filtrando por status aplicada
            rc_list, out_list, err_list = _run_cli([
                "--db",
                str(db_path),
                "list",
                "--status",
                "aplicada",
                "--json",
            ])
            self.assertEqual(rc_list, 0, err_list)
            listed = json.loads(out_list)
            self.assertEqual(listed["count"], 1)
            self.assertEqual(listed["applications"][0]["job_key"], keys["cards_key"])
            self.assertEqual(listed["applications"][0]["track_used"], "A")

            # list sem filtro em formato PT-BR
            rc_all, out_all, err_all = _run_cli(["--db-path", str(db_path), "list"])
            self.assertEqual(rc_all, 0, err_all)
            self.assertIn("FintechPay", out_all)
            self.assertIn("BankCore", out_all)

            # Erro: job_key inexistente
            rc_missing, _, err_missing = _run_cli([
                "--db-path",
                str(db_path),
                "set-status",
                "empresa_inexistente|cargo_inexistente",
                "aplicada",
            ])
            self.assertNotEqual(rc_missing, 0)
            self.assertIn("não encontrado", err_missing.lower())

            # Erro: status invalido
            rc_bad_st, _, err_bad_st = _run_cli([
                "--db-path",
                str(db_path),
                "set-status",
                keys["cards_key"],
                "contratado_invalido",
            ])
            self.assertNotEqual(rc_bad_st, 0)
            self.assertTrue(err_bad_st.strip())

            # Erro: trilha invalida
            rc_bad_tr, _, err_bad_tr = _run_cli([
                "--db-path",
                str(db_path),
                "set-status",
                keys["cards_key"],
                "aplicada",
                "--track",
                "Z",
            ])
            self.assertNotEqual(rc_bad_tr, 0)
            self.assertTrue(err_bad_tr.strip())

    def test_repost_report_gate_report_and_stats_subcommands(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "radar.sqlite3"
            keys = _seed_sample_store(db_path)

            # repost-report com --min-seen 2 traz FintechPay (flagged) e BankCore (seen_count=2)
            rc_rep, out_rep, err_rep = _run_cli([
                "--db-path",
                str(db_path),
                "--json",
                "repost-report",
                "--min-seen",
                "2",
            ])
            self.assertEqual(rc_rep, 0, err_rep)
            rep_data = json.loads(out_rep)
            self.assertEqual(rep_data["count"], 2)
            first = rep_data["reposts"][0]
            for field in ("first_published_at", "last_published_at", "seen_count", "repost_count", "is_repost"):
                self.assertIn(field, first)
            self.assertEqual(first["job_key"], keys["cards_key"])
            self.assertEqual(first["first_published_at"], "2026-11-10")
            self.assertEqual(first["last_published_at"], "2026-12-06")
            self.assertTrue(first["is_repost"])

            # --only-flagged traz somente FintechPay
            rc_flag, out_flag, err_flag = _run_cli([
                "--db-path",
                str(db_path),
                "--json",
                "repost-report",
                "--only-flagged",
            ])
            self.assertEqual(rc_flag, 0, err_flag)
            flag_data = json.loads(out_flag)
            self.assertEqual(flag_data["count"], 1)
            self.assertEqual(flag_data["reposts"][0]["company"], "FintechPay")

            # gate-report filtrado por rule_id
            rc_gate, out_gate, err_gate = _run_cli([
                "--db-path",
                str(db_path),
                "--json",
                "gate-report",
                "--rule",
                "hc_modalidade_inelegivel",
            ])
            self.assertEqual(rc_gate, 0, err_gate)
            gate_data = json.loads(out_gate)
            self.assertEqual(gate_data["count"], 1)
            rej = gate_data["rejections"][0]
            for field in ("rule_id", "span", "reason", "title", "company"):
                self.assertIn(field, rej)
            self.assertEqual(rej["rule_id"], "hc_modalidade_inelegivel")
            self.assertIn("hibrida em Sao Paulo", rej["span"])

            # gate-report completo em modo legivel
            rc_gate_all, out_gate_all, err_gate_all = _run_cli([
                "--db-path",
                str(db_path),
                "gate-report",
            ])
            self.assertEqual(rc_gate_all, 0, err_gate_all)
            self.assertIn("hc_modalidade_inelegivel", out_gate_all)
            self.assertIn("hc_idioma_obrigatorio", out_gate_all)

            # stats JSON e legivel
            rc_st, out_st, err_st = _run_cli([
                "--db-path",
                str(db_path),
                "--json",
                "stats",
            ])
            self.assertEqual(rc_st, 0, err_st)
            st_data = json.loads(out_st)
            for field in ("seen_urls", "job_history", "reposts", "gate_audit_log", "applications"):
                self.assertIn(field, st_data)
            self.assertEqual(st_data["job_history"], 4)
            self.assertEqual(st_data["reposts"], 1)
            self.assertEqual(st_data["gate_audit_log"], 2)

            rc_st_h, out_st_h, err_st_h = _run_cli(["--db-path", str(db_path), "stats"])
            self.assertEqual(rc_st_h, 0, err_st_h)
            self.assertIn("job_history", out_st_h)
            self.assertIn("gate_audit_log", out_st_h)

    def test_empty_db_outputs_cleanly_and_invalid_list_status_or_missing_file_returns_nonzero(self):
        import crm_cli

        self.assertEqual(Path(crm_cli.build_arg_parser().parse_args(["stats"]).db_path), Path("data") / "radar.sqlite3")

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "empty.sqlite3"

            rc_s, out_s, _ = _run_cli(["--db-path", str(db_path), "search", "nada"])
            self.assertEqual(rc_s, 0)
            self.assertIn("Nenhuma vaga", out_s)

            rc_l, out_l, _ = _run_cli(["--db-path", str(db_path), "list"])
            self.assertEqual(rc_l, 0)
            self.assertIn("Nenhuma candidatura", out_l)

            rc_r, out_r, _ = _run_cli(["--db-path", str(db_path), "repost-report"])
            self.assertEqual(rc_r, 0)
            self.assertIn("Nenhuma vaga", out_r)

            rc_g, out_g, _ = _run_cli(["--db-path", str(db_path), "gate-report"])
            self.assertEqual(rc_g, 0)
            self.assertIn("Nenhuma rejeição", out_g)

            rc_bad_list, _, err_bad_list = _run_cli(["--db-path", str(db_path), "list", "--status", "invalido"])
            self.assertNotEqual(rc_bad_list, 0)
            self.assertTrue(err_bad_list.strip())

            rc_missing_file, _, err_missing_file = _run_cli([
                "--db-path",
                str(db_path),
                "bootstrap",
                "--blacklist",
                str(Path(tmpdir) / "nao_existe.json"),
            ])
            self.assertNotEqual(rc_missing_file, 0)
            self.assertTrue(err_missing_file.strip())
            self.assertNotIn(tmpdir, err_missing_file)

    def test_db_path_rejects_empty_and_protected_docs_or_git_paths(self):
        for empty_db in ("", "   "):
            with self.subTest(db_path=empty_db):
                rc, _, err = _run_cli(["--db-path", empty_db, "stats"])
                self.assertEqual(rc, 1)
                self.assertTrue(err.strip())
                self.assertNotIn("Traceback", err)

        protected_paths = [
            ROOT / "docs",
            ROOT / "docs" / "radar.sqlite3",
            ROOT / ".git",
            ROOT / ".git" / "radar.sqlite3",
            ROOT / "data" / ".." / "docs" / "leak.sqlite3",
            ROOT / "data" / ".." / ".git" / "leak.sqlite3",
        ]
        for bad_path in protected_paths:
            with self.subTest(bad_path=str(bad_path)):
                rc, _, err = _run_cli(["--db-path", str(bad_path), "stats"])
                self.assertEqual(rc, 1)
                self.assertTrue(err.strip())
                self.assertNotIn("Traceback", err)
                self.assertNotIn(str(ROOT), err)

    def test_cli_catches_sqlite_and_os_errors_sanitizing_stderr_without_traceback(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            corrupt_db = tmp / "corrupt.sqlite3"
            corrupt_db.write_bytes(b"NOT_A_VALID_SQLITE_FILE_HEADER_1234567890" * 4)

            # Abertura de banco corrompido -> rc=1, mensagem sanitizada, sem traceback
            rc_corrupt, _, err_corrupt = _run_cli(["--db-path", str(corrupt_db), "stats"])
            self.assertEqual(rc_corrupt, 1)
            self.assertTrue(err_corrupt.strip())
            self.assertNotIn("Traceback", err_corrupt)
            self.assertNotIn(str(tmp), err_corrupt)

            # Passar diretorio existente como --db-path -> rc=1, sanitizado
            rc_dir, _, err_dir = _run_cli(["--db-path", str(tmp), "stats"])
            self.assertEqual(rc_dir, 1)
            self.assertTrue(err_dir.strip())
            self.assertNotIn("Traceback", err_dir)
            self.assertNotIn(str(tmp), err_dir)

            # Erro sqlite3/OSError propagado durante execucao de cada subcomando -> rc=1 sanitizado
            valid_db = tmp / "valid.sqlite3"
            _seed_sample_store(valid_db)
            synthetic_local_path = "C:" + "\\" + "Users" + "\\" + "LocalTestUser" + "\\secret\\file.db"
            subcommand_cases = [
                ("search_fts", ["search", "Cartoes"]),
                ("list_applications", ["list"]),
                ("list_reposts", ["repost-report"]),
                ("list_gate_rejections", ["gate-report"]),
                ("stats", ["stats"]),
                ("set_application_status", ["set-status", "k1", "aplicada"]),
                ("bootstrap_historical_lists", ["bootstrap", "--seen", str(tmp / "seen.json")]),
            ]
            for method_name, argv_tail in subcommand_cases:
                with self.subTest(method=method_name):
                    with mock.patch.object(
                        dedup_store.RadarStore,
                        method_name,
                        side_effect=sqlite3.OperationalError(f"disk I/O error at {synthetic_local_path}"),
                    ):
                        rc_sub, _, err_sub = _run_cli(["--db-path", str(valid_db), *argv_tail])
                    self.assertEqual(rc_sub, 1)
                    self.assertTrue(err_sub.strip())
                    self.assertNotIn("Traceback", err_sub)
                    self.assertNotIn("LocalTestUser", err_sub)


if __name__ == "__main__":
    unittest.main()
