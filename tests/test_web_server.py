#!/usr/bin/env python3
"""Testes de integracao e seguranca (TDD) para src/web_server.py."""

from __future__ import annotations

import concurrent.futures
import http.client
import io
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import dedup_store
import pipeline_v2
import semantic_evaluator
import web_server


def _http_request(
    port: int,
    method: str,
    path: str,
    *,
    body: dict | bytes | str | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    req_headers: dict[str, str] = {}
    if headers:
        req_headers.update(headers)

    payload: bytes | None = None
    if isinstance(body, dict):
        payload = json.dumps(body).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")
    elif isinstance(body, str):
        payload = body.encode("utf-8")
    elif isinstance(body, bytes):
        payload = body

    try:
        conn.request(method, path, body=payload, headers=req_headers)
        resp = conn.getresponse()
        raw = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, resp_headers, raw
    finally:
        conn.close()


def _extract_cookie_pair(set_cookie_header: str) -> str:
    return set_cookie_header.split(";", 1)[0].strip()


class WebServerIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmpdir.name)
        self.db_path = self.tmp / "radar.sqlite3"
        self.auth_file = self.tmp / "auth.json"
        self.runs_dir = self.tmp / "web_runs"
        self.web_dir = self.tmp / "web"
        self.web_dir.mkdir(parents=True, exist_ok=True)
        (self.web_dir / "index.html").write_text(
            "<!doctype html><html><body><h1>Radar v3</h1></body></html>\n",
            encoding="utf-8",
            newline="\n",
        )
        (self.web_dir / "styles.css").write_text("body { color: #111; }\n", encoding="utf-8", newline="\n")
        (self.web_dir / "app.js").write_text("console.log('radar');\n", encoding="utf-8", newline="\n")
        (self.tmp / "outside_secret.txt").write_text("TOP_SECRET_DATA\n", encoding="utf-8", newline="\n")

        self.username = "radar_admin"
        self.password = "S3nhaForte!2026"
        web_server.save_credentials(self.auth_file, self.username, self.password)

        self._seed_database_and_latest()
        self.profile_path = self._write_synthetic_profile_with_pii()
        self.watchlist_path = ROOT / "config" / "watchlist.example.json"

        self.server = web_server.create_server(
            host="127.0.0.1",
            port=0,
            db_path=self.db_path,
            web_dir=self.web_dir,
            auth_file=self.auth_file,
            runs_dir=self.runs_dir,
            no_auth=False,
            profile_path=self.profile_path,
            watchlist_path=self.watchlist_path,
            pipeline_cmd_builder=self._fake_pipeline_cmd_builder,
            quiet=True,
        )
        self.port = self.server.server_address[1]
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._thread.join(timeout=5)
        self._tmpdir.cleanup()

    def _seed_database_and_latest(self) -> None:
        with dedup_store.RadarStore(self.db_path) as store:
            obs1 = store.record_job_observation(
                {
                    "title": "Analista de Suporte N2 Pagamentos",
                    "company": "Dock",
                    "url": "https://dock.inhire.app/vagas/11111111-1111-1111-1111-111111111111",
                    "section": "remoto_br",
                    "work_model": "Remoto",
                    "city": "Brasil",
                    "source": "ats_watchlist",
                    "description": "Sustentacao de cartoes ISO 8583, APIs REST e SQL Oracle.",
                    "reasons": ["ISO 8583", "SQL Oracle"],
                    "published_at": "2026-12-06T10:00:00-03:00",
                    "liveness_status": "alive",
                },
                decision="recommended",
                score=86,
                track_winner="A",
                seen_at="2026-12-06T12:00:00-03:00",
            )
            self.job1_key = obs1["job_key"]

            obs2 = store.record_job_observation(
                {
                    "title": "Especialista em Sustentacao N2/N3",
                    "company": "Celcoin",
                    "url": "https://celcoin.gupy.io/jobs/9876543",
                    "section": "remoto_br",
                    "work_model": "Remoto",
                    "city": "Remoto BR",
                    "source": "gupy_mcp",
                    "description": "Analise de incidentes RCA, APIs, Splunk e Datadog.",
                    "reasons": ["RCA", "Datadog"],
                    "published_at": "2026-12-05T09:00:00-03:00",
                    "liveness_status": "alive",
                },
                decision="below_min_score",
                score=65,
                track_winner="B",
                seen_at="2026-12-05T10:00:00-03:00",
            )
            self.job2_key = obs2["job_key"]

            obs3 = store.record_job_observation(
                {
                    "title": "Analista de Suporte Tecnico Local",
                    "company": "Alfa Tech PB",
                    "url": "https://alfatech.example.org/vagas/suporte-jp",
                    "section": "grande_joao_pessoa",
                    "work_model": "Hibrido",
                    "city": "Joao Pessoa",
                    "source": "remotar",
                    "description": "Suporte N2 presencial/hibrido em Joao Pessoa com Jira e SQL.",
                    "reasons": ["Joao Pessoa", "Jira"],
                    "published_at": "2026-12-04T08:00:00-03:00",
                    "liveness_status": "alive",
                },
                decision="below_min_score",
                score=52,
                track_winner="C",
                seen_at="2026-12-04T09:00:00-03:00",
            )
            self.job3_key = obs3["job_key"]

            # Simula repostagem da job2 com nova URL e publicacao > 21 dias depois
            store.record_job_observation(
                {
                    "title": "Especialista em Sustentacao N2/N3",
                    "company": "Celcoin",
                    "url": "https://celcoin.gupy.io/jobs/9876999",
                    "section": "remoto_br",
                    "work_model": "Remoto",
                    "city": "Remoto BR",
                    "source": "gupy_mcp",
                    "description": "Analise de incidentes RCA, APIs, Splunk e Datadog.",
                    "published_at": "2027-01-05T09:00:00-03:00",
                    "liveness_status": "alive",
                },
                decision="below_min_score",
                score=65,
                track_winner="B",
                seen_at="2027-01-05T10:00:00-03:00",
            )

            # Rejeicao no Hard Gate
            store.record_gate_rejection(
                {
                    "title": "Desenvolvedor Java Senior",
                    "company": "Banco Beta",
                    "url": "https://bancobeta.example.org/jobs/java-sr",
                    "section": "remoto_br",
                    "source": "jobspy",
                    "description": "Desenvolvimento backend em Java Spring Boot com ingles fluente.",
                },
                gate_result=[
                    {
                        "rule_id": "hc_dev_producao",
                        "reason": "Vaga focada em desenvolvimento de software em producao.",
                        "span": "Desenvolvedor Java Senior",
                    },
                    {
                        "rule_id": "hc_idioma_obrigatorio",
                        "reason": "Exige ingles fluente.",
                        "span": "ingles fluente",
                    },
                ],
                rejected_at="2026-12-06T11:00:00-03:00",
            )

        # Cria latest/vagas_ranqueadas.json com metadados ricos para job1 + 1 vaga nova fora do SQLite
        latest_dir = self.runs_dir / "latest"
        latest_dir.mkdir(parents=True, exist_ok=True)
        latest_payload = {
            "generated_at": "2026-12-07T08:00:00-03:00",
            "schema_version": "3.0",
            "count": 2,
            "sections": {"remoto_br": 2, "grande_joao_pessoa": 0},
            "hard_gate": {
                "evaluated": 10,
                "passed": 8,
                "blocked": 2,
                "by_rule": {"hc_dev_producao": 1, "hc_idioma_obrigatorio": 1},
            },
            "jobs": [
                {
                    "title": "Analista de Suporte N2 Pagamentos",
                    "company": "Dock",
                    "url": "https://dock.inhire.app/vagas/11111111-1111-1111-1111-111111111111?utm_source=radar",
                    "section": "remoto_br",
                    "work_model": "Remoto",
                    "city": "Brasil",
                    "source": "ats_watchlist",
                    "score": 86,
                    "track_winner": "A",
                    "track_scores": {"A": 86, "B": 79, "C": 75},
                    "evidence_spans": ["ISO 8583", "APIs REST", "SQL Oracle"],
                    "gaps": ["Kafka"],
                    "rationale_ptbr": "Forte aderencia em operacoes de cartoes e SQL.",
                    "cv_facts_verified": True,
                    "coverage": 84,
                    "observed_fit": 88,
                    "published_at_br": "2026-12-06T10:00:00-03:00",
                    "liveness_status": "alive",
                },
                {
                    "title": "Application Support Analyst N2",
                    "company": "Stone",
                    "url": "https://boards.greenhouse.io/stone/jobs/445566",
                    "section": "remoto_br",
                    "work_model": "Remoto",
                    "city": "Brasil",
                    "source": "ats_watchlist",
                    "score": 78,
                    "track_winner": "C",
                    "track_scores": {"A": 72, "B": 74, "C": 78},
                    "evidence_spans": ["Application Support", "ITSM", "SLA"],
                    "gaps": ["Dynatrace"],
                    "rationale_ptbr": "Excelente encaixe para trilha C em Application Support.",
                    "cv_facts_verified": True,
                    "coverage": 76,
                    "observed_fit": 80,
                    "published_at_br": "2026-12-07T07:30:00-03:00",
                    "liveness_status": "alive",
                },
            ],
        }
        (latest_dir / "vagas_ranqueadas.json").write_text(
            json.dumps(latest_payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )

    def _write_synthetic_profile_with_pii(self) -> Path:
        base = json.loads((ROOT / "config" / "perfil.example.json").read_text(encoding="utf-8"))
        # PII sintetico montado por concatenacao para nunca deixar literais no codigo-fonte
        self.synth_email = "candidato.teste" + "@" + "gmail.com"
        self.synth_phone = "+55 (83) 9" + "9876-5432"
        self.synth_cpf = "123" + ".456." + "789-01"
        self.synth_win_path = "C:" + "\\" + "Users" + "\\" + "PessoaFake\\curriculo.pdf"
        self.synth_address = "Rua Privada 999, Apto 101"

        base["candidato"]["nome"] = "Nome Privado Completo"
        base["candidato"]["email"] = self.synth_email
        base["candidato"]["telefone"] = self.synth_phone
        base["candidato"]["cpf"] = self.synth_cpf
        base["candidato"]["endereco"] = self.synth_address
        base["fontes_suporte_locais"]["caminho_privado"] = self.synth_win_path
        base["cargos_alvo_prioritarios"].append(f"Analista N2 contato {self.synth_email}")

        profile_file = self.tmp / "perfil_privado_teste.json"
        profile_file.write_text(
            json.dumps(base, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        return profile_file

    def _fake_pipeline_cmd_builder(self, params: dict, run_dir: Path, db_path: Path) -> list[str]:
        # Modo lento se min_score == 99 para testar lock de concorrencia (409) e cancelamento
        if int(params.get("min_score", 70)) == 99:
            script = (
                "import time, sys\n"
                "print('run lento iniciado', flush=True)\n"
                "for i in range(60):\n"
                "    time.sleep(0.2)\n"
                "print('fim', flush=True)\n"
            )
            return [sys.executable, "-u", "-c", script]

        script = (
            "import json, pathlib, sys\n"
            "out_dir = pathlib.Path(sys.argv[1])\n"
            "print('Etapa 1: coletando conectores fake', flush=True)\n"
            "print('Etapa 2: gerando vagas_ranqueadas.json', flush=True)\n"
            "payload = {\n"
            "  'generated_at': '2026-12-07T09:00:00-03:00',\n"
            "  'schema_version': '3.0',\n"
            "  'count': 1,\n"
            "  'sections': {'remoto_br': 1, 'grande_joao_pessoa': 0},\n"
            "  'hard_gate': {'evaluated': 3, 'passed': 1, 'blocked': 2, 'by_rule': {'hc_dev_producao': 2}},\n"
            "  'enrichment': {'attempted': 1, 'enriched': 1},\n"
            "  'jobs': [{\n"
            "    'title': 'Analista de Suporte N2 APIs FakeRun',\n"
            "    'company': 'Matera',\n"
            "    'url': 'https://matera.inhire.app/vagas/22222222-2222-2222-2222-222222222222',\n"
            "    'section': 'remoto_br',\n"
            "    'work_model': 'Remoto',\n"
            "    'city': 'Brasil',\n"
            "    'source': 'ats_watchlist',\n"
            "    'score': 91,\n"
            "    'track_winner': 'A',\n"
            "    'evidence_spans': ['APIs REST', 'SQL'],\n"
            "    'gaps': [],\n"
            "    'rationale_ptbr': 'Gerada pelo run fake.'\n"
            "  }]\n"
            "}\n"
            "(out_dir / 'vagas_ranqueadas.json').write_text(json.dumps(payload), encoding='utf-8')\n"
            "print('Pipeline concluido com sucesso.', flush=True)\n"
        )
        return [sys.executable, "-u", "-c", script, str(run_dir)]

    def _login(self, extra_headers: dict[str, str] | None = None) -> tuple[str, str]:
        status, headers, raw = _http_request(
            self.port,
            "POST",
            "/api/auth/login",
            body={"username": self.username, "password": self.password},
            headers=extra_headers,
        )
        self.assertEqual(status, 200, raw.decode("utf-8", errors="replace"))
        data = json.loads(raw.decode("utf-8"))
        self.assertTrue(data["authenticated"])
        self.assertEqual(data["username"], self.username)
        self.assertTrue(data["csrf_token"])
        set_cookie = headers.get("set-cookie", "")
        self.assertIn("HttpOnly", set_cookie)
        self.assertIn("SameSite=Lax", set_cookie)
        return _extract_cookie_pair(set_cookie), data["csrf_token"]

    def _assert_security_headers(self, headers: dict[str, str], *, is_api: bool) -> None:
        self.assertEqual(headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(headers.get("x-frame-options"), "DENY")
        self.assertEqual(headers.get("referrer-policy"), "no-referrer")
        self.assertEqual(headers.get("content-security-policy"), web_server.CSP_HEADER)
        if is_api:
            self.assertEqual(headers.get("cache-control"), "no-store")

    def test_health_public_and_security_headers(self) -> None:
        status, headers, raw = _http_request(self.port, "GET", "/api/health")
        self.assertEqual(status, 200)
        self._assert_security_headers(headers, is_api=True)
        self.assertEqual(json.loads(raw.decode("utf-8")), {"ok": True, "service": "radar-v3-web"})

    def test_auth_required_on_protected_api_routes(self) -> None:
        for path in (
            "/api/overview",
            "/api/jobs",
            "/api/crm/applications",
            "/api/crm/search?q=Dock",
            "/api/runs",
            "/api/audit/gate",
            "/api/audit/reposts",
            "/api/profile",
        ):
            with self.subTest(path=path):
                status, headers, raw = _http_request(self.port, "GET", path)
                self.assertEqual(status, 401)
                self._assert_security_headers(headers, is_api=True)
                self.assertEqual(json.loads(raw.decode("utf-8"))["error"], "unauthorized")

        status, _, _ = _http_request(
            self.port,
            "POST",
            "/api/crm/status",
            body={"job_key": self.job1_key, "status": "salva"},
        )
        self.assertEqual(status, 401)

    def test_login_logout_secure_cookie_and_csrf_enforcement(self) -> None:
        # Antes do login: /api/auth/me indica nao autenticado
        status, _, raw = _http_request(self.port, "GET", "/api/auth/me")
        self.assertEqual(status, 200)
        me_anon = json.loads(raw.decode("utf-8"))
        self.assertFalse(me_anon["authenticated"])
        self.assertTrue(me_anon["auth_enabled"])
        self.assertEqual(me_anon["csrf_token"], "")

        # Login atras de proxy HTTPS deve incluir Secure no cookie
        status, headers, raw = _http_request(
            self.port,
            "POST",
            "/api/auth/login",
            body={"username": self.username, "password": self.password},
            headers={"X-Forwarded-Proto": "https"},
        )
        self.assertEqual(status, 200)
        self.assertIn("Secure", headers.get("set-cookie", ""))
        cookie = _extract_cookie_pair(headers["set-cookie"])
        csrf = json.loads(raw.decode("utf-8"))["csrf_token"]

        # /api/auth/me autenticado
        status, _, raw = _http_request(self.port, "GET", "/api/auth/me", headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        me_auth = json.loads(raw.decode("utf-8"))
        self.assertTrue(me_auth["authenticated"])
        self.assertEqual(me_auth["username"], self.username)
        self.assertEqual(me_auth["csrf_token"], csrf)

        # POST sem X-CSRF-Token -> 403
        status, headers, raw = _http_request(
            self.port,
            "POST",
            "/api/crm/status",
            body={"job_key": self.job1_key, "status": "salva"},
            headers={"Cookie": cookie},
        )
        self.assertEqual(status, 403)
        self._assert_security_headers(headers, is_api=True)
        self.assertEqual(json.loads(raw.decode("utf-8"))["error"], "invalid_csrf")

        # POST com X-CSRF-Token incorreto -> 403
        status, _, raw = _http_request(
            self.port,
            "POST",
            "/api/crm/status",
            body={"job_key": self.job1_key, "status": "salva"},
            headers={"Cookie": cookie, "X-CSRF-Token": "token-invalido"},
        )
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(raw.decode("utf-8"))["error"], "invalid_csrf")

        # Logout com CSRF valido expira o cookie
        status, headers, raw = _http_request(
            self.port,
            "POST",
            "/api/auth/logout",
            headers={"Cookie": cookie, "X-CSRF-Token": csrf},
        )
        self.assertEqual(status, 200)
        self.assertIn("Max-Age=0", headers.get("set-cookie", ""))
        self.assertEqual(json.loads(raw.decode("utf-8")), {"ok": True})

    def test_login_rate_limit_429_after_five_failures(self) -> None:
        # Sem --trust-proxy (padrao seguro), X-Real-IP deve ser ignorado
        for attempt in range(5):
            status, headers, raw = _http_request(
                self.port,
                "POST",
                "/api/auth/login",
                body={"username": self.username, "password": f"errada-{attempt}"},
                headers={"X-Real-IP": f"198.51.100.{10 + attempt}"},
            )
            self.assertEqual(status, 401, f"Tentativa {attempt + 1} deveria retornar 401")
            self._assert_security_headers(headers, is_api=True)
            self.assertEqual(json.loads(raw.decode("utf-8"))["error"], "invalid_credentials")

        # 6a tentativa do mesmo peer (127.0.0.1) bloqueada com 429 mesmo alterando X-Real-IP
        status, headers, raw = _http_request(
            self.port,
            "POST",
            "/api/auth/login",
            body={"username": self.username, "password": self.password},
            headers={"X-Real-IP": "198.51.100.99"},
        )
        self.assertEqual(status, 429)
        self._assert_security_headers(headers, is_api=True)
        self.assertEqual(json.loads(raw.decode("utf-8"))["error"], "too_many_attempts")

        # Com --trust-proxy, X-Real-IP valido de peer loopback isola os buckets por IP
        proxy_srv = web_server.create_server(
            host="127.0.0.1",
            port=0,
            db_path=self.db_path,
            web_dir=self.web_dir,
            auth_file=self.auth_file,
            runs_dir=self.runs_dir,
            no_auth=False,
            trust_proxy=True,
            quiet=True,
        )
        proxy_port = proxy_srv.server_address[1]
        t = threading.Thread(target=proxy_srv.serve_forever, daemon=True)
        t.start()
        try:
            client_headers = {"X-Real-IP": "198.51.100.42"}
            for attempt in range(5):
                st, _, _ = _http_request(
                    proxy_port,
                    "POST",
                    "/api/auth/login",
                    body={"username": self.username, "password": f"errada-{attempt}"},
                    headers=client_headers,
                )
                self.assertEqual(st, 401)

            st, _, raw = _http_request(
                proxy_port,
                "POST",
                "/api/auth/login",
                body={"username": self.username, "password": self.password},
                headers=client_headers,
            )
            self.assertEqual(st, 429)
            self.assertEqual(json.loads(raw.decode("utf-8"))["error"], "too_many_attempts")

            # Outro IP valido continua podendo autenticar
            st_ok, _, raw_ok = _http_request(
                proxy_port,
                "POST",
                "/api/auth/login",
                body={"username": self.username, "password": self.password},
                headers={"X-Real-IP": "198.51.100.99"},
            )
            self.assertEqual(st_ok, 200)
            self.assertTrue(json.loads(raw_ok.decode("utf-8"))["authenticated"])

            # X-Real-IP malformado cai de volta para o peer loopback (127.0.0.1) sem aceitar lixo
            st_mal, _, _ = _http_request(
                proxy_port,
                "POST",
                "/api/auth/login",
                body={"username": self.username, "password": self.password},
                headers={"X-Real-IP": "not-an-ip, 1.2.3.4"},
            )
            self.assertEqual(st_mal, 200)
        finally:
            proxy_srv.shutdown()
            proxy_srv.server_close()
            t.join(timeout=5)

    def test_static_files_path_traversal_and_payload_limit(self) -> None:
        status, headers, raw = _http_request(self.port, "GET", "/")
        self.assertEqual(status, 200)
        self._assert_security_headers(headers, is_api=False)
        self.assertIn("text/html", headers.get("content-type", ""))
        self.assertIn(b"Radar v3", raw)

        status, headers, _ = _http_request(self.port, "GET", "/app.js")
        self.assertEqual(status, 200)
        self.assertIn("javascript", headers.get("content-type", ""))

        for evil_path in (
            "/../outside_secret.txt",
            "/%2e%2e/outside_secret.txt",
            "/%252e%252e/outside_secret.txt",
            "/..%5coutside_secret.txt",
            "/.env",
        ):
            with self.subTest(path=evil_path):
                status, headers, raw = _http_request(self.port, "GET", evil_path)
                self.assertIn(status, (403, 404))
                self._assert_security_headers(headers, is_api=False)
                self.assertNotIn(b"TOP_SECRET_DATA", raw)

        # Limite 64 KB em POST -> 413
        cookie, csrf = self._login()
        oversized = ("x" * (65 * 1024)).encode("utf-8")
        status, headers, raw = _http_request(
            self.port,
            "POST",
            "/api/crm/status",
            body=oversized,
            headers={
                "Cookie": cookie,
                "X-CSRF-Token": csrf,
                "Content-Type": "application/json",
            },
        )
        self.assertEqual(status, 413)
        self._assert_security_headers(headers, is_api=True)
        self.assertEqual(json.loads(raw.decode("utf-8"))["error"], "payload_too_large")

    def test_no_auth_rejected_on_non_loopback_and_allowed_on_loopback(self) -> None:
        for non_loopback in ("0.0.0.0", "192.168.1.25", "::"):
            with self.subTest(host=non_loopback):
                with self.assertRaises(ValueError):
                    web_server.create_server(
                        host=non_loopback,
                        port=0,
                        db_path=self.db_path,
                        web_dir=self.web_dir,
                        auth_file=self.auth_file,
                        runs_dir=self.runs_dir,
                        no_auth=True,
                        quiet=True,
                    )

        # Em 127.0.0.1 deve subir e retornar authenticated=True, auth_enabled=False e csrf_token valido
        local_srv = web_server.create_server(
            host="127.0.0.1",
            port=0,
            db_path=self.db_path,
            web_dir=self.web_dir,
            auth_file=self.auth_file,
            runs_dir=self.runs_dir,
            no_auth=True,
            quiet=True,
        )
        local_port = local_srv.server_address[1]
        t = threading.Thread(target=local_srv.serve_forever, daemon=True)
        t.start()
        try:
            status, _, raw = _http_request(local_port, "GET", "/api/auth/me")
            self.assertEqual(status, 200)
            me = json.loads(raw.decode("utf-8"))
            self.assertTrue(me["authenticated"])
            self.assertFalse(me["auth_enabled"])
            self.assertTrue(me["csrf_token"])

            status, _, _ = _http_request(local_port, "GET", "/api/overview")
            self.assertEqual(status, 200)
        finally:
            local_srv.shutdown()
            local_srv.server_close()
            t.join(timeout=5)

    def test_cli_set_credentials_never_prints_secrets(self) -> None:
        cli_auth = self.tmp / "cli_auth.json"
        secret_pwd = "MinhaSenhaUltraSecreta#99"
        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()
        with mock.patch.dict(os.environ, {"TEST_RADAR_PWD": secret_pwd}):
            with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
                rc = web_server.main(
                    [
                        "--set-credentials",
                        "--auth-file",
                        str(cli_auth),
                        "--username",
                        "operador",
                        "--password-env",
                        "TEST_RADAR_PWD",
                    ]
                )
        self.assertEqual(rc, 0)
        combined_output = stdout_buf.getvalue() + stderr_buf.getvalue()
        self.assertNotIn(secret_pwd, combined_output)
        saved = json.loads(cli_auth.read_text(encoding="utf-8"))
        self.assertNotIn(saved["password_hash_b64"], combined_output)
        self.assertNotIn(saved["session_secret_b64"], combined_output)

        mgr = web_server.AuthManager(cli_auth)
        ok, user = mgr.verify_credentials("operador", secret_pwd)
        self.assertTrue(ok)
        self.assertEqual(user, "operador")

        # Tambem valida --password-stdin sem imprimir segredo
        stdin_auth = self.tmp / "stdin_auth.json"
        stdin_pwd = "SenhaViaStdin#2026"
        out2 = io.StringIO()
        err2 = io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO(stdin_pwd + "\n")):
            with redirect_stdout(out2), redirect_stderr(err2):
                rc2 = web_server.main(
                    [
                        "--set-credentials",
                        "--auth-file",
                        str(stdin_auth),
                        "--username",
                        "op_stdin",
                        "--password-stdin",
                    ]
                )
        self.assertEqual(rc2, 0)
        self.assertNotIn(stdin_pwd, out2.getvalue() + err2.getvalue())
        ok2, user2 = web_server.AuthManager(stdin_auth).verify_credentials("op_stdin", stdin_pwd)
        self.assertTrue(ok2)
        self.assertEqual(user2, "op_stdin")

    def test_overview_and_jobs_unification_and_filters(self) -> None:
        cookie, _ = self._login()

        # Overview
        status, _, raw = _http_request(self.port, "GET", "/api/overview", headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        ov = json.loads(raw.decode("utf-8"))
        self.assertEqual(ov["counts"]["approved_70"], 2)  # Dock (86) + Stone (78 do latest)
        self.assertEqual(ov["counts"]["tactical_60_69"], 1)  # Celcoin (65)
        self.assertEqual(ov["counts"]["remoto_br"], 3)
        self.assertEqual(ov["counts"]["grande_joao_pessoa"], 1)
        self.assertEqual(ov["schedule"]["daily_brt"], "10:00")
        self.assertEqual(ov["schedule"]["timezone"], "America/Sao_Paulo")

        # Listagem completa unificada: 3 do SQLite (excl. gate_rejected) + 1 nova do latest JSON = 4
        status, _, raw = _http_request(self.port, "GET", "/api/jobs", headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        jobs_resp = json.loads(raw.decode("utf-8"))
        self.assertEqual(jobs_resp["total"], 4)
        by_company = {j["company"]: j for j in jobs_resp["jobs"]}
        self.assertIn("Dock", by_company)
        self.assertIn("Stone", by_company)
        self.assertNotIn("Banco Beta", by_company)  # gate_rejected nao entra na aba de vagas

        # Metadados ricos mesclados na vaga da Dock
        dock = by_company["Dock"]
        self.assertEqual(dock["evidence_spans"], ["ISO 8583", "APIs REST", "SQL Oracle"])
        self.assertEqual(dock["gaps"], ["Kafka"])
        self.assertEqual(dock["track_scores"], {"A": 86, "B": 79, "C": 75})
        self.assertEqual(dock["coverage"], 84)
        self.assertEqual(dock["observed_fit"], 88)
        self.assertTrue(dock["cv_facts_verified"])

        # Filtros: band, section, track, q, sort
        status, _, raw = _http_request(self.port, "GET", "/api/jobs?band=approved", headers={"Cookie": cookie})
        self.assertEqual(json.loads(raw.decode("utf-8"))["total"], 2)

        status, _, raw = _http_request(self.port, "GET", "/api/jobs?band=tactical", headers={"Cookie": cookie})
        tactical = json.loads(raw.decode("utf-8"))
        self.assertEqual(tactical["total"], 1)
        self.assertEqual(tactical["jobs"][0]["company"], "Celcoin")

        status, _, raw = _http_request(self.port, "GET", "/api/jobs?band=below", headers={"Cookie": cookie})
        below = json.loads(raw.decode("utf-8"))
        self.assertEqual(below["total"], 1)
        self.assertEqual(below["jobs"][0]["company"], "Alfa Tech PB")

        status, _, raw = _http_request(
            self.port, "GET", "/api/jobs?section=grande_joao_pessoa", headers={"Cookie": cookie}
        )
        self.assertEqual(json.loads(raw.decode("utf-8"))["total"], 1)

        status, _, raw = _http_request(self.port, "GET", "/api/jobs?track=B", headers={"Cookie": cookie})
        self.assertEqual(json.loads(raw.decode("utf-8"))["jobs"][0]["company"], "Celcoin")

        status, _, raw = _http_request(self.port, "GET", "/api/jobs?q=iso%208583", headers={"Cookie": cookie})
        self.assertEqual(json.loads(raw.decode("utf-8"))["jobs"][0]["company"], "Dock")

        status, _, raw = _http_request(self.port, "GET", "/api/jobs?sort=company", headers={"Cookie": cookie})
        companies_sorted = [j["company"] for j in json.loads(raw.decode("utf-8"))["jobs"]]
        self.assertEqual(companies_sorted, ["Alfa Tech PB", "Celcoin", "Dock", "Stone"])

    def test_crm_status_persistence_applications_and_fts_search(self) -> None:
        cookie, csrf = self._login()

        # Rejeita status invalido (400) e track invalida (400)
        status, _, raw = _http_request(
            self.port,
            "POST",
            "/api/crm/status",
            body={"job_key": self.job1_key, "status": "invalido"},
            headers={"Cookie": cookie, "X-CSRF-Token": csrf},
        )
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw.decode("utf-8"))["error"], "invalid_status")

        status, _, raw = _http_request(
            self.port,
            "POST",
            "/api/crm/status",
            body={"job_key": self.job1_key, "status": "aplicada", "track_used": "Z"},
            headers={"Cookie": cookie, "X-CSRF-Token": csrf},
        )
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw.decode("utf-8"))["error"], "invalid_track")

        # Atualiza vaga existente no SQLite
        status, _, raw = _http_request(
            self.port,
            "POST",
            "/api/crm/status",
            body={
                "job_key": self.job1_key,
                "status": "aplicada",
                "track_used": "A",
                "note": "Enviei CV Trilha A via portal.",
            },
            headers={"Cookie": cookie, "X-CSRF-Token": csrf},
        )
        self.assertEqual(status, 200)
        app_data = json.loads(raw.decode("utf-8"))["application"]
        self.assertEqual(app_data["status"], "aplicada")
        self.assertEqual(app_data["track_used"], "A")

        # Atualiza vaga vinda somente do latest/vagas_ranqueadas.json (auto-persiste antes)
        status, _, raw = _http_request(self.port, "GET", "/api/jobs?q=Stone", headers={"Cookie": cookie})
        stone_job = json.loads(raw.decode("utf-8"))["jobs"][0]
        status, _, raw = _http_request(
            self.port,
            "POST",
            "/api/crm/status",
            body={
                "job_key": stone_job["job_key"],
                "status": "salva",
                "track_used": "C",
                "note": "Revisar requisitos de SLA",
            },
            headers={"Cookie": cookie, "X-CSRF-Token": csrf},
        )
        self.assertEqual(status, 200)

        # Atualiza vaga inédita passando campo opcional `job` no payload
        new_job_payload = {
            "title": "Analista de Operacoes de Cartoes N2",
            "company": "Elo",
            "url": "https://boards.greenhouse.io/elo/jobs/778899",
            "section": "remoto_br",
            "work_model": "Remoto",
            "city": "Brasil",
            "source": "ats_watchlist",
            "score": 82,
            "track_winner": "A",
            "description": "Operacoes de cartoes ISO 8583 e conciliacao.",
        }
        new_job_key = dedup_store.extract_dedup_keys(new_job_payload).primary_key
        status, _, raw = _http_request(
            self.port,
            "POST",
            "/api/crm/status",
            body={
                "job_key": new_job_key,
                "status": "entrevista",
                "track_used": "A",
                "note": "Entrevista tecnica marcada",
                "job": new_job_payload,
            },
            headers={"Cookie": cookie, "X-CSRF-Token": csrf},
        )
        self.assertEqual(status, 200)

        # Lista aplicacoes e verifica counts_by_status
        status, _, raw = _http_request(self.port, "GET", "/api/crm/applications", headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        crm_resp = json.loads(raw.decode("utf-8"))
        self.assertEqual(len(crm_resp["applications"]), 3)
        self.assertEqual(crm_resp["counts_by_status"]["aplicada"], 1)
        self.assertEqual(crm_resp["counts_by_status"]["salva"], 1)
        self.assertEqual(crm_resp["counts_by_status"]["entrevista"], 1)

        # Filtro status em /api/jobs reflete o CRM salvo no SQLite
        status, _, raw = _http_request(
            self.port, "GET", "/api/jobs?status=entrevista", headers={"Cookie": cookie}
        )
        self.assertEqual(status, 200)
        entrevista_jobs = json.loads(raw.decode("utf-8"))["jobs"]
        self.assertEqual(len(entrevista_jobs), 1)
        self.assertEqual(entrevista_jobs[0]["company"], "Elo")

        # Busca FTS5 anexa status do CRM (Dock e Elo possuem ISO 8583 indexado)
        status, _, raw = _http_request(self.port, "GET", "/api/crm/search?q=ISO+8583", headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        search_resp = json.loads(raw.decode("utf-8"))
        self.assertEqual(len(search_resp["results"]), 2)
        by_comp = {row["company"]: row for row in search_resp["results"]}
        self.assertEqual(by_comp["Dock"]["status"], "aplicada")
        self.assertEqual(by_comp["Dock"]["track_used"], "A")
        self.assertEqual(by_comp["Elo"]["status"], "entrevista")
        self.assertEqual(by_comp["Elo"]["track_used"], "A")

    def test_audit_gate_and_reposts(self) -> None:
        cookie, _ = self._login()

        status, _, raw = _http_request(self.port, "GET", "/api/audit/gate", headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        gate_resp = json.loads(raw.decode("utf-8"))
        self.assertEqual(gate_resp["total"], 2)
        self.assertEqual(gate_resp["by_rule"]["hc_dev_producao"], 1)
        self.assertEqual(gate_resp["by_rule"]["hc_idioma_obrigatorio"], 1)
        self.assertEqual(gate_resp["last_run_by_rule"]["hc_dev_producao"], 1)

        # Filtro por rule_id
        status, _, raw = _http_request(
            self.port, "GET", "/api/audit/gate?rule_id=hc_dev_producao", headers={"Cookie": cookie}
        )
        filtered = json.loads(raw.decode("utf-8"))
        self.assertEqual(filtered["total"], 1)
        self.assertEqual(filtered["rejections"][0]["span"], "Desenvolvedor Java Senior")

        # Repostagens
        status, _, raw = _http_request(self.port, "GET", "/api/audit/reposts", headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        repost_resp = json.loads(raw.decode("utf-8"))
        self.assertEqual(repost_resp["total"], 1)
        self.assertEqual(repost_resp["reposts"][0]["company"], "Celcoin")
        self.assertTrue(repost_resp["reposts"][0]["is_repost"])

    def test_runs_start_poll_validation_concurrency_and_cancel(self) -> None:
        cookie, csrf = self._login()

        # Rejeita conector invalido (400)
        status, _, raw = _http_request(
            self.port,
            "POST",
            "/api/runs/start",
            body={"connectors": ["gupy_mcp", "conector_invalido"]},
            headers={"Cookie": cookie, "X-CSRF-Token": csrf},
        )
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw.decode("utf-8"))["error"], "invalid_params")

        # Rejeita gemini_model invalido (400)
        status, _, _ = _http_request(
            self.port,
            "POST",
            "/api/runs/start",
            body={"gemini_model": "bad model; rm -rf /"},
            headers={"Cookie": cookie, "X-CSRF-Token": csrf},
        )
        self.assertEqual(status, 400)

        # Dispara run rapido fake -> 202 e promove latest/vagas_ranqueadas.json
        status, _, raw = _http_request(
            self.port,
            "POST",
            "/api/runs/start",
            body={
                "max_age_days": 7,
                "min_score": 70,
                "connectors": ["ats_watchlist"],
                "enable_semantic": False,
                "semantic_limit": 0,
                "semantic_workers": 2,
                "persist_observations": True,
            },
            headers={"Cookie": cookie, "X-CSRF-Token": csrf},
        )
        self.assertEqual(status, 202)
        run_id = json.loads(raw.decode("utf-8"))["run"]["run_id"]

        # Poll ate concluir
        deadline = time.time() + 10.0
        final_run = None
        while time.time() < deadline:
            st, _, rraw = _http_request(self.port, "GET", f"/api/runs/{run_id}", headers={"Cookie": cookie})
            self.assertEqual(st, 200)
            final_run = json.loads(rraw.decode("utf-8"))["run"]
            if final_run["status"] != "running":
                break
            time.sleep(0.05)

        self.assertIsNotNone(final_run)
        self.assertEqual(final_run["status"], "succeeded")
        self.assertTrue(any("Pipeline concluido com sucesso." in line for line in final_run["log_lines"]))
        latest_json = json.loads((self.runs_dir / "latest" / "vagas_ranqueadas.json").read_text(encoding="utf-8"))
        self.assertEqual(latest_json["jobs"][0]["company"], "Matera")

        # Dispara run lento (min_score=99) para testar lock 409 e cancelamento
        status, _, raw = _http_request(
            self.port,
            "POST",
            "/api/runs/start",
            body={"min_score": 99, "connectors": ["gupy_mcp"]},
            headers={"Cookie": cookie, "X-CSRF-Token": csrf},
        )
        self.assertEqual(status, 202)
        slow_id = json.loads(raw.decode("utf-8"))["run"]["run_id"]

        # Segunda tentativa concorrente -> 409
        status, _, raw = _http_request(
            self.port,
            "POST",
            "/api/runs/start",
            body={"min_score": 70},
            headers={"Cookie": cookie, "X-CSRF-Token": csrf},
        )
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(raw.decode("utf-8"))["error"], "run_already_active")

        # Cancela o run ativo -> 200 e status cancelled
        status, _, raw = _http_request(
            self.port,
            "POST",
            f"/api/runs/{slow_id}/cancel",
            headers={"Cookie": cookie, "X-CSRF-Token": csrf},
        )
        self.assertEqual(status, 200)
        cancel_resp = json.loads(raw.decode("utf-8"))
        self.assertTrue(cancel_resp["ok"])
        self.assertEqual(cancel_resp["run"]["status"], "cancelled")

        # Lista historico de runs
        status, _, raw = _http_request(self.port, "GET", "/api/runs", headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        runs_list = json.loads(raw.decode("utf-8"))
        self.assertIsNone(runs_list["active_run"])
        self.assertGreaterEqual(len(runs_list["runs"]), 2)

        # run_id invalido -> 400
        status, _, _ = _http_request(self.port, "GET", "/api/runs/bad..id", headers={"Cookie": cookie})
        self.assertEqual(status, 400)

    def test_profile_endpoint_sanitizes_all_pii_and_paths(self) -> None:
        cookie, _ = self._login()
        status, headers, raw = _http_request(self.port, "GET", "/api/profile", headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        self._assert_security_headers(headers, is_api=True)

        body_text = raw.decode("utf-8")
        data = json.loads(body_text)

        # Nenhum dado pessoal ou caminho local pode vazar
        for forbidden in (
            "Nome Privado Completo",
            self.synth_email,
            self.synth_phone,
            self.synth_cpf,
            self.synth_win_path,
            self.synth_address,
            "fontes_suporte_locais",
        ):
            self.assertNotIn(forbidden, body_text, f"PII/caminho vazado em /api/profile: {forbidden}")

        # Campos sanitizados obrigatorios presentes
        self.assertEqual(len(data["trilhas"]), 3)
        self.assertTrue(data["cargos_alvo_prioritarios"])
        self.assertTrue(data["competencias_evidenciadas"])
        self.assertTrue(data["nao_evidenciado_nao_afirmar"])
        self.assertTrue(data["restricoes_duras"])
        self.assertEqual(data["modalidade_e_localizacao"]["estado"], "PB")
        self.assertIn("inhire", data["watchlist"])
        self.assertIn("gupy_mcp", data["connectors"])

    def test_login_requires_json_content_type_415(self) -> None:
        payload = json.dumps({"username": self.username, "password": self.password})
        for bad_ct in ("text/plain", "application/x-www-form-urlencoded", ""):
            with self.subTest(content_type=bad_ct):
                hdrs = {"Content-Type": bad_ct} if bad_ct else {}
                status, headers, raw = _http_request(
                    self.port,
                    "POST",
                    "/api/auth/login",
                    body=payload,
                    headers=hdrs,
                )
                self.assertEqual(status, 415)
                self._assert_security_headers(headers, is_api=True)
                self.assertEqual(json.loads(raw.decode("utf-8"))["error"], "unsupported_media_type")

        # application/json com charset deve ser aceito
        status, _, raw = _http_request(
            self.port,
            "POST",
            "/api/auth/login",
            body=payload,
            headers={"Content-Type": "application/json; charset=utf-8"},
        )
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(raw.decode("utf-8"))["authenticated"])

    def test_transfer_encoding_chunked_rejected_with_411_and_close(self) -> None:
        raw_req = (
            "POST /api/auth/login HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{self.port}\r\n"
            "Content-Type: application/json\r\n"
            "Transfer-Encoding: chunked\r\n"
            "\r\n"
            "2\r\n{}\r\n0\r\n\r\n"
        ).encode("ascii")
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
            sock.sendall(raw_req)
            chunks: list[bytes] = []
            while True:
                data = sock.recv(4096)
                if not data:
                    break
                chunks.append(data)
        raw_resp = b"".join(chunks).decode("utf-8", errors="replace")
        head, _, body = raw_resp.partition("\r\n\r\n")
        self.assertIn("411", head.splitlines()[0])
        self.assertIn("connection: close", head.lower())
        self.assertEqual(json.loads(body)["error"], "transfer_encoding_not_supported")

    def test_no_auth_dns_rebinding_host_header_blocked_403(self) -> None:
        local_srv = web_server.create_server(
            host="127.0.0.1",
            port=0,
            db_path=self.db_path,
            web_dir=self.web_dir,
            auth_file=self.auth_file,
            runs_dir=self.runs_dir,
            no_auth=True,
            quiet=True,
        )
        local_port = local_srv.server_address[1]
        t = threading.Thread(target=local_srv.serve_forever, daemon=True)
        t.start()
        try:
            for evil_host in ("evil.attacker.example", f"evil.attacker.example:{local_port}", "localhost.evil.com:8096"):
                with self.subTest(host=evil_host):
                    status, headers, raw = _http_request(
                        local_port,
                        "GET",
                        "/api/overview",
                        headers={"Host": evil_host},
                    )
                    self.assertEqual(status, 403)
                    self._assert_security_headers(headers, is_api=True)
                    self.assertEqual(json.loads(raw.decode("utf-8"))["error"], "invalid_host")

            for valid_host in (f"localhost:{local_port}", f"127.0.0.1:{local_port}", f"[::1]:{local_port}"):
                with self.subTest(host=valid_host):
                    status, _, _ = _http_request(
                        local_port,
                        "GET",
                        "/api/health",
                        headers={"Host": valid_host},
                    )
                    self.assertEqual(status, 200)
        finally:
            local_srv.shutdown()
            local_srv.server_close()
            t.join(timeout=5)

    def test_non_ascii_cookie_and_csrf_headers_never_return_500(self) -> None:
        # Cookie com caractere non-ASCII (latin-1 \xe9) -> 401 (e nunca 500)
        raw_cookie_req = (
            "GET /api/overview HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{self.port}\r\n"
            "Cookie: radar_session=abc\xe9def.sig\xe9123\r\n"
            "Connection: close\r\n"
            "\r\n"
        ).encode("latin-1")
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
            sock.sendall(raw_cookie_req)
            resp_bytes = b"".join(iter(lambda: sock.recv(4096), b""))
        head, _, body = resp_bytes.decode("utf-8", errors="replace").partition("\r\n\r\n")
        self.assertIn("401", head.splitlines()[0])
        self.assertEqual(json.loads(body)["error"], "unauthorized")

        # X-CSRF-Token com caractere non-ASCII -> 403 (e nunca 500)
        cookie, _ = self._login()
        post_body = json.dumps({"job_key": self.job1_key, "status": "salva"}).encode("utf-8")
        raw_csrf_req = (
            "POST /api/crm/status HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{self.port}\r\n"
            f"Cookie: {cookie}\r\n"
            "X-CSRF-Token: token-inv\xe9lido\r\n"
            "Content-Type: application/json\r\n"
            f"Content-Length: {len(post_body)}\r\n"
            "Connection: close\r\n"
            "\r\n"
        ).encode("latin-1") + post_body
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
            sock.sendall(raw_csrf_req)
            resp_bytes = b"".join(iter(lambda: sock.recv(4096), b""))
        head, _, body = resp_bytes.decode("utf-8", errors="replace").partition("\r\n\r\n")
        self.assertIn("403", head.splitlines()[0])
        self.assertEqual(json.loads(body)["error"], "invalid_csrf")

    def test_login_semaphore_busy_429_and_toctou_burst_cap_and_ram_cap(self) -> None:
        # 1. Semaforo ocupado retorna 429 login_busy com Retry-After: 5
        self.assertTrue(self.server.app.login_semaphore.acquire(blocking=False))
        self.assertTrue(self.server.app.login_semaphore.acquire(blocking=False))
        try:
            status, headers, raw = _http_request(
                self.port,
                "POST",
                "/api/auth/login",
                body={"username": self.username, "password": self.password},
            )
            self.assertEqual(status, 429)
            self.assertEqual(headers.get("retry-after"), "5")
            self.assertEqual(json.loads(raw.decode("utf-8"))["error"], "login_busy")
        finally:
            self.server.app.login_semaphore.release()
            self.server.app.login_semaphore.release()

        # 2. Rajada concorrente de 10 tentativas do mesmo IP nunca excede 5 verificacoes (fecha TOCTOU)
        verify_calls = 0
        verify_lock = threading.Lock()
        barrier_srv = web_server.create_server(
            host="127.0.0.1",
            port=0,
            db_path=self.db_path,
            web_dir=self.web_dir,
            auth_file=self.auth_file,
            runs_dir=self.runs_dir,
            no_auth=False,
            quiet=True,
        )
        # Expande semaforo neste servidor isolado para provar que o proprio rate limiter fecha TOCTOU
        barrier_srv.app.login_semaphore = threading.BoundedSemaphore(value=12)

        def slow_fail_verify(_u: str, _p: str) -> tuple[bool, str]:
            nonlocal verify_calls
            with verify_lock:
                verify_calls += 1
            time.sleep(0.08)
            return False, "invalid_credentials"

        barrier_srv.app.auth.verify_credentials = slow_fail_verify  # type: ignore[method-assign]
        bport = barrier_srv.server_address[1]
        t = threading.Thread(target=barrier_srv.serve_forever, daemon=True)
        t.start()
        try:
            def _attempt(i: int) -> int:
                st, _, _ = _http_request(
                    bport,
                    "POST",
                    "/api/auth/login",
                    body={"username": self.username, "password": f"bad-{i}"},
                )
                return st

            with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
                statuses = list(pool.map(_attempt, range(10)))

            self.assertLessEqual(verify_calls, web_server.LOGIN_RATE_LIMIT_MAX_FAILURES)
            self.assertEqual(statuses.count(401), 5)
            self.assertEqual(statuses.count(429), 5)
        finally:
            barrier_srv.shutdown()
            barrier_srv.server_close()
            t.join(timeout=5)

        # 3. LoginRateLimiter respeita MAX_TRACKED_IPS e expurga entradas expiradas
        self.assertEqual(web_server.LoginRateLimiter.MAX_TRACKED_IPS, 4096)
        fake_now = [1000.0]
        limiter = web_server.LoginRateLimiter(max_tracked_ips=4, window_seconds=60, clock=lambda: fake_now[0])
        for i in range(10):
            limiter.record_failure(f"198.51.100.{i}")
        self.assertLessEqual(len(limiter._failures), 4)
        fake_now[0] += 120.0
        limiter.record_failure("203.0.113.1")
        self.assertEqual(list(limiter._failures.keys()), ["203.0.113.1"])

    def test_run_logs_redact_secrets_and_paths_and_truncate_long_lines(self) -> None:
        fake_api_key = "AI" + "zaSyTestFakeKey0123456789ABCDEFGH"
        fake_env_key = "CUSTOM_TEST_GEMINI_SECRET_987654321"
        fake_win_space_path = "C:" + "\\" + "Users" + "\\" + "Nome Sobrenome\\projetos\\segredo.txt"
        fake_unix_path = "/opt/radar-v3/data/auth.json"

        def leaky_cmd_builder(params: dict, run_dir: Path, db_path: Path) -> list[str]:
            script = (
                "import os, sys\n"
                "print('env_key=' + os.environ.get('GEMINI_API_KEY', ''), flush=True)\n"
                "print('google_key=' + sys.argv[1] + ' bearer=Bearer abcdef1234567890 token=mysecretval', flush=True)\n"
                "print('win_path=' + sys.argv[2] + ' unix_path=' + sys.argv[3], flush=True)\n"
                "print('LONG:' + ('A' * 5000), flush=True)\n"
            )
            return [sys.executable, "-u", "-c", script, fake_api_key, fake_win_space_path, fake_unix_path]

        redact_srv = web_server.create_server(
            host="127.0.0.1",
            port=0,
            db_path=self.db_path,
            web_dir=self.web_dir,
            auth_file=self.auth_file,
            runs_dir=self.tmp / "redact_runs",
            no_auth=True,
            pipeline_cmd_builder=leaky_cmd_builder,
            quiet=True,
        )
        rport = redact_srv.server_address[1]
        t = threading.Thread(target=redact_srv.serve_forever, daemon=True)
        t.start()
        try:
            with mock.patch.dict(os.environ, {"GEMINI_API_KEY": fake_env_key}, clear=False):
                st, _, me_raw = _http_request(rport, "GET", "/api/auth/me")
                self.assertEqual(st, 200)
                csrf = json.loads(me_raw.decode("utf-8"))["csrf_token"]

                st, _, start_raw = _http_request(
                    rport,
                    "POST",
                    "/api/runs/start",
                    body={"enable_semantic": False},
                    headers={"X-CSRF-Token": csrf},
                )
                self.assertEqual(st, 202)
                run_id = json.loads(start_raw.decode("utf-8"))["run"]["run_id"]

                deadline = time.time() + 10.0
                final_run = None
                while time.time() < deadline:
                    _, _, rraw = _http_request(rport, "GET", f"/api/runs/{run_id}")
                    final_run = json.loads(rraw.decode("utf-8"))["run"]
                    if final_run["status"] != "running":
                        break
                    time.sleep(0.05)

                self.assertIsNotNone(final_run)
                self.assertEqual(final_run["status"], "succeeded")
                joined_logs = "\n".join(final_run["log_lines"])
                disk_log = (self.tmp / "redact_runs" / run_id / "run.log").read_text(encoding="utf-8")

                for content in (joined_logs, disk_log):
                    self.assertNotIn(fake_env_key, content)
                    self.assertNotIn(fake_api_key, content)
                    self.assertNotIn("abcdef1234567890", content)
                    self.assertNotIn("mysecretval", content)
                    self.assertNotIn("Nome Sobrenome", content)
                    self.assertNotIn(fake_unix_path, content)
                    self.assertIn("[redacted-secret]", content)
                    self.assertIn("[redacted]", content)

                for line in final_run["log_lines"]:
                    self.assertLessEqual(len(line), web_server.MAX_RUN_LOG_LINE_CHARS)
        finally:
            redact_srv.shutdown()
            redact_srv.server_close()
            t.join(timeout=5)

    def test_gemini_model_alignment_rejects_legacy_and_dash_prefix(self) -> None:
        self.assertEqual(web_server.DEFAULT_GEMINI_MODEL, semantic_evaluator.DEFAULT_GEMINI_MODEL)
        self.assertEqual(
            web_server.FORBIDDEN_LEGACY_MODEL_PREFIXES,
            semantic_evaluator.FORBIDDEN_LEGACY_MODEL_PREFIXES,
        )

        cookie, csrf = self._login()
        for bad_model in ("gemini-2.5-flash", "gemini-2.0-pro", "gemini-1.5-pro", "--no-enrich", "-v"):
            with self.subTest(gemini_model=bad_model):
                status, _, raw = _http_request(
                    self.port,
                    "POST",
                    "/api/runs/start",
                    body={"gemini_model": bad_model},
                    headers={"Cookie": cookie, "X-CSRF-Token": csrf},
                )
                self.assertEqual(status, 400)
                self.assertEqual(json.loads(raw.decode("utf-8"))["error"], "invalid_params")

        # _default_pipeline_cmd_builder so passa --gemini-model quando preenchido
        cmd_empty = web_server._default_pipeline_cmd_builder(
            {
                "max_age_days": 7,
                "min_score": 70,
                "connectors": ["gupy_mcp"],
                "enable_semantic": True,
                "semantic_limit": 12,
                "semantic_workers": 4,
                "persist_observations": True,
                "gemini_model": "",
            },
            self.tmp / "r1",
            self.db_path,
        )
        self.assertIn("--enable-semantic", cmd_empty)
        self.assertNotIn("--gemini-model", cmd_empty)

        cmd_filled = web_server._default_pipeline_cmd_builder(
            {
                "max_age_days": 7,
                "min_score": 70,
                "connectors": ["gupy_mcp"],
                "enable_semantic": True,
                "semantic_limit": 12,
                "semantic_workers": 4,
                "persist_observations": True,
                "gemini_model": semantic_evaluator.DEFAULT_GEMINI_MODEL,
            },
            self.tmp / "r2",
            self.db_path,
        )
        self.assertIn("--gemini-model", cmd_filled)
        self.assertIn(semantic_evaluator.DEFAULT_GEMINI_MODEL, cmd_filled)

    def test_json_contract_bands_application_status_coverage_overview_and_crm_merge(self) -> None:
        cookie, csrf = self._login()

        # 1. /api/overview inclui generated_at do latest
        status, _, raw = _http_request(self.port, "GET", "/api/overview", headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        ov = json.loads(raw.decode("utf-8"))
        self.assertEqual(ov["generated_at"], "2026-12-07T08:00:00-03:00")

        # 2. /api/jobs aceita band=approved_70, tactical_60_69, below_60
        for band_param, expected_total in (
            ("approved_70", 2),
            ("tactical_60_69", 1),
            ("below_60", 1),
        ):
            with self.subTest(band=band_param):
                st, _, rraw = _http_request(self.port, "GET", f"/api/jobs?band={band_param}", headers={"Cookie": cookie})
                self.assertEqual(st, 200)
                self.assertEqual(json.loads(rraw.decode("utf-8"))["total"], expected_total)

        # 3. /api/jobs emite application_status + status, e coverage/observed_fit None para historica fora do latest
        st, _, rraw = _http_request(self.port, "GET", "/api/jobs", headers={"Cookie": cookie})
        self.assertEqual(st, 200)
        by_company = {j["company"]: j for j in json.loads(rraw.decode("utf-8"))["jobs"]}
        self.assertEqual(by_company["Dock"]["application_status"], "nova")
        self.assertEqual(by_company["Dock"]["status"], "nova")
        self.assertEqual(by_company["Dock"]["coverage"], 84)
        self.assertEqual(by_company["Dock"]["observed_fit"], 88)
        # Celcoin esta no SQLite mas NAO esta no latest -> coverage e observed_fit devem ser None (nao 0)
        self.assertIsNone(by_company["Celcoin"]["coverage"])
        self.assertIsNone(by_company["Celcoin"]["observed_fit"])
        self.assertEqual(by_company["Celcoin"]["application_status"], "nova")

        # 4. POST /api/crm/status mescla metadados ricos do latest mesmo quando body.job e minimo
        stone = by_company["Stone"]
        # Enriquecemos a entrada da Stone no latest com description/score_method/reasons antes do POST
        latest_file = self.runs_dir / "latest" / "vagas_ranqueadas.json"
        latest_data = json.loads(latest_file.read_text(encoding="utf-8"))
        for entry in latest_data["jobs"]:
            if entry["company"] == "Stone":
                entry["description"] = "Descricao completa rica da Stone com ITSM, SQL e APIs REST."
                entry["score_method"] = "radar_v3_hybrid"
                entry["reasons"] = ["Application Support", "ITSM"]
        latest_file.write_text(json.dumps(latest_data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")

        st, _, _ = _http_request(
            self.port,
            "POST",
            "/api/crm/status",
            body={
                "job_key": stone["job_key"],
                "status": "salva",
                "track_used": "C",
                "note": "Teste merge rico",
                "job": {
                    "title": stone["title"],
                    "company": "Stone",
                    "url": stone["url"],
                    "score": 78,
                },
            },
            headers={"Cookie": cookie, "X-CSRF-Token": csrf},
        )
        self.assertEqual(st, 200)

        with dedup_store.RadarStore(self.db_path) as store:
            persisted = store.get_job(stone["job_key"])
            self.assertIsNotNone(persisted)
            assert persisted is not None
            self.assertIn("Descricao completa rica da Stone", persisted["description"])
            self.assertEqual(persisted["score_method"], "radar_v3_hybrid")
            self.assertEqual(persisted["work_model"], "Remoto")
            self.assertEqual(persisted["source"], "ats_watchlist")
            self.assertEqual(persisted["liveness_status"], "alive")

        # 5. GET /api/crm/applications expoe track_winner e GET /api/audit/gate expoe raw_url
        st, _, crm_raw = _http_request(self.port, "GET", "/api/crm/applications", headers={"Cookie": cookie})
        self.assertEqual(st, 200)
        apps = json.loads(crm_raw.decode("utf-8"))["applications"]
        stone_app = next(a for a in apps if a["company"] == "Stone")
        self.assertEqual(stone_app["track_winner"], "C")

        st, _, gate_raw = _http_request(self.port, "GET", "/api/audit/gate", headers={"Cookie": cookie})
        self.assertEqual(st, 200)
        rejections = json.loads(gate_raw.decode("utf-8"))["rejections"]
        self.assertTrue(rejections)
        self.assertEqual(rejections[0]["raw_url"], "https://bancobeta.example.org/jobs/java-sr")

    def test_hardening_invariants_timeout_csp_forbidden_web_dir_and_json_send_error(self) -> None:
        self.assertEqual(web_server.RadarRequestHandler.timeout, 15)
        self.assertNotIn("fonts.googleapis.com", web_server.CSP_HEADER)
        self.assertNotIn("fonts.gstatic.com", web_server.CSP_HEADER)
        self.assertIn("object-src 'none'", web_server.CSP_HEADER)
        self.assertIn("style-src 'self'", web_server.CSP_HEADER)

        # ROOT/web deve ser proibido como db_path, auth_file ou runs_dir
        with self.assertRaises(ValueError):
            web_server.create_server(
                host="127.0.0.1",
                port=0,
                db_path=ROOT / "web" / "radar.sqlite3",
                web_dir=self.web_dir,
                auth_file=self.auth_file,
                runs_dir=self.runs_dir,
                quiet=True,
            )

        # Metodo desconhecido aciona send_error sobrescrito em JSON com security headers
        status, headers, raw = _http_request(self.port, "OPTIONS", "/api/health")
        self.assertEqual(status, 501)
        self._assert_security_headers(headers, is_api=True)
        self.assertIn("application/json", headers.get("content-type", ""))
        self.assertEqual(json.loads(raw.decode("utf-8"))["error"], "not_implemented")

        # IPv6 ::1 seleciona socket.AF_INET6 automaticamente
        try:
            v6_srv = web_server.create_server(
                host="::1",
                port=0,
                db_path=self.db_path,
                web_dir=self.web_dir,
                auth_file=self.auth_file,
                runs_dir=self.runs_dir,
                no_auth=True,
                quiet=True,
            )
        except OSError:
            pass
        else:
            try:
                self.assertEqual(v6_srv.address_family, socket.AF_INET6)
            finally:
                v6_srv.server_close()

        # _PII_WIN_PATH_RE redige caminho Windows com espaco no nome de usuario
        sample_space_path = "Erro em C:" + "\\" + "Users" + "\\" + "Nome Sobrenome\\docs\\cv.pdf fim"
        redacted_space = web_server._sanitize_profile_text(sample_space_path)
        self.assertNotIn("Nome Sobrenome", redacted_space)
        self.assertIn("[redacted]", redacted_space)
        self.assertTrue(redacted_space.endswith("fim"))

    def test_concurrent_sqlite_virgin_db_initialization_no_operational_error(self) -> None:
        virgin_db = self.tmp / "concurrent_virgin" / "radar.sqlite3"

        def _open_and_query(_idx: int) -> dict[str, int]:
            with dedup_store.RadarStore(virgin_db) as store:
                return store.stats()

        with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
            results = list(pool.map(_open_and_query, range(12)))

        self.assertEqual(len(results), 12)
        for st in results:
            self.assertEqual(st["job_history"], 0)
            self.assertEqual(st["seen_keys"], 0)

        with dedup_store.RadarStore(virgin_db) as store:
            assert store.conn is not None
            mode = store.conn.execute("PRAGMA journal_mode;").fetchone()[0].lower()
            self.assertEqual(mode, "wal")

    def test_pipeline_v2_write_outputs_atomic_and_cleans_tmp_on_error(self) -> None:
        out_dir = self.tmp / "atomic_out"
        now = datetime(2026, 12, 7, 10, 0, 0, tzinfo=timezone(timedelta(hours=-3)))
        pipeline_v2.write_outputs(
            [],
            now,
            {"attempted": 0, "enriched": 0, "dead_404": 0, "dead_soft_404": 0, "methods": {}},
            output_dir=out_dir,
        )
        self.assertTrue((out_dir / "vagas_ranqueadas.json").is_file())
        self.assertEqual(list(out_dir.glob("*.tmp")), [])

        with mock.patch("pipeline_v2.os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                pipeline_v2.write_outputs(
                    [],
                    now,
                    {"attempted": 0, "enriched": 0, "dead_404": 0, "dead_soft_404": 0, "methods": {}},
                    output_dir=out_dir,
                )
        self.assertEqual(list(out_dir.glob("*.tmp")), [])

    def test_hides_non_remote_outside_jp_across_all_bands_and_marks_unknown_modality_never_remoto_br(self) -> None:
        cookie, csrf = self._login()
        with dedup_store.RadarStore(self.db_path) as store:
            # 1. Cielo (60%, tactical) salva antes das correcoes com section=remoto_br, mas descricao hibrida Barueri
            cielo = store.record_job_observation(
                {
                    "title": "Analista de Sustentacao de Sistemas Pleno",
                    "company": "Cielo Hibrida",
                    "url": "https://cielo.inhire.app/tecnologia/vagas/431bdd69-1989-4dab-9c4e-ea5b681759ae/analista-de-sustentacao-de-sistemas-pleno-or-matera",
                    "section": "remoto_br",
                    "work_model": "remote",
                    "city": "Barueri",
                    "source": "remotar",
                    "description": "Sustentacao PIX Matera. Modelo de trabalho: Hibrido em Barueri/SP.",
                    "published_at": "2026-12-22T14:00:00-03:00",
                    "liveness_status": "unknown",
                },
                decision="below_min_score",
                score=60,
                track_winner="A",
                seen_at="2026-12-22T17:14:00-03:00",
            )
            # 2. Shopee (62%, tactical) com work_model=hybrid em Sao Paulo herdada como remoto_br
            store.record_job_observation(
                {
                    "title": "Analista Jr de Excelencia Operacional",
                    "company": "Shopee Hibrida",
                    "url": "https://shopee.inhire.app/vagas/e6b2ece9-c2c5-4e78-8d7f-0e6145be8685/pessoa-pessoa-analista-jr-de-excelencia-operacional",
                    "section": "remoto_br",
                    "work_model": "hybrid",
                    "city": "São Paulo",
                    "source": "remotar",
                    "description": "Adotamos um modelo de trabalho hibrido em Sao Paulo.",
                    "published_at": "2026-12-21T19:00:00-03:00",
                    "liveness_status": "alive",
                },
                decision="below_min_score",
                score=62,
                track_winner="C",
                seen_at="2026-12-21T19:23:00-03:00",
            )

            # 3. Vaga com modalidade desconhecida/nao verificada (liveness=unknown, sem texto remoto)
            store.record_job_observation(
                {
                    "title": "Analista de Suporte Sistemas",
                    "company": "Modalidade Incerta Co",
                    "url": "https://incerta.inhire.app/vagas/33333333-3333-4333-8333-333333333333/suporte",
                    "section": "remoto_br",
                    "work_model": "",
                    "city": "São Paulo",
                    "source": "remotar",
                    "description": "Atendimento de chamados N2 em SQL e APIs REST.",
                    "published_at": "2026-12-24T10:00:00-03:00",
                    "liveness_status": "unknown",
                },
                decision="below_min_score",
                score=63,
                track_winner="A",
                seen_at="2026-12-24T10:00:00-03:00",
            )

            # 4. Vaga cached sem fetch ao vivo -> nunca recebe Remoto BR
            store.record_job_observation(
                {
                    "title": "Analista de Suporte Cache",
                    "company": "Cached Only Co",
                    "url": "https://cachedonly.gupy.io/jobs/777777",
                    "section": "remoto_br",
                    "work_model": "remote",
                    "city": "Brasil",
                    "source": "gupy",
                    "description": "Suporte tecnico N2, SQL e APIs REST.",
                    "published_at": "2026-12-24T11:00:00-03:00",
                    "liveness_status": "cached",
                },
                decision="recommended",
                score=74,
                track_winner="A",
                seen_at="2026-12-24T11:00:00-03:00",
            )

        st_crm_set, _, _ = _http_request(
            self.port,
            "POST",
            "/api/crm/status",
            body={"job_key": cielo["job_key"], "status": "salva", "note": "Conferir depois"},
            headers={"Cookie": cookie, "X-CSRF-Token": csrf},
        )
        self.assertEqual(st_crm_set, 200)

        st, _, raw = _http_request(self.port, "GET", "/api/jobs?limit=200", headers={"Cookie": cookie})
        self.assertEqual(st, 200)
        jobs = json.loads(raw.decode("utf-8"))["jobs"]
        by_company = {j["company"]: j for j in jobs}

        # Hibridas fora da Grande JP barradas antes de exibicao em qualquer faixa
        self.assertNotIn("Cielo Hibrida", by_company)
        self.assertNotIn("Shopee Hibrida", by_company)

        # Desconhecida e cached NAO ganham section=remoto_br
        self.assertIn("Modalidade Incerta Co", by_company)
        self.assertEqual(by_company["Modalidade Incerta Co"]["section"], "unknown")
        self.assertFalse(by_company["Modalidade Incerta Co"]["modality_verified"])

        self.assertIn("Cached Only Co", by_company)
        self.assertEqual(by_company["Cached Only Co"]["section"], "unknown")
        self.assertFalse(by_company["Cached Only Co"]["modality_verified"])

        # Legitimos seguem presentes com secao correta
        self.assertEqual(by_company["Dock"]["section"], "remoto_br")
        self.assertTrue(by_company["Dock"]["modality_verified"])
        self.assertEqual(by_company["Alfa Tech PB"]["section"], "grande_joao_pessoa")

        # Overview nao conta desconhecida/hibrida em remoto_br
        st_ov, _, raw_ov = _http_request(self.port, "GET", "/api/overview", headers={"Cookie": cookie})
        self.assertEqual(st_ov, 200)
        ov = json.loads(raw_ov.decode("utf-8"))
        self.assertEqual(ov["counts"]["remoto_br"], 3)  # Dock, Celcoin, Stone
        self.assertGreaterEqual(ov["counts"]["unknown_modality"], 2)

        # 5. Vaga em section="unknown" com work_model="hybrid" em Sao Paulo tambem e barrada
        self.assertFalse(
            web_server._passes_display_modality_gate(
                {
                    "title": "Analista de Suporte N2",
                    "company": "UnknownSecHybrid",
                    "section": "unknown",
                    "work_model": "hybrid",
                    "city": "São Paulo",
                    "description": "Atuacao em suporte tecnico.",
                }
            )
        )
        # 6. Descricao vazia (dlen=0) ou "suporte remoto" generico nao ganha Remoto BR
        self.assertFalse(
            web_server.pipeline.has_verified_remote_modality(
                {
                    "title": "Support Engineer",
                    "work_model": "remote",
                    "city": "BR",
                    "source": "himalayas",
                    "liveness_status": "alive",
                    "description": "",
                }
            )
        )
        self.assertFalse(
            web_server.pipeline.has_verified_remote_modality(
                {
                    "title": "Analista de Suporte N2",
                    "work_model": "",
                    "city": "São Paulo",
                    "source": "remotar",
                    "liveness_status": "unknown",
                    "description": "Modelo hibrido com 2 dias de trabalho remoto na semana.",
                }
            )
        )

        # Marcar Dock (legitima remoto_br) no CRM deve preservar section="remoto_br" e modality_verified=True
        st_crm_dock, _, _ = _http_request(
            self.port,
            "POST",
            "/api/crm/status",
            body={"job_key": self.job1_key, "status": "aplicada", "track_used": "A"},
            headers={"Cookie": cookie, "X-CSRF-Token": csrf},
        )
        self.assertEqual(st_crm_dock, 200)

        # CRM preservado sem apagar historico nem marcacao do Edson
        st_crm, _, raw_crm = _http_request(self.port, "GET", "/api/crm/applications", headers={"Cookie": cookie})
        self.assertEqual(st_crm, 200)
        apps = json.loads(raw_crm.decode("utf-8"))["applications"]
        apps_by_key = {a["job_key"]: a for a in apps}
        self.assertEqual(apps_by_key[cielo["job_key"]]["status"], "salva")
        self.assertEqual(apps_by_key[self.job1_key]["section"], "remoto_br")
        self.assertTrue(apps_by_key[self.job1_key]["modality_verified"])

        # FTS5 (/api/crm/search) tambem barra Cielo hibrida e marca Modalidade Incerta como unknown
        st_fts_cielo, _, raw_fts_cielo = _http_request(
            self.port, "GET", "/api/crm/search?q=Cielo", headers={"Cookie": cookie}
        )
        self.assertEqual(st_fts_cielo, 200)
        self.assertEqual(
            [r["company"] for r in json.loads(raw_fts_cielo.decode("utf-8"))["results"]],
            [],
        )
        st_fts_incerta, _, raw_fts_incerta = _http_request(
            self.port, "GET", "/api/crm/search?q=Incerta", headers={"Cookie": cookie}
        )
        self.assertEqual(st_fts_incerta, 200)
        incerta_fts = json.loads(raw_fts_incerta.decode("utf-8"))["results"]
        self.assertEqual(len(incerta_fts), 1)
        self.assertEqual(incerta_fts[0]["section"], "unknown")
        self.assertFalse(incerta_fts[0]["modality_verified"])

    def test_blocks_linkedin_banco_abc_and_preserves_verified_jsonld_and_marks_unverified_unknown(self) -> None:
        cookie, _ = self._login()
        abc_desc = (
            "ESPECIALISTA DE SRE - SUSTENTAÇÃO Banco ABC Brasil São Paulo, SP. "
            "Buscamos Especialista em Sustentação de Infraestrutura AWS e Linux. "
            "Benefícios: Auxílio Home Office; Auxílio Infraestrutura para Home Office; TotalPass. "
            + ("Atuação técnica em ambientes financeiros críticos N1/N2. " * 10)
        )
        with dedup_store.RadarStore(self.db_path) as store:
            store.record_job_observation(
                {
                    "title": "ESPECIALISTA DE SRE - SUSTENTAÇÃO",
                    "company": "Banco ABC Brasil",
                    "url": "https://www.linkedin.com/jobs/view/4475733232",
                    "section": "remoto_br",
                    "work_model": "remote",
                    "city": "São Paulo, São Paulo, Brazil",
                    "source": "linkedin",
                    "description": abc_desc,
                    "published_at": "2026-12-15T10:00:00-03:00",
                    "liveness_status": "alive",
                    "enrichment_method": "html-text",
                },
                decision="recommended",
                score=73,
                track_winner="B",
                seen_at="2026-12-15T12:00:00-03:00",
            )
            store.record_job_observation(
                {
                    "title": "Analista de ITSM Sênior",
                    "company": "Beyond Verified",
                    "url": "https://jobs.quickin.io/imaginebeyond/jobs/6b20100a8792a700133d36b4",
                    "section": "remoto_br",
                    "work_model": "remote",
                    "city": "São Paulo, São Paulo, BR",
                    "source": "imaginebeyond",
                    "description": "Atendimento ITSM Jira Service Management. " * 10,
                    "published_at": "2026-12-20T10:00:00-03:00",
                    "liveness_status": "alive",
                    "enrichment_method": "json-ld",
                    "modality_confirmed_by_source": True,
                },
                decision="below_min_score",
                score=60,
                track_winner="B",
                seen_at="2026-12-20T12:00:00-03:00",
            )
            store.record_job_observation(
                {
                    "title": "Analista de Suporte NOC",
                    "company": "Confidencial Nerdin",
                    "url": "https://www.nerdin.com.br/vaga_emprego/vaga-analista-de-suporte-noc-12x36-101234.php",
                    "section": "remoto_br",
                    "work_model": "remote",
                    "city": "Home Office, HO, BR",
                    "source": "nerdin",
                    "description": "Monitoramento NOC 12x36 e sustentação de redes. " * 10,
                    "published_at": "2026-12-20T10:00:00-03:00",
                    "liveness_status": "alive",
                    "enrichment_method": "json-ld",
                },
                decision="below_min_score",
                score=65,
                track_winner="B",
                seen_at="2026-12-20T12:00:00-03:00",
            )
            store.record_job_observation(
                {
                    "title": "Analista de Infraestrutura e Suporte",
                    "company": "Avantti Unknown",
                    "url": "https://jobs.quickin.io/avanttibr/jobs/6b12f814c583de00131e1857",
                    "section": "remoto_br",
                    "work_model": "remote",
                    "city": "PINHAIS",
                    "source": "avanttibr",
                    "description": "Suporte e sustentação de ambientes de TI. " * 10,
                    "published_at": "2026-12-20T10:00:00-03:00",
                    "liveness_status": "unknown",
                    "enrichment_method": "",
                },
                decision="below_min_score",
                score=65,
                track_winner="B",
                seen_at="2026-12-20T12:00:00-03:00",
            )
            store.record_job_observation(
                {
                    "title": "Analista de Sustentação de Sistemas ITSM",
                    "company": "ACS Pro Unknown",
                    "url": "https://br.indeed.com/viewjob?jk=404e84c15641eb23",
                    "section": "remoto_br",
                    "work_model": "remote",
                    "city": "",
                    "source": "indeed_zohorecruit_live",
                    "description": "Sustentação e evolução ManageEngine ServiceDesk Plus (ITSM): catálogos, templates, roteamento, SLA/OLA, APIs/webhooks.",
                    "published_at": "2026-12-18T10:00:00-03:00",
                    "liveness_status": "unknown",
                    "enrichment_method": "",
                },
                decision="presented_approved_14d_alias",
                score=75,
                track_winner="A",
                seen_at="2026-12-18T12:00:00-03:00",
            )

        st, _, raw = _http_request(self.port, "GET", "/api/jobs?limit=200", headers={"Cookie": cookie})
        self.assertEqual(st, 200)
        by_company = {j["company"]: j for j in json.loads(raw.decode("utf-8"))["jobs"]}

        self.assertNotIn("Banco ABC Brasil", by_company)
        self.assertEqual(by_company["Beyond Verified"]["section"], "remoto_br")
        self.assertTrue(by_company["Beyond Verified"]["modality_verified"])
        self.assertEqual(by_company["Confidencial Nerdin"]["section"], "remoto_br")
        self.assertTrue(by_company["Confidencial Nerdin"]["modality_verified"])
        self.assertEqual(by_company["Avantti Unknown"]["section"], "unknown")
        self.assertFalse(by_company["Avantti Unknown"]["modality_verified"])
        self.assertEqual(by_company["ACS Pro Unknown"]["section"], "unknown")
        self.assertFalse(by_company["ACS Pro Unknown"]["modality_verified"])

        st_ov, _, raw_ov = _http_request(self.port, "GET", "/api/overview", headers={"Cookie": cookie})
        self.assertEqual(st_ov, 200)
        ov_counts = json.loads(raw_ov.decode("utf-8"))["counts"]
        self.assertEqual(ov_counts["approved_70"], 3)  # Dock (86), Stone (78), ACS Pro (75, unknown)
        self.assertEqual(ov_counts["remoto_br"], 5)  # Dock, Stone, Celcoin, Beyond, Confidencial
        self.assertEqual(ov_counts["unknown_modality"], 2)  # Avantti, ACS Pro

        # Backfill preserva enrichment_method e modality_confirmed_by_source
        with dedup_store.RadarStore(self.db_path) as store:
            backfill = store.list_backfill_candidates(
                current_scoring_version="future-version",
            )
            by_comp_bf = {c["company"]: c for c in backfill}
            self.assertEqual(by_comp_bf["Beyond Verified"]["enrichment_method"], "json-ld")
            self.assertTrue(by_comp_bf["Beyond Verified"]["modality_confirmed_by_source"])


if __name__ == "__main__":
    unittest.main()
