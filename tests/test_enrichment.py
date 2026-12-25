import json
import socket
import time
import unittest
from email.message import Message
from pathlib import Path
import sys
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))
import enrichment
from enrichment import (
    clean_html_text, detect_soft_404, enrich_jobs, extract_description_from_html,
    extract_inhire_description, fetch_greenhouse_description, fetch_job_description,
    parse_greenhouse_url, parse_inhire_url, summarize_enrichment, walk_jobposting,
)


class _FakeHTTPResponse:
    def __init__(self, body, status=200, content_type="text/html; charset=utf-8", charset="utf-8"):
        self._body = body.encode("utf-8") if isinstance(body, str) else body
        self.status = status
        self.headers = _FakeHeaders(content_type, charset=charset)

    def read(self, n=-1):
        return self._body if n < 0 else self._body[:n]

    def getcode(self):
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class _FakeHeaders:
    def __init__(self, content_type, charset="utf-8"):
        self._content_type = content_type
        self._charset = charset

    def get(self, key, default=""):
        if key.lower() == "content-type":
            return self._content_type
        return default

    def get_content_charset(self):
        return self._charset


class _SpyFile:
    def __init__(self):
        self.closed = False
        self.read_called = False

    def read(self, n=-1):
        self.read_called = True
        return b"redirect body should never be read unbounded"

    def close(self):
        self.closed = True


class EnrichmentTests(unittest.TestCase):
    def test_extracts_jsonld_jobposting(self):
        html = '''
        <html><head><script type="application/ld+json">
        {"@context":"https://schema.org","@type":"JobPosting",
         "description":"<p>Atuar com suporte N2, SQL, APIs, webhooks, logs, incidentes e troubleshooting. Experiência com clientes B2B e integrações de sistemas. Responsável por análise técnica, diagnóstico e resolução de problemas complexos.</p>",
         "qualifications":"Conhecimento em SQL, APIs REST, Postman e observabilidade."}
        </script></head><body><div>vaga</div></body></html>
        '''
        description, method = extract_description_from_html(html)
        self.assertEqual(method, "json-ld")
        self.assertIn("suporte N2", description)
        self.assertIn("Postman", description)

    def test_html_fallback_requires_substantial_text(self):
        body = " ".join(["Analista de suporte técnico responsável por atendimento, diagnóstico, incidentes, APIs, SQL e integrações."] * 12)
        description, method = extract_description_from_html(f"<html><body><main>{body}</main></body></html>")
        self.assertEqual(method, "html-text")
        self.assertGreater(len(description), 700)

    def test_walks_graph_for_jobposting(self):
        data = {"@graph": [{"@type": "Organization", "name": "X"}, {"@type": "JobPosting", "description": "abc"}]}
        posting = walk_jobposting(data)
        self.assertEqual(posting["@type"], "JobPosting")

    def test_short_page_is_not_false_description(self):
        description, method = extract_description_from_html("<html><body>Vaga de suporte</body></html>")
        self.assertEqual(description, "")
        self.assertEqual(method, "")

    def test_parses_inhire_public_job_url(self):
        parsed = parse_inhire_url("https://matera.inhire.app/vagas/fb593c1a-f1d3-4f37-8675-e300551cd2d2/analista-de-suporte")
        self.assertEqual(parsed, ("matera", "fb593c1a-f1d3-4f37-8675-e300551cd2d2"))

    def test_rejects_non_inhire_url(self):
        self.assertIsNone(parse_inhire_url("https://example.com/vagas/123/teste"))

    def test_extracts_inhire_detail_description(self):
        detail = {
            "description": "<p>Suporte N2 com SQL, Oracle, APIs REST, logs, incidentes, integrações e atendimento B2B.</p>" * 4,
            "requirements": "Conhecimento de Postman, webhooks e troubleshooting."
        }
        description = extract_inhire_description(detail)
        self.assertIn("Suporte N2", description)
        self.assertIn("Postman", description)
        self.assertGreaterEqual(len(description), 180)

    def test_clean_html_text_strips_noise_tags_and_compleo_boilerplate(self):
        main_body = " ".join([
            "Descrição real da vaga de suporte N2 com SQL, Oracle, APIs REST, logs em Splunk e troubleshooting de incidentes críticos."
        ] * 4)
        html = f"""
        <html>
          <body>
            <header>Trabalhe Conosco | Portal de Carreiras</header>
            <nav>Todas as Vagas | Login | Cadastro</nav>
            <aside>Filtros de vagas disponíveis</aside>
            <main>
              <h1>Analista de Suporte N2</h1>
              <p>{main_body}</p>
              <button>Candidatar-me agora</button>
              <div>Compartilhe: LinkedIn WhatsApp</div>
            </main>
            <form><label>Nome</label><input type="text" /></form>
            <footer>Ao clicar você CONCORDA com a política de privacidade do COMPLEO. Todos os direitos reservados.</footer>
          </body>
        </html>
        """
        cleaned = clean_html_text(html)
        self.assertIn("Descrição real da vaga de suporte N2", cleaned)
        self.assertNotIn("Trabalhe Conosco", cleaned)
        self.assertNotIn("Todas as Vagas", cleaned)
        self.assertNotIn("Filtros de vagas", cleaned)
        self.assertNotIn("Candidatar-me agora", cleaned)
        self.assertNotIn("Compartilhe:", cleaned)
        self.assertNotIn("política de privacidade do COMPLEO", cleaned)

        description, method = extract_description_from_html(html)
        self.assertEqual(method, "html-text")
        self.assertIn("Descrição real da vaga de suporte N2", description)
        self.assertNotIn("Trabalhe Conosco", description)
        self.assertNotIn("Todas as Vagas", description)
        self.assertNotIn("política de privacidade do COMPLEO", description)

    def test_clean_html_text_removes_cookie_banners_and_related_jobs_contamination(self):
        real_job = " ".join([
            "Atuar como Analista de Suporte N2 em operações de cartões, análise de logs, SQL Oracle, APIs REST e troubleshooting de cookies de sessão HTTP."
        ] * 3)
        html = f"""
        <html>
          <body>
            <div id="onetrust-banner-sdk" class="cookie-banner">
              Utilizamos cookies para melhorar sua experiência. Aceitar todos os cookies.
            </div>
            <main>
              <h1>Analista de Suporte N2</h1>
              <p>{real_job}</p>
              <section class="vagas-relacionadas">
                <h2>Outras oportunidades</h2>
                <p>Desenvolvedor Java Sênior - Oportunidade híbrida em São Paulo</p>
              </section>
              <h3>Vagas similares</h3>
              <p>Analista SAP FI/CO - Inglês fluente obrigatório - Presencial Curitiba</p>
            </main>
          </body>
        </html>
        """
        cleaned = clean_html_text(html)
        self.assertIn("Analista de Suporte N2 em operações de cartões", cleaned)
        self.assertIn("cookies de sessão HTTP", cleaned)
        self.assertNotIn("Utilizamos cookies", cleaned)
        self.assertNotIn("Aceitar todos os cookies", cleaned)
        self.assertNotIn("Desenvolvedor Java Sênior", cleaned)
        self.assertNotIn("Oportunidade híbrida em São Paulo", cleaned)
        self.assertNotIn("Analista SAP FI/CO", cleaned)
        self.assertNotIn("Inglês fluente obrigatório", cleaned)

    def test_parses_greenhouse_boards_and_job_boards_urls(self):
        self.assertEqual(
            parse_greenhouse_url("https://job-boards.greenhouse.io/empresa/jobs/1234567"),
            ("empresa", "1234567"),
        )
        self.assertEqual(
            parse_greenhouse_url("https://boards.greenhouse.io/nubank/jobs/4012345007/?gh_jid=4012345007"),
            ("nubank", "4012345007"),
        )
        self.assertEqual(
            parse_greenhouse_url("https://boards.greenhouse.io/embed/job_app?for=stripe&token=7654321"),
            ("stripe", "7654321"),
        )
        self.assertIsNone(parse_greenhouse_url("https://example.com/empresa/jobs/1234567"))
        self.assertIsNone(parse_greenhouse_url("https://boards.greenhouse.io/empresa/jobs/not-numeric"))

    def test_fetch_greenhouse_description_decodes_html_entities_and_uses_content_true(self):
        gh_payload = {
            "id": 1234567,
            "title": "Analista de Suporte N2",
            "location": {"name": "Remoto - Brasil"},
            "content": (
                "&lt;div class=&quot;content-intro&quot;&gt;&lt;p&gt;Atuar com suporte N2, SQL &amp;amp; Oracle, "
                "APIs REST, webhooks, Splunk, Datadog, RCA e atendimento a operações críticas de cartões e pagamentos. "
                "Responsável por análise de incidentes complexos, documentação de runbooks e interface com squads.&lt;/p&gt;"
                "&lt;footer&gt;Política de privacidade do COMPLEO&lt;/footer&gt;&lt;/div&gt;"
            ),
        }
        requested_urls = []

        def fake_urlopen(req, timeout=10):
            requested_urls.append(req.full_url)
            return _FakeHTTPResponse(
                json.dumps(gh_payload),
                status=200,
                content_type="application/json; charset=utf-8",
            )

        with patch.object(enrichment, "safe_urlopen", side_effect=fake_urlopen):
            result = fetch_job_description("https://job-boards.greenhouse.io/empresa/jobs/1234567")
            result_boards = fetch_greenhouse_description("https://boards.greenhouse.io/empresa/jobs/1234567")

        self.assertEqual(
            requested_urls,
            [
                "https://boards-api.greenhouse.io/v1/boards/empresa/jobs/1234567?content=true",
                "https://boards-api.greenhouse.io/v1/boards/empresa/jobs/1234567?content=true",
            ],
        )
        self.assertEqual(result["status"], "enriched")
        self.assertEqual(result["method"], "greenhouse-api")
        self.assertEqual(result["liveness_status"], "alive")
        self.assertIs(result["is_active"], True)
        self.assertEqual(result["location"], "Remoto - Brasil")
        self.assertEqual(result_boards["method"], "greenhouse-api")
        self.assertEqual(result_boards["liveness_status"], "alive")
        self.assertIn("SQL & Oracle", result["description"])
        self.assertIn("cartões e pagamentos", result["description"])
        self.assertNotIn("<p>", result["description"])
        self.assertNotIn("&lt;", result["description"])
        self.assertNotIn("COMPLEO", result["description"])
        self.assertIsNone(fetch_greenhouse_description("https://example.com/vagas/123"))

    def test_http_404_and_410_mark_dead_http_404_and_increment_summary_without_retry(self):
        calls = []

        def fake_urlopen(req, timeout=10):
            calls.append(req.full_url)
            url = req.full_url
            if "404-generic" in url:
                raise HTTPError(url, 404, "Not Found", hdrs=None, fp=None)
            if "boards-api.greenhouse.io" in url:
                raise HTTPError(url, 410, "Gone", hdrs=None, fp=None)
            if "api.inhire.app" in url:
                raise HTTPError(url, 404, "Not Found", hdrs=None, fp=None)
            if "403-blocked" in url:
                raise HTTPError(url, 403, "Forbidden", hdrs=None, fp=None)
            raise AssertionError(f"Unexpected URL: {url}")

        jobs = [
            {"title": "Vaga 404", "url": "https://empresa.com/jobs/404-generic", "description": "", "coverage": 20},
            {"title": "Vaga GH 410", "url": "https://boards.greenhouse.io/acme/jobs/999999", "description": "", "coverage": 20},
            {"title": "Vaga InHire 404", "url": "https://matera.inhire.app/vagas/fb593c1a-f1d3-4f37-8675-e300551cd2d2/suporte", "description": "", "coverage": 20},
            {"title": "Vaga 403", "url": "https://empresa.com/jobs/403-blocked", "description": "", "coverage": 20},
        ]

        def dummy_score(job, profile):
            return 50, ["ok"]

        with patch.object(enrichment, "safe_urlopen", side_effect=fake_urlopen):
            summary_r1 = enrich_jobs(jobs, score_fn=dummy_score, limit=10, workers=1, max_attempts=1)
            calls_after_r1 = list(calls)
            summary_r2 = enrich_jobs(jobs, score_fn=dummy_score, limit=10, workers=1, max_attempts=2)

        for idx, expected_code in [(0, 404), (1, 410), (2, 404)]:
            self.assertEqual(jobs[idx]["liveness_status"], "dead_http_404")
            self.assertEqual(jobs[idx]["enrichment_status"], "closed_http_404")
            self.assertEqual(jobs[idx]["http_status"], expected_code)
            self.assertIs(jobs[idx]["is_active"], False)
            self.assertIn(str(expected_code), jobs[idx]["liveness_span"])
            self.assertIn(str(expected_code), jobs[idx]["liveness_reason"])
            self.assertEqual(jobs[idx]["enrichment_attempts"], 1)

        # HTTP 403 is transient/blocked -> unknown (not falsely dead), eligible for retry in round 2
        self.assertEqual(jobs[3]["liveness_status"], "unknown")
        self.assertEqual(jobs[3]["http_status"], 403)
        self.assertIsNone(jobs[3]["is_active"])
        self.assertEqual(jobs[3]["enrichment_attempts"], 2)

        # Round 1 did not fall back to generic HTML on Greenhouse/InHire 404/410
        self.assertEqual(len(calls_after_r1), 4)
        # Round 2 only retried the 403 job, not the 3 dead_http_404 jobs
        self.assertEqual(len(calls), 5)

        self.assertEqual(summary_r1["dead_404"], 3)
        self.assertEqual(summary_r1["dead_soft_404"], 0)
        self.assertEqual(summary_r2["dead_404"], 3)
        self.assertEqual(summarize_enrichment(jobs)["dead_404"], 3)

    def test_detect_soft_404_identifies_gupy_and_linkedin_closed_pages_with_literal_span(self):
        positive_cases = [
            (
                "<html><body><h1>Ops! Esta vaga não está mais disponível para candidaturas.</h1></body></html>",
                "https://empresa.gupy.io/jobs/9876543",
                "Esta vaga não está mais disponível",
            ),
            (
                "<html><body><div class='alert'>Vaga encerrada pelo recrutador.</div></body></html>",
                "https://empresa.gupy.io/jobs/1111111",
                "Vaga encerrada",
            ),
            (
                "<html><body><p>Esta vaga não foi encontrada ou foi removida.</p></body></html>",
                "https://empresa.gupy.io/jobs/2222222",
                "Esta vaga não foi encontrada",
            ),
            (
                "<html><body><p>Desculpe, não encontramos a vaga solicitada.</p></body></html>",
                "https://empresa.gupy.io/jobs/3333333",
                "não encontramos a vaga",
            ),
            (
                "<html><body><header><span class='closed-eta'>No longer accepting applications</span></header></body></html>",
                "https://www.linkedin.com/jobs/view/4012345678",
                "No longer accepting applications",
            ),
            (
                "<html><body><div>Esta vaga não está mais aceitando candidaturas no momento.</div></body></html>",
                "https://www.linkedin.com/jobs/view/4012345679",
                "não está mais aceitando candidaturas",
            ),
            (
                "<html><body><div>Não aceita mais candidaturas</div></body></html>",
                "https://www.linkedin.com/jobs/view/4012345680",
                "Não aceita mais candidaturas",
            ),
            (
                "<html><body><div>Sorry, applications are closed for this role.</div></body></html>",
                "https://empresa.gupy.io/jobs/4444444",
                "applications are closed",
            ),
            (
                '<html><head><script id="__NEXT_DATA__" type="application/json">'
                '{"props":{"pageProps":{"job":{"id":555,"status":"closed"}}}}'
                "</script></head><body><div id='__next'></div></body></html>",
                "https://empresa.gupy.io/jobs/555",
                "closed",
            ),
        ]
        for body, url, expected_fragment in positive_cases:
            with self.subTest(url=url, expected_fragment=expected_fragment):
                is_soft, span = detect_soft_404(body, url)
                self.assertTrue(is_soft)
                self.assertIn(expected_fragment.lower(), span.lower())

    def test_detect_soft_404_avoids_false_positives_on_live_jobs_and_js_i18n_bundles(self):
        live_cards_html = """
        <html>
          <head>
            <script>
              window.__I18N__ = {
                "closed": "Esta vaga não está mais disponível",
                "linkedin": "No longer accepting applications"
              };
            </script>
          </head>
          <body>
            <main>
              <h1>Analista de Suporte N2 — Operações de Cartões</h1>
              <p>Atuar na análise de transações rejeitadas por expired credit cards, tokens expirados,
              SQL Oracle, APIs REST, Splunk e Datadog em ambiente 100% remoto Brasil.</p>
            </main>
          </body>
        </html>
        """
        is_soft, span = detect_soft_404(live_cards_html, "https://empresa.gupy.io/jobs/999888")
        self.assertFalse(is_soft)
        self.assertEqual(span, "")

    def test_soft_404_and_inhire_closed_status_propagate_through_enrich_jobs_and_summary(self):
        long_desc = (
            "Atuar com suporte N2, SQL Oracle, APIs REST, webhooks, Splunk, Datadog, RCA, "
            "operações de cartões e pagamentos, gestão de incidentes ITIL e troubleshooting."
        ) * 3
        gupy_soft_404 = (
            "<html><body><main><h1>Ops! Esta vaga não está mais disponível para candidaturas.</h1></main></body></html>"
        )
        linkedin_closed_with_jsonld = (
            '<html><head><script type="application/ld+json">'
            + json.dumps({"@context": "https://schema.org", "@type": "JobPosting", "description": long_desc})
            + "</script></head><body><header><span class='closed-banner'>No longer accepting applications</span></header>"
            + f"<main>{long_desc}</main></body></html>"
        )
        inhire_closed = json.dumps({"status": "closed", "description": f"<p>{long_desc}</p>"})
        live_html = (
            '<html><head><script type="application/ld+json">'
            + json.dumps({"@context": "https://schema.org", "@type": "JobPosting", "description": long_desc})
            + "</script></head><body><main>Vaga ativa</main></body></html>"
        )

        requested_urls = []

        def fake_urlopen(req, timeout=10):
            url = req.full_url
            requested_urls.append(url)
            if "gupy.io" in url:
                return _FakeHTTPResponse(gupy_soft_404, status=200)
            if "linkedin.com" in url:
                return _FakeHTTPResponse(linkedin_closed_with_jsonld, status=200)
            if "api.inhire.app" in url:
                return _FakeHTTPResponse(inhire_closed, status=200, content_type="application/json")
            if "live-job" in url:
                return _FakeHTTPResponse(live_html, status=200)
            raise AssertionError(f"Unexpected URL: {url}")

        jobs = [
            {"title": "Gupy Encerrada", "url": "https://empresa.gupy.io/jobs/777777", "description": "", "coverage": 20},
            {"title": "LinkedIn Encerrada", "url": "https://www.linkedin.com/jobs/view/888888", "description": "", "coverage": 20},
            {"title": "InHire Closed", "url": "https://dock.inhire.app/vagas/fb593c1a-f1d3-4f37-8675-e300551cd2d2/n2", "description": "", "coverage": 20},
            {"title": "Live Job", "url": "https://empresa.com/jobs/live-job", "description": "", "coverage": 20},
        ]

        with patch.object(enrichment, "safe_urlopen", side_effect=fake_urlopen):
            summary = enrich_jobs(jobs, score_fn=lambda j, p: (75, ["ok"]), limit=10, workers=1, max_attempts=1)

        # Gupy soft-404
        self.assertEqual(jobs[0]["liveness_status"], "dead_soft_404")
        self.assertEqual(jobs[0]["enrichment_status"], "closed_soft_404")
        self.assertIs(jobs[0]["is_active"], False)
        self.assertIn("Esta vaga não está mais disponível", jobs[0]["liveness_span"])

        # LinkedIn closed wins over JSON-LD and does NOT overwrite description
        self.assertEqual(jobs[1]["liveness_status"], "dead_soft_404")
        self.assertEqual(jobs[1]["enrichment_status"], "closed_soft_404")
        self.assertIs(jobs[1]["is_active"], False)
        self.assertEqual(jobs[1]["liveness_span"], "No longer accepting applications")
        self.assertEqual(jobs[1]["description"], "")

        # InHire closed status detected via API without fallback
        self.assertEqual(jobs[2]["liveness_status"], "dead_soft_404")
        self.assertEqual(jobs[2]["enrichment_status"], "closed_soft_404")
        self.assertIs(jobs[2]["is_active"], False)
        self.assertEqual(jobs[2]["liveness_span"], "status=closed")
        self.assertEqual(len(requested_urls), 4)

        # Live job enriched and marked alive
        self.assertEqual(jobs[3]["liveness_status"], "alive")
        self.assertEqual(jobs[3]["enrichment_status"], "enriched")
        self.assertIs(jobs[3]["is_active"], True)
        self.assertEqual(jobs[3]["liveness_span"], "")
        self.assertGreaterEqual(jobs[3]["description_length"], 180)

        self.assertEqual(summary["attempted"], 4)
        self.assertEqual(summary["enriched"], 1)
        self.assertEqual(summary["failed"], 3)
        self.assertEqual(summary["dead_404"], 0)
        self.assertEqual(summary["dead_soft_404"], 3)

    def test_safe_urlopen_blocks_non_http_schemes_and_non_global_ips(self):
        blocked_urls = [
            "file:///etc/passwd",
            "ftp://example.com/vagas.json",
            "gopher://example.com/1",
            "http:///no-host",
            "http://127.0.0.1/admin",
            "http://[::1]/admin",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.1/internal",
            "http://172.16.0.1/internal",
            "http://192.168.1.10/internal",
            "http://0.0.0.0/",
            "http://[::ffff:127.0.0.1]/",
            "http://[fe80::1]/",
            "http://[fc00::1]/",
        ]
        for url in blocked_urls:
            with self.subTest(url=url):
                with self.assertRaises(ValueError) as ctx:
                    enrichment.safe_urlopen(url, timeout=2)
                self.assertIn("Unsafe URL/IP blocked", str(ctx.exception))

        private_dns_cases = [
            [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))],
            [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 80))],
            [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.20.30.40", 443))],
            [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.0.5", 443))],
            [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::1", 443, 0, 0))],
            [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.2", 443)),
            ],
        ]
        for dns_result in private_dns_cases:
            with self.subTest(dns_result=dns_result):
                with patch.object(enrichment.socket, "getaddrinfo", return_value=dns_result):
                    with self.assertRaises(ValueError) as ctx:
                        enrichment.safe_urlopen("https://internal.corp.example/job", timeout=2)
                    self.assertIn("Unsafe URL/IP blocked", str(ctx.exception))

        res = enrichment.fetch_generic_description("http://169.254.169.254/latest/meta-data/", timeout=2)
        self.assertEqual(res["status"], "error")
        self.assertIn("Unsafe URL/IP blocked", res["error"])

    def test_safe_redirect_handler_blocks_unsafe_hops_strips_headers_and_limits_hops(self):
        public_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
        private_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 80))]

        class _FakeParent:
            def __init__(self):
                self.opened = []

            def open(self, req, timeout=None):
                self.opened.append((req, timeout))
                return _FakeHTTPResponse("ok", status=200)

        handler = enrichment._SafeRedirectHandler(max_redirects=5)
        parent = _FakeParent()
        handler.add_parent(parent)

        # 1. Redirect para scheme inseguro ou IP privado e bloqueado e nao le corpo
        for bad_loc, dns_mock in (
            ("file:///etc/passwd", public_dns),
            ("ftp://example.com/resource", public_dns),
            ("http://169.254.169.254/latest/meta-data/", public_dns),
            ("https://rebind.example/secret", private_dns),
        ):
            with self.subTest(location=bad_loc):
                req = Request("https://public.example/start", headers={"User-Agent": "Test/1.0"})
                req.timeout = 5
                fp = _SpyFile()
                hdrs = Message()
                hdrs["Location"] = bad_loc
                with patch.object(enrichment.socket, "getaddrinfo", return_value=dns_mock):
                    with self.assertRaises(ValueError) as ctx:
                        handler.http_error_302(req, fp, 302, "Found", hdrs)
                self.assertIn("Unsafe URL/IP blocked", str(ctx.exception))
                self.assertTrue(fp.closed)
                self.assertFalse(fp.read_called)

        # 2. Cross-origin remove X-Tenant, X-Inhire-Client, Authorization, Cookie e nunca chama fp.read()
        req_cross = Request(
            "https://api.inhire.app/job-posts/public/pages/123",
            headers={
                "X-Tenant": "acme",
                "X-Inhire-Client": "web-inhire",
                "Authorization": "Bearer secret",
                "Cookie": "sid=abc",
                "Accept": "application/json",
                "User-Agent": "Test/1.0",
            },
        )
        req_cross.timeout = 5
        fp_cross = _SpyFile()
        hdrs_cross = Message()
        hdrs_cross["Location"] = "https://other.example.org/final"
        with patch.object(enrichment.socket, "getaddrinfo", return_value=public_dns):
            handler.http_error_302(req_cross, fp_cross, 302, "Found", hdrs_cross)
        self.assertTrue(fp_cross.closed)
        self.assertFalse(fp_cross.read_called)
        redirected_req, _ = parent.opened[-1]
        lower_hdrs = {k.lower(): v for k, v in redirected_req.header_items()}
        for sensitive in ("x-tenant", "x-inhire-client", "authorization", "cookie"):
            self.assertNotIn(sensitive, lower_hdrs)
        self.assertEqual(lower_hdrs.get("accept"), "application/json")

        # 3. Same-origin preserva headers customizados
        req_same = Request(
            "https://api.inhire.app/v1/a",
            headers={"X-Tenant": "acme", "X-Inhire-Client": "web-inhire", "Accept": "application/json"},
        )
        req_same.timeout = 5
        fp_same = _SpyFile()
        hdrs_same = Message()
        hdrs_same["Location"] = "https://api.inhire.app/v1/b"
        with patch.object(enrichment.socket, "getaddrinfo", return_value=public_dns):
            handler.http_error_302(req_same, fp_same, 302, "Found", hdrs_same)
        same_req, _ = parent.opened[-1]
        same_lower = {k.lower(): v for k, v in same_req.header_items()}
        self.assertEqual(same_lower.get("x-tenant"), "acme")

        # 4. Cadeia real de redirects: permite ate max_redirects=5 e bloqueia o 6o hop
        class _ChainParent:
            def __init__(self, redirect_handler):
                self.handler = redirect_handler
                self.hops = 0

            def open(self, req, timeout=None):
                self.hops += 1
                fp = _SpyFile()
                hdrs = Message()
                hdrs["Location"] = f"https://public.example/hop/{self.hops + 1}"
                return self.handler.http_error_302(req, fp, 302, "Found", hdrs)

        chain_handler = enrichment._SafeRedirectHandler(max_redirects=5)
        chain_parent = _ChainParent(chain_handler)
        chain_handler.add_parent(chain_parent)
        req_chain = Request("https://public.example/hop/0")
        req_chain.timeout = 5
        fp_chain = _SpyFile()
        hdrs_chain = Message()
        hdrs_chain["Location"] = "https://public.example/hop/1"
        with patch.object(enrichment.socket, "getaddrinfo", return_value=public_dns):
            with self.assertRaises(HTTPError):
                chain_handler.http_error_302(req_chain, fp_chain, 302, "Found", hdrs_chain)
        self.assertEqual(chain_parent.hops, 5)
        self.assertTrue(fp_chain.closed)
        self.assertFalse(fp_chain.read_called)

    def test_parse_greenhouse_url_rejects_path_traversal_and_supports_eu_hosts(self):
        self.assertEqual(
            parse_greenhouse_url("https://boards.eu.greenhouse.io/empresa/jobs/1234567"),
            ("empresa", "1234567"),
        )
        self.assertEqual(
            parse_greenhouse_url("https://job-boards.eu.greenhouse.io/empresa-eu/jobs/7654321"),
            ("empresa-eu", "7654321"),
        )
        self.assertEqual(
            parse_greenhouse_url("https://boards.eu.greenhouse.io/embed/job_app?for=acme_eu&token=998877"),
            ("acme_eu", "998877"),
        )
        for bad_url in (
            "https://boards.greenhouse.io/../jobs/1234567",
            "https://boards.greenhouse.io/./jobs/1234567",
            "https://boards.greenhouse.io/%2e%2e/jobs/1234567",
            "https://boards.greenhouse.io/acme..evil/jobs/1234567",
            "https://boards.greenhouse.io/.hidden/jobs/1234567",
            "https://boards.greenhouse.io/embed/job_app?for=..&token=1234567",
            "https://boards.greenhouse.io/embed/job_app?for=.&token=1234567",
            "https://boards.greenhouse.io/embed/job_app?for=a..b&token=1234567",
        ):
            with self.subTest(bad_url=bad_url):
                self.assertIsNone(parse_greenhouse_url(bad_url))

    def test_redos_regression_40kb_adversarial_payloads_under_200ms(self):
        script_payload = "<script " * 5120  # >40 KB
        script_with_next = script_payload + 'id="__NEXT_DATA__"'
        script_with_ld = script_payload + 'type="application/ld+json"'
        script_unclosed_next = '<script id="__NEXT_DATA__">' * 1600  # >40 KB sem </script>
        boilerplate_payload = "ao clicar " * 4100  # >40 KB
        boilerplate_with_privacy = boilerplate_payload + " política de privacidade do COMPLEO"

        cases = [
            ("detect_soft_404 script", lambda: detect_soft_404(script_payload)),
            ("detect_soft_404 next", lambda: detect_soft_404(script_with_next)),
            ("detect_soft_404 unclosed next", lambda: detect_soft_404(script_unclosed_next)),
            ("extract_description script", lambda: extract_description_from_html(script_payload)),
            ("extract_description ld", lambda: extract_description_from_html(script_with_ld)),
            ("clean_html boilerplate", lambda: clean_html_text(f"<p>{boilerplate_payload}</p>")),
            ("clean_html boilerplate+priv", lambda: clean_html_text(f"<p>{boilerplate_with_privacy}</p>")),
        ]
        for label, fn in cases:
            with self.subTest(case=label):
                start = time.perf_counter()
                fn()
                elapsed = time.perf_counter() - start
                self.assertLess(elapsed, 0.2, f"{label} levou {elapsed:.3f}s (>= 0.2s)")

    def test_http_error_closes_response_socket_on_all_fetchers(self):
        spies = []

        def fake_urlopen_http_err(req, timeout=10):
            spy = _SpyFile()
            spies.append(spy)
            code = 500 if "inhire-500" in req.full_url else 404
            raise HTTPError(req.full_url, code, "Error", hdrs=Message(), fp=spy)

        with patch.object(enrichment, "safe_urlopen", side_effect=fake_urlopen_http_err):
            enrichment.fetch_greenhouse_description("https://boards.greenhouse.io/acme/jobs/12345")
            enrichment.fetch_inhire_description("https://acme.inhire.app/vagas/inhire-500-retry/suporte")
            enrichment.fetch_generic_description("https://example.com/jobs/404")

        # 1 greenhouse + 2 inhire retries + 1 generic = 4 HTTPErrors, todos fechados!
        self.assertEqual(len(spies), 4)
        self.assertTrue(all(spy.closed for spy in spies))

    def test_generic_fetch_handles_unknown_charset_lookup_error(self):
        long_desc = (
            "Atuar como Analista de Suporte Técnico N2 em operações de cartões, SQL Oracle, "
            "APIs REST, webhooks, Splunk, Datadog, RCA e gestão de incidentes críticos B2B."
        ) * 3
        html = f"<html><body><main><p>{long_desc}</p></main></body></html>"

        def fake_safe_urlopen(req, timeout=10):
            return _FakeHTTPResponse(
                html,
                status=200,
                content_type="text/html; charset=bogus-encoding-xyz",
                charset="bogus-encoding-xyz",
            )

        with patch.object(enrichment, "safe_urlopen", side_effect=fake_safe_urlopen):
            result = enrichment.fetch_generic_description("https://example.com/jobs/charset-test")

        self.assertEqual(result["status"], "enriched")
        self.assertIn("operações de cartões", result["description"])

    def test_enrich_jobs_status_not_enriched_when_short_and_passes_profile_to_score_fn(self):
        short_result = {
            "status": "enriched",
            "method": "html-text",
            "error": "",
            "description": "Descricao curta demais",
            "http_status": 200,
            "liveness_status": "alive",
            "liveness_span": "",
            "is_active": True,
            "liveness_reason": "",
        }
        received_profiles = []

        def spy_score(job, profile):
            received_profiles.append(profile)
            return 60, ["checked"]

        custom_profile = {"versao_schema": "1.0.0"}
        jobs_short = [
            {"title": "Vaga Curta", "url": "https://example.com/jobs/short", "description": "", "coverage": 10},
        ]
        with patch.object(enrichment, "fetch_job_description", return_value=dict(short_result)):
            summary = enrich_jobs(jobs_short, score_fn=spy_score, limit=5, workers=1, profile=custom_profile)

        self.assertNotEqual(jobs_short[0]["enrichment_status"], "enriched")
        self.assertEqual(summary["enriched"], 0)
        self.assertEqual(received_profiles, [custom_profile])

        # Retrocompatibilidade quando profile nao e passado
        received_default = []
        jobs_compat = [
            {"title": "Vaga Compat", "url": "https://example.com/jobs/compat", "description": "", "coverage": 10},
        ]
        with patch.object(enrichment, "fetch_job_description", return_value=dict(short_result)):
            enrich_jobs(jobs_compat, score_fn=lambda j, p: (received_default.append(p) or (50, ["ok"])), limit=5, workers=1)
        self.assertEqual(received_default, [None])

    def test_enrichment_error_sanitizes_url_credentials_and_query_strings(self):
        def fake_boom(req, timeout=10):
            raise RuntimeError(
                "Connection failed for https://user:supersecret@api.example.com/v1/job?api_key=XYZ123&token=SECRET"
            )

        with patch.object(enrichment, "safe_urlopen", side_effect=fake_boom):
            result = enrichment.fetch_generic_description("https://api.example.com/v1/job?api_key=XYZ123")

        self.assertEqual(result["status"], "error")
        self.assertNotIn("supersecret", result["error"])
        self.assertNotIn("user:", result["error"])
        self.assertNotIn("api_key", result["error"])
        self.assertNotIn("XYZ123", result["error"])
        self.assertNotIn("SECRET", result["error"])
        self.assertIn("https://api.example.com/v1/job", result["error"])

    def test_min_description_chars_120_shared_across_extractors_and_liveness(self):
        self.assertEqual(enrichment.MIN_DESCRIPTION_CHARS, 120)
        desc_135 = (
            "Atuacao 100% remota em suporte N2 de sistemas, SQL Oracle, APIs REST, "
            "Webhooks, Splunk, Datadog, RCA, ITIL, cartoes e incidentes criticos."
        )[:135]
        self.assertEqual(len(desc_135), 135)

        ld_html = f'<script type="application/ld+json">{json.dumps({"@type": "JobPosting", "description": desc_135})}</script>'
        extracted_ld, method_ld = enrichment.extract_description_from_html(ld_html)
        self.assertEqual(method_ld, "json-ld")
        self.assertGreaterEqual(len(extracted_ld), 120)

        self.assertGreaterEqual(
            len(enrichment.extract_inhire_description({"description": desc_135})),
            120,
        )
        self.assertGreaterEqual(
            len(enrichment.extract_greenhouse_description({"content": desc_135})),
            120,
        )

        short_cached = {
            "title": "Suporte N2",
            "url": "https://empresa.com/jobs/liveness-135",
            "description": "curta",
            "liveness_status": "cached",
        }
        with patch.object(
            enrichment,
            "fetch_job_description",
            return_value={
                "status": "enriched",
                "method": "json-ld",
                "error": "",
                "description": desc_135,
                "http_status": 200,
                "liveness_status": "alive",
                "liveness_span": "",
                "is_active": True,
                "liveness_reason": "",
                "location": "",
            },
        ):
            lv_stats = enrichment.verify_cached_finalists_liveness([short_cached], limit=5, workers=1)

        self.assertEqual(lv_stats["alive"], 1)
        self.assertEqual(short_cached["description"], desc_135)
        self.assertEqual(short_cached["description_length"], 135)

    def test_inhire_career_prefix_url_and_hybrid_metadata_override(self):
        self.assertEqual(
            parse_inhire_url(
                "https://cielo.inhire.app/tecnologia/vagas/2b0e5846-89c9-4d3d-b712-f4fca42d0c00/analista-de-tef-senior"
            ),
            ("cielo", "2b0e5846-89c9-4d3d-b712-f4fca42d0c00"),
        )
        solfacil_payload = {
            "workplaceType": "Hybrid",
            "location": "São Paulo, SP, BR",
            "locationComplement": "3x por semana ao lado do metrô Faria Lima",
            "description": (
                "<p>Liderar a operação de Service Desk N1/N2, processos ITIL, gestão de incidentes "
                "e controles de acesso e identidade com indicadores de SLA e auditorias.</p>"
            ),
            "requirements": "<p>Experiência sólida com ITIL, ITSM, gestão de acessos e liderança técnica.</p>",
        }
        with patch.object(
            enrichment,
            "safe_urlopen",
            return_value=_FakeHTTPResponse(json.dumps(solfacil_payload), content_type="application/json"),
        ):
            res_inhire = enrichment.fetch_job_description(
                "https://solfacil.inhire.app/vagas/f763bf41-9b28-408d-b20e-fe14d96bd95a/coordenador-a-de-gestao-de-identidade-e-suporte-tecnico"
            )
        self.assertEqual(res_inhire["work_model"], "hybrid")
        self.assertEqual(res_inhire["location"], "São Paulo, SP, BR")
        self.assertEqual(res_inhire["location_complement"], "3x por semana ao lado do metrô Faria Lima")

        job_from_agg = {
            "title": "Coordenador(a) de Gestão de Identidade e Suporte Técnico",
            "url": "https://solfacil.inhire.app/vagas/f763bf41-9b28-408d-b20e-fe14d96bd95a/coordenador-a-de-gestao-de-identidade-e-suporte-tecnico",
            "work_model": "remote",
            "city": "São Paulo",
            "description": "Resumo truncado do agregador " * 10,
            "coverage": 95,
            "liveness_status": "unknown",
        }
        with patch.object(enrichment, "fetch_job_description", return_value=res_inhire):
            lv = enrichment.verify_cached_finalists_liveness(
                [job_from_agg], limit=5, workers=1, include_unverified=True
            )
        self.assertEqual(lv["alive"], 1)
        self.assertEqual(job_from_agg["work_model"], "hybrid")
        self.assertEqual(job_from_agg["location_complement"], "3x por semana ao lado do metrô Faria Lima")

    def test_generic_html_extracts_solides_hybrid_header_and_ignores_pt_tech_hybrid_terms(self):
        svg_pad = "<svg viewBox='0 0 24 24'>" + ("<path d='M0 0h24v24H0z'/>" * 180) + "</svg>"
        solides_html = f"""
        <html><head><style>.hero {{ color: #000; }}</style>
        <script type="application/ld+json">
        {{"@context":"https://schema.org","@type":"JobPosting","title":"Especialista de Redes",
         "jobLocation":{{"@type":"Place","address":{{"addressLocality":"Petrópolis","addressRegion":"RJ","addressCountry":"BR"}}}},
         "description":"Atuacao tecnica em redes, firewalls, APIs REST e observabilidade de incidentes criticos para ambiente corporativo de alta disponibilidade e sustentacao N2/N3 com atendimento a incidentes."}}
        </script></head><body><main>
        <div>ESPECIALISTA DE REDES — FUTURE TECHNOLOGIES</div>
        {svg_pad}
        <div>Petrópolis - RJ · Integral · CLT · Híbrido · Sênior</div>
        <p>Sustentacao de aplicacoes e redes de alta disponibilidade.</p></main></body></html>
        """
        with patch.object(
            enrichment,
            "safe_urlopen",
            return_value=_FakeHTTPResponse(solides_html, content_type="text/html; charset=utf-8"),
        ):
            res_sol = enrichment.fetch_job_description("https://futurevagas.vagas.solides.com.br/vaga/821086")
        self.assertEqual(res_sol["work_model"], "hybrid")
        self.assertIn("Petrópolis", res_sol["location"])

        remote_tech_html = """
        <html><head></head><body><main>
        <div>100% Remoto BR · Especialista Cloud</div>
        <p>Voce atuara em ambiente de nuvem híbrida e arquitetura híbrida, SQL, APIs REST e gestao de incidentes em sustentacao N2/N3 totalmente remota.</p>
        </main></body></html>
        """
        with patch.object(
            enrichment,
            "safe_urlopen",
            return_value=_FakeHTTPResponse(remote_tech_html, content_type="text/html; charset=utf-8"),
        ):
            res_rem = enrichment.fetch_job_description("https://empresa.exemplo.com.br/vaga/1")
        self.assertEqual(res_rem.get("work_model", ""), "")
        self.assertIsNone(enrichment.parse_inhire_url("ftp://cielo.inhire.app/tecnologia/vagas/2b0e5846-89c9-4d3d-b712-f4fca42d0c00"))
        self.assertIsNone(enrichment.parse_inhire_url("http://[::1"))

    def test_enrich_jobs_fetches_authoritative_inhire_modality_even_with_long_aggregator_summary(self):
        cielo_url = "https://cielo.inhire.app/tecnologia/vagas/431bdd69-1989-4dab-9c4e-ea5b681759ae/analista-de-sustentacao-de-sistemas-pleno-or-matera"
        shopee_url = "https://shopee.inhire.app/vagas/e6b2ece9-c2c5-4e78-8d7f-0e6145be8685/pessoa-pessoa-analista-jr-de-excelencia-operacional"
        jobs = [
            {
                "title": "Analista de Sustentacao de Sistemas Pleno",
                "company": "Cielo",
                "url": cielo_url,
                "source": "remotar",
                "work_model": "remote",
                "city": "Barueri",
                "coverage": 100,
                "description": "Sustentacao PIX e plataforma Matera. " + ("Responsabilidades detalhadas no resumo. " * 35),
                "liveness_status": "unknown",
            },
            {
                "title": "Analista Jr de Excelencia Operacional",
                "company": "Shopee",
                "url": shopee_url,
                "source": "remotar",
                "work_model": "remote",
                "city": "São Paulo",
                "coverage": 100,
                "description": "Analise e tratamento de tickets e SLAs. " + ("Detalhe operacional truncado. " * 55),
                "liveness_status": "unknown",
            },
        ]

        def fake_fetch(url, timeout=10, max_bytes=2500000):
            if "431bdd69" in url:
                return enrichment._make_fetch_result(
                    status="enriched",
                    method="inhire-api",
                    description="Sustentacao Matera PIX. " + ("Modelo Hibrido em Barueri. " * 120),
                    http_status=200,
                    liveness_status="alive",
                    location="Barueri, SP, BR",
                    work_model="hybrid",
                )
            return enrichment._make_fetch_result(
                status="enriched",
                method="inhire-api",
                description="Adotamos um modelo de trabalho hibrido em Sao Paulo. " + ("Excelencia Operacional. " * 120),
                http_status=200,
                liveness_status="alive",
                location="São Paulo, SP, BR",
                work_model="hybrid",
            )

        with patch.object(enrichment, "fetch_job_description", side_effect=fake_fetch) as m_fetch:
            summary = enrichment.enrich_jobs(jobs, score_fn=None, limit=10, workers=1)

        self.assertEqual(m_fetch.call_count, 2)
        self.assertEqual(summary["enriched"], 2)
        self.assertEqual(jobs[0]["work_model"], "hybrid")
        self.assertEqual(jobs[0]["city"], "Barueri, SP, BR")
        self.assertEqual(jobs[1]["work_model"], "hybrid")
        self.assertEqual(jobs[1]["city"], "São Paulo, SP, BR")


if __name__ == "__main__":
    unittest.main()
