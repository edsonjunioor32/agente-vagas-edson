import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from email.message import Message
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.request import Request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import enrichment
import pipeline
from connectors import ats_watchlist, remotar


class _FakeHeaders:
    def __init__(self, content_type="application/json; charset=utf-8", charset="utf-8"):
        self._content_type = content_type
        self._charset = charset

    def get(self, key, default=""):
        if key.lower() == "content-type":
            return self._content_type
        return default

    def get_content_charset(self):
        return self._charset


class _FakeHTTPResponse:
    def __init__(self, body, status=200, content_type="application/json; charset=utf-8", charset="utf-8"):
        if isinstance(body, (dict, list)):
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            raw = body.encode("utf-8")
        else:
            raw = bytes(body)
        self._body = raw
        self.status = status
        self.headers = _FakeHeaders(content_type=content_type, charset=charset)
        self.closed = False
        self.read_calls = []

    def read(self, n=-1):
        self.read_calls.append(n)
        return self._body if n < 0 else self._body[:n]

    def getcode(self):
        return self.status

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


class _SpyHTTPError(HTTPError):
    def __init__(self, url, code, msg="Error", body=b"error", headers=None):
        hdrs = Message()
        for key, value in (headers or {}).items():
            hdrs[key] = value
        fp = io.BytesIO(body)
        super().__init__(url, code, msg, hdrs, fp)
        self.was_closed = False

    def close(self):
        self.was_closed = True
        super().close()


def _header_get(req: Request, name: str) -> str:
    for key, value in req.header_items():
        if key.lower() == name.lower():
            return value
    return ""


class WatchlistConfigAndLoaderTests(unittest.TestCase):
    def test_watchlist_example_json_is_valid_sanitized_and_curated(self):
        path = ROOT / "config" / "watchlist.example.json"
        self.assertTrue(path.is_file(), "config/watchlist.example.json deve existir")
        raw_bytes = path.read_bytes()
        self.assertFalse(raw_bytes.startswith(b"\xef\xbb\xbf"), "Arquivo deve ser UTF-8 sem BOM")
        self.assertNotIn(b"\r\n", raw_bytes, "Arquivo deve usar LF")

        raw_text = raw_bytes.decode("utf-8")
        for forbidden in ("C:\\Users", "c:\\users", "/Users/", "@gmail.com", "@hotmail.com"):
            self.assertNotIn(forbidden, raw_text)

        loaded = ats_watchlist.load_watchlist(explicit_path=path)
        self.assertEqual(ats_watchlist.validate_watchlist_schema(loaded), [])
        for ats_name in ("inhire", "greenhouse", "workday", "oracle"):
            self.assertIn(ats_name, loaded)
            self.assertGreater(len(loaded[ats_name]), 0, f"ATS {ats_name} deve ter seeds")

        inhire_tenants = {
            item["tenant"] if isinstance(item, dict) else item for item in loaded["inhire"]
        }
        greenhouse_boards = {
            item["board"] if isinstance(item, dict) else item for item in loaded["greenhouse"]
        }
        workday_tenants = {item["tenant"] for item in loaded["workday"]}
        oracle_companies = {item["company"] for item in loaded["oracle"]}

        self.assertTrue({"dock", "matera", "celcoin", "cielo", "alelo", "livelo", "nibo", "amcom", "cora"}.issubset(inhire_tenants))
        expected_new_inhire = {
            "valecard", "paytrack", "facilitapay", "trampay", "bancopine",
            "sicredi", "bankme", "warren", "educbank", "bancotoyota",
            "credipronto", "contaazul", "qive", "olist", "nuvemshop-tiendanube",
            "riachuelo", "db1", "solutis", "dtidigital", "semantix",
        }
        self.assertTrue(expected_new_inhire.issubset(inhire_tenants))
        self.assertEqual(len(loaded["inhire"]), 29)
        self.assertEqual(len(inhire_tenants), 29)
        self.assertTrue({"mercadobitcoin", "asaas", "omie"}.isdisjoint(inhire_tenants))

        self.assertTrue({"stone", "c6bank", "inter", "adyen"}.issubset(greenhouse_boards))
        expected_new_greenhouse = {
            "agibank", "bancopan", "bees", "brex", "capco", "vtex",
            "hotmartcareersbr", "blip-global", "rdstation", "stripe", "wise", "payoneer",
        }
        self.assertTrue(expected_new_greenhouse.issubset(greenhouse_boards))
        self.assertEqual(len(loaded["greenhouse"]), 24)
        self.assertEqual(len(greenhouse_boards), 24)
        self.assertTrue({"wellhub", "cloudwalk"}.isdisjoint(greenhouse_boards))

        self.assertEqual(workday_tenants, {"santander", "mastercard", "fiserv"})
        self.assertEqual(len(loaded["workday"]), 3)
        self.assertTrue({"PicPay", "Banco Original", "Dell"}.issubset(oracle_companies))
        self.assertEqual(len(loaded["oracle"]), 3)

        total_companies = (
            len(loaded["inhire"])
            + len(loaded["greenhouse"])
            + len(loaded["workday"])
            + len(loaded["oracle"])
        )
        self.assertEqual(total_companies, 59)

        for tenant in loaded["inhire"]:
            ats_watchlist.validate_inhire_tenant(tenant["tenant"] if isinstance(tenant, dict) else tenant)
        for board in loaded["greenhouse"]:
            ats_watchlist.validate_greenhouse_board(board["board"] if isinstance(board, dict) else board)
        for wd_entry in loaded["workday"]:
            ats_watchlist.validate_workday_entry(wd_entry)
        for or_entry in loaded["oracle"]:
            ats_watchlist.validate_oracle_entry(or_entry)

        keywords = [pipeline.norm(k) for k in loaded.get("title_filter_keywords", [])]
        for expected_kw in (
            "suporte",
            "sustentacao",
            "service desk",
            "application support",
            "noc",
            "cre",
            "customer reliability",
            "servicos de ti",
            "analista de servicos",
            "incident manager",
            "problem manager",
            "monitoramento de sistemas",
            "system monitoring",
            "infra monitoring",
            "observabilidade",
            "observability",
            "command center",
            "analista funcional",
            "functional analyst",
            "application analyst",
            "production support analyst",
            "support specialist",
            "payments operations",
            "card operations",
        ):
            self.assertIn(expected_kw, keywords)

        self.assertTrue(ats_watchlist.matches_title_keywords("Celcoin — CRE JR", loaded["title_filter_keywords"]))
        self.assertTrue(
            ats_watchlist.matches_title_keywords("Analista de Serviços de TI N2", loaded["title_filter_keywords"])
        )
        self.assertTrue(
            ats_watchlist.matches_title_keywords("IT Support Specialist", loaded["title_filter_keywords"])
        )
        self.assertTrue(
            ats_watchlist.matches_title_keywords("Analista de Integração de APIs", loaded["title_filter_keywords"])
        )
        self.assertTrue(
            ats_watchlist.matches_title_keywords("Analista de Implantação de Sistemas", loaded["title_filter_keywords"])
        )
        self.assertTrue(
            ats_watchlist.matches_title_keywords("Sr Staff Technical Incident Manager", loaded["title_filter_keywords"])
        )
        self.assertTrue(
            ats_watchlist.matches_title_keywords("3830: Analista Funcional - Pleno", loaded["title_filter_keywords"])
        )
        self.assertTrue(
            ats_watchlist.matches_title_keywords(
                "Analista de Monitoramento de Sistemas Júnior", loaded["title_filter_keywords"]
            )
        )
        self.assertTrue(
            ats_watchlist.matches_title_keywords("System Monitoring Analyst", loaded["title_filter_keywords"])
        )
        self.assertTrue(
            ats_watchlist.matches_title_keywords("Infra Monitoring Engineer", loaded["title_filter_keywords"])
        )
        self.assertTrue(
            ats_watchlist.matches_title_keywords("Payments Operations Analyst", loaded["title_filter_keywords"])
        )
        self.assertFalse(
            ats_watchlist.matches_title_keywords("Analista de Monitoramento de Fraude", loaded["title_filter_keywords"])
        )
        self.assertFalse(
            ats_watchlist.matches_title_keywords("Video Production Analyst", loaded["title_filter_keywords"])
        )
        self.assertFalse(
            ats_watchlist.matches_title_keywords("Analista de Crédito Pleno", loaded["title_filter_keywords"])
        )
        self.assertFalse(
            ats_watchlist.matches_title_keywords("Senior Microservices Software Engineer", loaded["title_filter_keywords"])
        )
        self.assertFalse(
            ats_watchlist.matches_title_keywords("Sales Support Representative", loaded["title_filter_keywords"])
        )

    def test_load_watchlist_precedence_explicit_env_local_example(self):
        base = {
            "inhire": ["dock"],
            "greenhouse": [],
            "workday": [],
            "oracle": [],
            "title_filter_keywords": ["suporte"],
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            example_path = root / "config" / "watchlist.example.json"
            local_path = root / "config" / "local" / "watchlist.json"
            env_path = root / "env_watchlist.json"
            explicit_path = root / "explicit_watchlist.json"

            for target, tenant in (
                (example_path, "example_tenant"),
                (local_path, "local_tenant"),
                (env_path, "env_tenant"),
                (explicit_path, "explicit_tenant"),
            ):
                target.parent.mkdir(parents=True, exist_ok=True)
                payload = dict(base, inhire=[tenant])
                target.write_text(json.dumps(payload), encoding="utf-8")

            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("RADAR_WATCHLIST_PATH", None)
                self.assertEqual(ats_watchlist.load_watchlist(root=root)["inhire"], ["local_tenant"])

                local_path.unlink()
                self.assertEqual(ats_watchlist.load_watchlist(root=root)["inhire"], ["example_tenant"])

            with patch.dict(os.environ, {"RADAR_WATCHLIST_PATH": str(env_path)}, clear=False):
                self.assertEqual(ats_watchlist.load_watchlist(root=root)["inhire"], ["env_tenant"])
                self.assertEqual(
                    ats_watchlist.load_watchlist(explicit_path=explicit_path, root=root)["inhire"],
                    ["explicit_tenant"],
                )

    def test_load_watchlist_enforces_root_confinement_and_sanitizes_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp)
            secret_dir = parent / "pasta_privada_segredo"
            secret_dir.mkdir(parents=True, exist_ok=True)
            outside = secret_dir / "outside.json"
            outside.write_text('{"inhire": ["dock"]}', encoding="utf-8")

            root = parent / "repo"
            inside = root / "config" / "watchlist.example.json"
            inside.parent.mkdir(parents=True, exist_ok=True)
            inside.write_text('{"inhire": ["dock"]}', encoding="utf-8")

            # Caminho relativo dentro de root funciona
            loaded = ats_watchlist.load_watchlist(explicit_path="config/watchlist.example.json", root=root)
            self.assertEqual(loaded["inhire"], ["dock"])

            # Path traversal relativo e absoluto fora de root sao bloqueados
            with self.assertRaises(ValueError):
                ats_watchlist.load_watchlist(explicit_path="../pasta_privada_segredo/outside.json", root=root)
            with self.assertRaises(ValueError):
                ats_watchlist.load_watchlist(explicit_path="config/../../pasta_privada_segredo/outside.json", root=root)
            with self.assertRaises(ValueError):
                ats_watchlist.load_watchlist(explicit_path=outside, root=root)
            with patch.dict(os.environ, {"RADAR_WATCHLIST_PATH": "../pasta_privada_segredo/outside.json"}, clear=False):
                with self.assertRaises(ValueError):
                    ats_watchlist.load_watchlist(root=root)

            # Mensagens de erro nao expoem diretorios fora do root
            missing = secret_dir / "missing.json"
            with self.assertRaises(FileNotFoundError) as ctx_missing:
                ats_watchlist.load_watchlist(explicit_path=missing)
            self.assertNotIn("pasta_privada_segredo", str(ctx_missing.exception))

            bad_json = secret_dir / "broken.json"
            bad_json.write_text("{json invalido", encoding="utf-8")
            with self.assertRaises(ats_watchlist.WatchlistValidationError) as ctx_json:
                ats_watchlist.load_watchlist(explicit_path=bad_json)
            self.assertNotIn("pasta_privada_segredo", str(ctx_json.exception))

    def test_validate_watchlist_schema_rejects_invalid_structures(self):
        self.assertTrue(ats_watchlist.validate_watchlist_schema("not-a-dict"))
        self.assertTrue(ats_watchlist.validate_watchlist_schema({}))
        self.assertTrue(ats_watchlist.validate_watchlist_schema({"inhire": "dock"}))
        self.assertTrue(ats_watchlist.validate_watchlist_schema({"inhire": ["dock"], "title_filter_keywords": "suporte"}))
        self.assertTrue(ats_watchlist.validate_watchlist_schema({"workday": [{"company": "X", "host": "x.wd1.myworkdayjobs.com"}]}))
        self.assertTrue(ats_watchlist.validate_watchlist_schema({"oracle": [{"company": "X", "host": "x.fa.ocs.oraclecloud.com"}]}))

    def test_load_watchlist_enforces_max_watchlist_bytes_before_reading(self):
        self.assertEqual(ats_watchlist.MAX_WATCHLIST_BYTES, 5 * 1024 * 1024)
        with tempfile.TemporaryDirectory() as tmp:
            big_path = Path(tmp) / "huge_watchlist.json"
            big_path.write_text('{"inhire": ["' + ("a" * 2048) + '"]}', encoding="utf-8")
            with patch.object(ats_watchlist, "MAX_WATCHLIST_BYTES", 512):
                with self.assertRaises(ats_watchlist.WatchlistValidationError) as ctx:
                    ats_watchlist.load_watchlist(explicit_path=big_path)
            self.assertIn("limite", str(ctx.exception).lower())


class SecurityAndAgentShieldTests(unittest.TestCase):
    def test_slug_and_host_validation_blocks_path_traversal_and_ssrf(self):
        calls = []

        def spy_opener(req, timeout=12):
            calls.append(req.full_url)
            return _FakeHTTPResponse({})

        for bad_slug in ("../etc", "dock/admin", "dock\\admin", "dock\r\nX-Evil: 1", "dock?a=1", "dock#frag", "", "   "):
            with self.assertRaises(ValueError, msg=f"InHire devia rejeitar {bad_slug!r}"):
                ats_watchlist.fetch_inhire_tenant(bad_slug, opener=spy_opener)
            with self.assertRaises(ValueError, msg=f"Greenhouse devia rejeitar {bad_slug!r}"):
                ats_watchlist.fetch_greenhouse_board(bad_slug, opener=spy_opener)

        bad_workday_entries = [
            {"company": "Evil", "host": "127.0.0.1", "tenant": "t", "site": "s"},
            {"company": "Evil", "host": "localhost", "tenant": "t", "site": "s"},
            {"company": "Evil", "host": "evil.example.com", "tenant": "t", "site": "s"},
            {"company": "Evil", "host": "a.wd1.myworkdayjobs.com/path", "tenant": "t", "site": "s"},
            {"company": "Evil", "host": "a.wd1.myworkdayjobs.com", "tenant": "../t", "site": "s"},
            {"company": "Evil", "host": "a.wd1.myworkdayjobs.com", "tenant": "t", "site": "s/../../x"},
        ]
        for entry in bad_workday_entries:
            with self.assertRaises(ValueError, msg=f"Workday devia rejeitar {entry!r}"):
                ats_watchlist.fetch_workday_site(entry, opener=spy_opener)

        bad_oracle_entries = [
            {"company": "Evil", "host": "169.254.169.254", "site": "CX_1"},
            {"company": "Evil", "host": "evil.example.com", "site": "CX_1"},
            {"company": "Evil", "host": "fa.ocs.oraclecloud.com", "site": "CX_1;limit=9999"},
            {"company": "Evil", "host": "fa.ocs.oraclecloud.com", "site": "../CX_1"},
            {"company": "Evil", "host": "fa.ocs.oraclecloud.com", "site": "CX_1\nX: 1"},
        ]
        for entry in bad_oracle_entries:
            with self.assertRaises(ValueError, msg=f"Oracle devia rejeitar {entry!r}"):
                ats_watchlist.fetch_oracle_site(entry, opener=spy_opener)

        self.assertEqual(calls, [], "Nenhuma requisicao HTTP deve ocorrer para slugs/hosts invalidos")

    def test_responses_and_http_errors_are_closed_and_max_bytes_enforced(self):
        ok_resp = _FakeHTTPResponse({"jobs": []})
        ats_watchlist.fetch_greenhouse_board("stone", opener=lambda req, timeout=12: ok_resp)
        self.assertTrue(ok_resp.closed)

        huge_resp = _FakeHTTPResponse("x" * 2048)
        with self.assertRaises(ValueError):
            ats_watchlist.fetch_greenhouse_board("stone", opener=lambda req, timeout=12: huge_resp, max_bytes=256)
        self.assertTrue(huge_resp.closed)

        spy_err = _SpyHTTPError("https://boards-api.greenhouse.io/v1/boards/stone/jobs?content=true", 404, "Not Found")

        def failing_opener(req, timeout=12):
            raise spy_err

        res = ats_watchlist.fetch_watchlist_jobs(
            {"greenhouse": ["stone"]},
            opener=failing_opener,
        )
        self.assertTrue(spy_err.was_closed)
        self.assertEqual(res.jobs, [])
        self.assertEqual(len(res.errors), 1)

    def test_default_opener_uses_enrichment_safe_urlopen(self):
        called_urls = []

        def fake_safe_urlopen(req, timeout=10, max_redirects=5):
            called_urls.append((req.full_url, timeout))
            if "greenhouse" in req.full_url:
                return _FakeHTTPResponse({"jobs": []})
            return _FakeHTTPResponse({"data": []})

        with patch.object(enrichment, "safe_urlopen", side_effect=fake_safe_urlopen):
            ats_watchlist.fetch_greenhouse_board("stone", timeout=9)
            remotar.fetch_remotar_jobs(timeout=7)

        self.assertEqual(len(called_urls), 2)
        self.assertIn("boards-api.greenhouse.io/v1/boards/stone/jobs?content=true", called_urls[0][0])
        self.assertEqual(called_urls[0][1], 9)
        self.assertIn("api.remotar.com.br/jobs", called_urls[1][0])
        self.assertEqual(called_urls[1][1], 7)

    def test_ats_watchlist_and_remotar_support_opener_director_interface(self):
        class _FakeOpenerDirector:
            def __init__(self, response):
                self._response = response
                self.opened = []

            def open(self, req, timeout=12):
                self.opened.append((req.full_url, timeout))
                return self._response

        gh_resp = _FakeHTTPResponse({"jobs": []})
        gh_dir = _FakeOpenerDirector(gh_resp)
        self.assertEqual(ats_watchlist.fetch_greenhouse_board("stone", timeout=8, opener=gh_dir), [])
        self.assertTrue(gh_resp.closed)
        self.assertEqual(len(gh_dir.opened), 1)

        rem_resp = _FakeHTTPResponse({"data": []})
        rem_dir = _FakeOpenerDirector(rem_resp)
        rem_res = remotar.fetch_remotar_jobs(timeout=6, opener=rem_dir)
        self.assertEqual(rem_res.errors, [])
        self.assertTrue(rem_resp.closed)
        self.assertEqual(len(rem_dir.opened), 1)

    def test_is_brazil_eligible_location_rejects_foreign_uf_collisions_and_foreign_remote(self):
        rejected_cases = [
            ("Boston, MA, United States", "US"),
            ("Boston, MA", ""),
            ("Philadelphia, PA, USA", ""),
            ("Madrid, ES", ""),
            ("Charleston, SC, USA", ""),
            ("Stockholm, SE", ""),
            ("Lima, PE", ""),
            ("Mexico City, DF", ""),
            ("Bucharest, RO", ""),
            ("Remoto", "PT"),
            ("Remoto - Portugal", ""),
            ("Remote - MENA", ""),
        ]
        for loc, country in rejected_cases:
            self.assertFalse(
                ats_watchlist.is_brazil_eligible_location(
                    loc,
                    country=country,
                    title="Analista de Suporte N2",
                    default_brazil_board=False,
                ),
                msg=f"Local estrangeiro deveria retornar False: loc={loc!r}, country={country!r}",
            )

        accepted_cases = [
            ("São Paulo, SP, Brazil", ""),
            ("João Pessoa - PB", ""),
            ("Remoto - Brasil", ""),
            ("Remoto", "BR"),
            ("Vitória - ES", ""),
            ("Recife - PE", ""),
        ]
        for loc, country in accepted_cases:
            self.assertTrue(
                ats_watchlist.is_brazil_eligible_location(
                    loc,
                    country=country,
                    title="Application Support Engineer",
                    default_brazil_board=False,
                ),
                msg=f"Local BR valido deveria retornar True: loc={loc!r}, country={country!r}",
            )


class InHireCollectorTests(unittest.TestCase):
    def test_inhire_headers_prefilter_before_detail_and_normalizes(self):
        seen_requests = []
        listing_payload = {
            "jobsPage": [
                {
                    "jobId": "11111111-2222-3333-4444-555555555555",
                    "displayName": "Analista de Suporte N2 - Cartões",
                    "location": "Brasil",
                    "workplaceType": "remote",
                    "publishedAt": "2026-12-06T12:00:00Z",
                    "department": "Operações",
                    "status": "published",
                },
                {
                    "jobId": "22222222-2222-3333-4444-555555555555",
                    "displayName": "Analista de Tecnologia de Produto",
                    "location": "Brasil",
                    "workplaceType": "remote",
                    "publishedAt": "2026-12-06T12:00:00Z",
                    "status": "published",
                },
                {
                    "jobId": "33333333-2222-3333-4444-555555555555",
                    "displayName": "Application Support Engineer",
                    "location": "New York, NY, United States",
                    "workplaceType": "remote",
                    "publishedAt": "2026-12-06T12:00:00Z",
                    "status": "published",
                },
                {
                    "jobId": "44444444-2222-3333-4444-555555555555",
                    "displayName": "Analista de NOC N2",
                    "location": "Remoto - Brasil",
                    "workplaceType": "remote",
                    "publishedAt": "2026-12-05T15:00:00Z",
                    "status": "published",
                },
            ]
        }
        detail_payload_1 = {
            "jobId": "11111111-2222-3333-4444-555555555555",
            "status": "published",
            "description": "<main><p>Suporte N2 em operações de cartões, SQL Oracle, APIs REST e Splunk.</p></main><footer>Política de privacidade do COMPLEO</footer>",
            "requirements": "<p>Experiência com incidentes e troubleshooting.</p>",
        }
        detail_payload_4 = {
            "jobId": "44444444-2222-3333-4444-555555555555",
            "status": "published",
            "description": "<p>Monitoramento NOC 24x7, Datadog, Splunk e incidentes críticos.</p>",
        }

        def fake_opener(req, timeout=12):
            seen_requests.append(req)
            if req.full_url.endswith("/public/pages"):
                return _FakeHTTPResponse(listing_payload)
            if req.full_url.endswith("/11111111-2222-3333-4444-555555555555"):
                return _FakeHTTPResponse(detail_payload_1)
            if req.full_url.endswith("/44444444-2222-3333-4444-555555555555"):
                return _FakeHTTPResponse(detail_payload_4)
            raise AssertionError(f"URL inesperada: {req.full_url}")

        jobs = ats_watchlist.fetch_inhire_tenant(
            "dock",
            opener=fake_opener,
            fetch_details=True,
            title_keywords=["suporte", "noc"],
        )

        self.assertEqual(len(jobs), 2)
        # Apenas 1 listagem + 2 detalhes (NUNCA busca detalhe da vaga de Tecnologia ou New York!)
        self.assertEqual(len(seen_requests), 3)
        for req in seen_requests:
            self.assertEqual(_header_get(req, "X-Inhire-Client"), "web-inhire")
            self.assertEqual(_header_get(req, "X-Tenant"), "dock")

        titles = [j["title"] for j in jobs]
        self.assertIn("Analista de Suporte N2 - Cartões", titles)
        self.assertIn("Analista de NOC N2", titles)
        self.assertNotIn("Analista de Tecnologia de Produto", titles)

        first = jobs[0]
        self.assertEqual(first["source"], "inhire")
        self.assertEqual(first["work_model"], "remote")
        self.assertEqual(first["country"], "BR")
        self.assertEqual(first["market"], "BR")
        self.assertTrue(pipeline.is_safe_http_url(first["url"]))
        self.assertIn("dock.inhire.app/vagas/11111111-2222-3333-4444-555555555555", first["url"])
        self.assertIn("SQL Oracle", first["description"])
        self.assertNotIn("COMPLEO", first["description"])
        self.assertEqual(pipeline.classify_section(first), "remoto_br")

    def test_inhire_skips_closed_jobs_and_degrades_on_detail_timeout(self):
        listing = {
            "jobsPage": [
                {
                    "jobId": "aaaa1111-2222-3333-4444-555555555555",
                    "displayName": "Analista de Suporte N2",
                    "location": "Brasil",
                    "workplaceType": "remote",
                    "status": "published",
                },
                {
                    "jobId": "bbbb1111-2222-3333-4444-555555555555",
                    "displayName": "Analista de Suporte N3",
                    "location": "Brasil",
                    "workplaceType": "remote",
                    "status": "closed",
                },
            ]
        }

        def fake_opener(req, timeout=12):
            if req.full_url.endswith("/public/pages"):
                return _FakeHTTPResponse(listing)
            raise TimeoutError("detail timed out")

        jobs = ats_watchlist.fetch_inhire_tenant("matera", opener=fake_opener, fetch_details=True)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["title"], "Analista de Suporte N2")

    def test_inhire_ignores_malicious_job_id_from_listing_payload(self):
        seen_urls = []
        listing = {
            "jobsPage": [
                {
                    "jobId": "../../admin/secret",
                    "displayName": "Analista de Suporte N2",
                    "location": "Brasil",
                    "workplaceType": "remote",
                }
            ]
        }

        def fake_opener(req, timeout=12):
            seen_urls.append(req.full_url)
            return _FakeHTTPResponse(listing)

        jobs = ats_watchlist.fetch_inhire_tenant("dock", opener=fake_opener, fetch_details=True)
        self.assertEqual(jobs, [])
        self.assertEqual(len(seen_urls), 1)

    def test_inhire_reads_published_date_from_detail_fallback_and_continues_on_invalid_url(self):
        listing = {
            "jobsPage": [
                {
                    "jobId": "55555555-2222-3333-4444-555555555555",
                    "displayName": "Analista de Suporte N2",
                    "location": "Remoto - Brasil",
                    "workplaceType": "remote",
                    "url": "mailto:rh@dock.tech",
                    "applyUrl": "https://dock.inhire.app/vagas/55555555-2222-3333-4444-555555555555",
                    "status": "published",
                }
            ]
        }
        detail = {
            "jobId": "55555555-2222-3333-4444-555555555555",
            "status": "published",
            "publishedAt": "2026-12-06T09:30:00Z",
            "description": "<p>Suporte N2 em pagamentos e cartoes.</p>",
        }

        def fake_opener(req, timeout=12):
            if req.full_url.endswith("/public/pages"):
                return _FakeHTTPResponse(listing)
            return _FakeHTTPResponse(detail)

        jobs = ats_watchlist.fetch_inhire_tenant("dock", opener=fake_opener, fetch_details=True)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["published_date"], "2026-12-06T09:30:00Z")
        self.assertEqual(jobs[0]["url"], "https://dock.inhire.app/vagas/55555555-2222-3333-4444-555555555555")


class GreenhouseCollectorTests(unittest.TestCase):
    def test_greenhouse_fetches_content_true_unescapes_html_and_filters_brazil(self):
        seen_urls = []
        payload = {
            "jobs": [
                {
                    "id": 9001,
                    "title": "Analista de Sustentação de Sistemas N2",
                    "absolute_url": "https://boards.greenhouse.io/stone/jobs/9001",
                    "first_published": "2026-12-06T10:00:00-03:00",
                    "location": {"name": "Remote - Brazil"},
                    "departments": [{"name": "Sustentação"}],
                    "content": "&lt;nav&gt;Menu&lt;/nav&gt;&lt;p&gt;Atuar com SQL, APIs REST &amp;amp; Webhooks em pagamentos.&lt;/p&gt;",
                },
                {
                    "id": 9002,
                    "title": "Application Support Engineer",
                    "absolute_url": "https://boards.greenhouse.io/stone/jobs/9002",
                    "location": {"name": "New York, NY"},
                    "content": "&lt;p&gt;US only role.&lt;/p&gt;",
                },
                {
                    "id": 9003,
                    "title": "Analista de Suporte Técnico",
                    "absolute_url": "javascript:alert(1)",
                    "location": {"name": "Brasil - Remoto"},
                    "content": "&lt;p&gt;URL insegura deve ser ignorada.&lt;/p&gt;",
                },
                {
                    "id": 9004,
                    "title": "Analista de Suporte Local",
                    "absolute_url": "https://boards.greenhouse.io/stone/jobs/9004",
                    "location": {"name": "João Pessoa, PB - Híbrido"},
                    "content": "&lt;p&gt;Atuação híbrida na Paraíba com suporte N2.&lt;/p&gt;",
                },
            ]
        }

        def fake_opener(req, timeout=12):
            seen_urls.append(req.full_url)
            return _FakeHTTPResponse(payload)

        jobs = ats_watchlist.fetch_greenhouse_board(
            "stone",
            opener=fake_opener,
            title_keywords=["sustentacao", "suporte"],
        )

        self.assertEqual(seen_urls, ["https://boards-api.greenhouse.io/v1/boards/stone/jobs?content=true"])
        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0]["source"], "greenhouse")
        self.assertEqual(jobs[0]["work_model"], "remote")
        self.assertIn("APIs REST & Webhooks", jobs[0]["description"])
        self.assertNotIn("Menu", jobs[0]["description"])
        self.assertEqual(jobs[0]["categories"], ["Sustentação"])
        self.assertEqual(pipeline.classify_section(jobs[0]), "remoto_br")

        self.assertEqual(jobs[1]["work_model"], "hybrid")
        self.assertEqual(pipeline.classify_section(jobs[1]), "grande_joao_pessoa")

    def test_greenhouse_uses_brazil_secondary_office_when_primary_is_foreign(self):
        payload = {
            "jobs": [
                {
                    "id": 9100,
                    "title": "Application Support Engineer",
                    "absolute_url": "https://boards.greenhouse.io/adyen/jobs/9100",
                    "location": {"name": "London, UK"},
                    "offices": [{"name": "Remote, Brazil", "location": "Remote, Brazil"}],
                    "content": "&lt;p&gt;Support APIs and payment flows for Brazil.&lt;/p&gt;",
                }
            ]
        }
        jobs = ats_watchlist.fetch_greenhouse_board(
            "adyen",
            opener=lambda req, timeout=12: _FakeHTTPResponse(payload),
        )
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["city"], "Remote, Brazil")
        self.assertEqual(jobs[0]["work_model"], "remote")
        self.assertEqual(pipeline.classify_section(jobs[0]), "remoto_br")


class WorkdayCollectorTests(unittest.TestCase):
    def test_workday_posts_cxs_payload_filters_brazil_and_builds_canonical_url(self):
        captured = {}
        payload = {
            "total": 3,
            "jobPostings": [
                {
                    "title": "Analista de Suporte a Aplicações N2",
                    "externalPath": "/job/Brazil---Remote/Analista-Suporte-N2_JR-1001",
                    "locationsText": "Brazil - Remote",
                    "postedOn": "Posted 2 Days Ago",
                    "remoteType": "Remote",
                    "bulletFields": ["JR-1001", "CLT"],
                },
                {
                    "title": "Production Support Analyst",
                    "externalPath": "/job/Madrid---Spain/Production-Support_JR-1002",
                    "locationsText": "Madrid, Spain",
                    "postedOn": "Posted Today",
                    "remoteType": "Remote",
                },
                {
                    "title": "Analista de Marketing",
                    "externalPath": "/job/Sao-Paulo---Brazil/Marketing_JR-1003",
                    "locationsText": "São Paulo, Brazil",
                    "postedOn": "Posted Yesterday",
                    "remoteType": "Remote",
                },
            ],
        }

        def fake_opener(req, timeout=12):
            captured["url"] = req.full_url
            captured["method"] = req.get_method()
            captured["body"] = json.loads(req.data.decode("utf-8"))
            return _FakeHTTPResponse(payload)

        entry = {
            "company": "Santander",
            "host": "santander.wd3.myworkdayjobs.com",
            "tenant": "santander",
            "site": "SantanderCareers",
        }
        jobs = ats_watchlist.fetch_workday_site(
            entry,
            opener=fake_opener,
            title_keywords=["suporte", "production support"],
        )

        self.assertEqual(captured["method"], "POST")
        self.assertEqual(
            captured["url"],
            "https://santander.wd3.myworkdayjobs.com/wday/cxs/santander/SantanderCareers/jobs",
        )
        self.assertEqual(captured["body"], {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": ""})
        self.assertEqual(len(jobs), 1)
        job = jobs[0]
        self.assertEqual(job["company"], "Santander")
        self.assertEqual(job["source"], "workday")
        self.assertEqual(job["work_model"], "remote")
        self.assertEqual(
            job["url"],
            "https://santander.wd3.myworkdayjobs.com/SantanderCareers/job/Brazil---Remote/Analista-Suporte-N2_JR-1001",
        )
        self.assertIsNotNone(pipeline.parse_date(job["published_date"]))
        self.assertEqual(pipeline.classify_section(job), "remoto_br")

    def test_workday_parses_pt_br_and_english_relative_dates(self):
        from datetime import datetime

        ref_now = datetime(2026, 12, 7, 15, 0, tzinfo=pipeline.BR_TZ)
        cases = [
            ("Publicado há 2 dias", "2026-12-05"),
            ("há 3 dias", "2026-12-04"),
            ("2 dias atrás", "2026-12-05"),
            ("Publicado hoje", "2026-12-07"),
            ("Publicado ontem", "2026-12-06"),
            ("Posted 2 Days Ago", "2026-12-05"),
        ]
        for raw_label, expected_iso in cases:
            self.assertEqual(
                ats_watchlist._parse_workday_posted_on(raw_label, now=ref_now),
                expected_iso,
                msg=f"Falha ao parsear data Workday: {raw_label!r}",
            )

    def test_workday_retries_http_429_with_capped_retry_after_and_backoff(self):
        entry = {
            "company": "Santander",
            "host": "santander.wd3.myworkdayjobs.com",
            "tenant": "santander",
            "site": "SantanderCareers",
        }
        ok_payload = {
            "total": 1,
            "jobPostings": [
                {
                    "title": "Analista de Suporte N2",
                    "externalPath": "/job/Brazil---Remote/Suporte-N2_JR-2001",
                    "locationsText": "Brazil - Remote",
                    "postedOn": "Posted Today",
                    "remoteType": "Remote",
                }
            ],
        }

        # 1. Recupera apos dois 429 respeitando Retry-After limitado a <= 5s
        sleeps: list[float] = []
        errors_created: list[_SpyHTTPError] = []
        attempts = {"n": 0}

        def opener_recover(req, timeout=12):
            attempts["n"] += 1
            if attempts["n"] == 1:
                err = _SpyHTTPError(req.full_url, 429, "Too Many Requests", headers={"Retry-After": "2"})
                errors_created.append(err)
                raise err
            if attempts["n"] == 2:
                err = _SpyHTTPError(req.full_url, 429, "Too Many Requests", headers={"Retry-After": "90"})
                errors_created.append(err)
                raise err
            return _FakeHTTPResponse(ok_payload)

        jobs = ats_watchlist.fetch_workday_site(
            entry,
            opener=opener_recover,
            title_keywords=["suporte"],
            sleep_fn=sleeps.append,
        )
        self.assertEqual(len(jobs), 1)
        self.assertEqual(attempts["n"], 3)
        self.assertEqual(sleeps, [2.0, 5.0])
        self.assertTrue(all(e.was_closed for e in errors_created))

        # 2. Sem Retry-After usa backoff exponencial <= 5s e para apos max_retries=2
        sleeps_backoff: list[float] = []
        errors_exhausted: list[_SpyHTTPError] = []

        def opener_always_429(req, timeout=12):
            err = _SpyHTTPError(req.full_url, 429, "Too Many Requests")
            errors_exhausted.append(err)
            raise err

        with self.assertRaises(HTTPError) as ctx:
            ats_watchlist.fetch_workday_site(
                entry,
                opener=opener_always_429,
                backoff_base=1.5,
                sleep_fn=sleeps_backoff.append,
            )
        self.assertEqual(ctx.exception.code, 429)
        self.assertEqual(len(errors_exhausted), 3)
        self.assertEqual(sleeps_backoff, [1.5, 3.0])
        self.assertTrue(all(e.was_closed for e in errors_exhausted))

        # 3. HTTP 500 nao aciona retry
        sleeps_500: list[float] = []
        err_500 = _SpyHTTPError("https://santander.wd3.myworkdayjobs.com/wday/cxs/santander/SantanderCareers/jobs", 500, "Server Error")

        def opener_500(req, timeout=12):
            raise err_500

        with self.assertRaises(HTTPError) as ctx500:
            ats_watchlist.fetch_workday_site(entry, opener=opener_500, sleep_fn=sleeps_500.append)
        self.assertEqual(ctx500.exception.code, 500)
        self.assertEqual(sleeps_500, [])
        self.assertTrue(err_500.was_closed)

    def test_workday_gentle_spacing_in_watchlist_and_single_concurrency_guard(self):
        watchlist = {
            "title_filter_keywords": ["suporte"],
            "workday": [
                {
                    "company": "Santander",
                    "host": "santander.wd3.myworkdayjobs.com",
                    "tenant": "santander",
                    "site": "SantanderCareers",
                },
                {
                    "company": "Mastercard",
                    "host": "mastercard.wd1.myworkdayjobs.com",
                    "tenant": "mastercard",
                    "site": "CorporateCareers",
                },
                {
                    "company": "Fiserv",
                    "host": "fiserv.wd5.myworkdayjobs.com",
                    "tenant": "fiserv",
                    "site": "EXT",
                },
            ],
        }
        sleeps: list[float] = []
        mastercard_calls = {"n": 0}

        def fake_opener(req, timeout=12):
            if "mastercard" in req.full_url:
                mastercard_calls["n"] += 1
                if mastercard_calls["n"] == 1:
                    raise _SpyHTTPError(req.full_url, 429, "Too Many Requests", headers={"Retry-After": "1.5"})
            return _FakeHTTPResponse({"jobPostings": []})

        res = ats_watchlist.fetch_watchlist_jobs(
            watchlist,
            ats_filter="workday",
            opener=fake_opener,
            sleep_fn=sleeps.append,
        )
        self.assertEqual(res.errors, [])
        self.assertEqual(mastercard_calls["n"], 2)
        # Espacamento gentil antes da 2a entrada + retry 429 da Mastercard + espacamento antes da 3a entrada
        self.assertEqual(
            sleeps,
            [
                ats_watchlist.DEFAULT_WORKDAY_SPACING,
                1.5,
                ats_watchlist.DEFAULT_WORKDAY_SPACING,
            ],
        )

        # Guarda de concorrencia garante no maximo 1 requisicao Workday ativa simultaneamente
        in_flight = 0
        max_in_flight = 0
        state_lock = threading.Lock()

        def slow_opener(req, timeout=12):
            nonlocal in_flight, max_in_flight
            with state_lock:
                in_flight += 1
                max_in_flight = max(max_in_flight, in_flight)
            try:
                time.sleep(0.05)
                return _FakeHTTPResponse({"jobPostings": []})
            finally:
                with state_lock:
                    in_flight -= 1

        entry = watchlist["workday"][0]
        threads = [
            threading.Thread(
                target=ats_watchlist.fetch_workday_site,
                args=(entry,),
                kwargs={"opener": slow_opener, "sleep_fn": lambda _: None},
            )
            for _ in range(3)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5.0)
        self.assertEqual(max_in_flight, 1)


class OracleCollectorTests(unittest.TestCase):
    def test_oracle_fetches_finder_endpoint_filters_brazil_and_normalizes(self):
        seen_urls = []
        payload = {
            "items": [
                {
                    "requisitionList": [
                        {
                            "Id": "50123",
                            "Title": "Analista de Sustentação N2 - Pagamentos",
                            "PrimaryLocation": "São Paulo, SP, Brazil",
                            "PrimaryLocationCountry": "BR",
                            "WorkplaceType": "Remote",
                            "PostedDate": "2026-12-06",
                            "ShortDescriptionStr": "<p>Atuar com sustentação de sistemas financeiros, SQL e APIs REST.</p>",
                        },
                        {
                            "Id": "50124",
                            "Title": "Application Support Specialist",
                            "PrimaryLocation": "Austin, TX, United States",
                            "PrimaryLocationCountry": "US",
                            "WorkplaceType": "Remote",
                            "PostedDate": "2026-12-06",
                        },
                        {
                            "Id": "50125",
                            "Title": "TechOps Engineer",
                            "PrimaryLocation": "Remote",
                            "PrimaryLocationCountry": "US",
                            "SecondaryLocations": [{"Name": "Remote, Brazil", "CountryCode": "BR"}],
                            "WorkplaceType": "Remote",
                            "PostedDate": "2026-12-05",
                            "ShortDescriptionStr": "<p>TechOps e incidentes para LATAM/Brasil.</p>",
                        },
                    ]
                }
            ]
        }

        def fake_opener(req, timeout=12):
            seen_urls.append(req.full_url)
            return _FakeHTTPResponse(payload)

        entry = {
            "company": "PicPay",
            "host": "fa-eucx-saasfaprod1.fa.ocs.oraclecloud.com",
            "site": "CX_1001",
        }
        jobs = ats_watchlist.fetch_oracle_site(
            entry,
            opener=fake_opener,
            title_keywords=["sustentacao", "application support", "techops"],
        )

        self.assertEqual(
            seen_urls,
            [
                "https://fa-eucx-saasfaprod1.fa.ocs.oraclecloud.com/hcmRestApi/resources/latest/"
                "recruitingCEJobRequisitions?onlyData=true&expand=requisitionList.secondaryLocations"
                "&finder=findReqs;siteNumber=CX_1001,limit=50"
            ],
        )
        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0]["company"], "PicPay")
        self.assertEqual(jobs[0]["source"], "oracle")
        self.assertEqual(jobs[0]["work_model"], "remote")
        self.assertIn("/sites/CX_1001/job/50123", jobs[0]["url"])
        self.assertIn("sustentação de sistemas financeiros", jobs[0]["description"])
        self.assertEqual(pipeline.classify_section(jobs[0]), "remoto_br")

    def test_oracle_url_fallback_continues_past_invalid_external_url_and_blocks_pt_remote(self):
        payload = {
            "items": [
                {
                    "requisitionList": [
                        {
                            "Id": "60001",
                            "Title": "Analista de Suporte N2 - Fallback ApplyUrl",
                            "PrimaryLocation": "Remoto - Brasil",
                            "PrimaryLocationCountry": "BR",
                            "ExternalApplyURL": "mailto:vagas@picpay.com",
                            "ApplyUrl": "https://careers.picpay.com/jobs/60001",
                            "WorkplaceType": "Remote",
                            "PostedDate": "2026-12-06",
                        },
                        {
                            "Id": "60002",
                            "Title": "Analista de Suporte N2 - Fallback JavaScript",
                            "PrimaryLocation": "Remoto - Brasil",
                            "PrimaryLocationCountry": "BR",
                            "ExternalApplyURL": "javascript:void(0)",
                            "url": "https://careers.picpay.com/jobs/60002",
                            "WorkplaceType": "Remote",
                            "PostedDate": "2026-12-06",
                        },
                        {
                            "Id": "60003",
                            "Title": "Analista de Suporte N2 - Fallback Canonical",
                            "PrimaryLocation": "Remoto - Brasil",
                            "PrimaryLocationCountry": "BR",
                            "ExternalApplyURL": "mailto:vagas@picpay.com",
                            "WorkplaceType": "Remote",
                            "PostedDate": "2026-12-06",
                        },
                        {
                            "Id": "60004",
                            "Title": "Analista de Suporte N2",
                            "PrimaryLocation": "Remoto",
                            "PrimaryLocationCountry": "PT",
                            "WorkplaceType": "Remote",
                            "PostedDate": "2026-12-06",
                        },
                        {
                            "Id": "60005",
                            "Title": "Analista de Suporte N2",
                            "PrimaryLocation": "Boston, MA, United States",
                            "PrimaryLocationCountry": "US",
                            "WorkplaceType": "Remote",
                            "PostedDate": "2026-12-06",
                        },
                    ]
                }
            ]
        }
        entry = {
            "company": "PicPay",
            "host": "fa-eucx-saasfaprod1.fa.ocs.oraclecloud.com",
            "site": "CX_1001",
        }
        jobs = ats_watchlist.fetch_oracle_site(
            entry,
            opener=lambda req, timeout=12: _FakeHTTPResponse(payload),
            title_keywords=["suporte"],
        )
        self.assertEqual(len(jobs), 3)
        self.assertEqual(jobs[0]["url"], "https://careers.picpay.com/jobs/60001")
        self.assertEqual(jobs[1]["url"], "https://careers.picpay.com/jobs/60002")
        self.assertIn("/sites/CX_1001/job/60003", jobs[2]["url"])


class WatchlistOrchestratorTests(unittest.TestCase):
    def test_fetch_watchlist_jobs_aggregates_and_isolates_failures(self):
        watchlist = {
            "title_filter_keywords": ["suporte", "sustentacao"],
            "inhire": ["dock", "missing_404", "../evil"],
            "greenhouse": ["stone", "timeout_board"],
            "workday": [
                {
                    "company": "Santander",
                    "host": "santander.wd3.myworkdayjobs.com",
                    "tenant": "santander",
                    "site": "SantanderCareers",
                },
                {
                    "company": "Edenred",
                    "host": "edenred.wd3.myworkdayjobs.com",
                    "tenant": "edenred",
                    "site": "Edenred",
                },
            ],
            "oracle": [
                {
                    "company": "PicPay",
                    "host": "fa-eucx-saasfaprod1.fa.ocs.oraclecloud.com",
                    "site": "CX_1001",
                },
                {
                    "company": "Dell",
                    "host": "fa-euwp-saasfaprod1.fa.ocs.oraclecloud.com",
                    "site": "CX_1",
                },
            ],
        }

        def fake_opener(req, timeout=12):
            url = req.full_url
            if "api.inhire.app" in url:
                tenant = _header_get(req, "X-Tenant")
                if tenant == "missing_404":
                    raise _SpyHTTPError(url, 404, "Not Found")
                if url.endswith("/public/pages"):
                    return _FakeHTTPResponse({
                        "jobsPage": [
                            {
                                "jobId": "11111111-1111-1111-1111-111111111111",
                                "displayName": "Analista de Suporte N2",
                                "location": "Brasil",
                                "workplaceType": "remote",
                            },
                            {
                                "jobId": "22222222-2222-2222-2222-222222222222",
                                "displayName": "Designer de Produto",
                                "location": "Brasil",
                                "workplaceType": "remote",
                            },
                        ]
                    })
                return _FakeHTTPResponse({"description": "<p>Suporte N2 em pagamentos.</p>"})

            if "boards-api.greenhouse.io" in url:
                if "/timeout_board/" in url:
                    raise TimeoutError("timed out")
                return _FakeHTTPResponse({
                    "jobs": [
                        {
                            "id": 10,
                            "title": "Analista de Sustentação N2",
                            "absolute_url": "https://boards.greenhouse.io/stone/jobs/10",
                            "location": {"name": "Remote - Brazil"},
                            "content": "&lt;p&gt;Sustentação e SQL.&lt;/p&gt;",
                        }
                    ]
                })

            if "santander.wd3.myworkdayjobs.com" in url:
                return _FakeHTTPResponse({
                    "jobPostings": [
                        {
                            "title": "Analista de Suporte Técnico",
                            "externalPath": "/job/Brazil---Remote/Suporte_JR1",
                            "locationsText": "Brazil - Remote",
                            "remoteType": "Remote",
                            "postedOn": "Posted Today",
                        }
                    ]
                })
            if "edenred.wd3.myworkdayjobs.com" in url:
                return _FakeHTTPResponse("{json quebrado", content_type="application/json")

            if "CX_1001" in url:
                return _FakeHTTPResponse({
                    "items": [{
                        "requisitionList": [{
                            "Id": "900",
                            "Title": "Analista de Suporte N2",
                            "PrimaryLocation": "Remote, Brazil",
                            "PrimaryLocationCountry": "BR",
                            "WorkplaceType": "Remote",
                            "PostedDate": "2026-12-06",
                        }]
                    }]
                })
            if "CX_1" in url:
                raise _SpyHTTPError(url, 500, "Internal Server Error")

            raise AssertionError(f"URL inesperada: {url}")

        result = ats_watchlist.fetch_watchlist_jobs(watchlist, opener=fake_opener)

        self.assertIsInstance(result, ats_watchlist.WatchlistResult)
        self.assertEqual(result.connector, "ats_watchlist")
        self.assertEqual(result.fetched_count, 4)
        self.assertEqual(len(result.jobs), 4)
        self.assertGreaterEqual(result.skipped_count, 1)
        self.assertEqual(len(result.errors), 5)
        self.assertEqual({j["source"] for j in result.jobs}, {"inhire", "greenhouse", "workday", "oracle"})
        self.assertEqual(set(result.per_ats.keys()), {"inhire", "greenhouse", "workday", "oracle"})
        self.assertEqual(result.per_ats["inhire"]["errors"], 2)
        self.assertEqual(result.per_ats["greenhouse"]["errors"], 1)
        self.assertEqual(result.per_ats["workday"]["errors"], 1)
        self.assertEqual(result.per_ats["oracle"]["errors"], 1)

    def test_fetch_watchlist_jobs_respects_ats_filter(self):
        watchlist = {
            "inhire": ["dock"],
            "greenhouse": ["stone"],
            "workday": [],
            "oracle": [],
        }
        called = []

        def fake_opener(req, timeout=12):
            called.append(req.full_url)
            return _FakeHTTPResponse({"jobs": []})

        res = ats_watchlist.fetch_watchlist_jobs(watchlist, opener=fake_opener, ats_filter="greenhouse")
        self.assertEqual(len(called), 1)
        self.assertIn("greenhouse.io", called[0])
        self.assertEqual(list(res.per_ats.keys()), ["greenhouse"])

        with self.assertRaises(ValueError):
            ats_watchlist.fetch_watchlist_jobs(watchlist, opener=fake_opener, ats_filter=["unknown_ats"])

    def test_greenhouse_default_max_bytes_is_15mb_while_other_ats_remain_5mb(self):
        self.assertEqual(ats_watchlist.DEFAULT_MAX_BYTES, 5_000_000)
        self.assertEqual(ats_watchlist.DEFAULT_GREENHOUSE_MAX_BYTES, 15_000_000)

        over_5mb_pad = "x" * 5_500_000
        gh_payload = json.dumps(
            {
                "jobs": [
                    {
                        "id": 77,
                        "title": "Analista de Suporte N2",
                        "absolute_url": "https://boards.greenhouse.io/stone/jobs/77",
                        "location": {"name": "Remote - Brazil"},
                        "content": "<p>Suporte N2 em APIs REST.</p>",
                        "pad": over_5mb_pad,
                    }
                ]
            },
            ensure_ascii=False,
        ).encode("utf-8")
        other_ats_over_5mb = (b'{"jobsPage": [], "pad": "' + over_5mb_pad.encode("ascii") + b'"}')

        gh_direct_resp = _FakeHTTPResponse(gh_payload)
        direct_jobs = ats_watchlist.fetch_greenhouse_board(
            "stone",
            opener=lambda req, timeout=12: gh_direct_resp,
        )
        self.assertEqual(len(direct_jobs), 1)
        self.assertEqual(gh_direct_resp.read_calls, [ats_watchlist.DEFAULT_GREENHOUSE_MAX_BYTES + 1])
        self.assertTrue(gh_direct_resp.closed)

        responses_by_ats: dict[str, _FakeHTTPResponse] = {}

        def multi_ats_opener(req, timeout=12):
            url = req.full_url
            if "boards-api.greenhouse.io" in url:
                resp = _FakeHTTPResponse(gh_payload)
                responses_by_ats["greenhouse"] = resp
                return resp
            if "api.inhire.app" in url:
                resp = _FakeHTTPResponse(other_ats_over_5mb)
                responses_by_ats["inhire"] = resp
                return resp
            if "myworkdayjobs.com" in url:
                resp = _FakeHTTPResponse(other_ats_over_5mb)
                responses_by_ats["workday"] = resp
                return resp
            if "oraclecloud.com" in url:
                resp = _FakeHTTPResponse(other_ats_over_5mb)
                responses_by_ats["oracle"] = resp
                return resp
            raise AssertionError(f"URL inesperada: {url}")

        watchlist = {
            "inhire": ["dock"],
            "greenhouse": ["stone"],
            "workday": [
                {
                    "company": "Santander",
                    "host": "santander.wd3.myworkdayjobs.com",
                    "tenant": "santander",
                    "site": "SantanderCareers",
                }
            ],
            "oracle": [
                {
                    "company": "PicPay",
                    "host": "fa-eucx-saasfaprod1.fa.ocs.oraclecloud.com",
                    "site": "CX_1001",
                }
            ],
        }
        res = ats_watchlist.fetch_watchlist_jobs(watchlist, opener=multi_ats_opener)

        self.assertEqual(len(res.jobs), 1)
        self.assertEqual(res.jobs[0]["source"], "greenhouse")
        self.assertEqual(responses_by_ats["greenhouse"].read_calls, [15_000_001])
        for other_ats in ("inhire", "workday", "oracle"):
            self.assertEqual(responses_by_ats[other_ats].read_calls, [5_000_001])
            self.assertEqual(res.per_ats[other_ats]["errors"], 1)
            self.assertTrue(responses_by_ats[other_ats].closed)
        self.assertEqual(res.per_ats["greenhouse"]["errors"], 0)
        self.assertEqual(len(res.errors), 3)

        explicit_res = ats_watchlist.fetch_watchlist_jobs(
            {"greenhouse": ["stone"]},
            opener=lambda req, timeout=12: _FakeHTTPResponse(gh_payload),
            max_bytes=256,
        )
        self.assertEqual(explicit_res.jobs, [])
        self.assertEqual(explicit_res.per_ats["greenhouse"]["errors"], 1)
        self.assertTrue(any("256 bytes" in err for err in explicit_res.errors))


class RemotarCollectorTests(unittest.TestCase):
    def test_remotar_api_filters_100_percent_remote_br_and_normalizes(self):
        api_payload = {
            "data": [
                {
                    "id": "job-101",
                    "title": "Analista de Suporte N2 - Fintech",
                    "company": {"name": "Fintech Remota"},
                    "externalLink": "https://remotar.com.br/job/job-101/analista-suporte-n2",
                    "description": "<header>Menu</header><main><p>Suporte N2, SQL, Oracle e APIs REST.</p></main>",
                    "createdAt": "2026-12-06T14:00:00Z",
                    "tags": ["SQL", "APIs REST", "Suporte N2"],
                    "category": "Suporte",
                    "workModel": "remote",
                    "location": "Brasil",
                    "country": "Brasil",
                },
                {
                    "id": "job-102",
                    "title": "Analista de Suporte Híbrido",
                    "company": {"name": "Empresa Hibrida"},
                    "externalLink": "https://remotar.com.br/job/job-102/hibrido",
                    "description": "<p>Atuação híbrida 2x por semana em São Paulo.</p>",
                    "workModel": "hybrid",
                    "location": "São Paulo - SP",
                },
                {
                    "id": "job-103",
                    "title": "Technical Support Engineer",
                    "company": {"name": "US Corp"},
                    "externalLink": "https://remotar.com.br/job/job-103/us-only",
                    "description": "<p>Remote US only.</p>",
                    "workModel": "remote",
                    "location": "United States Only",
                    "country": "US",
                },
                {
                    "id": "job-104",
                    "title": "Analista de Suporte XSS",
                    "company": {"name": "Bad URL"},
                    "externalLink": "javascript:alert(1)",
                    "description": "<p>Remoto Brasil</p>",
                    "workModel": "remote",
                    "location": "Brasil",
                },
                {
                    "id": "job-105",
                    "title": "Designer UX Pleno",
                    "company": {"name": "Design Co"},
                    "externalLink": "https://remotar.com.br/job/job-105/ux",
                    "description": "<p>Figma e prototipação.</p>",
                    "workModel": "remote",
                    "location": "Brasil",
                },
            ]
        }

        result = remotar.fetch_remotar_jobs(
            queries=["suporte"],
            limit=10,
            opener=lambda req, timeout=12: _FakeHTTPResponse(api_payload),
        )

        self.assertIsInstance(result, remotar.RemotarResult)
        self.assertEqual(result.connector, "remotar")
        self.assertEqual(result.errors, [])
        self.assertEqual(result.fetched_count, 1)
        self.assertEqual(len(result.jobs), 1)
        self.assertEqual(result.skipped_count, 4)

        job = result.jobs[0]
        self.assertEqual(job["source"], "remotar")
        self.assertEqual(job["company"], "Fintech Remota")
        self.assertEqual(job["work_model"], "remote")
        self.assertEqual(job["country"], "BR")
        self.assertEqual(job["market"], "BR")
        self.assertIn("SQL, Oracle e APIs REST", job["description"])
        self.assertNotIn("Menu", job["description"])
        self.assertEqual(pipeline.classify_section(job), "remoto_br")

    def test_remotar_falls_back_to_html_jsonld_when_api_returns_403(self):
        html_page = """
        <html><head>
        <script type="application/ld+json">
        {
          "@context": "https://schema.org",
          "@type": "ItemList",
          "itemListElement": [
            {
              "@type": "JobPosting",
              "title": "Analista de Sustentação N2",
              "hiringOrganization": {"@type": "Organization", "name": "Pagamentos BR"},
              "url": "https://remotar.com.br/job/555/analista-sustentacao-n2",
              "datePosted": "2026-12-06",
              "jobLocationType": "TELECOMMUTE",
              "applicantLocationRequirements": {"@type": "Country", "name": "Brasil"},
              "description": "<p>Sustentação de sistemas, SQL, APIs REST e gestão de incidentes.</p>"
            },
            {
              "@type": "JobPosting",
              "title": "Support Analyst US",
              "hiringOrganization": {"@type": "Organization", "name": "USA Inc"},
              "url": "https://remotar.com.br/job/556/support-us",
              "datePosted": "2026-12-06",
              "jobLocationType": "TELECOMMUTE",
              "applicantLocationRequirements": {"@type": "Country", "name": "United States"},
              "description": "<p>Must reside in the United States.</p>"
            }
          ]
        }
        </script>
        </head><body><h1>Remotar</h1></body></html>
        """

        def fake_opener(req, timeout=12):
            if "api.remotar.com.br" in req.full_url:
                raise _SpyHTTPError(req.full_url, 403, "Forbidden")
            return _FakeHTTPResponse(html_page, content_type="text/html; charset=utf-8")

        result = remotar.fetch_remotar_jobs(opener=fake_opener)
        self.assertEqual(result.connector, "remotar")
        self.assertEqual(result.fetched_count, 1)
        self.assertEqual(result.skipped_count, 1)
        self.assertEqual(result.jobs[0]["title"], "Analista de Sustentação N2")
        self.assertEqual(result.jobs[0]["company"], "Pagamentos BR")
        self.assertEqual(result.jobs[0]["source"], "remotar")
        self.assertEqual(result.jobs[0]["work_model"], "remote")
        self.assertEqual(result.jobs[0]["country"], "BR")
        self.assertEqual(result.jobs[0]["market"], "BR")

    def test_remotar_falls_back_to_html_cards_when_jsonld_absent(self):
        html_page = """
        <html><body>
          <main>
            <article class="job-card">
              <a href="/job/777/analista-de-suporte-n2">Analista de Suporte N2</a>
              <span class="company">SaaS Brasil</span>
              <p>100% Remoto Brasil - SQL, APIs REST e atendimento técnico B2B.</p>
            </article>
            <article class="job-card">
              <a href="/job/778/analista-presencial">Analista de Suporte Presencial</a>
              <span class="company">Empresa SP</span>
              <p>Presencial em São Paulo</p>
            </article>
          </main>
        </body></html>
        """

        def fake_opener(req, timeout=12):
            if "api.remotar.com.br" in req.full_url:
                return _FakeHTTPResponse("{invalid json", content_type="application/json")
            return _FakeHTTPResponse(html_page, content_type="text/html; charset=utf-8")

        result = remotar.fetch_remotar_jobs(opener=fake_opener)
        self.assertEqual(result.fetched_count, 1)
        self.assertEqual(result.jobs[0]["url"], "https://remotar.com.br/job/777/analista-de-suporte-n2")
        self.assertEqual(result.jobs[0]["source"], "remotar")
        self.assertEqual(result.jobs[0]["work_model"], "remote")

    def test_remotar_degrades_safely_on_403_500_timeout_and_invalid_json(self):
        scenarios = [
            lambda req, timeout=12: (_ for _ in ()).throw(_SpyHTTPError(req.full_url, 403, "Forbidden")),
            lambda req, timeout=12: (_ for _ in ()).throw(_SpyHTTPError(req.full_url, 500, "Server Error")),
            lambda req, timeout=12: (_ for _ in ()).throw(TimeoutError("connection timed out")),
            lambda req, timeout=12: (_ for _ in ()).throw(URLError("dns failure")),
            lambda req, timeout=12: _FakeHTTPResponse("{invalid json", content_type="application/json"),
        ]
        for opener in scenarios:
            result = remotar.fetch_remotar_jobs(opener=opener)
            self.assertIsInstance(result, remotar.RemotarResult)
            self.assertEqual(result.connector, "remotar")
            self.assertEqual(result.jobs, [])
            self.assertEqual(result.fetched_count, 0)
            self.assertGreaterEqual(len(result.errors), 1)

    def test_remotar_next_data_fallback_dedup_limit_and_query_sanitization(self):
        next_payload = {
            "props": {
                "pageProps": {
                    "jobs": [
                        {
                            "id": "n1",
                            "slug": "suporte-n2",
                            "title": "Analista de Suporte N2",
                            "company": "Fintech Next",
                            "description": "<p>Suporte e sustentacao remota Brasil.</p>",
                            "location": "Brasil",
                            "workModel": "remote",
                        },
                        {
                            "id": "n2",
                            "slug": "sustentacao-n2",
                            "title": "Analista de Sustentacao e Suporte",
                            "company": "Banco Digital",
                            "description": "<p>Sustentacao de sistemas financeiros.</p>",
                            "location": "Brasil",
                            "workModel": "remote",
                        },
                    ]
                }
            }
        }
        html_page = (
            "<html><body>"
            f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(next_payload)}</script>'
            "</body></html>"
        )
        seen_urls = []

        def fake_opener(req, timeout=12):
            seen_urls.append(req.full_url)
            if "api.remotar.com.br" in req.full_url:
                return _FakeHTTPResponse('"maintenance"', content_type="application/json")
            return _FakeHTTPResponse(html_page, content_type="text/html; charset=utf-8")

        result = remotar.fetch_remotar_jobs(
            queries=["suporte\r\nX-Injected: 1", "suporte"],
            limit=1,
            opener=fake_opener,
        )
        for url in seen_urls:
            self.assertNotIn("\r", url)
            self.assertNotIn("\n", url)
        self.assertEqual(result.method, "html-nextdata")
        self.assertEqual(result.fetched_count, 1)
        self.assertEqual(result.jobs[0]["url"], "https://remotar.com.br/job/n1/suporte-n2")

    def test_remotar_closes_responses_and_http_errors_and_enforces_max_bytes(self):
        spy_err = _SpyHTTPError("https://api.remotar.com.br/jobs", 500, "Server Error")
        html_resp = _FakeHTTPResponse("<html><body>Sem vagas</body></html>", content_type="text/html")

        def fake_opener(req, timeout=12):
            if "api.remotar.com.br" in req.full_url:
                raise spy_err
            return html_resp

        res = remotar.fetch_remotar_jobs(opener=fake_opener)
        self.assertTrue(spy_err.was_closed)
        self.assertTrue(html_resp.closed)
        self.assertEqual(res.jobs, [])
        self.assertEqual(len(res.errors), 2)

        huge_resp = _FakeHTTPResponse("{" + ("a" * 2048), content_type="application/json")
        res_huge = remotar.fetch_remotar_jobs(
            opener=lambda req, timeout=12: huge_resp,
            max_bytes=128,
        )
        self.assertTrue(huge_resp.closed)
        self.assertEqual(res_huge.jobs, [])
        self.assertTrue(any("limite" in err for err in res_huge.errors))

    def test_remotar_url_rejects_protocol_relative_and_continues_on_invalid_first_url(self):
        self.assertEqual(remotar._build_remotar_url({"externalLink": "//evil.example.com/phish"}), "")
        self.assertEqual(
            remotar._build_remotar_url({
                "externalLink": "//evil.example.com/phish",
                "url": "/job/888/suporte-n2",
            }),
            "https://remotar.com.br/job/888/suporte-n2",
        )
        self.assertEqual(
            remotar._build_remotar_url({
                "externalLink": "mailto:jobs@empresa.com",
                "url": "https://remotar.com.br/job/889/suporte-n2",
            }),
            "https://remotar.com.br/job/889/suporte-n2",
        )
        self.assertEqual(
            remotar._build_remotar_url({
                "externalLink": "javascript:alert(1)",
                "applyUrl": "https://remotar.com.br/job/890/suporte-n2",
            }),
            "https://remotar.com.br/job/890/suporte-n2",
        )

    def test_remotar_card_parser_validates_hostname_closes_company_tags_and_extracts_dates(self):
        html_page = """
        <html><body>
          <article class="job-card">
            <a href="https://evil.example.com/remotar.com.br/job/1">Phishing Suporte N2</a>
            <span class="company">Evil Corp</span>
            <p>100% Remoto Brasil</p>
          </article>
          <article class="job-card">
            <a href="https://evil-remotar.com.br/job/2">Spoofed Domain Suporte N2</a>
            <span class="company">Spoof Corp</span>
            <p>100% Remoto Brasil</p>
          </article>
          <article class="job-card">
            <a href="https://www.remotar.com.br/job/779/analista-suporte-a">Analista de Suporte N2 A</a>
            <a class="company" href="/company/fintech-a">Fintech A</a>
            <time datetime="2026-12-06T10:00:00Z">06/12/2026</time>
            <p>100% Remoto Brasil - SQL e APIs REST.</p>
          </article>
          <article class="job-card">
            <a href="/job/780/analista-suporte-b">Analista de Suporte N2 B</a>
            <h2 class="empresa">Fintech B</h2>
            <span>Publicado há 2 dias</span>
            <p>100% Remoto Brasil - Cartões e Pagamentos.</p>
          </article>
          <article class="job-card">
            <a href="/job/781/analista-suporte-c">Analista de Suporte N2 C</a>
            <small class="org">Fintech C</small>
            <span>05/12/2026</span>
            <p>100% Remoto Brasil - Sustentação N2.</p>
          </article>
        </body></html>
        """
        cards, method = remotar.parse_remotar_html(html_page)
        self.assertEqual(method, "html-cards")
        self.assertEqual(len(cards), 3)
        self.assertEqual([c["company"] for c in cards], ["Fintech A", "Fintech B", "Fintech C"])
        self.assertEqual(cards[0]["published_date"], "2026-12-06T10:00:00Z")
        self.assertIsNotNone(pipeline.parse_date(cards[1]["published_date"]))
        self.assertEqual(cards[2]["published_date"], "2026-12-05")

    def test_remotar_jsonld_extracts_property_value_identifier_and_fallback_counts_ok(self):
        import connectors

        html_page = """
        <html><head>
        <script type="application/ld+json">
        {
          "@context": "https://schema.org",
          "@type": "JobPosting",
          "identifier": {"@type": "PropertyValue", "name": "Remotar", "value": "rm-555"},
          "title": "Analista de Suporte N2",
          "hiringOrganization": {"@type": "Organization", "name": "Pagamentos BR"},
          "url": "https://remotar.com.br/job/555/analista-suporte-n2",
          "datePosted": "2026-12-06",
          "jobLocationType": "TELECOMMUTE",
          "applicantLocationRequirements": {"@type": "Country", "name": "Brasil"},
          "description": "<p>Suporte N2 em pagamentos, SQL e APIs REST.</p>"
        }
        </script>
        </head><body></body></html>
        """

        def fake_opener(req, timeout=12):
            if "api.remotar.com.br" in req.full_url:
                raise _SpyHTTPError(req.full_url, 403, "Forbidden")
            return _FakeHTTPResponse(html_page, content_type="text/html; charset=utf-8")

        result = remotar.fetch_remotar_jobs(opener=fake_opener)
        self.assertEqual(len(result.jobs), 1)
        self.assertEqual(result.jobs[0]["id"], "rm-555")
        self.assertEqual(result.jobs[0]["country"], "BR")
        self.assertEqual(result.errors, [])
        self.assertGreaterEqual(len(result.warnings), 1)

        jobs, summary = connectors.collect_local_connector_jobs(["remotar"], opener=fake_opener)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(summary["connectors_ok"], 1)
        self.assertEqual(summary["connectors_failed"], 0)
        self.assertTrue(summary["by_connector"]["remotar"]["ok"])

    def test_remotar_does_not_forge_remote_without_explicit_remote_signal_on_city(self):
        api_payload = {
            "data": [
                {
                    "id": "rm-ambig-sp",
                    "title": "Analista de Suporte N2",
                    "company": {"name": "Empresa SP"},
                    "externalLink": "https://empresasp.inhire.app/vagas/aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa/suporte-n2",
                    "description": "<p>Suporte N2, SQL, APIs REST e gestão de incidentes.</p>",
                    "createdAt": "2026-12-23T12:00:00Z",
                    "location": "São Paulo",
                }
            ]
        }
        result = remotar.fetch_remotar_jobs(
            queries=[""],
            limit=10,
            opener=lambda req, timeout=12: _FakeHTTPResponse(api_payload),
        )
        self.assertEqual(len(result.jobs), 1)
        self.assertNotEqual(result.jobs[0]["work_model"], "remote")

    def test_remotar_api_rejects_type_hybrid_cielo_177613_and_ignores_remote_benefit_noise(self):
        cielo_like_desc = (
            "<p>Buscamos uma pessoa para integrar nosso time de Tecnologia na sustentacao "
            "e operacao dos sistemas que suportam o PIX na Cielo e plataforma Matera.</p>"
            "<p>Beneficios: Auxilio Trabalho Remoto, Seguro de Vida, Previdencia Privada.</p>"
        )
        api_payload = {
            "data": [
                {
                    "id": 177613,
                    "title": "Analista de Sustentação de Sistemas Pleno",
                    "company": {"name": "Cielo"},
                    "externalLink": "https://cielo.inhire.app/tecnologia/vagas/431bdd69-1989-4dab-9c4e-ea5b681759ae/analista-de-sustentacao-de-sistemas-pleno-or-matera",
                    "description": cielo_like_desc,
                    "createdAt": "2026-12-22T14:39:53.912-03:00",
                    "city": "Barueri",
                    "state": "SP",
                    "type": "hybrid",
                    "jobBenefits": [{"description": "Auxílio Trabalho Remoto"}],
                },
                {
                    "id": 177999,
                    "title": "Analista de Suporte Sistemas",
                    "company": {"name": "Empresa Beneficio"},
                    "externalLink": "https://empresab.inhire.app/vagas/bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb/suporte",
                    "description": "<p>Atuacao em sistemas financeiros.</p><p>Beneficios: Auxilio Trabalho Remoto e VA.</p>",
                    "createdAt": "2026-12-25T10:00:00-03:00",
                    "city": "São Paulo",
                    "state": "SP",
                },
                {
                    "id": 178000,
                    "title": "Analista de Suporte N2",
                    "company": {"name": "Fintech Remota"},
                    "externalLink": "https://fintech.inhire.app/vagas/cccccccc-cccc-cccc-cccc-cccccccccccc/suporte-n2",
                    "description": "<p>Vaga 100% remota no Brasil para sustentacao N2, SQL e APIs REST.</p>",
                    "createdAt": "2026-12-25T11:00:00-03:00",
                    "city": "Brasil",
                    "type": "remote",
                },
            ]
        }
        result = remotar.fetch_remotar_jobs(
            queries=[""],
            limit=10,
            opener=lambda req, timeout=12: _FakeHTTPResponse(api_payload),
        )
        urls = [j["url"] for j in result.jobs]
        self.assertNotIn(
            "https://cielo.inhire.app/tecnologia/vagas/431bdd69-1989-4dab-9c4e-ea5b681759ae/analista-de-sustentacao-de-sistemas-pleno-or-matera",
            urls,
        )
        for j in result.jobs:
            if j["company"] == "Empresa Beneficio":
                self.assertNotEqual(j["work_model"], "remote")
        self.assertEqual([j["company"] for j in result.jobs if j["work_model"] == "remote"], ["Fintech Remota"])


if __name__ == "__main__":
    unittest.main()
