import io
import json
import os
import sys
import threading
import time
import unittest
from datetime import date, datetime, timezone
from email.message import Message
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import enrichment
import hard_gate
import pipeline
import profile_loader


class _FakeHTTPResponse:
    """Fake de resposta HTTP deterministico com rastreamento de close()."""

    def __init__(self, body: bytes, status: int = 200, headers: dict[str, str] | None = None):
        self._buf = io.BytesIO(body)
        self.status = status
        msg = Message()
        for key, value in (headers or {"Content-Type": "application/json; charset=utf-8"}).items():
            msg[key] = value
        self.headers = msg
        self.closed = False

    def read(self, amt: int = -1) -> bytes:
        return self._buf.read(amt)

    def getcode(self) -> int:
        return self.status

    def close(self) -> None:
        self.closed = True
        self._buf.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


class _TrackedHTTPError(HTTPError):
    """HTTPError que rastreia fechamento obrigatorio do stream."""

    def __init__(self, url: str, code: int, msg: str, headers: dict[str, str] | None = None, body: bytes = b""):
        hdrs = Message()
        for key, value in (headers or {}).items():
            hdrs[key] = value
        fp = io.BytesIO(body)
        super().__init__(url, code, msg, hdrs, fp)
        self.closed = False

    def close(self) -> None:
        self.closed = True
        super().close()


class TestConnectorsBase(unittest.TestCase):
    def test_default_surgical_queries_cover_support_and_payments(self):
        from connectors.base import DEFAULT_SURGICAL_QUERIES

        expected = (
            "Analista de Suporte N2",
            "Sustentação de Sistemas",
            "Application Support",
            "Production Support",
            "Service Desk",
            "Suporte Técnico Cartões Pagamentos",
            "TechOps",
            "Incident Manager",
            "Analista Funcional",
            "Monitoramento NOC",
            "Technical Support Engineer",
        )
        self.assertEqual(DEFAULT_SURGICAL_QUERIES, expected)

    def test_connector_result_is_frozen_and_supports_defaults(self):
        from connectors.base import ConnectorResult

        res = ConnectorResult(connector="demo", jobs=[], errors=["timeout"])
        self.assertEqual(res.connector, "demo")
        self.assertEqual(res.jobs, [])
        self.assertEqual(res.errors, ["timeout"])
        self.assertEqual(res.fetched_count, 0)
        self.assertEqual(res.skipped_count, 0)
        with self.assertRaises(Exception):
            res.connector = "mutated"  # type: ignore[misc]

    def test_normalize_connector_job_cleans_html_and_enforces_safe_url(self):
        from connectors.base import normalize_connector_job

        raw_valid = {
            "id": "abc-123",
            "title": "  Analista de Suporte N2 — Cartões  ",
            "company": "Fintech Segura",
            "url": "https://fintech.example.com/jobs/123",
            "work_model": "Home Office",
            "city": "João Pessoa",
            "state": "PB",
            "country": "BR",
            "market": "BR",
            "published_date": date(2026, 12, 5),
            "vacancy_type": "vacancy_type_effective",
            "pcd": False,
            "skills": "SQL, Oracle, APIs REST, SQL",
            "contract_types": "CLT",
            "description": (
                "<header>Trabalhe Conosco</header>"
                "<main><p>Atuação em suporte N2 de cartões com SQL, Oracle e Splunk.</p></main>"
                "<footer>Candidatar-me agora</footer>"
            ),
        }
        job = normalize_connector_job(raw_valid, source="gupy_mcp")
        self.assertIsNotNone(job)
        assert job is not None
        self.assertEqual(job["title"], "Analista de Suporte N2 — Cartões")
        self.assertEqual(job["source"], "gupy_mcp")
        self.assertEqual(job["work_model"], "remote")
        self.assertEqual(job["city"], "João Pessoa")
        self.assertEqual(job["state"], "PB")
        self.assertEqual(job["country"], "BR")
        self.assertEqual(job["market"], "BR")
        self.assertEqual(job["published_date"], "2026-12-05")
        self.assertEqual(job["vacancy_type"], "vacancy_type_effective")
        self.assertFalse(job["pcd"])
        self.assertEqual(job["skills"], ["SQL", "Oracle", "APIs REST"])
        self.assertEqual(job["contract_types"], ["CLT"])
        self.assertIn("suporte N2 de cartões", job["description"])
        self.assertNotIn("<p>", job["description"])
        self.assertNotIn("Trabalhe Conosco", job["description"])

        # Rejeita titulo vazio e URLs inseguras
        self.assertIsNone(normalize_connector_job({"title": "   ", "url": "https://ok.example/1"}, source="x"))
        self.assertIsNone(normalize_connector_job({"title": "Suporte N2", "url": "javascript:alert(1)"}, source="x"))
        self.assertIsNone(normalize_connector_job({"title": "Suporte N2", "url": "file:///etc/passwd"}, source="x"))

    def test_safe_fetch_json_uses_safe_urlopen_enforces_max_bytes_and_closes_resources(self):
        from connectors.base import safe_fetch_json

        # 1. Usa enrichment.safe_urlopen quando opener=None e fecha response
        resp_ok = _FakeHTTPResponse(json.dumps({"ok": True, "items": [1, 2]}).encode("utf-8"))
        with mock.patch.object(enrichment, "safe_urlopen", return_value=resp_ok) as patched_open:
            data = safe_fetch_json("https://api.example.com/jobs", timeout=9, max_bytes=4096)
        self.assertEqual(data, {"ok": True, "items": [1, 2]})
        self.assertTrue(resp_ok.closed)
        self.assertEqual(patched_open.call_count, 1)
        self.assertEqual(patched_open.call_args.kwargs.get("timeout"), 9)

        # 2. Bloqueia URL insegura antes de abrir rede
        with self.assertRaises(ValueError):
            safe_fetch_json("file:///etc/passwd", opener=lambda req, timeout=12: resp_ok)

        # 3. Bloqueia payload acima de max_bytes e fecha response mesmo assim
        resp_big = _FakeHTTPResponse(b'{"data": "' + (b"x" * 200) + b'"}')
        with self.assertRaises(ValueError):
            safe_fetch_json("https://api.example.com/big", max_bytes=64, opener=lambda req, timeout=12: resp_big)
        self.assertTrue(resp_big.closed)

        # 4. Fecha HTTPError ao propagar falha
        err = _TrackedHTTPError("https://api.example.com/fail", 503, "Service Unavailable")

        def _raising_opener(req, timeout=12):
            raise err

        with self.assertRaises(HTTPError):
            safe_fetch_json("https://api.example.com/fail", opener=_raising_opener)
        self.assertTrue(err.closed)

    def test_run_connectors_safely_isolates_connector_exceptions(self):
        from connectors.base import ConnectorResult, normalize_connector_job, run_connectors_safely

        job = normalize_connector_job(
            {
                "title": "Analista de Suporte N2",
                "company": "Empresa Boa",
                "url": "https://empresa.example.com/jobs/1",
                "work_model": "remote",
            },
            source="ok_conn",
        )
        assert job is not None

        def conn_ok() -> ConnectorResult:
            return ConnectorResult(
                connector="ok_conn",
                jobs=[job],
                errors=[],
                fetched_count=2,
                skipped_count=1,
            )

        def conn_boom() -> ConnectorResult:
            raise RuntimeError("Falha de rede com Bearer ghp_SECRETTOKEN12345")

        def conn_partial() -> ConnectorResult:
            return ConnectorResult(
                connector="partial_conn",
                jobs=[],
                errors=["Timeout em 1 query"],
                fetched_count=0,
                skipped_count=0,
            )

        jobs, summary = run_connectors_safely([conn_ok, conn_boom, conn_partial])
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["title"], "Analista de Suporte N2")
        self.assertEqual(summary["connectors_total"], 3)
        self.assertEqual(summary["connectors_ok"], 1)
        self.assertEqual(summary["connectors_failed"], 2)
        self.assertEqual(summary["total_jobs"], 1)
        self.assertIn("ok_conn", summary["by_connector"])
        self.assertIn("conn_boom", summary["by_connector"])
        self.assertIn("partial_conn", summary["by_connector"])
        # Segredo nunca deve vazar nos erros sumarizados
        joined_errors = " ".join(summary["errors"])
        self.assertNotIn("ghp_SECRETTOKEN12345", joined_errors)

    def test_normalize_work_model_prioritizes_hybrid_and_onsite_before_remote(self):
        from connectors.base import normalize_connector_job

        cases = [
            ("Híbrido (2x home office / 3x presencial)", "hybrid"),
            ("Hybrid / Remote 2 days", "hybrid"),
            ("Presencial (não remoto)", "onsite"),
            ("On-site (no remote)", "onsite"),
            ("Não remoto", "onsite"),
            ("Home Office", "remote"),
        ]
        for raw_wm, expected in cases:
            job = normalize_connector_job(
                {
                    "title": "Analista de Suporte N2",
                    "url": "https://empresa.example.com/jobs/wm",
                    "work_model": raw_wm,
                },
                source="demo",
            )
            assert job is not None
            self.assertEqual(job["work_model"], expected, msg=f"Falha para {raw_wm!r}")

        # Mesmo no campo booleano/string 'remote', hybrid/onsite vencem remote
        for raw_remote, expected in (
            ("Presencial (não remoto)", "onsite"),
            ("Hybrid / Remote", "hybrid"),
        ):
            job = normalize_connector_job(
                {
                    "title": "Analista de Suporte N2",
                    "url": "https://empresa.example.com/jobs/wm2",
                    "remote": raw_remote,
                },
                source="demo",
            )
            assert job is not None
            self.assertEqual(job["work_model"], expected)

    def test_sanitize_error_redacts_secrets_before_truncation_and_strips_controls(self):
        from connectors.base import sanitize_error

        custom_secret = "tok_internal_9876543210_SUPERSECRET"
        # Posiciona o segredo cruzando a fronteira de truncamento (max_len=220)
        msg = ("Falha ao consultar endpoint\r\n\t" + ("a" * 170) + f" token={custom_secret} fim")
        with mock.patch.object(
            enrichment,
            "_sanitize_error_text",
            side_effect=AssertionError("Nao deve depender de enrichment._sanitize_error_text"),
        ):
            cleaned = sanitize_error(msg, max_len=220, secrets=(custom_secret,))

        self.assertLessEqual(len(cleaned), 220)
        self.assertNotIn(custom_secret, cleaned)
        self.assertNotIn("tok_internal_", cleaned)
        self.assertNotIn("SUPERSECRET", cleaned)
        self.assertIn("<redacted>", cleaned)
        self.assertNotIn("\r", cleaned)
        self.assertNotIn("\n", cleaned)
        self.assertNotIn("\t", cleaned)

        url_err = sanitize_error("Erro em https://user:pass@api.example.com/v1?api_key=abc#frag\nlinha2")
        self.assertNotIn("user:pass", url_err)
        self.assertNotIn("api_key=abc", url_err)
        self.assertNotIn("\n", url_err)

    def test_clean_description_unescapes_html_entities_without_tags(self):
        from connectors.base import normalize_connector_job

        job = normalize_connector_job(
            {
                "title": "Analista de Suporte N2",
                "url": "https://empresa.example.com/jobs/desc",
                "description": "APIs REST &amp; Webhooks&nbsp;em &quot;Cartões&quot;\n\nSQL &amp; Oracle",
            },
            source="demo",
        )
        assert job is not None
        self.assertIn('APIs REST & Webhooks em "Cartões"', job["description"])
        self.assertIn("SQL & Oracle", job["description"])
        self.assertNotIn("&amp;", job["description"])
        self.assertNotIn("&nbsp;", job["description"])
        self.assertNotIn("\xa0", job["description"])

    def test_safe_fetch_raw_validates_timeout_and_supports_opener_director(self):
        from connectors.base import safe_fetch_raw

        resp = _FakeHTTPResponse(b'{"ok": true}')
        for bad_timeout in (0, -1, float("nan"), float("inf"), float("-inf"), True):
            with self.assertRaises(ValueError, msg=f"timeout invalido devia falhar: {bad_timeout!r}"):
                safe_fetch_raw("https://api.example.com/jobs", timeout=bad_timeout, opener=lambda r, timeout=12: resp)

        class _FakeOpenerDirector:
            def __init__(self, response):
                self._response = response
                self.seen = []

            def open(self, req, timeout=12):
                self.seen.append((req.full_url, timeout))
                return self._response

        director = _FakeOpenerDirector(resp)
        payload, headers, status = safe_fetch_raw("https://api.example.com/jobs", timeout=7, opener=director)
        self.assertEqual(payload, b'{"ok": true}')
        self.assertEqual(status, 200)
        self.assertIn("application/json", headers.get("content-type", ""))
        self.assertTrue(resp.closed)
        self.assertEqual(director.seen, [("https://api.example.com/jobs", 7)])

    def test_is_missing_value_handles_pandas_na_and_non_finite_floats(self):
        from connectors.base import is_missing_value

        class NAType:
            pass

        class _StrNA:
            def __str__(self):
                return "<NA>"

        for missing in (None, "", "  ", "<NA>", float("nan"), float("inf"), float("-inf"), NAType(), _StrNA()):
            self.assertTrue(is_missing_value(missing), msg=f"Devia ser missing: {missing!r}")

        for present in (0, False, 1.5, "SQL", "0"):
            self.assertFalse(is_missing_value(present), msg=f"Nao devia ser missing: {present!r}")

    def test_job_connector_protocol_run_connectors_alias_and_duplicate_exception_names(self):
        from connectors.base import JobConnector, run_connectors, run_connectors_safely

        self.assertIs(run_connectors, run_connectors_safely)

        class _ProtoConnector:
            name = "proto_demo"

            def fetch(self, limit: int = 50):
                return [
                    {
                        "title": "Analista de Suporte N2",
                        "url": "https://empresa.example.com/jobs/proto",
                    }
                ]

        self.assertIsInstance(_ProtoConnector(), JobConnector)

        def _boom_1():
            raise RuntimeError("boom 1")

        def _boom_2():
            raise RuntimeError("boom 2")

        _boom_1.connector_name = "dup_fail"
        _boom_2.connector_name = "dup_fail"

        jobs, summary = run_connectors([_boom_1, _boom_2])
        self.assertEqual(jobs, [])
        self.assertEqual(summary["connectors_total"], 2)
        self.assertEqual(summary["connectors_failed"], 2)
        self.assertEqual(len(summary["by_connector"]), 2)
        self.assertIn("dup_fail", summary["by_connector"])
        self.assertTrue(any(k.startswith("dup_fail#") for k in summary["by_connector"]))

    def test_run_connectors_safely_runs_in_parallel_preserving_input_order_and_isolation(self):
        from connectors.base import ConnectorResult, normalize_connector_job, run_connectors_safely

        barrier = threading.Barrier(3, timeout=3.0)
        main_tid = threading.get_ident()
        seen_tids: list[int] = []
        tid_lock = threading.Lock()

        def _make_job(idx: int, src: str) -> dict:
            job = normalize_connector_job(
                {
                    "title": f"Analista de Suporte N2 {idx}",
                    "company": f"Empresa {idx}",
                    "url": f"https://empresa{idx}.example.com/jobs/{idx}",
                    "work_model": "remote",
                },
                source=src,
            )
            assert job is not None
            return job

        def conn_first_slow() -> ConnectorResult:
            with tid_lock:
                seen_tids.append(threading.get_ident())
            barrier.wait()
            time.sleep(0.05)
            return ConnectorResult(connector="first_slow", jobs=[_make_job(1, "first_slow")], fetched_count=1)

        def conn_second_boom() -> ConnectorResult:
            with tid_lock:
                seen_tids.append(threading.get_ident())
            barrier.wait()
            raise RuntimeError("Falha concorrente isolada")

        def conn_third_fast() -> ConnectorResult:
            with tid_lock:
                seen_tids.append(threading.get_ident())
            barrier.wait()
            return ConnectorResult(connector="third_fast", jobs=[_make_job(3, "third_fast")], fetched_count=1)

        # Se fosse sequencial, barrier.wait() daria BrokenBarrierError por timeout
        jobs, summary = run_connectors_safely(
            [conn_first_slow, conn_second_boom, conn_third_fast],
            parallel=True,
            max_workers=5,
        )
        self.assertEqual([j["source"] for j in jobs], ["first_slow", "third_fast"])
        self.assertEqual(list(summary["by_connector"].keys()), ["first_slow", "conn_second_boom", "third_fast"])
        self.assertEqual(summary["connectors_total"], 3)
        self.assertEqual(summary["connectors_ok"], 2)
        self.assertEqual(summary["connectors_failed"], 1)
        self.assertEqual(len(summary["errors"]), 1)
        self.assertIn("conn_second_boom", summary["errors"][0])

        # Modo parallel=False executa sequencialmente na thread chamadora preservando o mesmo contrato
        seq_tids: list[int] = []

        def seq_a() -> ConnectorResult:
            seq_tids.append(threading.get_ident())
            return ConnectorResult(connector="seq_a", jobs=[_make_job(10, "seq_a")], fetched_count=1)

        def seq_b() -> ConnectorResult:
            seq_tids.append(threading.get_ident())
            return ConnectorResult(connector="seq_b", jobs=[_make_job(11, "seq_b")], fetched_count=1)

        seq_jobs, seq_summary = run_connectors_safely([seq_a, seq_b], parallel=False)
        self.assertEqual(seq_tids, [main_tid, main_tid])
        self.assertEqual([j["source"] for j in seq_jobs], ["seq_a", "seq_b"])
        self.assertEqual(list(seq_summary["by_connector"].keys()), ["seq_a", "seq_b"])


class TestGupyMcpAdapter(unittest.TestCase):
    def _sample_gupy_job(self, **overrides):
        base = {
            "id": 9876543,
            "name": "Analista de Suporte N2 — Cartões",
            "careerPageName": "Fintech Pagamentos",
            "jobUrl": "https://fintech.gupy.io/jobs/9876543",
            "workplaceType": "remote",
            "isRemoteWork": True,
            "type": "vacancy_type_effective",
            "disabilities": False,
            "publishedDate": "2026-12-05T10:00:00.000Z",
            "applicationDeadline": "2026-12-20T23:59:59.000Z",
            "city": "São Paulo",
            "state": "São Paulo",
            "country": "Brasil",
            "description": "<p>Atuação em <b>suporte N2</b> de cartões, SQL, Oracle e APIs REST.</p>",
        }
        base.update(overrides)
        return base

    def test_parse_gupy_mcp_payload_supports_all_envelopes_and_hard_gate_talent_pool(self):
        from connectors.gupy_mcp_adapter import parse_gupy_mcp_payload

        effective = self._sample_gupy_job()
        talent_pool = self._sample_gupy_job(
            id=9876544,
            name="Banco de Talentos — Suporte",
            jobUrl="https://fintech.gupy.io/jobs/9876544",
            type="vacancy_type_talent_pool",
            disabilities=True,
        )
        unsafe = self._sample_gupy_job(id=999, jobUrl="javascript:void(0)")

        envelopes = [
            {"data": {"data": [effective, talent_pool, unsafe]}},
            {"data": [effective, talent_pool]},
            {"jobs": [effective, talent_pool]},
            [effective, talent_pool],
            {
                "jsonrpc": "2.0",
                "id": 1,
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps({"data": [effective, talent_pool]}),
                        }
                    ]
                },
            },
        ]

        for payload in envelopes:
            jobs = parse_gupy_mcp_payload(payload)
            self.assertEqual(len(jobs), 2)
            first, second = jobs[0], jobs[1]
            self.assertEqual(first["source"], "gupy_mcp")
            self.assertEqual(first["title"], "Analista de Suporte N2 — Cartões")
            self.assertEqual(first["company"], "Fintech Pagamentos")
            self.assertEqual(first["work_model"], "remote")
            self.assertEqual(first["vacancy_type"], "vacancy_type_effective")
            self.assertFalse(first["pcd"])
            self.assertEqual(first["published_date"], "2026-12-05T10:00:00.000Z")
            self.assertEqual(first["expires_at"], "2026-12-20T23:59:59.000Z")
            self.assertEqual(first["city"], "São Paulo")
            self.assertEqual(first["state"], "São Paulo")
            self.assertIn("suporte N2", first["description"])
            self.assertNotIn("<p>", first["description"])

            self.assertEqual(second["vacancy_type"], "vacancy_type_talent_pool")
            self.assertTrue(second["pcd"])

        # Valida integracao direta com Hard Gate: vacancy_type_talent_pool deve ser bloqueado
        profile = profile_loader.load_profile(ROOT / "config" / "perfil.example.json")
        parsed_pool = parse_gupy_mcp_payload([talent_pool])[0]
        gate_res = hard_gate.evaluate_hard_gate(parsed_pool, profile, section="remoto_br")
        self.assertFalse(gate_res.passed)
        self.assertTrue(any(v.rule_id == "hc_tipo_vaga_inelegivel" for v in gate_res.violations))

    def test_fetch_gupy_mcp_jobs_live_json_sse_retry_429_and_error_isolation(self):
        from connectors.gupy_mcp_adapter import GUPY_MCP_ENDPOINT, fetch_gupy_mcp_jobs

        job_a = self._sample_gupy_job(id=101, jobUrl="https://empresa.gupy.io/jobs/101")
        job_b = self._sample_gupy_job(
            id=102,
            name="Analista de Sustentação N2",
            jobUrl="https://empresa.gupy.io/jobs/102",
        )
        requests_seen: list[tuple[str, dict]] = []
        sleeps: list[float] = []
        closed_errors: list[_TrackedHTTPError] = []
        closed_responses: list[_FakeHTTPResponse] = []
        call_index = {"n": 0}

        def fake_opener(req: Request, timeout: int = 12):
            call_index["n"] += 1
            body_json = json.loads((req.data or b"{}").decode("utf-8"))
            requests_seen.append((req.full_url, body_json))
            # 1a tentativa da query 1 retorna 429 -> deve fechar HTTPError e fazer retry
            if call_index["n"] == 1:
                err = _TrackedHTTPError(
                    req.full_url,
                    429,
                    "Too Many Requests",
                    headers={"Retry-After": "1"},
                )
                closed_errors.append(err)
                raise err
            # 2a tentativa (retry query 1) retorna JSON direto com job_a
            if call_index["n"] == 2:
                payload = {
                    "jsonrpc": "2.0",
                    "id": body_json["id"],
                    "result": {"content": [{"type": "text", "text": json.dumps({"data": [job_a]})}]},
                }
                resp = _FakeHTTPResponse(
                    json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                )
                closed_responses.append(resp)
                return resp
            # 3a chamada (query 2) retorna SSE text/event-stream com job_a duplicado + job_b novo
            if call_index["n"] == 3:
                sse_obj = {
                    "jsonrpc": "2.0",
                    "id": body_json["id"],
                    "result": {"content": [{"type": "text", "text": json.dumps({"data": [job_a, job_b]})}]},
                }
                sse_body = (
                    ": keep-alive\n\n"
                    "event: message\n"
                    f"data: {json.dumps(sse_obj)}\n\n"
                ).encode("utf-8")
                resp = _FakeHTTPResponse(
                    sse_body,
                    headers={"Content-Type": "text/event-stream; charset=utf-8"},
                )
                closed_responses.append(resp)
                return resp
            # 4a chamada (query 3) falha com TimeoutError -> isolado sem derrubar as anteriores
            raise TimeoutError("timed out")

        result = fetch_gupy_mcp_jobs(
            queries=("Analista de Suporte N2", "Sustentação de Sistemas", "TechOps"),
            limit_per_query=15,
            remote_only=True,
            timeout=10,
            sleep_fn=sleeps.append,
            opener=fake_opener,
        )

        self.assertEqual(result.connector, "gupy_mcp")
        self.assertEqual(len(result.jobs), 2)
        self.assertEqual({j["url"] for j in result.jobs}, {job_a["jobUrl"], job_b["jobUrl"]})
        self.assertEqual(result.fetched_count, 3)
        self.assertEqual(result.skipped_count, 1)  # job_a duplicado na query 2
        self.assertEqual(len(result.errors), 1)
        self.assertIn("TimeoutError", result.errors[0])
        self.assertEqual(len(sleeps), 1)
        self.assertTrue(all(e.closed for e in closed_errors))
        self.assertTrue(all(r.closed for r in closed_responses))
        self.assertTrue(all(url == GUPY_MCP_ENDPOINT for url, _ in requests_seen))
        first_params = requests_seen[0][1]["params"]
        self.assertEqual(first_params["name"], "search_jobs")
        self.assertEqual(first_params["arguments"]["term"], "Analista de Suporte N2")
        self.assertTrue(first_params["arguments"]["isRemote"])
        self.assertEqual(first_params["arguments"]["limit"], 15)
        self.assertEqual(
            first_params["arguments"]["jobTypes"],
            "vacancy_type_effective,vacancy_legal_entity",
        )

    def test_gupy_job_types_parameter_and_parallel_fetch_preserves_order_and_429_retry(self):
        from connectors.gupy_mcp_adapter import fetch_gupy_mcp_jobs

        # 1. job_types=None omite jobTypes; valor customizado e repassado fielmente
        captured_args: list[dict] = []

        def _capture_opener(req: Request, timeout: int = 12):
            body_json = json.loads((req.data or b"{}").decode("utf-8"))
            captured_args.append(body_json["params"]["arguments"])
            payload = {
                "jsonrpc": "2.0",
                "id": body_json["id"],
                "result": {"content": [{"type": "text", "text": json.dumps({"data": []})}]},
            }
            return _FakeHTTPResponse(json.dumps(payload).encode("utf-8"))

        fetch_gupy_mcp_jobs(queries=("Suporte N2",), job_types=None, opener=_capture_opener)
        fetch_gupy_mcp_jobs(
            queries=("Suporte N2",),
            job_types="vacancy_type_effective",
            opener=_capture_opener,
        )
        self.assertNotIn("jobTypes", captured_args[0])
        self.assertEqual(captured_args[1]["jobTypes"], "vacancy_type_effective")

        # 2. Paralelismo real quando opener is None e len(queries) > 1 (preserva ordem + dedup + 429)
        job_1 = self._sample_gupy_job(id=201, name="Suporte Q1", jobUrl="https://empresa.gupy.io/jobs/201")
        job_2 = self._sample_gupy_job(id=202, name="Suporte Q2", jobUrl="https://empresa.gupy.io/jobs/202")
        job_3 = self._sample_gupy_job(id=203, name="Suporte Q3", jobUrl="https://empresa.gupy.io/jobs/203")

        barrier = threading.Barrier(3, timeout=3.0)
        q2_attempts = {"n": 0}
        lock = threading.Lock()
        sleeps: list[float] = []

        def _parallel_safe_urlopen(req: Request, timeout: int = 12):
            body_json = json.loads((req.data or b"{}").decode("utf-8"))
            term = body_json["params"]["arguments"]["term"]
            if term == "Q1":
                barrier.wait()
                time.sleep(0.05)  # termina depois de Q3 para provar ordenacao deterministica
                data = [job_1]
            elif term == "Q2":
                with lock:
                    q2_attempts["n"] += 1
                    attempt = q2_attempts["n"]
                if attempt == 1:
                    barrier.wait()
                    raise _TrackedHTTPError(
                        req.full_url,
                        429,
                        "Too Many Requests",
                        headers={"Retry-After": "0"},
                    )
                data = [job_1, job_2]  # job_1 duplicado de Q1
            else:
                barrier.wait()
                data = [job_3]

            payload = {
                "jsonrpc": "2.0",
                "id": body_json["id"],
                "result": {"content": [{"type": "text", "text": json.dumps({"data": data})}]},
            }
            return _FakeHTTPResponse(json.dumps(payload).encode("utf-8"))

        with mock.patch.object(enrichment, "safe_urlopen", side_effect=_parallel_safe_urlopen):
            res = fetch_gupy_mcp_jobs(
                queries=("Q1", "Q2", "Q3"),
                workers=3,
                sleep_fn=sleeps.append,
                opener=None,
            )

        self.assertEqual(res.errors, [])
        self.assertEqual([j["url"] for j in res.jobs], [job_1["jobUrl"], job_2["jobUrl"], job_3["jobUrl"]])
        self.assertEqual(res.fetched_count, 4)
        self.assertEqual(res.skipped_count, 1)
        self.assertEqual(len(sleeps), 1)

    def test_gupy_parses_false_is_remote_strings_and_enforces_extract_max_depth(self):
        from connectors.gupy_mcp_adapter import _extract_raw_records, parse_gupy_mcp_payload

        for falsy_remote in ("false", "False", "0", "no", "nao", "não"):
            rec = self._sample_gupy_job(workplaceType="", isRemoteWork=falsy_remote)
            jobs = parse_gupy_mcp_payload([rec])
            self.assertEqual(len(jobs), 1)
            self.assertEqual(jobs[0]["work_model"], "", msg=f"isRemoteWork={falsy_remote!r} nao pode virar remote")

        truthy_rec = self._sample_gupy_job(workplaceType="", isRemoteWork="true")
        self.assertEqual(parse_gupy_mcp_payload([truthy_rec])[0]["work_model"], "remote")

        # Envelope recursivo profundo alem de max_depth=8 deve retornar [] sem RecursionError
        nested: dict | str = json.dumps({"data": [self._sample_gupy_job()]})
        for _ in range(15):
            nested = {"result": {"content": [{"type": "text", "text": json.dumps(nested)}]}}
        self.assertEqual(_extract_raw_records(nested), [])

    def test_default_gupy_queries_and_local_city_queries_run_with_dedup(self):
        from connectors.gupy_mcp_adapter import (
            DEFAULT_GUPY_LOCAL_CITIES,
            DEFAULT_GUPY_LOCAL_QUERIES,
            DEFAULT_GUPY_QUERIES,
            fetch_gupy_mcp_jobs,
        )

        self.assertEqual(
            DEFAULT_GUPY_QUERIES,
            (
                "Suporte",
                "Service Desk",
                "Sustentação",
                "Analista de Serviços",
                "Sistemas",
                "Operações",
                "Incidentes",
                "Monitoramento NOC",
                "Application Support",
                "Analista Funcional",
            ),
        )
        self.assertEqual(DEFAULT_GUPY_LOCAL_CITIES, "João Pessoa,Cabedelo,Bayeux,Santa Rita")
        self.assertEqual(DEFAULT_GUPY_LOCAL_QUERIES, ("Suporte", "TI", "Analista"))

        remote_job = self._sample_gupy_job(
            id=301,
            name="Analista de Suporte N2 Remoto",
            jobUrl="https://fintech.gupy.io/jobs/301",
            workplaceType="remote",
            isRemoteWork=True,
        )
        local_job = self._sample_gupy_job(
            id=302,
            name="Analista de Suporte Local JP",
            jobUrl="https://empresa-pb.gupy.io/jobs/302",
            workplaceType="hybrid",
            isRemoteWork=False,
            city="João Pessoa",
            state="PB",
        )
        captured_args: list[dict] = []

        def fake_opener(req: Request, timeout: int = 12):
            body_json = json.loads((req.data or b"{}").decode("utf-8"))
            args = body_json["params"]["arguments"]
            captured_args.append(args)
            if "city" in args:
                # Simula sobreposicao com remote_job + vaga local nova
                data = [remote_job, local_job] if args["term"] == "Suporte" else []
            else:
                data = [remote_job] if args["term"] == "Suporte" else []
            payload = {
                "jsonrpc": "2.0",
                "id": body_json["id"],
                "result": {"content": [{"type": "text", "text": json.dumps({"data": data})}]},
            }
            return _FakeHTTPResponse(json.dumps(payload).encode("utf-8"))

        res = fetch_gupy_mcp_jobs(opener=fake_opener)
        self.assertEqual(res.errors, [])
        self.assertEqual(len(captured_args), 13)

        remote_calls = captured_args[:10]
        local_calls = captured_args[10:]
        self.assertEqual(tuple(c["term"] for c in remote_calls), DEFAULT_GUPY_QUERIES)
        self.assertEqual(tuple(c["term"] for c in local_calls), DEFAULT_GUPY_LOCAL_QUERIES)

        for args in remote_calls:
            self.assertEqual(args["limit"], 40)
            self.assertIs(args["isRemote"], True)
            self.assertEqual(args["workplaceTypes"], "remote")
            self.assertNotIn("city", args)
            self.assertEqual(args["jobTypes"], "vacancy_type_effective,vacancy_legal_entity")

        for args in local_calls:
            self.assertEqual(args["limit"], 40)
            self.assertEqual(args["city"], DEFAULT_GUPY_LOCAL_CITIES)
            self.assertNotIn("isRemote", args)
            self.assertNotIn("workplaceTypes", args)
            self.assertEqual(args["jobTypes"], "vacancy_type_effective,vacancy_legal_entity")

        self.assertEqual(len(res.jobs), 2)
        self.assertEqual(res.fetched_count, 3)
        self.assertEqual(res.skipped_count, 1)  # remote_job deduplicada entre busca remota e local
        by_url = {j["url"]: j for j in res.jobs}
        self.assertEqual(pipeline.classify_section(by_url[remote_job["jobUrl"]]), "remoto_br")
        self.assertEqual(pipeline.classify_section(by_url[local_job["jobUrl"]]), "grande_joao_pessoa")

        # include_local_cities=False mesmo com queries=None desabilita consultas locais
        only_remote_args: list[dict] = []

        def remote_only_opener(req: Request, timeout: int = 12):
            body_json = json.loads((req.data or b"{}").decode("utf-8"))
            only_remote_args.append(body_json["params"]["arguments"])
            payload = {
                "jsonrpc": "2.0",
                "id": body_json["id"],
                "result": {"content": [{"type": "text", "text": json.dumps({"data": []})}]},
            }
            return _FakeHTTPResponse(json.dumps(payload).encode("utf-8"))

        fetch_gupy_mcp_jobs(include_local_cities=False, opener=remote_only_opener)
        self.assertEqual(len(only_remote_args), 10)
        self.assertTrue(all("city" not in a for a in only_remote_args))

    def test_explicit_queries_preserve_retrocompat_and_support_local_city_opt_in(self):
        from connectors.gupy_mcp_adapter import _call_gupy_mcp_query, fetch_gupy_mcp_jobs

        captured_args: list[dict] = []

        def capture_opener(req: Request, timeout: int = 12):
            body_json = json.loads((req.data or b"{}").decode("utf-8"))
            captured_args.append(body_json["params"]["arguments"])
            payload = {
                "jsonrpc": "2.0",
                "id": body_json["id"],
                "result": {"content": [{"type": "text", "text": json.dumps({"data": []})}]},
            }
            return _FakeHTTPResponse(json.dumps(payload).encode("utf-8"))

        # 1. queries explicito nao inclui consultas locais por padrao (100% retrocompativel)
        res_explicit = fetch_gupy_mcp_jobs(queries=("Suporte", "TechOps"), opener=capture_opener)
        self.assertEqual(res_explicit.errors, [])
        self.assertEqual(len(captured_args), 2)
        self.assertEqual([a["term"] for a in captured_args], ["Suporte", "TechOps"])
        self.assertTrue(all(a["limit"] == 40 and a.get("isRemote") is True and "city" not in a for a in captured_args))

        # 2. opt-in explicito de consulta local combinado com queries explicito
        captured_args.clear()
        res_opt_in = fetch_gupy_mcp_jobs(
            queries=("Suporte",),
            include_local_cities=True,
            local_cities="João Pessoa,Cabedelo",
            opener=capture_opener,
        )
        self.assertEqual(res_opt_in.errors, [])
        self.assertEqual(len(captured_args), 4)
        self.assertNotIn("city", captured_args[0])
        self.assertIs(captured_args[0]["isRemote"], True)
        for local_arg in captured_args[1:]:
            self.assertEqual(local_arg["city"], "João Pessoa,Cabedelo")
            self.assertNotIn("isRemote", local_arg)
            self.assertNotIn("workplaceTypes", local_arg)

        # 3. _call_gupy_mcp_query com city sempre omite isRemote/workplaceTypes mesmo se remote_only=True
        captured_args.clear()
        _call_gupy_mcp_query(
            "Suporte",
            request_id=99,
            limit_per_query=25,
            remote_only=True,
            city="João Pessoa,Cabedelo,Bayeux,Santa Rita",
            timeout=10,
            max_bytes=1_000_000,
            max_retries=0,
            backoff_base=0.1,
            sleep_fn=lambda _: None,
            opener=capture_opener,
        )
        self.assertEqual(len(captured_args), 1)
        self.assertEqual(captured_args[0]["city"], "João Pessoa,Cabedelo,Bayeux,Santa Rita")
        self.assertNotIn("isRemote", captured_args[0])
        self.assertNotIn("workplaceTypes", captured_args[0])


class _FakeDataFrame:
    """Stub duck-typed de pandas.DataFrame para testes sem dependencia externa."""

    def __init__(self, rows: list[dict]):
        self._rows = rows

    def to_dict(self, orient: str = "records") -> list[dict]:
        assert orient == "records"
        return list(self._rows)


class TestJobSpyAdapter(unittest.TestCase):
    def test_parse_jobspy_records_handles_dicts_and_dataframe_like_objects(self):
        from connectors.jobspy_adapter import parse_jobspy_records

        rows = [
            {
                "id": "li-4001",
                "job_url": "https://www.linkedin.com/jobs/view/4001",
                "title": "Analista de Suporte N2 — Pagamentos",
                "company": "Adquirente BR",
                "location": "João Pessoa, PB, Brazil",
                "is_remote": True,
                "date_posted": date(2026, 12, 4),
                "description": "<p>Suporte a cartões, SQL, Oracle e APIs REST.</p>",
                "site": "linkedin",
                "job_type": "fulltime",
                "min_amount": float("nan"),
                "max_amount": float("nan"),
            },
            {
                "url": "https://br.indeed.com/viewjob?jk=abc999",
                "title": "Production Support Engineer",
                "company": "Fintech Global",
                "location": "São Paulo, SP, Brasil",
                "is_remote": False,
                "date_posted": "2026-12-06",
                "description": "Atuação híbrida em sustentação de microsserviços e Splunk.",
                "site": "indeed",
                "job_type": "contract",
            },
            {
                "job_url": "https://www.linkedin.com/jobs/view/4003",
                "title": "Application Support Analyst",
                "company": "US Corp",
                "location": "Austin, TX, United States",
                "is_remote": True,
                "date_posted": "2026-12-05",
                "description": "US based support role.",
                "site": "",
            },
            {
                "job_url": "javascript:alert(1)",
                "title": "Vaga Insegura",
                "company": "Evil",
            },
        ]

        for source_obj in (rows, _FakeDataFrame(rows)):
            jobs = parse_jobspy_records(source_obj, default_source="jobspy_linkedin")
            self.assertEqual(len(jobs), 3)
            j1, j2, j3 = jobs
            self.assertEqual(j1["source"], "jobspy_linkedin")
            self.assertEqual(j1["work_model"], "remote")
            self.assertEqual(j1["city"], "João Pessoa")
            self.assertEqual(j1["state"], "PB")
            self.assertEqual(j1["country"], "BR")
            self.assertEqual(j1["published_date"], "2026-12-04")
            self.assertEqual(j1["contract_types"], ["fulltime"])
            self.assertIsNone(j1["salary_min"])
            self.assertNotIn("<p>", j1["description"])

            self.assertEqual(j2["source"], "jobspy_indeed")
            self.assertEqual(j2["city"], "São Paulo")
            self.assertEqual(j2["state"], "SP")
            self.assertEqual(j2["contract_types"], ["contract"])

            self.assertEqual(j3["source"], "jobspy_linkedin")
            self.assertEqual(j3["country"], "United States")

    def test_fetch_jobspy_jobs_returns_clean_error_when_python_jobspy_missing(self):
        from connectors.jobspy_adapter import fetch_jobspy_jobs

        with mock.patch.dict(sys.modules, {"jobspy": None}):
            result = fetch_jobspy_jobs(queries=("Analista de Suporte N2",))

        self.assertEqual(result.connector, "jobspy")
        self.assertEqual(result.jobs, [])
        self.assertEqual(result.errors, ["python-jobspy not installed"])
        self.assertEqual(result.fetched_count, 0)
        self.assertEqual(result.skipped_count, 0)

    def test_fetch_jobspy_jobs_runs_surgical_queries_dedups_and_isolates_errors(self):
        from connectors.jobspy_adapter import fetch_jobspy_jobs

        calls: list[dict] = []

        def fake_scrape(**kwargs):
            calls.append(kwargs)
            term = kwargs["search_term"]
            if term == "TechOps":
                raise RuntimeError("Indeed rate limit 429")
            return _FakeDataFrame([
                {
                    "job_url": "https://www.linkedin.com/jobs/view/5001",
                    "title": f"{term} — N2",
                    "company": "Fintech Cartões",
                    "location": "Brazil",
                    "is_remote": True,
                    "date_posted": "2026-12-06",
                    "description": "Suporte N2 em meios de pagamento com SQL e Oracle.",
                    "site": "linkedin",
                },
                {
                    "job_url": f"https://www.linkedin.com/jobs/view/500{len(calls) + 1}",
                    "title": f"{term} Exclusivo",
                    "company": "Banco Digital",
                    "location": "Brazil",
                    "is_remote": True,
                    "date_posted": "2026-12-06",
                    "description": "Sustentação de sistemas financeiros.",
                    "site": "glassdoor",
                },
            ])

        result = fetch_jobspy_jobs(
            queries=("Analista de Suporte N2", "Sustentação de Sistemas", "TechOps"),
            location="Brazil",
            hours_old=168,
            results_wanted=10,
            is_remote=True,
            sites=("linkedin", "indeed", "glassdoor"),
            scrape_fn=fake_scrape,
        )

        self.assertEqual(result.connector, "jobspy")
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0]["hours_old"], 168)
        self.assertEqual(calls[0]["results_wanted"], 10)
        self.assertEqual(calls[0]["site_name"], ["linkedin", "indeed", "glassdoor"])
        self.assertTrue(calls[0]["is_remote"])
        self.assertEqual(result.fetched_count, 4)
        self.assertEqual(result.skipped_count, 1)  # 5001 duplicada entre query 1 e 2
        self.assertEqual(len(result.jobs), 3)
        self.assertEqual(len(result.errors), 1)
        self.assertIn("RuntimeError", result.errors[0])

    def test_url_dedup_key_preserves_indeed_jk_and_gupy_case_while_stripping_utm(self):
        from connectors.base import url_dedup_key

        self.assertNotEqual(
            url_dedup_key("https://br.indeed.com/viewjob?jk=aaa111&utm_source=x"),
            url_dedup_key("https://br.indeed.com/viewjob?jk=bbb222"),
        )
        self.assertEqual(
            url_dedup_key("https://empresa.gupy.io/jobs/9876543/?utm_source=linkedin"),
            url_dedup_key("https://empresa.gupy.io/jobs/9876543"),
        )
        self.assertNotEqual(
            url_dedup_key("https://empresa.gupy.io/jobs/AbCdEf"),
            url_dedup_key("https://empresa.gupy.io/jobs/abcdef"),
        )

    def test_jobspy_supports_numpy_bool_and_avoids_us_city_uf_false_positives(self):
        from connectors.jobspy_adapter import _parse_bool_flag, parse_jobspy_records

        class bool_:
            def __init__(self, v: bool):
                self._v = v

            def __bool__(self) -> bool:
                return self._v

        self.assertIs(_parse_bool_flag(bool_(True)), True)
        self.assertIs(_parse_bool_flag(bool_(False)), False)

        rows = [
            {
                "job_url": "https://www.linkedin.com/jobs/view/9101",
                "title": "Application Support Analyst",
                "company": "Boston Corp",
                "location": "Boston, MA",
                "is_remote": bool_(False),
                "site": "linkedin",
            },
            {
                "job_url": "https://www.linkedin.com/jobs/view/9102",
                "title": "Application Support Analyst",
                "company": "Philly Corp",
                "location": "Philadelphia, PA",
                "is_remote": bool_(True),
                "site": "linkedin",
            },
            {
                "job_url": "https://www.linkedin.com/jobs/view/9103",
                "title": "Analista de Suporte N2",
                "company": "Empresa MA",
                "location": "São Luís, MA",
                "is_remote": bool_(True),
                "site": "linkedin",
            },
            {
                "job_url": "https://www.linkedin.com/jobs/view/9104",
                "title": "Analista de Suporte N2",
                "company": "Empresa PA",
                "location": "Belém, PA",
                "is_remote": bool_(False),
                "site": "linkedin",
            },
        ]
        jobs = parse_jobspy_records(rows)
        self.assertEqual(len(jobs), 4)
        self.assertNotEqual(jobs[0]["country"], "BR")
        self.assertEqual(jobs[0]["work_model"], "")
        self.assertNotEqual(jobs[1]["country"], "BR")
        self.assertEqual(jobs[1]["work_model"], "remote")
        self.assertEqual(jobs[2]["country"], "BR")
        self.assertEqual(jobs[2]["state"], "MA")
        self.assertEqual(jobs[3]["country"], "BR")
        self.assertEqual(jobs[3]["state"], "PA")

    def test_jobspy_defaults_to_indeed_accepts_explicit_linkedin_and_preserves_safe_direct_url(self):
        from connectors.jobspy_adapter import (
            DEFAULT_JOBSPY_SITES,
            fetch_jobspy_jobs,
            parse_jobspy_records,
        )

        self.assertEqual(DEFAULT_JOBSPY_SITES, ("indeed",))

        calls: list[dict] = []

        def fake_scrape(**kwargs):
            calls.append(kwargs)
            return [
                {
                    "job_url": "https://br.indeed.com/viewjob?jk=celcoin01",
                    "job_url_direct": "https://celcoin.inhire.app/vagas/12345",
                    "title": "CRE JR",
                    "company": "Celcoin",
                    "location": "Brasil",
                    "is_remote": True,
                    "date_posted": "2026-12-06",
                    "description": "Customer Reliability Engineer com SQL e APIs REST.",
                    "site": "indeed",
                },
                {
                    "job_url": "https://br.indeed.com/viewjob?jk=unsafe02",
                    "job_url_direct": "javascript:alert(1)",
                    "title": "Analista de Suporte N2",
                    "company": "UnsafeDirectCo",
                    "location": "Brasil",
                    "is_remote": True,
                    "date_posted": "2026-12-06",
                    "description": "Suporte N2 remoto.",
                    "site": "indeed",
                },
            ]

        default_res = fetch_jobspy_jobs(queries=("Analista de Suporte N2",), scrape_fn=fake_scrape)
        self.assertEqual(calls[0]["site_name"], ["indeed"])
        self.assertFalse(calls[0]["linkedin_fetch_description"])
        self.assertEqual(len(default_res.jobs), 2)
        self.assertEqual(default_res.jobs[0]["url"], "https://br.indeed.com/viewjob?jk=celcoin01")
        self.assertEqual(default_res.jobs[0].get("direct_url"), "https://celcoin.inhire.app/vagas/12345")
        self.assertEqual(default_res.jobs[1]["url"], "https://br.indeed.com/viewjob?jk=unsafe02")
        self.assertNotIn("direct_url", default_res.jobs[1])

        # LinkedIn segue aceito quando solicitado explicitamente via sites
        fetch_jobspy_jobs(
            queries=("Analista de Suporte N2",),
            sites=("linkedin", "indeed"),
            scrape_fn=fake_scrape,
        )
        self.assertEqual(calls[1]["site_name"], ["linkedin", "indeed"])
        self.assertFalse(calls[1]["linkedin_fetch_description"])

        # parse_jobspy_records tambem preserva direct_url seguro
        parsed = parse_jobspy_records([
            {
                "job_url": "https://br.indeed.com/viewjob?jk=direct99",
                "job_url_direct": "https://empresa.gupy.io/jobs/999",
                "title": "Analista de Serviços de TI",
                "company": "Fintech Direct",
                "site": "indeed",
            }
        ])
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["url"], "https://br.indeed.com/viewjob?jk=direct99")
        self.assertEqual(parsed[0].get("direct_url"), "https://empresa.gupy.io/jobs/999")


class TestGitHubDevOpsBrasil(unittest.TestCase):
    def test_fetch_devops_brasil_jobs_skips_prs_extracts_labels_company_and_metadata(self):
        from connectors.github_devops_brasil import fetch_devops_brasil_jobs

        issues_fixture = [
            {
                "id": 1001,
                "number": 501,
                "state": "open",
                "title": "[Remoto] Analista de Suporte N2 / TechOps @ Pagamentos Cloud",
                "html_url": "https://github.com/DevOps-Brasil/Vagas/issues/501",
                "created_at": "2026-12-06T14:30:00Z",
                "labels": [
                    {"name": "Remoto"},
                    {"name": "CLT"},
                    {"name": "Pleno"},
                    {"name": "SQL"},
                    {"name": "Datadog"},
                ],
                "body": "Atuação 100% remota em sustentação N2, APIs REST, SQL/Oracle e Datadog.",
            },
            {
                "id": 1002,
                "number": 502,
                "state": "open",
                "title": "[João Pessoa/PB] Analista de Sustentação de Sistemas na Fintech PB",
                "html_url": "https://github.com/DevOps-Brasil/Vagas/issues/502",
                "created_at": "2026-12-05T11:00:00Z",
                "labels": [
                    {"name": "Híbrido"},
                    {"name": "PJ"},
                    {"name": "Sênior"},
                ],
                "body": "Vaga híbrida em João Pessoa - PB com foco em incidentes e RCA.",
            },
            {
                "id": 1003,
                "number": 503,
                "state": "open",
                "title": "[Home Office] SRE / Production Support @ Banco Digital",
                "html_url": "https://github.com/DevOps-Brasil/Vagas/pull/503",
                "created_at": "2026-12-06T15:00:00Z",
                "pull_request": {"url": "https://api.github.com/repos/DevOps-Brasil/Vagas/pulls/503"},
                "labels": [{"name": "Home Office"}],
                "body": "Este item e um PR e deve ser ignorado.",
            },
            {
                "id": 1004,
                "number": 504,
                "state": "open",
                "title": "[Presencial] Vaga Maliciosa @ Evil",
                "html_url": "javascript:alert(1)",
                "created_at": "2026-12-06T16:00:00Z",
                "labels": [{"name": "Presencial"}],
                "body": "URL invalida.",
            },
        ]

        seen_requests: list[Request] = []
        fake_resp = _FakeHTTPResponse(json.dumps(issues_fixture).encode("utf-8"))

        def fake_opener(req: Request, timeout: int = 12):
            seen_requests.append(req)
            return fake_resp

        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": ""}, clear=False):
            result = fetch_devops_brasil_jobs(max_issues=40, timeout=11, opener=fake_opener)

        self.assertEqual(result.connector, "github_devops_brasil")
        self.assertEqual(result.errors, [])
        self.assertEqual(result.fetched_count, 4)
        self.assertEqual(result.skipped_count, 2)  # 1 PR + 1 URL insegura
        self.assertEqual(len(result.jobs), 2)
        self.assertTrue(fake_resp.closed)
        self.assertEqual(len(seen_requests), 1)
        self.assertIn("repos/DevOps-Brasil/Vagas/issues?state=open&per_page=40", seen_requests[0].full_url)
        self.assertIsNone(seen_requests[0].get_header("Authorization"))

        j1, j2 = result.jobs
        self.assertEqual(j1["source"], "github_devops_brasil")
        self.assertEqual(j1["title"], "Analista de Suporte N2 / TechOps")
        self.assertEqual(j1["company"], "Pagamentos Cloud")
        self.assertEqual(j1["work_model"], "remote")
        self.assertEqual(j1["contract_types"], ["CLT"])
        self.assertEqual(j1["seniority"], "Pleno")
        self.assertIn("SQL", j1["skills"])
        self.assertIn("Datadog", j1["skills"])

        self.assertEqual(j2["title"], "Analista de Sustentação de Sistemas")
        self.assertEqual(j2["company"], "Fintech PB")
        self.assertEqual(j2["work_model"], "hybrid")
        self.assertEqual(j2["city"], "João Pessoa")
        self.assertEqual(j2["state"], "PB")
        self.assertEqual(j2["contract_types"], ["PJ"])
        self.assertEqual(j2["seniority"], "Sênior")
        # Verifica compatibilidade com classify_section para Grande Joao Pessoa
        self.assertEqual(pipeline.classify_section(j1), "remoto_br")
        self.assertEqual(pipeline.classify_section(j2), "grande_joao_pessoa")

    def test_fetch_devops_brasil_jobs_uses_github_token_without_ever_leaking_it(self):
        from connectors.github_devops_brasil import fetch_devops_brasil_jobs

        synthetic_token = "ghp_TESTFAKE9876543210ABCDEF"
        seen_headers: dict[str, str] = {}
        err = _TrackedHTTPError(
            "https://api.github.com/repos/DevOps-Brasil/Vagas/issues?state=open&per_page=50",
            403,
            f"Forbidden for Bearer {synthetic_token}",
        )

        def fake_opener(req: Request, timeout: int = 12):
            seen_headers["Authorization"] = req.get_header("Authorization") or ""
            raise err

        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": synthetic_token}, clear=False):
            result = fetch_devops_brasil_jobs(opener=fake_opener)

        self.assertEqual(seen_headers["Authorization"], f"Bearer {synthetic_token}")
        self.assertTrue(err.closed)
        self.assertEqual(result.connector, "github_devops_brasil")
        self.assertEqual(result.jobs, [])
        self.assertEqual(len(result.errors), 1)
        self.assertNotIn(synthetic_token, " ".join(result.errors))

    def test_parse_devops_brasil_mixed_bracket_and_jsonrpc_error_and_batch1_orchestration(self):
        from connectors.base import run_connectors_safely
        from connectors.github_devops_brasil import parse_devops_brasil_issue
        from connectors.gupy_mcp_adapter import fetch_gupy_mcp_jobs
        from connectors.jobspy_adapter import fetch_jobspy_jobs

        # 1. Mixed bracket [Hibrido | Joao Pessoa/PB]
        issue = {
            "number": 700,
            "state": "open",
            "title": "[Híbrido | João Pessoa/PB] Analista de Suporte N2 @ Adquirente PB",
            "html_url": "https://github.com/DevOps-Brasil/Vagas/issues/700",
            "created_at": "2026-12-06T09:00:00Z",
            "labels": [{"name": "CLT"}],
            "body": "Atuação em João Pessoa - PB com suporte a cartões.",
        }
        parsed = parse_devops_brasil_issue(issue)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed["work_model"], "hybrid")
        self.assertEqual(parsed["city"], "João Pessoa")
        self.assertEqual(parsed["state"], "PB")
        self.assertEqual(parsed["company"], "Adquirente PB")

        # 2. Gupy MCP JSON-RPC error + JobSpy fake + DevOps-Brasil combinados via run_connectors_safely
        def gupy_err_opener(req: Request, timeout: int = 12):
            return _FakeHTTPResponse(
                json.dumps({"jsonrpc": "2.0", "id": 1, "error": {"code": -32602, "message": "Invalid params"}}).encode("utf-8")
            )

        class _FakeNaT:
            def isoformat(self):
                raise ValueError("NaTType does not support isoformat")

            def __str__(self):
                return "NaT"

        def ok_jobspy_scrape(**kwargs):
            return [
                {
                    "job_url": "https://www.linkedin.com/jobs/view/8888",
                    "title": "Application Support N2",
                    "company": "Fintech Cartões",
                    "location": "Remote, Brazil",
                    "is_remote": True,
                    "date_posted": _FakeNaT(),
                    "description": "Suporte a sistemas de pagamento com SQL e APIs.",
                    "site": "linkedin",
                }
            ]

        jobs, summary = run_connectors_safely([
            lambda: fetch_gupy_mcp_jobs(queries=("TechOps",), opener=gupy_err_opener),
            lambda: fetch_jobspy_jobs(queries=("Application Support",), scrape_fn=ok_jobspy_scrape),
        ])

        self.assertEqual(summary["connectors_total"], 2)
        self.assertEqual(summary["connectors_ok"], 1)
        self.assertEqual(summary["connectors_failed"], 1)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["published_date"], "")
        self.assertEqual(jobs[0]["city"], "")
        self.assertEqual(jobs[0]["work_model"], "remote")

    def test_devops_brasil_bracket_modalities_body_precedence_and_token_redaction_before_truncation(self):
        from connectors.github_devops_brasil import (
            fetch_devops_brasil_jobs,
            parse_devops_brasil_issue,
        )

        bracket_cases = [
            ("[Remoto - PJ] Analista de Suporte N2 @ Fintech", "remote", "Brasil", ""),
            ("[Remoto - BR] Analista de Suporte N2 @ Fintech", "remote", "Brasil", ""),
            ("[Híbrido - SP] Analista de Suporte N2 @ Fintech", "hybrid", "", "SP"),
            ("[Presencial - RJ] Analista de Suporte N2 @ Fintech", "onsite", "", "RJ"),
            ("[Híbrido (2x home office / 3x presencial)] Analista N2 @ Fintech", "hybrid", "", ""),
            ("[Presencial (não remoto)] Analista N2 @ Fintech", "onsite", "", ""),
        ]
        for idx, (raw_title, exp_wm, exp_city, exp_state) in enumerate(bracket_cases, start=800):
            parsed = parse_devops_brasil_issue({
                "number": idx,
                "state": "open",
                "title": raw_title,
                "html_url": f"https://github.com/DevOps-Brasil/Vagas/issues/{idx}",
                "created_at": "2026-12-06T10:00:00Z",
                "labels": [],
                "body": "Atuacao em suporte de sistemas.",
            })
            assert parsed is not None
            self.assertEqual(parsed["work_model"], exp_wm, msg=f"work_model errado para {raw_title}")
            self.assertEqual(parsed["city"], exp_city, msg=f"city errada para {raw_title}")
            self.assertEqual(parsed["state"], exp_state, msg=f"state errado para {raw_title}")

        # Corpo mencionando hibrido/presencial + home office nunca pode virar remote
        parsed_hybrid_body = parse_devops_brasil_issue({
            "number": 820,
            "state": "open",
            "title": "Analista de Suporte N2 @ Fintech",
            "html_url": "https://github.com/DevOps-Brasil/Vagas/issues/820",
            "created_at": "2026-12-06T10:00:00Z",
            "labels": [],
            "body": "Atuação em modelo híbrido com 2 dias de home office e 3 dias no escritório.",
        })
        assert parsed_hybrid_body is not None
        self.assertEqual(parsed_hybrid_body["work_model"], "hybrid")

        parsed_onsite_body = parse_devops_brasil_issue({
            "number": 821,
            "state": "open",
            "title": "Analista de Suporte N2 @ Fintech",
            "html_url": "https://github.com/DevOps-Brasil/Vagas/issues/821",
            "created_at": "2026-12-06T10:00:00Z",
            "labels": [],
            "body": "Vaga presencial em SP (sem home office).",
        })
        assert parsed_onsite_body is not None
        self.assertEqual(parsed_onsite_body["work_model"], "onsite")

        # Token customizado na fronteira de truncamento (220 chars) deve ser redigido ANTES do corte
        custom_token = "custom_gh_secret_token_9988776655"

        def _long_err_opener(req: Request, timeout: int = 12):
            raise RuntimeError(("x" * 195) + f" cred={custom_token} trailing")

        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": custom_token}, clear=False):
            res = fetch_devops_brasil_jobs(opener=_long_err_opener)
        self.assertEqual(len(res.errors), 1)
        self.assertNotIn(custom_token, res.errors[0])
        self.assertNotIn("custom_gh_secret", res.errors[0])


class TestLocalConnectorsCliAndCiContract(unittest.TestCase):
    def test_local_connectors_flag_activates_collectors_and_ci_keeps_them_disabled(self):
        import tempfile
        import pipeline_v2

        parser = pipeline_v2.build_arg_parser()
        args_default = parser.parse_args([])
        self.assertFalse(args_default.local_connectors)
        args_on = parser.parse_args(["--local-connectors"])
        self.assertTrue(args_on.local_connectors)

        profile = profile_loader.load_profile(ROOT / "config" / "perfil.example.json")
        now = datetime(2026, 12, 7, 12, 0, tzinfo=pipeline.BR_TZ)
        base_snapshot = [
            {
                "id": "snap-1",
                "title": "Analista de Suporte N2 - Cartões",
                "company": "Fintech Base",
                "url": "https://base.example.com/jobs/1",
                "source": "snapshot",
                "work_model": "remote",
                "city": "Brasil",
                "country": "BR",
                "market": "BR",
                "published_date": "2026-12-06T10:00:00Z",
                "description": "Suporte N2 em pagamentos, cartões, SQL, Oracle, APIs REST e incidentes.",
            }
        ]
        connector_job = {
            "id": "conn-1",
            "title": "Analista de Sustentação N2 - Pagamentos",
            "company": "Fintech Conector",
            "url": "https://github.com/DevOps-Brasil/Vagas/issues/999",
            "source": "github_devops_brasil",
            "work_model": "remote",
            "city": "Brasil",
            "country": "BR",
            "market": "BR",
            "published_date": "2026-12-06T12:00:00Z",
            "description": "Sustentação N2 em meios de pagamento, cartões, SQL, Oracle, APIs REST e Datadog.",
        }

        calls: list[dict] = []

        def fake_collector(enabled_connectors, *, watchlist_path=None, timeout=12, **kwargs):
            calls.append({
                "enabled": enabled_connectors,
                "watchlist_path": watchlist_path,
                "timeout": timeout,
                "extra": kwargs,
            })
            return (
                [connector_job],
                {
                    "connectors_total": 1,
                    "connectors_ok": 1,
                    "connectors_failed": 0,
                    "total_jobs": 1,
                    "fetched_count": 1,
                    "skipped_count": 0,
                    "errors": [],
                    "by_connector": {"devops_brasil": {"ok": True, "jobs": 1, "errors": []}},
                    "enabled": list(enabled_connectors or ["devops_brasil"]),
                },
            )

        with tempfile.TemporaryDirectory() as tmp:
            out_off = Path(tmp) / "off"
            payload_off = pipeline_v2.run_pipeline_v3(
                snapshot=base_snapshot,
                profile=profile,
                output_dir=out_off,
                now=now,
                min_score=0,
                enable_enrichment=False,
                enable_semantic=False,
                local_connectors=False,
                connector_collector=fake_collector,
            )
            self.assertEqual(calls, [])
            self.assertNotIn("connectors", payload_off)

            out_on = Path(tmp) / "on"
            payload_on = pipeline_v2.run_pipeline_v3(
                snapshot=base_snapshot,
                profile=profile,
                output_dir=out_on,
                now=now,
                min_score=0,
                enable_enrichment=False,
                enable_semantic=False,
                local_connectors=True,
                connectors=["devops_brasil"],
                connector_collector=fake_collector,
            )
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0]["enabled"], ["devops_brasil"])
            self.assertIn("connectors", payload_on)
            self.assertEqual(payload_on["connectors"]["connectors_ok"], 1)
            urls_on = {j["url"] for j in payload_on["jobs"]}
            self.assertIn(connector_job["url"], urls_on)

        # CI padrao em .github/workflows/vagas.yml deve manter conectores locais inativos
        workflow_text = (ROOT / ".github" / "workflows" / "vagas.yml").read_text(encoding="utf-8")
        self.assertIn('ENABLE_LOCAL_CONNECTORS: "false"', workflow_text)
        self.assertNotIn("--local-connectors", workflow_text)
        self.assertNotIn("--connectors", workflow_text)


if __name__ == "__main__":
    unittest.main()
