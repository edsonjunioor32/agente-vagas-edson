import base64
import csv
import io
import json
import os
import sys
import tempfile
import unittest
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import dedup_store
import enrichment
import pipeline_v2
import profile_loader
import scoring_v3

BR_TZ = timezone(timedelta(hours=-3))
REF_NOW = datetime(2026, 12, 7, 14, 0, 0, tzinfo=BR_TZ)
EXAMPLE_PROFILE_PATH = ROOT / "config" / "perfil.example.json"

STRONG_REMOTE_DESC = (
    "Atuacao 100% remota no Brasil como Analista de Suporte N2 em Operacoes de Cartoes "
    "e Meios de Pagamento (BaaS). Responsavel por investigacao de incidentes criticos em "
    "autorizacao, captura, clearing, liquidacao e conciliacao Visa/Mastercard/Elo, "
    "consultas avancadas em SQL e Oracle, testes de APIs REST e Webhooks via Postman, "
    "monitoramento de logs em Splunk e Datadog, analise de causa raiz (RCA), gestao de "
    "mudancas (GMUD), ITIL v3, runbooks e atendimento tecnico em Jira e Zendesk. "
    + ("Processo estruturado com documentacao tecnica e rituais operacionais padrao. " * 20)
)

STRONG_LOCAL_JP_DESC = (
    "Atuacao hibrida em Cabedelo - PB / Grande Joao Pessoa como Analista de Suporte N2 "
    "e Sustentacao de Aplicacoes Criticas. Investigacao de incidentes em sistemas "
    "financeiros e meios de pagamento, consultas SQL em Oracle e SQL Server, analise de "
    "APIs REST, JSON e Webhooks, monitoramento em Grafana e Datadog, gestao de backlog, "
    "testes e homologacao, ITIL, SLA, Freshdesk e documentacao de runbooks. "
    + ("Processo estruturado com documentacao tecnica e rituais operacionais padrao. " * 20)
)

GOOD_10D_DESC = (
    "Vaga 100% remota Brasil para Especialista em Sustentacao de Sistemas N2/N3 em fintech. "
    "Foco em analise de causa raiz (RCA), SQL analitico em Oracle e MySQL, sustentacao de "
    "microsservicos, APIs REST, Webhooks, observabilidade com Splunk, Datadog e Grafana, "
    "lideranca tecnica, mentoria e gestao de incidentes criticos. "
    + ("Processo estruturado com documentacao tecnica e rituais operacionais padrao. " * 20)
)

N1_DESC = (
    "Atuacao 100% remota Brasil para Analista de Suporte N1 em sistemas financeiros. "
    "Triagem de chamados no Jira e Zendesk, consultas SQL basicas em Oracle, testes de "
    "APIs REST com Postman, acompanhamento de SLA, ITIL, homologacao e gestao de incidentes."
)

N2_DESC = (
    "Atuacao 100% remota Brasil para Analista de Suporte N2 em operacoes de cartoes e "
    "sistemas criticos. Investigacao de autorizacao, clearing, conciliacao, SQL/Oracle, "
    "APIs REST, Webhooks, Splunk, Datadog, RCA, ITIL v3, GMUD e gestao de incidentes. "
    + ("Processo estruturado com documentacao tecnica e rituais operacionais padrao. " * 25)
)


def _make_v4_snapshot(records: list[dict]) -> dict:
    """Constroi um snapshot compacto schema v4 compativel com pipeline.decode_snapshot."""
    sources: list[str] = []
    companies: list[str] = []
    areas: list[str] = []
    seniorities: list[str] = []
    work_models: list[str] = []
    markets: list[str] = []
    countries: list[str] = []
    currencies: list[str] = [""]

    def _idx(bucket: list[str], value: str) -> int:
        val = str(value or "")
        if val not in bucket:
            bucket.append(val)
        return bucket.index(val)

    jobs_cols: dict[str, list] = {
        "title": [],
        "src": [],
        "cmp": [],
        "area": [],
        "sen": [],
        "wm": [],
        "mk": [],
        "co": [],
        "city": [],
        "pub": [],
        "seen": [],
        "url": [],
        "sk": [],
        "ct": [],
        "pcd": [],
        "exp": [],
        "status": [],
        "type": [],
        "publication_type": [],
        "smin": [],
        "smax": [],
        "cur": [],
    }

    for rec in records:
        jobs_cols["title"].append(rec["title"])
        jobs_cols["src"].append(_idx(sources, rec.get("source", "gupy")))
        jobs_cols["cmp"].append(_idx(companies, rec.get("company", "Empresa Exemplo")))
        jobs_cols["area"].append(_idx(areas, rec.get("area", "Suporte, Atendimento e CS")))
        jobs_cols["sen"].append(_idx(seniorities, rec.get("seniority", "Pleno")))
        jobs_cols["wm"].append(_idx(work_models, rec.get("work_model", "remote")))
        jobs_cols["mk"].append(_idx(markets, rec.get("market", "BR")))
        jobs_cols["co"].append(_idx(countries, rec.get("country", "BR")))
        jobs_cols["city"].append(rec.get("city", "Brasil"))
        jobs_cols["pub"].append(rec.get("pub", "2026-12-05T12:00:00-03:00"))
        jobs_cols["seen"].append(rec.get("seen", "2026-12-06T12:00:00-03:00"))
        jobs_cols["url"].append(rec["url"])
        jobs_cols["sk"].append(rec.get("skills", ""))
        jobs_cols["ct"].append(rec.get("contract_types", "CLT"))
        jobs_cols["pcd"].append(1 if rec.get("pcd") else 0)
        jobs_cols["exp"].append(rec.get("exp", "2027-01-31"))
        jobs_cols["status"].append(rec.get("status", "public_search"))
        jobs_cols["type"].append(rec.get("vacancy_type", "vacancy_type_effective"))
        jobs_cols["publication_type"].append(rec.get("publication_type", ""))
        jobs_cols["smin"].append(rec.get("smin"))
        jobs_cols["smax"].append(rec.get("smax"))
        jobs_cols["cur"].append(_idx(currencies, rec.get("currency", "BRL")))

    return {
        "schema_version": 4,
        "count": len(records),
        "dict": {
            "source": sources,
            "company": companies,
            "area": areas,
            "seniority": seniorities,
            "work_model": work_models,
            "market": markets,
            "country": countries,
            "currency": currencies,
        },
        "jobs": jobs_cols,
    }


def _make_fetch_result(
    description: str = "",
    *,
    status: str = "enriched",
    method: str = "json-ld",
    http_status: int | None = 200,
    liveness_status: str = "alive",
    liveness_span: str = "",
    error: str = "",
    location: str | None = None,
    work_model: str | None = None,
) -> dict:
    payload = {
        "status": status,
        "method": method,
        "error": error,
        "description": description,
        "http_status": http_status,
        "liveness_status": liveness_status,
        "liveness_span": liveness_span,
        "is_active": True if liveness_status == "alive" else (False if "dead" in liveness_status else None),
        "liveness_reason": liveness_span,
    }
    if location is not None:
        payload["location"] = location
    if work_model is not None:
        payload["work_model"] = work_model
    return payload


@dataclass
class _FakeInteraction:
    output_text: str


class _FakeInteractionsAPI:
    def __init__(self, responses_by_title: dict[str, dict]):
        self.responses_by_title = responses_by_title
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        prompt = str(kwargs.get("input") or "")
        for marker, payload in self.responses_by_title.items():
            if marker in prompt:
                return _FakeInteraction(output_text=json.dumps(payload, ensure_ascii=False))
        default_payload = {
            "score": 84,
            "track_winner": "A",
            "track_scores": {"A": 84, "B": 78, "C": 75},
            "evidence_spans": ["Operacoes de Cartoes, SQL/Oracle, APIs REST e Splunk"],
            "gaps": [],
            "rationale_ptbr": "Aderencia forte em suporte N2 de cartoes, SQL/Oracle e APIs REST.",
        }
        return _FakeInteraction(output_text=json.dumps(default_payload, ensure_ascii=False))


class _FakeGeminiClient:
    def __init__(self, responses_by_title: dict[str, dict]):
        self.interactions = _FakeInteractionsAPI(responses_by_title)


class PipelineV3E2ETests(unittest.TestCase):
    def _audit_regression_fixture(self) -> tuple[dict, dict[str, dict]]:
        b64_token = base64.b64encode(json.dumps({"jobId": 9876543}).encode("utf-8")).decode("ascii")
        url_good_remote = "https://fintechpay.gupy.io/jobs/9876543"
        url_good_remote_utm = "https://fintechpay.gupy.io/jobs/9876543/?utm_source=linkedin"
        url_good_remote_b64 = f"https://fintechpay.gupy.io/job/{b64_token}?jobBoardSource=mcp_candidate"
        url_good_local = "https://localpb.gupy.io/jobs/5550001"
        url_old_10d = "https://fintechold.gupy.io/jobs/5550002"
        url_false_remote = "https://ntconsult.gupy.io/jobs/5550003"
        url_dead_404 = "https://morta404.gupy.io/jobs/5550004"
        url_soft_404 = "https://soft404.gupy.io/jobs/5550005"
        url_english_req = "https://inglesreq.gupy.io/jobs/5550006"
        url_dev_dotnet = "https://devcorp.gupy.io/jobs/5550007"
        url_dba_pure = "https://dbacorp.gupy.io/jobs/5550008"
        url_totvs_sap = "https://erpcorp.gupy.io/jobs/5550009"
        url_pcd_exclusive = "https://pcdcorp.gupy.io/jobs/5550010"
        url_empty_desc = "https://vazia.gupy.io/jobs/5550011"
        url_dock_n1 = "https://dock.gupy.io/jobs/5550012"
        url_dock_n2 = "https://dock.gupy.io/jobs/5550013"
        url_hybrid_sp = "https://saopaulo.gupy.io/jobs/5550014"

        records = [
            # 3 copias intra-lote da mesma vaga (direta + utm + base64 Gupy)
            {
                "title": "Analista de Suporte N2 - Operacoes de Cartoes",
                "company": "FintechPay",
                "url": url_good_remote,
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-05T10:00:00-03:00",
                "skills": "SQL · Oracle · APIs REST · Splunk · ITIL",
            },
            {
                "title": "Analista de Suporte N2 - Operacoes de Cartoes (Remoto)",
                "company": "FintechPay",
                "url": url_good_remote_utm,
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-05T10:00:00-03:00",
                "skills": "SQL · Oracle",
            },
            {
                "title": "Analista de Suporte N2 - Operacoes de Cartoes",
                "company": "FintechPay",
                "url": url_good_remote_b64,
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-05T10:00:00-03:00",
                "skills": "SQL",
            },
            # Vaga boa local na Grande Joao Pessoa (Cabedelo - PB)
            {
                "title": "Analista de Suporte N2 - Sustentacao de Aplicacoes",
                "company": "ParaibaTech",
                "url": url_good_local,
                "work_model": "hybrid",
                "city": "Cabedelo - PB",
                "pub": "2026-12-04T15:00:00-03:00",
                "skills": "SQL · Oracle · APIs REST · ITIL · Freshdesk",
            },
            # Vaga > 7d (10 dias atras: 2026-11-27)
            {
                "title": "Especialista em Sustentacao de Sistemas N2/N3",
                "company": "FintechOld",
                "url": url_old_10d,
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-11-27T10:00:00-03:00",
                "skills": "SQL · Oracle · Splunk · Datadog · RCA",
            },
            # Falso remoto NTConsult
            {
                "title": "Analista de Suporte N2 - Sustentacao",
                "company": "NTConsult",
                "url": url_false_remote,
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-06T09:00:00-03:00",
                "skills": "SQL · APIs REST · ITIL",
            },
            # HTTP 404
            {
                "title": "Analista de Suporte N2 - Cartoes",
                "company": "Morta404",
                "url": url_dead_404,
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-06T09:00:00-03:00",
                "skills": "SQL · Oracle · APIs REST",
            },
            # Soft-404 Gupy
            {
                "title": "Analista de Suporte N2 - Meios de Pagamento",
                "company": "Soft404",
                "url": url_soft_404,
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-06T09:00:00-03:00",
                "skills": "SQL · Oracle · Splunk",
            },
            # Ingles avancado/fluente obrigatorio
            {
                "title": "Analista de Suporte N2 - Application Support",
                "company": "GlobalPay",
                "url": url_english_req,
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-06T09:00:00-03:00",
                "skills": "SQL · APIs REST · Datadog",
            },
            # Dev .NET/C# producao
            {
                "title": "Analista de Sustentacao de Sistemas N2",
                "company": "DevCorp",
                "url": url_dev_dotnet,
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-06T09:00:00-03:00",
                "skills": "SQL · APIs REST · .NET · C#",
            },
            # DBA puro
            {
                "title": "Analista de Banco de Dados Oracle",
                "company": "DBACorp",
                "url": url_dba_pure,
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-06T09:00:00-03:00",
                "skills": "Oracle · SQL",
            },
            # TOTVS Protheus / SAP
            {
                "title": "Analista de Suporte ERP Protheus",
                "company": "ERPCorp",
                "url": url_totvs_sap,
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-06T09:00:00-03:00",
                "skills": "SQL · Protheus",
            },
            # PcD exclusivo
            {
                "title": "Analista de Suporte N2 (Exclusiva PcD)",
                "company": "PcDCorp",
                "url": url_pcd_exclusive,
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-06T09:00:00-03:00",
                "skills": "SQL · Oracle · ITIL",
                "pcd": True,
            },
            # Vaga sem descricao (nunca inflar para >= 70%)
            {
                "title": "Analista de Suporte a Aplicacoes N2",
                "company": "SemDescricao",
                "url": url_empty_desc,
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-06T09:00:00-03:00",
                "skills": "",
            },
            # N1 vs N2 da mesma empresa (nao devem colidir na deduplicacao)
            {
                "title": "Analista de Suporte N1",
                "company": "Dock",
                "url": url_dock_n1,
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-05T11:00:00-03:00",
                "skills": "SQL · Oracle · APIs REST · Jira · ITIL",
            },
            {
                "title": "Analista de Suporte N2",
                "company": "Dock",
                "url": url_dock_n2,
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-05T11:00:00-03:00",
                "skills": "SQL · Oracle · APIs REST · Splunk · ITIL",
            },
            # Hibrido fora da PB (descartado na classificacao de secao)
            {
                "title": "Analista de Suporte N2 - Cartoes",
                "company": "SaoPauloBank",
                "url": url_hybrid_sp,
                "work_model": "hybrid",
                "city": "Sao Paulo - SP",
                "pub": "2026-12-06T10:00:00-03:00",
                "skills": "SQL · Oracle · APIs REST",
            },
        ]

        fetch_map = {
            url_good_remote: _make_fetch_result(STRONG_REMOTE_DESC, method="json-ld"),
            url_good_remote_utm: _make_fetch_result(STRONG_REMOTE_DESC, method="json-ld"),
            url_good_remote_b64: _make_fetch_result(STRONG_REMOTE_DESC, method="json-ld"),
            url_good_local: _make_fetch_result(STRONG_LOCAL_JP_DESC, method="html-text"),
            url_old_10d: _make_fetch_result(GOOD_10D_DESC, method="json-ld"),
            url_false_remote: _make_fetch_result(
                "Sobre a vaga: esta e uma oportunidade hibrida em Sao Paulo (3x por semana no escritorio "
                "na regiao da Paulista) para Analista de Suporte N2 em sustentacao de sistemas criticos "
                "e meios de pagamento. Atuacao com consultas SQL em Oracle, investigacao de APIs REST, "
                "monitoramento de logs em Splunk e Datadog, gestao de incidentes e ITIL v3.",
                method="json-ld",
            ),
            url_dead_404: _make_fetch_result(
                "",
                status="closed_http_404",
                method="",
                http_status=404,
                liveness_status="dead_http_404",
                liveness_span="HTTP 404",
                error="HTTP 404: Not Found",
            ),
            url_soft_404: _make_fetch_result(
                "",
                status="closed_soft_404",
                method="",
                http_status=200,
                liveness_status="dead_soft_404",
                liveness_span="Esta vaga nao esta mais disponivel",
                error="soft-404: Esta vaga nao esta mais disponivel",
            ),
            url_english_req: _make_fetch_result(
                "Atuacao 100% remota em Application Support N2 com foco em sustentacao de sistemas "
                "financeiros, consultas SQL/Oracle, APIs REST, Webhooks, Datadog e gestao de incidentes. "
                "Requisitos obrigatorios: Ingles avancado para reunioes diarias e atendimento direto "
                "com clientes globais em tempo real.",
                method="json-ld",
            ),
            url_dev_dotnet: _make_fetch_result(
                "Atuacao 100% remota em sustentacao N2 de sistemas financeiros e integracoes de APIs. "
                "Requisitos obrigatorios: experiencia solida em desenvolvimento backend .NET/C# e "
                "correcao de bugs no codigo-fonte em producao, alem de criacao de novas funcionalidades "
                "e manutencao evolutiva de microsservicos em C#.",
                method="json-ld",
            ),
            url_dba_pure: _make_fetch_result(
                "Atuacao 100% remota como especialista em bancos de dados corporativos de alta "
                "disponibilidade. Principais atividades: administracao de banco de dados Oracle, "
                "rotinas de backup/restore com RMAN, Oracle RAC, Data Guard, gestao de tablespaces "
                "e performance tuning de instancia Oracle em ambiente critico.",
                method="json-ld",
            ),
            url_totvs_sap: _make_fetch_result(
                "Atuacao 100% remota no suporte e sustentacao de sistemas corporativos ERP. "
                "Principais responsabilidades: atendimento de chamados em TOTVS Protheus, ADVPL, "
                "Datasul e modulos SAP FI/CO para rotinas fiscais, SPED e fechamento contabil mensal.",
                method="json-ld",
            ),
            url_pcd_exclusive: _make_fetch_result(
                "Vaga exclusiva para pessoas com deficiencia (PcD) - obrigatorio laudo medico "
                "caracterizador. Atuacao 100% remota como Analista de Suporte N2 em sistemas "
                "financeiros com SQL, Oracle, APIs REST, Splunk, Datadog, RCA e processos ITIL.",
                method="json-ld",
            ),
            url_empty_desc: _make_fetch_result(
                "",
                status="not_available",
                method="",
                http_status=200,
                liveness_status="unknown",
                error="descricao util nao encontrada",
            ),
            url_dock_n1: _make_fetch_result(N1_DESC, method="json-ld"),
            url_dock_n2: _make_fetch_result(N2_DESC, method="json-ld"),
        }
        return _make_v4_snapshot(records), fetch_map

    def test_e2e_deterministic_full_regression_and_output_contracts(self):
        snapshot, fetch_map = self._audit_regression_fixture()

        def fake_fetch(url, timeout=10, max_bytes=2500000):
            return dict(fetch_map[url])

        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir) / "output"
            with mock.patch("enrichment.fetch_job_description", side_effect=fake_fetch):
                with mock.patch.dict(os.environ, {"GEMINI_API_KEY": ""}, clear=False):
                    payload = pipeline_v2.run_pipeline_v3(
                        snapshot=snapshot,
                        profile_path=EXAMPLE_PROFILE_PATH,
                        output_dir=out_dir,
                        now=REF_NOW,
                        max_age_days=7,
                        min_score=70,
                        max_jobs=100,
                        enable_semantic=False,
                    )

            # 1. Verifica contrato raiz retrocompativel + v3
            self.assertEqual(payload["schema_version"], "3.0")
            self.assertEqual(payload["window_days"], 7)
            self.assertEqual(payload["min_score"], 70)
            self.assertEqual(payload["count"], len(payload["jobs"]))
            self.assertIn("generated_at", payload)
            self.assertIn("sections", payload)
            self.assertEqual(
                payload["sections"]["remoto_br"] + payload["sections"]["grande_joao_pessoa"],
                payload["count"],
            )

            # 2. Verifica enrichment stats (inclui dead_404 e dead_soft_404)
            enr = payload["enrichment"]
            for key in ("attempted", "enriched", "failed", "dead_404", "dead_soft_404", "methods"):
                self.assertIn(key, enr)
            self.assertGreaterEqual(enr["dead_404"], 1)
            self.assertGreaterEqual(enr["dead_soft_404"], 1)
            self.assertGreaterEqual(enr["attempted"], enr["enriched"])

            # 3. Verifica hard_gate stats bloqueando TODAS as armadilhas da auditoria
            hg = payload["hard_gate"]
            for key in ("evaluated", "passed", "blocked", "by_rule"):
                self.assertIn(key, hg)
            self.assertEqual(hg["evaluated"], hg["passed"] + hg["blocked"])
            by_rule = hg["by_rule"]
            self.assertGreaterEqual(by_rule.get("hc_modalidade_inelegivel", 0), 1)
            self.assertGreaterEqual(by_rule.get("hc_vaga_inativa", 0), 2)  # 404 + soft-404
            self.assertGreaterEqual(by_rule.get("hc_idioma_obrigatorio", 0), 1)
            self.assertGreaterEqual(by_rule.get("hc_dev_producao", 0), 1)
            self.assertGreaterEqual(by_rule.get("hc_dba_puro", 0), 1)
            self.assertGreaterEqual(by_rule.get("hc_erp_fiscal_contabil", 0), 1)
            self.assertGreaterEqual(by_rule.get("hc_tipo_vaga_inelegivel", 0), 1)

            # 4. Verifica vagas aprovadas e rejeitadas no ranking final
            urls = [j["url"] for j in payload["jobs"]]
            self.assertIn("https://fintechpay.gupy.io/jobs/9876543", urls)
            self.assertIn("https://localpb.gupy.io/jobs/5550001", urls)
            self.assertIn("https://dock.gupy.io/jobs/5550013", urls)

            # Deduplicacao intra-lote: 3 copias da FintechPay viram 1 unico registro
            fintech_entries = [j for j in payload["jobs"] if j["company"] == "FintechPay"]
            self.assertEqual(len(fintech_entries), 1)

            # Armadilhas, >7d, 404, soft-404, hibrido SP e vazia NUNCA entram no ranking
            blocked_urls = {
                "https://fintechold.gupy.io/jobs/5550002",
                "https://ntconsult.gupy.io/jobs/5550003",
                "https://morta404.gupy.io/jobs/5550004",
                "https://soft404.gupy.io/jobs/5550005",
                "https://inglesreq.gupy.io/jobs/5550006",
                "https://devcorp.gupy.io/jobs/5550007",
                "https://dbacorp.gupy.io/jobs/5550008",
                "https://erpcorp.gupy.io/jobs/5550009",
                "https://pcdcorp.gupy.io/jobs/5550010",
                "https://vazia.gupy.io/jobs/5550011",
                "https://saopaulo.gupy.io/jobs/5550014",
            }
            self.assertTrue(blocked_urls.isdisjoint(set(urls)))

            # Secoes corretas
            by_url = {j["url"]: j for j in payload["jobs"]}
            self.assertEqual(by_url["https://fintechpay.gupy.io/jobs/9876543"]["section"], "remoto_br")
            self.assertEqual(by_url["https://localpb.gupy.io/jobs/5550001"]["section"], "grande_joao_pessoa")
            self.assertGreaterEqual(payload["sections"]["remoto_br"], 2)
            self.assertEqual(payload["sections"]["grande_joao_pessoa"], 1)

            # Contrato por vaga (docs/app.js + v3)
            required_job_fields = (
                "title", "company", "source", "work_model", "city", "score", "coverage",
                "observed_fit", "reasons", "published_at", "published_at_br", "url",
                "score_method", "enrichment_status", "enrichment_method", "section",
                "track_winner", "track_scores", "matched_evidence", "evidence_spans",
                "gaps", "cv_facts_verified", "liveness_status", "is_repost", "hard_gate",
            )
            for job in payload["jobs"]:
                for field in required_job_fields:
                    self.assertIn(field, job, f"Campo ausente em job: {field}")
                self.assertEqual(job["score_method"], "radar_v3_deterministic")
                self.assertIn(job["section"], {"remoto_br", "grande_joao_pessoa"})
                self.assertIn(job["track_winner"], {"A", "B", "C"})
                self.assertGreaterEqual(job["score"], 70)
                self.assertTrue(job["cv_facts_verified"])
                self.assertNotIn(job["liveness_status"], {"dead_http_404", "dead_soft_404"})
                self.assertTrue(job["hard_gate"]["passed"])

            # 5. Contrato dos 3 arquivos gerados
            json_path = out_dir / "vagas_ranqueadas.json"
            csv_path = out_dir / "vagas_ranqueadas.csv"
            md_path = out_dir / "resumo.md"
            self.assertTrue(json_path.is_file())
            self.assertTrue(csv_path.is_file())
            self.assertTrue(md_path.is_file())

            # JSON valido UTF-8 sem BOM
            json_bytes = json_path.read_bytes()
            self.assertFalse(json_bytes.startswith(b"\xef\xbb\xbf"))
            reloaded = json.loads(json_bytes.decode("utf-8"))
            self.assertEqual(reloaded["count"], payload["count"])

            # CSV UTF-8 com BOM
            csv_bytes = csv_path.read_bytes()
            self.assertTrue(csv_bytes.startswith(b"\xef\xbb\xbf"))
            rows = list(csv.DictReader(io.StringIO(csv_bytes.decode("utf-8-sig"))))
            self.assertEqual(len(rows), payload["count"])
            self.assertIn("section", rows[0])
            self.assertIn("track_winner", rows[0])
            self.assertIn("url", rows[0])

            # resumo.md: secoes separadas + URL completa por extenso
            md_text = md_path.read_text(encoding="utf-8")
            self.assertIn("100% Remoto Brasil", md_text)
            self.assertIn("Grande João Pessoa/PB", md_text)
            for job in payload["jobs"]:
                self.assertIn(job["url"], md_text)
            self.assertIn("Trilha", md_text)

    def test_window_14_days_accepts_older_job_and_empty_desc_never_inflates_and_n1_n2_no_collision(self):
        snapshot, fetch_map = self._audit_regression_fixture()

        def fake_fetch(url, timeout=10, max_bytes=2500000):
            return dict(fetch_map[url])

        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir) / "output"
            with mock.patch("enrichment.fetch_job_description", side_effect=fake_fetch):
                payload = pipeline_v2.run_pipeline_v3(
                    snapshot=snapshot,
                    profile_path=EXAMPLE_PROFILE_PATH,
                    output_dir=out_dir,
                    now=REF_NOW,
                    max_age_days=14,
                    min_score=0,
                    max_jobs=100,
                    enable_semantic=False,
                )

        by_url = {j["url"]: j for j in payload["jobs"]}
        # Vaga de 10 dias entra com max_age_days=14 e atinge >= 70
        self.assertIn("https://fintechold.gupy.io/jobs/5550002", by_url)
        self.assertGreaterEqual(by_url["https://fintechold.gupy.io/jobs/5550002"]["score"], 70)

        # Vaga sem descricao nunca infla para >= 70 (teto conservador <= 55)
        self.assertIn("https://vazia.gupy.io/jobs/5550011", by_url)
        self.assertLessEqual(by_url["https://vazia.gupy.io/jobs/5550011"]["score"], 55)

        # N1 e N2 da mesma empresa ("Dock") coexistem sem colisao na deduplicacao
        self.assertIn("https://dock.gupy.io/jobs/5550012", by_url)
        self.assertIn("https://dock.gupy.io/jobs/5550013", by_url)
        self.assertNotEqual(
            by_url["https://dock.gupy.io/jobs/5550012"]["title"],
            by_url["https://dock.gupy.io/jobs/5550013"]["title"],
        )

    def test_local_section_enrichment_quota_prevents_starvation_by_remote_jobs(self):
        records = []
        fetch_map = {}
        # 12 vagas remoto_br sem descricao inicial
        for i in range(1, 13):
            url = f"https://remoto{i}.gupy.io/jobs/{10000 + i}"
            records.append({
                "title": f"Analista de Suporte N2 - Cartoes {i}",
                "company": f"RemoteCo{i}",
                "url": url,
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-06T12:00:00-03:00",
                "skills": "SQL · Oracle · APIs REST",
            })
            fetch_map[url] = _make_fetch_result(STRONG_REMOTE_DESC, method="json-ld")

        # 2 vagas locais em Joao Pessoa / Cabedelo
        local_url_1 = "https://jp1.gupy.io/jobs/20001"
        local_url_2 = "https://jp2.gupy.io/jobs/20002"
        records.append({
            "title": "Analista de Suporte N2 - Sustentacao",
            "company": "JPTech1",
            "url": local_url_1,
            "work_model": "hybrid",
            "city": "Joao Pessoa - PB",
            "pub": "2026-12-06T10:00:00-03:00",
            "skills": "SQL · Oracle · APIs REST",
        })
        records.append({
            "title": "Analista de Suporte N2 - Aplicacoes",
            "company": "JPTech2",
            "url": local_url_2,
            "work_model": "onsite",
            "city": "Cabedelo - PB",
            "pub": "2026-12-06T10:00:00-03:00",
            "skills": "SQL · Oracle · APIs REST",
        })
        fetch_map[local_url_1] = _make_fetch_result(STRONG_LOCAL_JP_DESC, method="json-ld")
        fetch_map[local_url_2] = _make_fetch_result(STRONG_LOCAL_JP_DESC, method="json-ld")

        snapshot = _make_v4_snapshot(records)

        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir) / "output"
            with mock.patch(
                "enrichment.fetch_job_description",
                side_effect=lambda u, timeout=10, max_bytes=2500000: dict(fetch_map[u]),
            ):
                payload = pipeline_v2.run_pipeline_v3(
                    snapshot=snapshot,
                    profile_path=EXAMPLE_PROFILE_PATH,
                    output_dir=out_dir,
                    now=REF_NOW,
                    max_age_days=7,
                    min_score=70,
                    enrich_limit=6,
                    enrich_second_limit=6,
                    enable_semantic=False,
                )

        local_jobs = [j for j in payload["jobs"] if j["section"] == "grande_joao_pessoa"]
        self.assertGreaterEqual(len(local_jobs), 1, "Vagas de Grande Joao Pessoa foram esmagadas fora do ENRICH_LIMIT")
        self.assertTrue(all(j["enrichment_status"] == "enriched" for j in local_jobs))

    def test_radar_store_blacklist_and_persistence_block_seen_jobs_and_log_gate_rejections(self):
        snapshot, fetch_map = self._audit_regression_fixture()

        def fake_fetch(url, timeout=10, max_bytes=2500000):
            return dict(fetch_map[url])

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            db_path = tmp / "radar.sqlite3"
            blacklist_path = tmp / "master_blacklist_urls.json"
            seen_path = tmp / "all_seen_urls.json"
            blacklist_path.write_text(
                json.dumps(["https://fintechpay.gupy.io/jobs/9876543/?utm_source=old"]),
                encoding="utf-8",
            )
            seen_path.write_text(
                json.dumps(["https://dock.gupy.io/jobs/5550013"]),
                encoding="utf-8",
            )

            with mock.patch("enrichment.fetch_job_description", side_effect=fake_fetch):
                payload_1 = pipeline_v2.run_pipeline_v3(
                    snapshot=snapshot,
                    profile_path=EXAMPLE_PROFILE_PATH,
                    output_dir=tmp / "out1",
                    now=REF_NOW,
                    max_age_days=7,
                    min_score=70,
                    db_path=db_path,
                    bootstrap_blacklist=blacklist_path,
                    bootstrap_seen=seen_path,
                    persist_observations=True,
                    enable_semantic=False,
                )

            urls_1 = {j["url"] for j in payload_1["jobs"]}
            # Ambas as vagas da blacklist/seen foram barradas!
            self.assertNotIn("https://fintechpay.gupy.io/jobs/9876543", urls_1)
            self.assertNotIn("https://dock.gupy.io/jobs/5550013", urls_1)
            # A vaga local nova (nao blacklisted) passou
            self.assertIn("https://localpb.gupy.io/jobs/5550001", urls_1)

            # Rejeicoes do gate foram registradas no SQLite com span literal
            with dedup_store.RadarStore(db_path) as store:
                rejections = store.list_gate_rejections(rule_id="hc_modalidade_inelegivel")
                self.assertGreaterEqual(len(rejections), 1)
                self.assertIn("hibrida em Sao Paulo", rejections[0]["span"])

            # 2a execucao no mesmo banco: vaga local ja persistida tambem e barrada
            with mock.patch("enrichment.fetch_job_description", side_effect=fake_fetch):
                payload_2 = pipeline_v2.run_pipeline_v3(
                    snapshot=snapshot,
                    profile_path=EXAMPLE_PROFILE_PATH,
                    output_dir=tmp / "out2",
                    now=REF_NOW,
                    max_age_days=7,
                    min_score=70,
                    db_path=db_path,
                    persist_observations=True,
                    enable_semantic=False,
                )
            self.assertNotIn("https://localpb.gupy.io/jobs/5550001", {j["url"] for j in payload_2["jobs"]})

    def test_stage3_gemini_hybrid_mode_and_hallucination_guard(self):
        records = [
            {
                "title": "Analista de Suporte N2 - Operacoes de Cartoes",
                "company": "FintechHybrid",
                "url": "https://hybrid.gupy.io/jobs/70001",
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-06T12:00:00-03:00",
                "skills": "SQL · Oracle · APIs REST · Splunk · ITIL",
            },
            {
                "title": "Analista de Suporte N2 - Sustentacao de Aplicacoes",
                "company": "HallucinationCheckCo",
                "url": "https://halluc.gupy.io/jobs/70002",
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-06T11:00:00-03:00",
                "skills": "SQL · Oracle · APIs REST · Datadog · ITIL",
            },
        ]
        snapshot = _make_v4_snapshot(records)
        fetch_map = {
            "https://hybrid.gupy.io/jobs/70001": _make_fetch_result(STRONG_REMOTE_DESC),
            "https://halluc.gupy.io/jobs/70002": _make_fetch_result(N2_DESC),
        }

        fake_client = _FakeGeminiClient({
            "FintechHybrid": {
                "score": 88,
                "track_winner": "A",
                "track_scores": {"A": 88, "B": 81, "C": 77},
                "evidence_spans": [
                    "Experiencia comprovada em Operacoes de Cartoes, ISO 8583, SQL/Oracle e Splunk"
                ],
                "gaps": ["Vaga menciona Kafka (nao evidenciado no perfil)"],
                "rationale_ptbr": "Excelente alinhamento com a Trilha A em cartoes, APIs REST e SQL/Oracle.",
            },
            "HallucinationCheckCo": {
                "score": 95,
                "track_winner": "B",
                "track_scores": {"A": 85, "B": 95, "C": 80},
                "evidence_spans": [
                    "Candidato possui experiencia direta e dominio de Dynatrace e ServiceNow"
                ],
                "gaps": [],
                "rationale_ptbr": "Forte aderencia comprovada em Dynatrace e ServiceNow para sustentacao.",
            },
        })

        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir) / "output"
            with mock.patch(
                "enrichment.fetch_job_description",
                side_effect=lambda u, timeout=10, max_bytes=2500000: dict(fetch_map[u]),
            ):
                payload = pipeline_v2.run_pipeline_v3(
                    snapshot=snapshot,
                    profile_path=EXAMPLE_PROFILE_PATH,
                    output_dir=out_dir,
                    now=REF_NOW,
                    max_age_days=7,
                    min_score=70,
                    enable_semantic=True,
                    semantic_limit=10,
                    gemini_client=fake_client,
                )

        self.assertEqual(len(fake_client.interactions.calls), 2)
        by_company = {j["company"]: j for j in payload["jobs"]}

        # Vaga 1: modo hibrido verificado
        hybrid_job = by_company["FintechHybrid"]
        self.assertEqual(hybrid_job["score_method"], "radar_v3_hybrid")
        self.assertEqual(hybrid_job["score"], 88)
        self.assertEqual(hybrid_job["track_winner"], "A")
        self.assertTrue(hybrid_job["cv_facts_verified"])
        self.assertEqual(hybrid_job["gaps"], ["Vaga menciona Kafka (nao evidenciado no perfil)"])

        # Vaga 2: alucinacao bloqueada por verify_cv_facts e sanitizada para deterministico
        halluc_job = by_company["HallucinationCheckCo"]
        self.assertFalse(halluc_job["cv_facts_verified"])
        self.assertEqual(halluc_job["score_method"], "radar_v3_deterministic")
        self.assertTrue(halluc_job.get("hallucination_flags"))
        joined_affirmative = " ".join(halluc_job["evidence_spans"] + [halluc_job.get("rationale_ptbr", "")])
        self.assertNotIn("Dynatrace", joined_affirmative)
        self.assertNotIn("ServiceNow", joined_affirmative)

    def test_cli_main_parses_args_and_runs_deterministically_without_gemini_key(self):
        records = [
            {
                "title": "Analista de Suporte N2 - Operacoes de Cartoes",
                "company": "CliFintech",
                "url": "https://clifintech.gupy.io/jobs/80001",
                "work_model": "remote",
                "city": "Brasil",
                "pub": datetime.now(BR_TZ).strftime("%Y-%m-%d"),
                "skills": "SQL · Oracle · APIs REST · Splunk · ITIL",
            }
        ]
        snapshot = _make_v4_snapshot(records)

        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir) / "cli_out"
            with mock.patch("pipeline.load_json_url", return_value=snapshot):
                with mock.patch(
                    "enrichment.fetch_job_description",
                    return_value=_make_fetch_result(STRONG_REMOTE_DESC),
                ):
                    with mock.patch.dict(os.environ, {"GEMINI_API_KEY": ""}, clear=False):
                        exit_code = pipeline_v2.main([
                            "--profile", str(EXAMPLE_PROFILE_PATH),
                            "--output-dir", str(out_dir),
                            "--max-age-days", "7",
                            "--min-score", "70",
                            "--no-llm",
                        ])
            self.assertEqual(exit_code, 0)
            data = json.loads((out_dir / "vagas_ranqueadas.json").read_text(encoding="utf-8"))
            self.assertEqual(data["count"], 1)
            self.assertEqual(data["jobs"][0]["score_method"], "radar_v3_deterministic")
            self.assertEqual(data["jobs"][0]["section"], "remoto_br")

    def test_enable_semantic_true_without_gemini_key_degrades_safely(self):
        snapshot = _make_v4_snapshot([
            {
                "title": "Analista de Suporte N2 - Operacoes de Cartoes",
                "company": "SafeDegradeCo",
                "url": "https://safedegrade.gupy.io/jobs/90001",
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-06T12:00:00-03:00",
                "skills": "SQL · Oracle · APIs REST · Splunk · ITIL",
            }
        ])
        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir) / "out"
            with mock.patch(
                "enrichment.fetch_job_description",
                return_value=_make_fetch_result(STRONG_REMOTE_DESC),
            ):
                with mock.patch.dict(os.environ, {"GEMINI_API_KEY": ""}, clear=False):
                    payload = pipeline_v2.run_pipeline_v3(
                        snapshot=snapshot,
                        profile_path=EXAMPLE_PROFILE_PATH,
                        output_dir=out_dir,
                        now=REF_NOW,
                        enable_semantic=True,
                        min_score=70,
                    )
        self.assertEqual(payload["count"], 1)
        job = payload["jobs"][0]
        self.assertEqual(job["score_method"], "radar_v3_deterministic")
        self.assertEqual(job["semantic_fallback_reason"], "missing_gemini_api_key")
        self.assertTrue(job["cv_facts_verified"])

    def test_in_memory_radar_store_blocks_seen_job_and_zero_output_stays_valid(self):
        snapshot = _make_v4_snapshot([
            {
                "title": "Analista de Suporte N2 - Operacoes de Cartoes",
                "company": "AlreadySeenCo",
                "url": "https://seenmem.gupy.io/jobs/91001",
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-06T12:00:00-03:00",
                "skills": "SQL · Oracle · APIs REST",
            }
        ])
        with dedup_store.RadarStore(":memory:") as mem_store:
            mem_store.record_job_observation(
                {
                    "title": "Analista de Suporte N2 - Operacoes de Cartoes",
                    "company": "AlreadySeenCo",
                    "url": "https://seenmem.gupy.io/jobs/91001/?utm_source=email",
                }
            )
            with tempfile.TemporaryDirectory() as tmpdir:
                out_dir = Path(tmpdir) / "empty_out"
                payload = pipeline_v2.run_pipeline_v3(
                    snapshot=snapshot,
                    profile_path=EXAMPLE_PROFILE_PATH,
                    output_dir=out_dir,
                    now=REF_NOW,
                    store=mem_store,
                    enable_enrichment=False,
                    enable_semantic=False,
                )
                self.assertEqual(payload["count"], 0)
                self.assertEqual(payload["jobs"], [])
                self.assertEqual(payload["sections"], {"remoto_br": 0, "grande_joao_pessoa": 0})
                self.assertTrue((out_dir / "vagas_ranqueadas.json").is_file())
                self.assertTrue((out_dir / "vagas_ranqueadas.csv").is_file())
                self.assertTrue((out_dir / "resumo.md").is_file())
                self.assertTrue((out_dir / "vagas_ranqueadas.csv").read_bytes().startswith(b"\xef\xbb\xbf"))

    def test_workflow_vagas_yml_contract_assertions_pass_against_generated_output(self):
        workflow_path = ROOT / ".github" / "workflows" / "vagas.yml"
        wf_text = workflow_path.read_text(encoding="utf-8")

        # Confirma parametros chave do workflow v3 sem secrets hardcoded
        self.assertIn("MAX_AGE_DAYS", wf_text)
        self.assertIn("MIN_SCORE", wf_text)
        self.assertIn("ENABLE_SEMANTIC: \"false\"", wf_text)
        self.assertIn("python -m unittest discover -s tests -v", wf_text)

        # Extrai o bloco python - <<'PY' ... PY do workflow e executa de verdade
        start_marker = "python - <<'PY'\n"
        self.assertIn(start_marker, wf_text)
        after_start = wf_text.split(start_marker, 1)[1]
        raw_block = after_start.split("\n          PY", 1)[0]
        script_lines = [line[10:] if line.startswith("          ") else line for line in raw_block.splitlines()]
        script_code = "\n".join(script_lines) + "\n"

        snapshot, fetch_map = self._audit_regression_fixture()
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            out_dir = tmp_path / "output"
            with mock.patch(
                "enrichment.fetch_job_description",
                side_effect=lambda u, timeout=10, max_bytes=2500000: dict(fetch_map[u]),
            ):
                pipeline_v2.run_pipeline_v3(
                    snapshot=snapshot,
                    profile_path=EXAMPLE_PROFILE_PATH,
                    output_dir=out_dir,
                    now=REF_NOW,
                    max_age_days=7,
                    min_score=70,
                    enable_semantic=False,
                )

            old_cwd = os.getcwd()
            try:
                os.chdir(tmp_path)
                exec_globals: dict = {}
                exec(compile(script_code, str(workflow_path), "exec"), exec_globals)
            finally:
                os.chdir(old_cwd)

            # Contrato CI deve rejeitar explicitamente URLs nao-HTTP(S)
            self.assertIn('startswith(("http://", "https://"))', wf_text)
            json_path = out_dir / "vagas_ranqueadas.json"
            tampered = json.loads(json_path.read_text(encoding="utf-8"))
            tampered["jobs"][0]["url"] = "javascript:alert(1)"
            json_path.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")

            old_cwd = os.getcwd()
            try:
                os.chdir(tmp_path)
                with self.assertRaises(AssertionError):
                    exec(compile(script_code, str(workflow_path), "exec"), {})
            finally:
                os.chdir(old_cwd)

    def test_ingestion_rejects_unsafe_non_http_urls(self):
        records = [
            {
                "title": "Analista de Suporte N2 - Operacoes de Cartoes",
                "company": "SafeCo",
                "url": "https://safeco.gupy.io/jobs/77701",
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-06T12:00:00-03:00",
                "skills": "SQL · Oracle · APIs REST · Splunk · ITIL",
            },
            {
                "title": "Analista de Suporte N2 - Operacoes de Cartoes",
                "company": "XssJsCo",
                "url": "javascript:alert(document.cookie)",
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-06T12:00:00-03:00",
                "skills": "SQL · Oracle · APIs REST · Splunk · ITIL",
            },
            {
                "title": "Analista de Suporte N2 - Operacoes de Cartoes",
                "company": "XssDataCo",
                "url": "data:text/html,<script>alert(1)</script>",
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-06T12:00:00-03:00",
                "skills": "SQL · Oracle · APIs REST · Splunk · ITIL",
            },
            {
                "title": "Analista de Suporte N2 - Operacoes de Cartoes",
                "company": "FileSchemeCo",
                "url": "file:///etc/passwd",
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-06T12:00:00-03:00",
                "skills": "SQL · Oracle · APIs REST · Splunk · ITIL",
            },
            {
                "title": "Analista de Suporte N2 - Operacoes de Cartoes",
                "company": "EmptyHostCo",
                "url": "https:///jobs/no-host",
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-06T12:00:00-03:00",
                "skills": "SQL · Oracle · APIs REST · Splunk · ITIL",
            },
        ]
        snapshot = _make_v4_snapshot(records)

        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir) / "out"
            with mock.patch(
                "enrichment.fetch_job_description",
                return_value=_make_fetch_result(STRONG_REMOTE_DESC),
            ):
                payload = pipeline_v2.run_pipeline_v3(
                    snapshot=snapshot,
                    profile_path=EXAMPLE_PROFILE_PATH,
                    output_dir=out_dir,
                    now=REF_NOW,
                    max_age_days=7,
                    min_score=70,
                    enable_semantic=False,
                )

        urls = [j["url"] for j in payload["jobs"]]
        self.assertEqual(urls, ["https://safeco.gupy.io/jobs/77701"])

    def test_csv_formula_injection_is_neutralized_with_leading_apostrophe(self):
        # Valida helper _csv_safe diretamente para todos os prefixos perigosos
        self.assertEqual(pipeline_v2._csv_safe("=CMD|' /C calc'!A0"), "'=CMD|' /C calc'!A0")
        self.assertEqual(pipeline_v2._csv_safe("@SUM(1+1)*cmd"), "'@SUM(1+1)*cmd")
        self.assertEqual(pipeline_v2._csv_safe("+1+1"), "'+1+1")
        self.assertEqual(pipeline_v2._csv_safe("-2+3"), "'-2+3")
        self.assertEqual(pipeline_v2._csv_safe("\t=1+1"), "'\t=1+1")
        self.assertEqual(pipeline_v2._csv_safe("\r=1+1"), "'\r=1+1")
        self.assertEqual(pipeline_v2._csv_safe("Analista N2"), "Analista N2")
        self.assertEqual(pipeline_v2._csv_safe(85), 85)

        records = [
            {
                "title": "=CMD|' /C calc'!A0 Analista de Suporte N2 - Operacoes de Cartoes",
                "company": "@SUM(1+1)*cmd",
                "url": "https://formulaco.gupy.io/jobs/88801",
                "work_model": "remote",
                "city": "+Brasil",
                "pub": "2026-12-06T12:00:00-03:00",
                "skills": "SQL · Oracle · APIs REST · Splunk · ITIL",
            }
        ]
        snapshot = _make_v4_snapshot(records)

        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir) / "out"
            with mock.patch(
                "enrichment.fetch_job_description",
                return_value=_make_fetch_result(STRONG_REMOTE_DESC),
            ):
                payload = pipeline_v2.run_pipeline_v3(
                    snapshot=snapshot,
                    profile_path=EXAMPLE_PROFILE_PATH,
                    output_dir=out_dir,
                    now=REF_NOW,
                    max_age_days=7,
                    min_score=70,
                    enable_semantic=False,
                )

            self.assertEqual(payload["count"], 1)
            csv_text = (out_dir / "vagas_ranqueadas.csv").read_text(encoding="utf-8-sig")
            rows = list(csv.DictReader(io.StringIO(csv_text)))
            self.assertEqual(len(rows), 1)
            self.assertTrue(rows[0]["title"].startswith("'=CMD|"))
            self.assertTrue(rows[0]["company"].startswith("'@SUM("))
            self.assertTrue(rows[0]["city"].startswith("'+Brasil"))

    def test_output_dir_rejects_docs_and_git_protected_directories(self):
        forbidden_paths = [
            ROOT / "docs",
            ROOT / "docs" / "nested",
            ROOT / ".git",
            ROOT / ".git" / "hooks",
            ROOT / "output" / ".." / "docs",
            ROOT / "output" / ".." / ".git",
        ]
        for bad_path in forbidden_paths:
            with self.subTest(bad_path=str(bad_path)):
                with self.assertRaises(ValueError):
                    pipeline_v2._resolve_output_dir(bad_path)

        with mock.patch.dict(os.environ, {"OUTPUT_DIR": str(ROOT / "docs")}, clear=False):
            with self.assertRaises(ValueError):
                pipeline_v2._resolve_output_dir(None)

        with mock.patch.dict(os.environ, {"OUTPUT_DIR": str(ROOT / ".git")}, clear=False):
            with self.assertRaises(ValueError):
                pipeline_v2._resolve_output_dir(None)

        # Diretorio irmao seguro nao deve sofrer falso positivo
        with tempfile.TemporaryDirectory() as tmpdir:
            safe_dir = Path(tmpdir) / "docs-output"
            self.assertEqual(pipeline_v2._resolve_output_dir(safe_dir), safe_dir)

    def test_module_cleanup_and_prepare_jobs_backwards_compatibility(self):
        # Constantes globais mortas em import time removidas
        for dead_const in (
            "ENRICH_LIMIT",
            "ENRICH_SECOND_LIMIT",
            "ENRICH_WORKERS",
            "ENRICH_TIMEOUT",
            "MAX_HTML_BYTES",
        ):
            self.assertFalse(
                hasattr(pipeline_v2, dead_const),
                f"Constante global morta ainda presente em pipeline_v2: {dead_const}",
            )

        # _local_cities_from_profile duplicado removido
        self.assertFalse(hasattr(pipeline_v2, "_local_cities_from_profile"))

        # enrich_jobs recebe score_fn=scoring_v3.score_deterministic_v3 e profile diretamente (sem _bound_score_fn)
        snapshot = _make_v4_snapshot([
            {
                "title": "Analista de Suporte N2 - Operacoes de Cartoes",
                "company": "DirectProfileCo",
                "url": "https://directprofile.gupy.io/jobs/71001",
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-06T12:00:00-03:00",
                "skills": "SQL · Oracle · APIs REST · Splunk · ITIL",
            }
        ])
        profile_v3 = profile_loader.load_profile(explicit_path=EXAMPLE_PROFILE_PATH)
        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir) / "out"
            with mock.patch(
                "enrichment.enrich_jobs",
                wraps=enrichment.enrich_jobs,
            ) as spy_enrich, mock.patch(
                "enrichment.fetch_job_description",
                return_value=_make_fetch_result(STRONG_REMOTE_DESC),
            ):
                pipeline_v2.run_pipeline_v3(
                    snapshot=snapshot,
                    profile=profile_v3,
                    output_dir=out_dir,
                    now=REF_NOW,
                    min_score=70,
                    enable_semantic=False,
                )
            self.assertGreaterEqual(spy_enrich.call_count, 1)
            first_kwargs = spy_enrich.call_args_list[0].kwargs
            self.assertIs(first_kwargs.get("score_fn"), scoring_v3.score_deterministic_v3)
            self.assertIs(first_kwargs.get("profile"), profile_v3)

        # Wrapper leve prepare_jobs(profile) preservado para retrocompatibilidade
        self.assertTrue(callable(getattr(pipeline_v2, "prepare_jobs", None)))
        prepared_jobs, prepared_now = pipeline_v2.prepare_jobs(
            profile_v3,
            snapshot=snapshot,
            now=REF_NOW,
            max_age_days=7,
        )
        self.assertEqual(len(prepared_jobs), 1)
        self.assertEqual(prepared_jobs[0]["company"], "DirectProfileCo")
        self.assertEqual(prepared_now, REF_NOW)

    def test_repost_detection_e2e_two_runs_flags_repost_and_preserves_first_published_at(self):
        first_now = datetime(2026, 11, 10, 14, 0, 0, tzinfo=BR_TZ)
        second_now = datetime(2026, 12, 6, 14, 0, 0, tzinfo=BR_TZ)
        first_pub = "2026-11-10T10:00:00-03:00"
        second_pub = "2026-12-06T10:00:00-03:00"

        snap_run_1 = _make_v4_snapshot([
            {
                "title": "Analista de Suporte N2 - Operacoes de Cartoes",
                "company": "RepostFintech",
                "url": "https://repostfintech.gupy.io/jobs/1111111",
                "work_model": "remote",
                "city": "Brasil",
                "pub": first_pub,
                "seen": first_pub,
                "skills": "SQL · Oracle · APIs REST · Splunk · ITIL",
            }
        ])
        snap_run_2 = _make_v4_snapshot([
            {
                "title": "Analista de Suporte N2 - Operacoes de Cartoes (Remoto)",
                "company": "RepostFintech",
                "url": "https://repostfintech.gupy.io/jobs/2222222",
                "work_model": "remote",
                "city": "Brasil",
                "pub": second_pub,
                "seen": second_pub,
                "skills": "SQL · Oracle · APIs REST · Splunk · ITIL",
            }
        ])

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            db_path = tmp / "radar_repost.sqlite3"
            with mock.patch(
                "enrichment.fetch_job_description",
                return_value=_make_fetch_result(STRONG_REMOTE_DESC),
            ):
                payload_1 = pipeline_v2.run_pipeline_v3(
                    snapshot=snap_run_1,
                    profile_path=EXAMPLE_PROFILE_PATH,
                    output_dir=tmp / "run1",
                    now=first_now,
                    max_age_days=7,
                    min_score=70,
                    db_path=db_path,
                    persist_observations=True,
                    enable_semantic=False,
                )
                payload_2 = pipeline_v2.run_pipeline_v3(
                    snapshot=snap_run_2,
                    profile_path=EXAMPLE_PROFILE_PATH,
                    output_dir=tmp / "run2",
                    now=second_now,
                    max_age_days=7,
                    min_score=70,
                    db_path=db_path,
                    persist_observations=True,
                    enable_semantic=False,
                )

            self.assertEqual(payload_1["count"], 1)
            self.assertFalse(payload_1["jobs"][0]["is_repost"])
            self.assertEqual(payload_2["count"], 0)

            with dedup_store.RadarStore(db_path) as store:
                reposts = store.list_reposts(only_flagged=True)
                self.assertEqual(len(reposts), 1)
                self.assertTrue(reposts[0]["is_repost"])
                self.assertEqual(reposts[0]["company"], "RepostFintech")
                self.assertEqual(reposts[0]["first_published_at"], first_pub)
                self.assertEqual(reposts[0]["last_published_at"], second_pub)
                self.assertGreaterEqual(reposts[0]["distinct_url_count"], 2)

    def test_missing_published_date_is_rejected_by_window_allow_missing_false(self):
        records = [
            {
                "title": "Analista de Suporte N2 - Operacoes de Cartoes",
                "company": "NoDateCo",
                "url": "https://nodate.gupy.io/jobs/99001",
                "work_model": "remote",
                "city": "Brasil",
                "pub": "",
                "seen": "",
                "skills": "SQL · Oracle · APIs REST · Splunk · ITIL",
            },
            {
                "title": "Analista de Suporte N2 - Operacoes de Cartoes",
                "company": "InvalidDateCo",
                "url": "https://invaliddate.gupy.io/jobs/99002",
                "work_model": "remote",
                "city": "Brasil",
                "pub": "not-a-date",
                "seen": "",
                "skills": "SQL · Oracle · APIs REST · Splunk · ITIL",
            },
            {
                "title": "Analista de Suporte N2 - Operacoes de Cartoes",
                "company": "ValidDateCo",
                "url": "https://validdate.gupy.io/jobs/99003",
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-06T12:00:00-03:00",
                "seen": "2026-12-06T12:00:00-03:00",
                "skills": "SQL · Oracle · APIs REST · Splunk · ITIL",
            },
        ]
        snapshot = _make_v4_snapshot(records)

        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir) / "out"
            with mock.patch(
                "enrichment.fetch_job_description",
                return_value=_make_fetch_result(STRONG_REMOTE_DESC),
            ):
                payload = pipeline_v2.run_pipeline_v3(
                    snapshot=snapshot,
                    profile_path=EXAMPLE_PROFILE_PATH,
                    output_dir=out_dir,
                    now=REF_NOW,
                    max_age_days=7,
                    min_score=70,
                    enable_semantic=False,
                )

        urls = [j["url"] for j in payload["jobs"]]
        self.assertEqual(urls, ["https://validdate.gupy.io/jobs/99003"])

    def test_docs_surgical_security_patch_and_gitignore_defensive_entries(self):
        app_js = (ROOT / "docs" / "app.js").read_text(encoding="utf-8")
        self.assertIn("function safeHttpUrl(", app_js)
        self.assertIn("function cleanText(", app_js)
        self.assertNotIn("escapeText", app_js)
        self.assertIn("els.emptyState?.querySelector('h2')", app_js)
        self.assertIn("parsed.protocol === 'https:' || parsed.protocol === 'http:'", app_js)

        gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
        for entry in (
            "master_blacklist_urls.json",
            "all_seen_urls.json",
            "*credentials*.json",
            "cookies*.txt",
            "*.pem",
            "*.key",
        ):
            self.assertIn(entry, gitignore, f"Entrada defensiva ausente no .gitignore: {entry}")

    def test_unverified_api_fallback_excluded_from_outputs_and_recorded_as_semantic_api_fallback_in_store(self):
        records = [
            {
                "title": "Analista de Suporte N2 - Operacoes de Cartoes #1",
                "company": "OkHybridCo",
                "url": "https://okhybrid.gupy.io/jobs/71001",
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-06T12:00:00-03:00",
                "skills": "SQL · Oracle · APIs REST · Splunk · ITIL",
            },
            {
                "title": "Analista de Suporte N2 - Operacoes de Cartoes #2",
                "company": "InvalidJsonCo",
                "url": "https://invalidjson.gupy.io/jobs/71002",
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-06T11:30:00-03:00",
                "skills": "SQL · Oracle · APIs REST · Splunk · ITIL",
            },
            {
                "title": "Analista de Suporte N2 - Operacoes de Cartoes #3",
                "company": "ApiErrCo1",
                "url": "https://apierr1.gupy.io/jobs/71003",
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-06T11:00:00-03:00",
                "skills": "SQL · Oracle · APIs REST · Splunk · ITIL",
            },
            {
                "title": "Analista de Suporte N2 - Operacoes de Cartoes #4",
                "company": "ApiErrCo2",
                "url": "https://apierr2.gupy.io/jobs/71004",
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-06T10:30:00-03:00",
                "skills": "SQL · Oracle · APIs REST · Splunk · ITIL",
            },
            {
                "title": "Analista de Suporte N2 - Operacoes de Cartoes #5",
                "company": "CircuitSkipCo",
                "url": "https://circuitskip.gupy.io/jobs/71005",
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-06T10:00:00-03:00",
                "skills": "SQL · Oracle · APIs REST · Splunk · ITIL",
            },
        ]
        snapshot = _make_v4_snapshot(records)

        class _SequencedInteractionsAPI:
            def __init__(self):
                self.calls: list[dict] = []

            def create(self, **kwargs):
                self.calls.append(kwargs)
                prompt = str(kwargs.get("input") or "")
                if "OkHybridCo" in prompt:
                    return _FakeInteraction(
                        output_text=json.dumps(
                            {
                                "score": 88,
                                "track_winner": "A",
                                "track_scores": {"A": 88, "B": 81, "C": 77},
                                "evidence_spans": ["Operacoes de Cartoes, SQL/Oracle, APIs REST e Splunk"],
                                "gaps": [],
                                "rationale_ptbr": "Aderencia forte em suporte N2 de cartoes, SQL/Oracle e APIs REST.",
                            },
                            ensure_ascii=False,
                        )
                    )
                if "InvalidJsonCo" in prompt:
                    return _FakeInteraction(output_text="{json invalido")
                raise TimeoutError("Gemini API timeout simulado")

        class _SequencedClient:
            def __init__(self):
                self.interactions = _SequencedInteractionsAPI()

        fake_client = _SequencedClient()

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            out_dir = tmp / "out"
            db_path = tmp / "radar_fallback.sqlite3"
            with mock.patch(
                "enrichment.fetch_job_description",
                return_value=_make_fetch_result(STRONG_REMOTE_DESC),
            ):
                payload = pipeline_v2.run_pipeline_v3(
                    snapshot=snapshot,
                    profile_path=EXAMPLE_PROFILE_PATH,
                    output_dir=out_dir,
                    now=REF_NOW,
                    max_age_days=7,
                    min_score=70,
                    db_path=db_path,
                    persist_observations=True,
                    enable_semantic=True,
                    semantic_limit=10,
                    semantic_workers=1,
                    gemini_client=fake_client,
                )

            ranked = json.loads((out_dir / "vagas_ranqueadas.json").read_text(encoding="utf-8"))
            self.assertEqual(payload["count"], 1)
            self.assertEqual([j["company"] for j in ranked["jobs"]], ["OkHybridCo"])

            with dedup_store.RadarStore(db_path) as store:
                rows = {
                    row["company"]: dict(row)
                    for row in store.conn.execute("SELECT company, decision, score_method FROM job_history").fetchall()
                }
            self.assertEqual(rows["OkHybridCo"]["decision"], "recommended")
            self.assertEqual(rows["OkHybridCo"]["score_method"], "radar_v3_hybrid")
            for failed_co in ("InvalidJsonCo", "ApiErrCo1", "ApiErrCo2", "CircuitSkipCo"):
                self.assertEqual(rows[failed_co]["decision"], "semantic_api_fallback")
                self.assertEqual(rows[failed_co]["score_method"], "radar_v3_deterministic")

    def test_run_pipeline_v3_skips_gemini_for_jobs_below_semantic_det_floor(self):
        records = [
            {
                "title": "Analista de Suporte N2 - Operacoes de Cartoes",
                "company": "StrongRemoteCo",
                "url": "https://strongremote.gupy.io/jobs/72001",
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-06T12:00:00-03:00",
                "skills": "SQL · Oracle · APIs REST · Splunk · ITIL",
            },
            {
                "title": "Analista Administrativo",
                "company": "WeakGenericCo",
                "url": "https://weakgeneric.gupy.io/jobs/72002",
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-06T12:00:00-03:00",
                "skills": "",
            },
        ]
        snapshot = _make_v4_snapshot(records)
        weak_desc = (
            "Atuacao 100% remota em rotinas administrativas, organizacao de documentos, "
            "planilhas operacionais internas e relatorios gerenciais para diretoria."
        )
        profile = profile_loader.load_profile(explicit_path=EXAMPLE_PROFILE_PATH)
        det_weak = scoring_v3.evaluate_deterministic_v3(
            {
                "title": "Analista Administrativo",
                "company": "WeakGenericCo",
                "work_model": "remote",
                "city": "Brasil",
                "section": "remoto_br",
                "skills": [],
                "description": weak_desc,
            },
            profile,
        )
        self.assertLess(det_weak.score, 55)

        fake_client = _FakeGeminiClient({})
        fetch_map = {
            "https://strongremote.gupy.io/jobs/72001": _make_fetch_result(STRONG_REMOTE_DESC),
            "https://weakgeneric.gupy.io/jobs/72002": _make_fetch_result(weak_desc),
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir) / "out"
            with mock.patch(
                "enrichment.fetch_job_description",
                side_effect=lambda u, timeout=10, max_bytes=2500000: dict(fetch_map[u]),
            ):
                payload = pipeline_v2.run_pipeline_v3(
                    snapshot=snapshot,
                    profile=profile,
                    output_dir=out_dir,
                    now=REF_NOW,
                    max_age_days=7,
                    min_score=70,
                    enable_semantic=True,
                    semantic_limit=10,
                    gemini_client=fake_client,
                )

        self.assertEqual(len(fake_client.interactions.calls), 1)
        self.assertIn("StrongRemoteCo", str(fake_client.interactions.calls[0].get("input") or ""))
        self.assertNotIn("WeakGenericCo", str(fake_client.interactions.calls[0].get("input") or ""))
        self.assertEqual([j["company"] for j in payload["jobs"]], ["StrongRemoteCo"])

    def test_backfill_rehydrates_below_min_score_jobs_e2e_135_and_full_desc_with_gate_and_gemini(self):
        import sqlite3

        def _create_desc_db(db_path: Path, rows: list[dict]) -> None:
            db_path.unlink(missing_ok=True)
            conn = sqlite3.connect(str(db_path))
            conn.executescript(
                """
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
                    job_uid UNINDEXED, source, title, company, description, url UNINDEXED
                );
                """
            )
            for row in rows:
                conn.execute(
                    """
                    INSERT INTO job_descriptions (
                        job_uid, source, native_id, title, company, url,
                        description, description_sha256, content_kind, status,
                        http_status, error, attempts, first_seen_at, last_seen_at,
                        checked_at, fetched_at, next_attempt_at, parser_version
                    ) VALUES (?, 'gupy', ?, ?, ?, ?, ?, '', 'json-ld', 'fetched', 200, '', 1,
                              '2026-12-06T10:00:00Z', '2026-12-06T10:00:00Z',
                              '2026-12-06T10:00:00Z', '2026-12-06T10:00:00Z', '', '1')
                    """,
                    (
                        row["job_uid"],
                        row["native_id"],
                        row["title"],
                        row["company"],
                        row["url"],
                        row["description"],
                    ),
                )
            conn.commit()
            conn.close()

        desc_135 = (
            "100% remoto Brasil suporte N2 cartoes BaaS, SQL Oracle, APIs REST Webhooks, "
            "Splunk Datadog RCA ITIL Jira Zendesk e incidentes criticos."
        )
        desc_135 = desc_135[:135]
        self.assertEqual(len(desc_135), 135)

        gate_reject_desc = (
            "Atuacao presencial em Sao Paulo 5x por semana como desenvolvedor Java Spring Boot "
            "e Angular em projetos de software de producao com requisitos de graduacao obrigatoria."
        )

        # Rodada 1: 4 vagas chegam sem descrição e sem skills -> todas caem em below_min_score
        records_r1 = [
            {
                "title": "Analista de Suporte N2 - Cartoes",
                "company": "BackfillFullCo",
                "url": "https://backfillfull.gupy.io/jobs/81001",
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-05T12:00:00-03:00",
                "skills": "",
            },
            {
                "title": "Analista de Suporte N2 - Cartoes",
                "company": "Backfill135Co",
                "url": "https://backfill135.gupy.io/jobs/81002",
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-05T12:00:00-03:00",
                "skills": "",
            },
            {
                "title": "Analista de Suporte N2 - Cartoes",
                "company": "BackfillGateCo",
                "url": "https://backfillgate.gupy.io/jobs/81003",
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-05T12:00:00-03:00",
                "skills": "",
            },
            {
                "title": "Analista de Suporte N2 - Cartoes",
                "company": "BackfillNoDescCo",
                "url": "https://backfillnodesc.gupy.io/jobs/81004",
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-05T12:00:00-03:00",
                "skills": "",
            },
        ]
        snap_r1 = _make_v4_snapshot(records_r1)
        # Rodada 2: apenas BackfillFullCo e BackfillNoDescCo continuam no snapshot;
        # Backfill135Co e BackfillGateCo já saíram do snapshot e vêm via list_backfill_candidates.
        snap_r2 = _make_v4_snapshot([records_r1[0], records_r1[3]])

        profile = profile_loader.load_profile(explicit_path=EXAMPLE_PROFILE_PATH)
        fake_client = _FakeGeminiClient(
            {
                "BackfillFullCo": {
                    "score": 88,
                    "track_winner": "A",
                    "track_scores": {"A": 88, "B": 80, "C": 76},
                    "evidence_spans": ["Operacoes de Cartoes, SQL e Oracle, APIs REST e Splunk"],
                    "gaps": [],
                    "rationale_ptbr": "Aderencia excelente apos backfill completo.",
                },
                "Backfill135Co": {
                    "score": 82,
                    "track_winner": "A",
                    "track_scores": {"A": 82, "B": 76, "C": 72},
                    "evidence_spans": ["suporte N2 cartoes BaaS, SQL Oracle, APIs REST Webhooks"],
                    "gaps": [],
                    "rationale_ptbr": "Aderencia comprovada com descricao de 135 chars.",
                },
            }
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            radar_db = tmp / "radar.sqlite3"
            desc_db = tmp / "descriptions.sqlite3"
            # Rodada 1: descriptions.sqlite3 ainda vazio (sem descrições)
            _create_desc_db(desc_db, [])

            r1_now = datetime(2026, 12, 6, 8, 45, 0, tzinfo=BR_TZ)
            r2_now = datetime(2026, 12, 7, 8, 45, 0, tzinfo=BR_TZ)

            payload_r1 = pipeline_v2.run_pipeline_v3(
                snapshot=snap_r1,
                profile=profile,
                output_dir=tmp / "out_r1",
                now=r1_now,
                max_age_days=7,
                min_score=70,
                enable_enrichment=False,
                enable_semantic=False,
                db_path=radar_db,
                descriptions_db=desc_db,
                persist_observations=True,
            )
            self.assertEqual(payload_r1["count"], 0)

            with dedup_store.RadarStore(radar_db) as store:
                for co in ("BackfillFullCo", "Backfill135Co", "BackfillGateCo", "BackfillNoDescCo"):
                    row = store.conn.execute(
                        "SELECT decision, description FROM job_history WHERE company = ?",
                        (co,),
                    ).fetchone()
                    self.assertIsNotNone(row)
                    self.assertEqual(row["decision"], "below_min_score")
                    self.assertEqual(row["description"], "")

            # Entre R1 e R2: collector popula descriptions.sqlite3 para 3 vagas (1 sem descrição)
            _create_desc_db(
                desc_db,
                [
                    {
                        "job_uid": "gupy:81001",
                        "native_id": "81001",
                        "title": "Analista de Suporte N2 - Cartoes",
                        "company": "BackfillFullCo",
                        "url": "https://backfillfull.gupy.io/jobs/81001",
                        "description": STRONG_REMOTE_DESC,
                    },
                    {
                        "job_uid": "gupy:81002",
                        "native_id": "81002",
                        "title": "Analista de Suporte N2 - Cartoes",
                        "company": "Backfill135Co",
                        "url": "https://backfill135.gupy.io/jobs/81002",
                        "description": desc_135,
                    },
                    {
                        "job_uid": "gupy:81003",
                        "native_id": "81003",
                        "title": "Analista de Suporte N2 - Cartoes",
                        "company": "BackfillGateCo",
                        "url": "https://backfillgate.gupy.io/jobs/81003",
                        "description": gate_reject_desc,
                    },
                ],
            )

            def _fake_liveness_fetch(url, timeout=10, max_bytes=2500000):
                if "81001" in url:
                    return _make_fetch_result(STRONG_REMOTE_DESC, liveness_status="alive")
                if "81002" in url:
                    return _make_fetch_result(desc_135, liveness_status="alive")
                raise AssertionError(f"Nao deveria buscar URL fora do backfill aprovado: {url}")

            with mock.patch(
                "enrichment.fetch_job_description",
                side_effect=_fake_liveness_fetch,
            ):
                payload_r2 = pipeline_v2.run_pipeline_v3(
                    snapshot=snap_r2,
                    profile=profile,
                    output_dir=tmp / "out_r2",
                    now=r2_now,
                    max_age_days=7,
                    min_score=70,
                    enable_enrichment=True,
                    enable_semantic=True,
                    semantic_limit=10,
                    gemini_client=fake_client,
                    db_path=radar_db,
                    descriptions_db=desc_db,
                    persist_observations=True,
                )

            self.assertEqual(payload_r2["description_cache"]["backfilled_from_cache"], 3)
            self.assertEqual(
                {j["company"] for j in payload_r2["jobs"]},
                {"BackfillFullCo", "Backfill135Co"},
            )
            disk_json = json.loads((tmp / "out_r2" / "vagas_ranqueadas.json").read_text(encoding="utf-8"))
            self.assertEqual(
                {j["company"] for j in disk_json["jobs"]},
                {"BackfillFullCo", "Backfill135Co"},
            )
            self.assertTrue(all("_backfill_candidate" not in j for j in disk_json["jobs"]))

            with dedup_store.RadarStore(radar_db) as store:
                rows = {
                    row["company"]: dict(row)
                    for row in store.conn.execute("SELECT * FROM job_history").fetchall()
                }
                self.assertEqual(rows["BackfillFullCo"]["decision"], "recommended")
                self.assertEqual(rows["BackfillFullCo"]["score_method"], "radar_v3_hybrid")
                self.assertEqual(rows["BackfillFullCo"]["last_score"], 88)
                self.assertEqual(rows["BackfillFullCo"]["seen_count"], 1)
                self.assertEqual(rows["BackfillFullCo"]["repost_count"], 1)
                self.assertEqual(rows["BackfillFullCo"]["is_repost"], 0)

                self.assertEqual(rows["Backfill135Co"]["decision"], "recommended")
                self.assertEqual(rows["Backfill135Co"]["score_method"], "radar_v3_hybrid")
                self.assertEqual(rows["Backfill135Co"]["last_score"], 70)
                self.assertEqual(rows["Backfill135Co"]["seen_count"], 1)
                self.assertEqual(rows["Backfill135Co"]["repost_count"], 1)
                self.assertEqual(rows["Backfill135Co"]["is_repost"], 0)

                self.assertEqual(rows["BackfillGateCo"]["decision"], "gate_rejected")
                self.assertEqual(rows["BackfillGateCo"]["seen_count"], 1)
                self.assertEqual(rows["BackfillGateCo"]["repost_count"], 1)
                self.assertEqual(rows["BackfillGateCo"]["is_repost"], 0)

                # BackfillNoDescCo não tinha descrição no descriptions.sqlite3 -> não reprocessada
                self.assertEqual(rows["BackfillNoDescCo"]["decision"], "below_min_score")
                self.assertEqual(rows["BackfillNoDescCo"]["seen_count"], 1)
                self.assertEqual(rows["BackfillNoDescCo"]["description"], "")

    def test_reentry_e2e_gemini_fallback_idempotency_and_dead_404_non_loop(self):
        gemini_calls: list[str] = []
        fail_first_fallback = {"fail": True}

        class _FlakyInteractions:
            def create(self, **kwargs):
                prompt = str(kwargs.get("input") or "")
                gemini_calls.append(prompt)
                if "FallbackRetryCo" in prompt and fail_first_fallback["fail"]:
                    raise RuntimeError("503 temporary upstream error")
                payload = {
                    "score": 84,
                    "track_winner": "A",
                    "track_scores": {"A": 84, "B": 76, "C": 70},
                    "evidence_spans": ["Operacoes de Cartoes, SQL e Oracle, APIs REST e Splunk"],
                    "gaps": [],
                    "rationale_ptbr": "Aprovada apos retry do Gemini.",
                }
                return _FakeInteraction(output_text=json.dumps(payload, ensure_ascii=False))

        class _FlakyGeminiClient:
            def __init__(self):
                self.interactions = _FlakyInteractions()

        desc_ok = STRONG_REMOTE_DESC
        records_r1 = [
            {
                "title": "Analista de Suporte N2 - Cartoes",
                "company": "FallbackRetryCo",
                "url": "https://fallbackretry.gupy.io/jobs/92001",
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-05T12:00:00-03:00",
                "skills": "SQL Oracle REST APIs Splunk Datadog ITIL",
                "description": desc_ok,
            },
            {
                "title": "Analista de Suporte N2 - Cartoes",
                "company": "DeadOnLivenessCo",
                "url": "https://deadonliveness.gupy.io/jobs/92002",
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-05T12:00:00-03:00",
                "skills": "SQL Oracle REST APIs Splunk Datadog ITIL",
                "description": desc_ok,
            },
        ]
        snap_r1 = _make_v4_snapshot(records_r1)
        # Rodada 2: DeadOnLivenessCo continua no feed (mas nunca pode reentrar por ser dead_http_404),
        # enquanto FallbackRetryCo saiu do snapshot e vem via store_backfill por semantic_api_fallback.
        snap_r2 = _make_v4_snapshot([records_r1[1]])
        profile = profile_loader.load_profile(explicit_path=EXAMPLE_PROFILE_PATH)
        client = _FlakyGeminiClient()

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            radar_db = tmp / "radar.sqlite3"
            desc_db = tmp / "descriptions.sqlite3"
            conn = __import__("sqlite3").connect(str(desc_db))
            try:
                conn.executescript(
                    """
                    CREATE TABLE job_descriptions (
                        job_uid TEXT PRIMARY KEY, source TEXT NOT NULL, native_id TEXT NOT NULL DEFAULT '',
                        title TEXT NOT NULL DEFAULT '', company TEXT NOT NULL DEFAULT '',
                        url TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
                        description_sha256 TEXT NOT NULL DEFAULT '', content_kind TEXT NOT NULL DEFAULT '',
                        status TEXT NOT NULL DEFAULT 'fetched', http_status INTEGER DEFAULT 200,
                        error TEXT NOT NULL DEFAULT '', attempts INTEGER NOT NULL DEFAULT 1,
                        first_seen_at TEXT NOT NULL DEFAULT '', last_seen_at TEXT NOT NULL DEFAULT '',
                        checked_at TEXT NOT NULL DEFAULT '', fetched_at TEXT NOT NULL DEFAULT '',
                        next_attempt_at TEXT NOT NULL DEFAULT '', parser_version TEXT NOT NULL DEFAULT '1'
                    );
                    CREATE VIRTUAL TABLE job_descriptions_fts USING fts5(
                        job_uid UNINDEXED, source, title, company, description, url UNINDEXED
                    );
                    """
                )
                conn.execute(
                    "INSERT INTO job_descriptions (job_uid, source, native_id, title, company, url, description, status) "
                    "VALUES ('gupy:92001', 'gupy', '92001', 'Analista de Suporte N2 - Cartoes', 'FallbackRetryCo', 'https://fallbackretry.gupy.io/jobs/92001', ?, 'fetched')",
                    (desc_ok,),
                )
                conn.execute(
                    "INSERT INTO job_descriptions (job_uid, source, native_id, title, company, url, description, status) "
                    "VALUES ('gupy:92002', 'gupy', '92002', 'Analista de Suporte N2 - Cartoes', 'DeadOnLivenessCo', 'https://deadonliveness.gupy.io/jobs/92002', ?, 'fetched')",
                    (desc_ok,),
                )
                conn.commit()
            finally:
                conn.close()

            liveness_calls: list[str] = []

            def _liveness_r1(url, timeout=10, max_bytes=2500000):
                liveness_calls.append(url)
                if "92002" in url:
                    return {
                        "status": "closed_http_404",
                        "method": "",
                        "error": "HTTP 404",
                        "description": "",
                        "http_status": 404,
                        "liveness_status": "dead_http_404",
                        "liveness_span": "HTTP 404",
                        "is_active": False,
                        "liveness_reason": "http_404",
                        "location": "",
                    }
                return {
                    "status": "enriched",
                    "method": "json-ld",
                    "error": "",
                    "description": desc_ok,
                    "http_status": 200,
                    "liveness_status": "alive",
                    "liveness_span": "",
                    "is_active": True,
                    "liveness_reason": "",
                    "location": "",
                }

            # Rodada 1: Gemini falha em FallbackRetryCo (grava semantic_api_fallback);
            # DeadOnLivenessCo retorna 404 no liveness e grava dead_url/dead_http_404.
            with mock.patch("enrichment.fetch_job_description", side_effect=_liveness_r1):
                r1 = pipeline_v2.run_pipeline_v3(
                    snapshot=snap_r1,
                    profile=profile,
                    output_dir=tmp / "out1",
                    now=REF_NOW,
                    max_age_days=7,
                    min_score=70,
                    enable_enrichment=True,
                    enable_semantic=True,
                    semantic_limit=10,
                    gemini_client=client,
                    db_path=radar_db,
                    descriptions_db=desc_db,
                    persist_observations=True,
                )

            self.assertEqual(r1["jobs"], [])
            with dedup_store.RadarStore(radar_db) as store:
                by_co = {
                    row["company"]: dict(row)
                    for row in store.conn.execute("SELECT * FROM job_history").fetchall()
                }
                self.assertEqual(by_co["FallbackRetryCo"]["decision"], "semantic_api_fallback")
                self.assertIn(by_co["DeadOnLivenessCo"]["decision"], {"gate_rejected", "dead_url"})
                self.assertEqual(by_co["DeadOnLivenessCo"]["liveness_status"], "dead_http_404")

            # Rodada 2: Gemini volta a funcionar -> APENAS FallbackRetryCo reentra, DeadOnLivenessCo NAO faz loop
            fail_first_fallback["fail"] = False
            liveness_calls.clear()
            gemini_calls.clear()
            with mock.patch("enrichment.fetch_job_description", side_effect=_liveness_r1):
                r2 = pipeline_v2.run_pipeline_v3(
                    snapshot=snap_r2,
                    profile=profile,
                    output_dir=tmp / "out2",
                    now=REF_NOW + timedelta(hours=1),
                    max_age_days=7,
                    min_score=70,
                    enable_enrichment=True,
                    enable_semantic=True,
                    semantic_limit=10,
                    gemini_client=client,
                    db_path=radar_db,
                    descriptions_db=desc_db,
                    persist_observations=True,
                )

            self.assertEqual([j["company"] for j in r2["jobs"]], ["FallbackRetryCo"])
            self.assertEqual(len(gemini_calls), 1)
            self.assertFalse(any("92002" in u for u in liveness_calls))
            with dedup_store.RadarStore(radar_db) as store:
                by_co = {
                    row["company"]: dict(row)
                    for row in store.conn.execute("SELECT * FROM job_history").fetchall()
                }
                self.assertEqual(by_co["FallbackRetryCo"]["decision"], "recommended")
                self.assertEqual(by_co["FallbackRetryCo"]["seen_count"], 1)

            # Rodada 3: Idempotencia — rodar novamente com mesmo snapshot nao duplica recommended nem chama Gemini
            gemini_calls.clear()
            liveness_calls.clear()
            with mock.patch("enrichment.fetch_job_description", side_effect=_liveness_r1):
                r3 = pipeline_v2.run_pipeline_v3(
                    snapshot=snap_r1,
                    profile=profile,
                    output_dir=tmp / "out3",
                    now=REF_NOW + timedelta(hours=2),
                    max_age_days=7,
                    min_score=70,
                    enable_enrichment=True,
                    enable_semantic=True,
                    semantic_limit=10,
                    gemini_client=client,
                    db_path=radar_db,
                    descriptions_db=desc_db,
                    persist_observations=True,
                )

            self.assertEqual(r3["jobs"], [])
            self.assertEqual(gemini_calls, [])
            self.assertEqual(liveness_calls, [])

    def test_sonda_claude_13_fortes_mais_3_adjacentes_62_limite_12_e_reserva_55_69(self):
        import sqlite3

        def _setup_desc_db(db_path: Path, jobs_list: list[dict]) -> None:
            conn = sqlite3.connect(str(db_path))
            try:
                conn.executescript(
                    """
                    CREATE TABLE job_descriptions (
                        job_uid TEXT PRIMARY KEY, source TEXT NOT NULL, native_id TEXT NOT NULL DEFAULT '',
                        title TEXT NOT NULL DEFAULT '', company TEXT NOT NULL DEFAULT '',
                        url TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
                        description_sha256 TEXT NOT NULL DEFAULT '', content_kind TEXT NOT NULL DEFAULT '',
                        status TEXT NOT NULL DEFAULT 'fetched', http_status INTEGER DEFAULT 200,
                        error TEXT NOT NULL DEFAULT '', attempts INTEGER NOT NULL DEFAULT 1,
                        first_seen_at TEXT NOT NULL DEFAULT '', last_seen_at TEXT NOT NULL DEFAULT '',
                        checked_at TEXT NOT NULL DEFAULT '', fetched_at TEXT NOT NULL DEFAULT '',
                        next_attempt_at TEXT NOT NULL DEFAULT '', parser_version TEXT NOT NULL DEFAULT '1'
                    );
                    CREATE VIRTUAL TABLE job_descriptions_fts USING fts5(
                        job_uid UNINDEXED, source, title, company, description, url UNINDEXED
                    );
                    """
                )
                for idx, rec in enumerate(jobs_list, 1):
                    nid = rec["url"].rsplit("/", 1)[-1]
                    conn.execute(
                        "INSERT INTO job_descriptions (job_uid, source, native_id, title, company, url, description, status) "
                        "VALUES (?, 'gupy', ?, ?, ?, ?, ?, 'fetched')",
                        (f"gupy:{nid}", nid, rec["title"], rec["company"], rec["url"], STRONG_REMOTE_DESC),
                    )
                conn.commit()
            finally:
                conn.close()

        class _ProbeInteractions:
            def __init__(self):
                self.evaluated_companies: list[str] = []

            def create(self, **kwargs):
                prompt = str(kwargs.get("input") or "")
                for tag_idx in range(1, 30):
                    for prefix in ("Strong", "Adj"):
                        marker = f"{prefix}{tag_idx:02d}Co"
                        if marker in prompt:
                            self.evaluated_companies.append(marker)
                payload = {
                    "score": 76,
                    "track_winner": "A",
                    "track_scores": {"A": 76, "B": 72, "C": 68},
                    "evidence_spans": ["Operacoes de Cartoes, SQL e Oracle, APIs REST e Splunk"],
                    "gaps": [],
                    "rationale_ptbr": "Aprovada na sonda de fila do Gemini.",
                }
                return _FakeInteraction(output_text=json.dumps(payload, ensure_ascii=False))

        class _ProbeGeminiClient:
            def __init__(self):
                self.interactions = _ProbeInteractions()

        profile = profile_loader.load_profile(explicit_path=EXAMPLE_PROFILE_PATH)
        lv_ok = lambda u, timeout=10, max_bytes=2500000: _make_fetch_result(
            STRONG_REMOTE_DESC, liveness_status="alive"
        )

        # Cenario A: Sonda exata do Claude (13 fortes + 3 adjacentes nota 62, limite 12, reserva 0):
        # Na R1 as 12 fortes consomem os slots; as 3 adjacentes viram 'awaiting_ai'; na R2 todas as 3 sao avaliadas pelo Gemini.
        strong_13 = [
            {
                "title": "Analista de Suporte N2 - Cartoes",
                "company": f"Strong{i:02d}Co",
                "url": f"https://strong{i:02d}.gupy.io/jobs/{70000 + i}",
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-06T12:00:00-03:00",
                "skills": "SQL Oracle REST APIs Splunk Datadog ITIL",
            }
            for i in range(1, 14)
        ]
        adj_3 = [
            {
                "title": "Analista Funcional Pleno",
                "company": f"Adj{i:02d}Co",
                "url": f"https://adj{i:02d}.gupy.io/jobs/{71000 + i}",
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-06T12:00:00-03:00",
                "skills": "",
            }
            for i in range(1, 4)
        ]
        # Confirma que titulo adjacente sem match direto realmente pontua 62 no scoring_v3 vigente
        probe_adj = dict(adj_3[0], description=STRONG_REMOTE_DESC)
        det_adj, _ = scoring_v3.score_deterministic_v3(probe_adj, profile)
        self.assertEqual(det_adj, 62)

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            radar_db = tmp / "probe_a.sqlite3"
            desc_db = tmp / "desc_a.sqlite3"
            _setup_desc_db(desc_db, [*strong_13, *adj_3])
            client_a = _ProbeGeminiClient()

            with mock.patch("enrichment.fetch_job_description", side_effect=lv_ok):
                r1 = pipeline_v2.run_pipeline_v3(
                    snapshot=_make_v4_snapshot([*strong_13, *adj_3]),
                    profile=profile,
                    output_dir=tmp / "out_a1",
                    now=REF_NOW,
                    max_age_days=7,
                    min_score=70,
                    enable_enrichment=True,
                    enable_semantic=True,
                    semantic_limit=12,
                    semantic_reserved_mid_slots=0,
                    gemini_client=client_a,
                    db_path=radar_db,
                    descriptions_db=desc_db,
                    persist_observations=True,
                )

            self.assertEqual(len(client_a.interactions.evaluated_companies), 12)
            self.assertFalse(any(c.startswith("Adj") for c in client_a.interactions.evaluated_companies))
            with dedup_store.RadarStore(radar_db) as store:
                by_cmp = {
                    row["company"]: dict(row)
                    for row in store.conn.execute("SELECT * FROM job_history").fetchall()
                }
                for i in range(1, 4):
                    self.assertEqual(by_cmp[f"Adj{i:02d}Co"]["decision"], "awaiting_ai")

            client_a.interactions.evaluated_companies.clear()
            with mock.patch("enrichment.fetch_job_description", side_effect=lv_ok):
                r2 = pipeline_v2.run_pipeline_v3(
                    snapshot=_make_v4_snapshot([strong_13[0]]),
                    profile=profile,
                    output_dir=tmp / "out_a2",
                    now=REF_NOW + timedelta(hours=2),
                    max_age_days=7,
                    min_score=70,
                    enable_enrichment=True,
                    enable_semantic=True,
                    semantic_limit=12,
                    semantic_reserved_mid_slots=0,
                    gemini_client=client_a,
                    db_path=radar_db,
                    descriptions_db=desc_db,
                    persist_observations=True,
                )

            self.assertEqual(set(client_a.interactions.evaluated_companies), {"Adj01Co", "Adj02Co", "Adj03Co"})
            self.assertEqual({j["company"] for j in r2["jobs"]}, {"Adj01Co", "Adj02Co", "Adj03Co"})

        # Cenario B: Reserva ativa padrao (limit=12 -> 2 slots 55-69) com 13 fortes + 5 adjacentes (62):
        # R1 avalia 10 fortes + 2 adjacentes via reserva; os outros 3 adjacentes viram 'awaiting_ai' e entram na R2.
        adj_5 = [
            *adj_3,
            {
                "title": "Analista Funcional Pleno",
                "company": "Adj04Co",
                "url": "https://adj04.gupy.io/jobs/71004",
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-06T12:00:00-03:00",
                "skills": "",
            },
            {
                "title": "Analista Funcional Pleno",
                "company": "Adj05Co",
                "url": "https://adj05.gupy.io/jobs/71005",
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-06T12:00:00-03:00",
                "skills": "",
            },
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            radar_db = tmp / "probe_b.sqlite3"
            desc_db = tmp / "desc_b.sqlite3"
            _setup_desc_db(desc_db, [*strong_13, *adj_5])
            client_b = _ProbeGeminiClient()

            with mock.patch("enrichment.fetch_job_description", side_effect=lv_ok):
                r_b1 = pipeline_v2.run_pipeline_v3(
                    snapshot=_make_v4_snapshot([*strong_13, *adj_5]),
                    profile=profile,
                    output_dir=tmp / "out_b1",
                    now=REF_NOW,
                    max_age_days=7,
                    min_score=70,
                    enable_enrichment=True,
                    enable_semantic=True,
                    semantic_limit=12,
                    gemini_client=client_b,
                    db_path=radar_db,
                    descriptions_db=desc_db,
                    persist_observations=True,
                )

            r1_adj = [c for c in client_b.interactions.evaluated_companies if c.startswith("Adj")]
            self.assertEqual(len(client_b.interactions.evaluated_companies), 12)
            self.assertEqual(len(r1_adj), 2)
            with dedup_store.RadarStore(radar_db) as store:
                awaiting = {
                    row["company"]
                    for row in store.conn.execute(
                        "SELECT company FROM job_history WHERE decision = 'awaiting_ai'"
                    ).fetchall()
                }
            self.assertEqual(len(awaiting), 3)

            client_b.interactions.evaluated_companies.clear()
            with mock.patch("enrichment.fetch_job_description", side_effect=lv_ok):
                r_b2 = pipeline_v2.run_pipeline_v3(
                    snapshot=_make_v4_snapshot([strong_13[0]]),
                    profile=profile,
                    output_dir=tmp / "out_b2",
                    now=REF_NOW + timedelta(hours=2),
                    max_age_days=7,
                    min_score=70,
                    enable_enrichment=True,
                    enable_semantic=True,
                    semantic_limit=12,
                    gemini_client=client_b,
                    db_path=radar_db,
                    descriptions_db=desc_db,
                    persist_observations=True,
                )

            self.assertEqual(set(client_b.interactions.evaluated_companies), awaiting)
            self.assertEqual({j["company"] for j in r_b2["jobs"]}, awaiting)

    def _run_pending_ai_round(
        self, tmp: Path, name: str, jobs: list[dict], *, hours: int = 0, fetch=None, **kwargs
    ) -> dict:
        """Uma rodada do pipeline sem rede e sem chave de IA no ambiente."""
        fetch = fetch or (lambda url, timeout=10, max_bytes=2500000: _make_fetch_result(STRONG_REMOTE_DESC))
        with (
            mock.patch.dict("os.environ", {"GEMINI_API_KEY": ""}),
            mock.patch("enrichment.fetch_job_description", side_effect=fetch),
        ):
            return pipeline_v2.run_pipeline_v3(
                snapshot=_make_v4_snapshot(jobs),
                profile=profile_loader.load_profile(explicit_path=EXAMPLE_PROFILE_PATH),
                output_dir=tmp / f"out_{name}",
                now=REF_NOW + timedelta(hours=hours),
                max_age_days=7,
                min_score=70,
                enable_enrichment=True,
                db_path=tmp / "radar.sqlite3",
                persist_observations=True,
                **kwargs,
            )

    @staticmethod
    def _pending_adjacent_job(idx: int) -> dict:
        # Titulo adjacente com STRONG_REMOTE_DESC pontua 62 (faixa 55-69), ver sonda 13+3.
        return {
            "title": "Analista Funcional Pleno",
            "company": f"Pend{idx:02d}Co",
            "url": f"https://pend{idx:02d}.gupy.io/jobs/{72000 + idx}",
            "work_model": "remote",
            "city": "Brasil",
            "pub": "2026-12-06T12:00:00-03:00",
            "skills": "",
        }

    @staticmethod
    def _history_by_company(tmp: Path) -> dict[str, dict]:
        with dedup_store.RadarStore(tmp / "radar.sqlite3") as store:
            return {
                row["company"]: dict(row)
                for row in store.conn.execute("SELECT * FROM job_history").fetchall()
            }

    def test_awaiting_ai_survives_ai_outage_and_is_evaluated_when_client_returns(self):
        outages = {
            "ia_desligada": {"enable_semantic": False},
            "sem_chave": {"enable_semantic": True},
        }
        for label, outage in outages.items():
            with self.subTest(outage=label), tempfile.TemporaryDirectory() as tmpdir:
                tmp = Path(tmpdir)
                queued, arrived_in_outage = self._pending_adjacent_job(1), self._pending_adjacent_job(2)

                self._run_pending_ai_round(
                    tmp, "r1", [queued], enable_semantic=True, semantic_limit=0, gemini_client=_FakeGeminiClient({})
                )
                self.assertEqual(self._history_by_company(tmp)["Pend01Co"]["decision"], "awaiting_ai")

                outage_round = self._run_pending_ai_round(
                    tmp, "r2", [queued, arrived_in_outage], hours=1, semantic_limit=12, **outage
                )
                self.assertEqual(outage_round["jobs"], [])
                history = self._history_by_company(tmp)
                self.assertEqual(
                    {company: row["decision"] for company, row in history.items()},
                    {"Pend01Co": "awaiting_ai", "Pend02Co": "awaiting_ai"},
                )

                client = _FakeGeminiClient({})
                recovered = self._run_pending_ai_round(
                    tmp, "r3", [queued], hours=2, enable_semantic=True, semantic_limit=12, gemini_client=client
                )
                self.assertEqual(len(client.interactions.calls), 2)
                self.assertEqual({job["company"] for job in recovered["jobs"]}, {"Pend01Co", "Pend02Co"})

                # Avaliacao real encerra a pendencia: nada e reavaliado na rodada seguinte
                client.interactions.calls.clear()
                self._run_pending_ai_round(
                    tmp, "r4", [queued], hours=3, enable_semantic=True, semantic_limit=12, gemini_client=client
                )
                self.assertEqual(client.interactions.calls, [])

    def test_reentry_without_gemini_slot_does_not_consume_attempts(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            queued = self._pending_adjacent_job(1)
            rounds_without_slot = dedup_store.MAX_AWAITING_AI_ATTEMPTS + 2
            for idx in range(rounds_without_slot):
                self._run_pending_ai_round(
                    tmp, f"r{idx}", [queued], hours=idx, enable_semantic=True, semantic_limit=0,
                    gemini_client=_FakeGeminiClient({}),
                )
            row = self._history_by_company(tmp)["Pend01Co"]
            self.assertEqual((row["decision"], row["reentry_attempts"]), ("awaiting_ai", 0))

            client = _FakeGeminiClient({})
            final = self._run_pending_ai_round(
                tmp, "final", [queued], hours=rounds_without_slot, enable_semantic=True, semantic_limit=12,
                gemini_client=client,
            )
            self.assertEqual(len(client.interactions.calls), 1)
            self.assertEqual([job["company"] for job in final["jobs"]], ["Pend01Co"])
            row = self._history_by_company(tmp)["Pend01Co"]
            self.assertEqual((row["decision"], row["reentry_attempts"]), ("recommended", 1))

    def test_exhausted_awaiting_ai_with_borrowed_title_does_not_replace_eligible_job(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            eligible = {**self._pending_adjacent_job(1), "company": "MesmaCo", "url": "https://mesmaco.gupy.io/jobs/123"}
            exhausted = {**eligible, "title": "Analista de Processos Pleno", "url": "https://mesmaco.gupy.io/jobs/456"}
            with dedup_store.RadarStore(tmp / "radar.sqlite3") as store:
                for job in (eligible, exhausted):
                    saved = store.record_job_observation(
                        {**job, "description": STRONG_REMOTE_DESC, "published_date": job["pub"], "section": "remoto_br"},
                        decision="awaiting_ai",
                        score=62,
                        track_winner="A",
                        seen_at="2026-12-06T13:00:00-03:00",
                    )
                store.conn.execute(
                    "UPDATE job_history SET reentry_attempts = ? WHERE job_key = ?",
                    (dedup_store.MAX_AWAITING_AI_ATTEMPTS, saved["job_key"]),
                )
                store.conn.commit()

            client = _FakeGeminiClient({})
            result = self._run_pending_ai_round(
                tmp, "r1", [{**exhausted, "title": eligible["title"]}],
                enable_semantic=True, semantic_limit=12, gemini_client=client,
            )
            self.assertEqual(len(client.interactions.calls), 1)
            self.assertEqual([job["url"] for job in result["jobs"]], ["https://mesmaco.gupy.io/jobs/123"])

    def _seed_awaiting_ai(self, tmp: Path, jobs: list[dict]) -> None:
        with dedup_store.RadarStore(tmp / "radar.sqlite3") as store:
            for job in jobs:
                store.record_job_observation(
                    {**job, "description": STRONG_REMOTE_DESC, "published_date": job["pub"], "section": "remoto_br"},
                    decision="awaiting_ai",
                    score=62,
                    track_winner="A",
                    seen_at="2026-12-06T13:00:00-03:00",
                )

    def test_pending_ai_backlog_does_not_starve_enrichment_of_new_jobs(self):
        new_jobs = [
            {
                **self._pending_adjacent_job(idx),
                "title": "Analista de Suporte N2",
                "company": f"Nova{idx:02d}Co",
                "url": f"https://nova{idx:02d}.gupy.io/jobs/{73000 + idx}",
            }
            for idx in range(1, 6)
        ]
        new_urls = {job["url"] for job in new_jobs}
        # Pendencia com descricao salva so ocupa busca se ainda puder ir a IA nesta rodada
        for label, ai, max_pending_fetches in (
            ("ia_desligada", {"enable_semantic": False}, 0),
            ("ia_ligada", {"enable_semantic": True, "gemini_client": _FakeGeminiClient({})}, 2),
        ):
            with self.subTest(label), tempfile.TemporaryDirectory() as tmpdir:
                tmp = Path(tmpdir)
                self._seed_awaiting_ai(tmp, [self._pending_adjacent_job(idx) for idx in range(1, 13)])
                fetched: list[str] = []

                def _fetch(url, timeout=10, max_bytes=2500000):
                    fetched.append(url)
                    return _make_fetch_result(STRONG_REMOTE_DESC)

                self._run_pending_ai_round(
                    tmp, "r1", new_jobs, fetch=_fetch, semantic_limit=2,
                    enrich_limit=5 + max_pending_fetches, enrich_second_limit=0, **ai,
                )
                self.assertTrue(new_urls <= set(fetched), sorted(fetched))
                self.assertLessEqual(len(set(fetched) - new_urls), max_pending_fetches)

    def test_shared_title_never_hides_the_eligible_pending_job(self):
        eligible = {**self._pending_adjacent_job(1), "company": "MesmaCo", "url": "https://mesmaco.gupy.io/jobs/123"}
        expired = {
            **eligible,
            "title": "Analista de Processos Pleno",
            "url": "https://mesmaco.gupy.io/jobs/456",
            "pub": "2026-11-15T12:00:00-03:00",
        }
        cases = {
            # /456 passou de 14 dias e foi republicada com data nova e o titulo da /123
            "republicada_com_titulo_emprestado": (
                [eligible, expired], {**expired, "title": eligible["title"], "pub": eligible["pub"]}
            ),
            # /789 e inedita, usa o mesmo titulo e nao tem descricao utilizavel
            "url_nova_sem_descricao": ([eligible], {**eligible, "url": "https://mesmaco.gupy.io/jobs/789"}),
        }
        for label, (seeded, incoming) in cases.items():
            for order in (1, -1):
                with self.subTest(label, order=order), tempfile.TemporaryDirectory() as tmpdir:
                    tmp = Path(tmpdir)
                    self._seed_awaiting_ai(tmp, seeded[::order])
                    result = self._run_pending_ai_round(
                        tmp, "r1", [incoming],
                        enable_semantic=True, semantic_limit=12, gemini_client=_FakeGeminiClient({}),
                    )
                    self.assertIn(eligible["url"], [job["url"] for job in result["jobs"]])

    def test_snapshot_generated_at_freshness_retry_and_stale_warning(self):
        profile = profile_loader.load_profile(explicit_path=EXAMPLE_PROFILE_PATH)
        run_now = datetime(2026, 12, 7, 10, 0, 0, tzinfo=BR_TZ)
        rec = [
            {
                "title": "Analista de Suporte N2 - Cartoes",
                "company": "FreshnessCo",
                "url": "https://fresh.gupy.io/jobs/88001",
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-07T09:00:00-03:00",
                "skills": "SQL Oracle REST APIs Splunk Datadog ITIL",
            }
        ]
        stale_snap = dict(_make_v4_snapshot(rec), generated_at="2026-12-06T22:00:00-03:00")
        fresh_snap = dict(_make_v4_snapshot(rec), generated_at="2026-12-07T09:28:00-03:00")

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            sleeps: list[int] = []
            responses = iter([stale_snap, fresh_snap])

            with mock.patch("pipeline.load_json_url", side_effect=lambda url: next(responses)):
                payload_ok = pipeline_v2.run_pipeline_v3(
                    source_url="https://raw.githubusercontent.com/example/repo/main/vagas.json",
                    profile=profile,
                    output_dir=tmp / "out_ok",
                    now=run_now,
                    enable_enrichment=False,
                    enable_semantic=False,
                    freshness_retries=3,
                    freshness_retry_delay_seconds=5,
                    sleep_fn=lambda s: sleeps.append(s),
                )

            self.assertEqual(sleeps, [5])
            self.assertTrue(payload_ok["snapshot_freshness"]["fresh"])
            self.assertEqual(payload_ok["snapshot_freshness"]["attempts"], 2)
            resumo_ok = (tmp / "out_ok" / "resumo.md").read_text(encoding="utf-8")
            self.assertIn("Frescor do snapshot", resumo_ok)

            # Caso continue velho apos todas as tentativas -> registra alerta no JSON e resumo.md
            sleeps.clear()
            with mock.patch("pipeline.load_json_url", return_value=stale_snap):
                payload_stale = pipeline_v2.run_pipeline_v3(
                    source_url="https://raw.githubusercontent.com/example/repo/main/vagas.json",
                    profile=profile,
                    output_dir=tmp / "out_stale",
                    now=run_now,
                    enable_enrichment=False,
                    enable_semantic=False,
                    freshness_retries=2,
                    freshness_retry_delay_seconds=5,
                    sleep_fn=lambda s: sleeps.append(s),
                )

            self.assertEqual(sleeps, [5, 5])
            self.assertFalse(payload_stale["snapshot_freshness"]["fresh"])
            self.assertEqual(payload_stale["snapshot_freshness"]["attempts"], 3)
            self.assertIn("defasado", payload_stale["snapshot_freshness"]["warning"])
            resumo_stale = (tmp / "out_stale" / "resumo.md").read_text(encoding="utf-8")
            self.assertIn("ALERTA — Snapshot defasado", resumo_stale)

    def test_hybrid_solfacil_cielo_blocked_by_live_ats_before_gemini_while_jp_hybrid_and_remote_pass(self):
        profile = profile_loader.load_profile(explicit_path=EXAMPLE_PROFILE_PATH)
        sol_url = (
            "https://solfacil.inhire.app/vagas/f763bf41-9b28-408d-b20e-fe14d96bd95a/"
            "coordenador-a-de-gestao-de-identidade-e-suporte-tecnico"
        )
        cielo_url = (
            "https://cielo.inhire.app/tecnologia/vagas/2b0e5846-89c9-4d3d-b712-f4fca42d0c00/"
            "analista-de-tef-senior"
        )
        jp_url = "https://empresajp.gupy.io/jobs/78001"
        rem_url = "https://remoto.gupy.io/jobs/78002"

        sol_summary = (
            "A Solfácil busca Coordenador(a) de Gestão de Identidade e Suporte Técnico para "
            "liderar operação de Service Desk N2/N3, autorização, ITIL v3 e gestão de incidentes. "
        ) * 6  # >= 200 chars e alta cobertura, simulando resumo truncado do Remotar
        cielo_summary = (
            "A Cielo busca Analista de TEF Sênior para suporte técnico especializado N2/N3, "
            "mensageria ISO 8583, APIs REST, homologações e gestão de incidentes. "
        ) * 6

        records = [
            {
                "title": "Coordenador(a) de Gestão de Identidade e Suporte Técnico",
                "company": "Solfácil",
                "url": sol_url,
                "source": "remotar",
                "work_model": "remote",
                "city": "São Paulo",
                "pub": "2026-12-06T12:00:00-03:00",
                "desc": sol_summary,
                "skills": "Suporte Técnico N2/N3 · ITIL · Gestão de Incidentes · Liderança",
            },
            {
                "title": "Analista de TEF Sênior",
                "company": "Cielo",
                "url": cielo_url,
                "source": "remotar",
                "work_model": "remote",
                "city": "Barueri",
                "pub": "2026-12-06T12:00:00-03:00",
                "desc": cielo_summary,
                "skills": "TEF · ISO 8583 · APIs REST · Gestão de Incidentes",
            },
            {
                "title": "Analista de Suporte N2 - Cartoes",
                "company": "HybridJPCo",
                "url": jp_url,
                "source": "gupy_mcp",
                "work_model": "hybrid",
                "city": "João Pessoa",
                "pub": "2026-12-06T12:00:00-03:00",
                "desc": STRONG_REMOTE_DESC.replace("Atuacao 100% remota no Brasil.", "Atuação híbrida 2x/semana em João Pessoa - PB."),
                "skills": "SQL · Oracle · APIs REST · ITIL",
            },
            {
                "title": "Analista de Suporte N2 - Cartoes",
                "company": "LegitRemoteCo",
                "url": rem_url,
                "source": "gupy_mcp",
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-06T12:00:00-03:00",
                "desc": STRONG_REMOTE_DESC,
                "skills": "SQL · Oracle · APIs REST · ITIL",
            },
        ]
        fetch_map = {
            sol_url: {
                **_make_fetch_result(sol_summary, method="inhire-api", liveness_status="alive", location="São Paulo, SP, BR"),
                "work_model": "hybrid",
                "location_complement": "3x por semana ao lado do metrô Faria Lima",
            },
            cielo_url: {
                **_make_fetch_result(cielo_summary, method="inhire-api", liveness_status="alive", location="Barueri, SP, BR"),
                "work_model": "hybrid",
                "location_complement": "",
            },
            jp_url: _make_fetch_result(
                STRONG_REMOTE_DESC.replace("Atuacao 100% remota no Brasil.", "Atuação híbrida 2x/semana em João Pessoa - PB."),
                liveness_status="alive",
                location="João Pessoa, PB",
            ),
            rem_url: _make_fetch_result(STRONG_REMOTE_DESC, liveness_status="alive", location="Brasil"),
        }

        client = _FakeGeminiClient({})
        with (
            tempfile.TemporaryDirectory() as tmpdir,
            mock.patch("enrichment.fetch_job_description", side_effect=lambda u, *a, **kw: dict(fetch_map[u])),
        ):
            tmp = Path(tmpdir)
            payload = pipeline_v2.run_pipeline_v3(
                snapshot=_make_v4_snapshot(records),
                profile=profile,
                output_dir=tmp / "out",
                now=REF_NOW,
                max_age_days=7,
                min_score=70,
                enable_enrichment=True,
                enable_semantic=True,
                semantic_limit=12,
                gemini_client=client,
                db_path=tmp / "radar.sqlite3",
                persist_observations=True,
            )

            with dedup_store.RadarStore(tmp / "radar.sqlite3") as store:
                by_co = {
                    row["company"]: dict(row)
                    for row in store.conn.execute("SELECT company, decision FROM job_history").fetchall()
                }

        evaluated = {
            co
            for co in ("Solfácil", "Cielo", "HybridJPCo", "LegitRemoteCo")
            if any(co in str(call.get("input") or "") for call in client.interactions.calls)
        }
        self.assertNotIn("Solfácil", evaluated)
        self.assertNotIn("Cielo", evaluated)
        self.assertEqual(evaluated, {"HybridJPCo", "LegitRemoteCo"})
        self.assertEqual({j["company"] for j in payload["jobs"]}, {"HybridJPCo", "LegitRemoteCo"})
        self.assertEqual(by_co["Solfácil"]["decision"], "gate_rejected")
        self.assertEqual(by_co["Cielo"]["decision"], "gate_rejected")

        # Caminho B: resumo >=200 chars e alta cobertura (pula Stage 1.5), barrado na verificação ao vivo pré-Gemini
        future_url = "https://futurevagas.vagas.solides.com.br/vaga/821086"
        future_extra = {
            "title": "Coordenador(a) de Suporte N2/N3",
            "company": "FUTURE TECHNOLOGIES",
            "url": future_url,
            "source": "remotar",
            "work_model": "remote",
            "city": "Petrópolis",
            "published_date": "2026-12-06T12:00:00-03:00",
            "description": STRONG_REMOTE_DESC.replace("Atuacao 100% remota no Brasil como ", ""),
            "skills": ["SQL", "Oracle", "APIs REST", "ITIL"],
        }
        client_b = _FakeGeminiClient({})
        with (
            tempfile.TemporaryDirectory() as tmpdir,
            mock.patch(
                "enrichment.fetch_job_description",
                return_value=_make_fetch_result(
                    STRONG_REMOTE_DESC.replace("Atuacao 100% remota no Brasil como ", ""),
                    method="json-ld",
                    liveness_status="alive",
                    location="Petrópolis, RJ",
                    work_model="hybrid",
                ),
            ),
        ):
            tmp_b = Path(tmpdir)
            payload_b = pipeline_v2.run_pipeline_v3(
                snapshot=_make_v4_snapshot([]),
                extra_jobs=[future_extra],
                profile=profile,
                output_dir=tmp_b / "out",
                now=REF_NOW,
                max_age_days=7,
                min_score=70,
                enable_enrichment=True,
                enable_semantic=True,
                semantic_limit=12,
                gemini_client=client_b,
                db_path=tmp_b / "radar.sqlite3",
                persist_observations=True,
            )
        self.assertEqual(len(client_b.interactions.calls), 0)
        self.assertEqual(payload_b["jobs"], [])

        # Caminho C: 20 vagas >=75 + 1 hibrida na faixa 55-69 (reserved_mid_slots) deve ser verificada ao vivo antes do Gemini
        top_extras = [
            {
                "title": "Analista de Suporte N2 - Cartoes",
                "company": f"TopRemote{i:02d}Co",
                "url": f"https://topremote{i:02d}.gupy.io/jobs/{79000 + i}",
                "source": "gupy_mcp",
                "work_model": "remote",
                "city": "Brasil",
                "published_date": "2026-12-06T12:00:00-03:00",
                "description": STRONG_REMOTE_DESC,
                "skills": ["SQL", "Oracle", "APIs REST", "ITIL"],
            }
            for i in range(1, 21)
        ]
        mid_hybrid_url = "https://midhibrida.inhire.app/tecnologia/vagas/22222222-2222-2222-2222-222222222222/analista-funcional"
        mid_hybrid_extra = {
            "title": "Analista Funcional de Integracoes",
            "company": "MidHibridaCo",
            "url": mid_hybrid_url,
            "source": "remotar",
            "work_model": "remote",
            "city": "São Paulo",
            "published_date": "2026-12-06T12:00:00-03:00",
            "description": (
                "Atuacao em operacoes com SQL, Oracle, APIs REST, gestao de incidentes, ITIL e homologacao. "
            ) * 4,
            "skills": ["SQL", "Oracle", "APIs REST", "ITIL"],
        }
        client_c = _FakeGeminiClient({})
        with (
            tempfile.TemporaryDirectory() as tmpdir,
            mock.patch(
                "enrichment.fetch_job_description",
                side_effect=lambda u, *a, **kw: _make_fetch_result(
                    mid_hybrid_extra["description"] if u == mid_hybrid_url else STRONG_REMOTE_DESC,
                    method="inhire-api",
                    liveness_status="alive",
                    location="São Paulo, SP, BR" if u == mid_hybrid_url else "Brasil",
                    work_model="hybrid" if u == mid_hybrid_url else "remote",
                ),
            ),
        ):
            tmp_c = Path(tmpdir)
            payload_c = pipeline_v2.run_pipeline_v3(
                snapshot=_make_v4_snapshot([]),
                extra_jobs=[*top_extras, mid_hybrid_extra],
                profile=profile,
                output_dir=tmp_c / "out",
                now=REF_NOW,
                max_age_days=7,
                min_score=70,
                enable_enrichment=True,
                enable_semantic=True,
                semantic_limit=20,
                semantic_reserved_mid_slots=2,
                gemini_client=client_c,
                db_path=tmp_c / "radar.sqlite3",
                persist_observations=True,
            )
        self.assertFalse(
            any("MidHibridaCo" in str(c.get("input") or "") for c in client_c.interactions.calls),
            "Vaga hibrida na faixa 55-69 com reserved_mid_slots nao pode chegar ao Gemini sem verificacao ao vivo",
        )
        self.assertNotIn("MidHibridaCo", {j["company"] for j in payload_c["jobs"]})

    def test_live_check_covers_deliverables_beyond_20_up_to_100_and_exposes_unverified_visibly(self):
        profile = profile_loader.load_profile(explicit_path=EXAMPLE_PROFILE_PATH)
        long_remote_summary = STRONG_REMOTE_DESC
        if len(long_remote_summary) < 1850:
            long_remote_summary = long_remote_summary + (" Rotina N2/N3 documentada." * 80)

        top_24 = [
            {
                "title": "Analista de Suporte N2 - Cartoes",
                "company": f"Deliver{i:02d}Co",
                "url": f"https://deliver{i:02d}.gupy.io/jobs/{85000 + i}",
                "source": "gupy_mcp",
                "work_model": "remote",
                "city": "Brasil",
                "published_date": "2026-12-06T12:00:00-03:00",
                "description": long_remote_summary,
                "skills": ["SQL", "Oracle", "APIs REST", "Splunk", "ITIL"],
            }
            for i in range(1, 25)
        ]
        # 25a vaga >=70 fora de top max(semantic_limit=12, 20), pulando Stage 1.5 (enrich_limit=0 / snapshot rico),
        # que na pagina live do ATS revela modalidade hibrida em Barueri/SP.
        hidden_25_url = "https://hidden25.inhire.app/tecnologia/vagas/33333333-3333-3333-3333-333333333333/analista-suporte"
        hidden_25 = {
            "title": "Analista de Suporte N2 - Cartoes",
            "company": "Hidden25HybridCo",
            "url": hidden_25_url,
            "source": "remotar",
            "work_model": "remote",
            "city": "Brasil",
            "published_date": "2026-12-06T10:00:00-03:00",
            "description": long_remote_summary,
            "skills": ["SQL", "Oracle", "APIs REST", "Splunk", "ITIL"],
        }
        fetch_calls: list[str] = []

        def _fetch_top25(url, timeout=10, max_bytes=2500000):
            fetch_calls.append(url)
            if url == hidden_25_url:
                return {
                    **_make_fetch_result(
                        long_remote_summary,
                        method="inhire-api",
                        liveness_status="alive",
                        location="Barueri, SP, BR",
                    ),
                    "work_model": "hybrid",
                }
            return _make_fetch_result(long_remote_summary, liveness_status="alive", location="Brasil")

        with (
            tempfile.TemporaryDirectory() as tmpdir,
            mock.patch("enrichment.fetch_job_description", side_effect=_fetch_top25),
        ):
            tmp = Path(tmpdir)
            payload = pipeline_v2.run_pipeline_v3(
                snapshot=_make_v4_snapshot([]),
                extra_jobs=[*top_24, hidden_25],
                profile=profile,
                output_dir=tmp / "out",
                now=REF_NOW,
                max_age_days=7,
                min_score=70,
                max_jobs=100,
                enrich_limit=0,
                enable_enrichment=True,
                enable_semantic=True,
                semantic_limit=12,
                gemini_client=_FakeGeminiClient({}),
                db_path=tmp / "radar_25.sqlite3",
                persist_observations=True,
            )

        self.assertIn(hidden_25_url, fetch_calls)
        self.assertNotIn("Hidden25HybridCo", {j["company"] for j in payload["jobs"]})
        self.assertEqual(len(payload["jobs"]), 24)

        # Falha na checagem ao vivo (HTTP 403) nao entrega silenciosamente: expoe em unverified_live_jobs + resumo.md + DB
        ok_url = "https://liveok.gupy.io/jobs/86001"
        fail_url = "https://livefail.gupy.io/jobs/86002"
        live_extras = [
            {
                "title": "Analista de Suporte N2 - Cartoes",
                "company": "LiveOkCo",
                "url": ok_url,
                "source": "gupy_mcp",
                "work_model": "remote",
                "city": "Brasil",
                "published_date": "2026-12-06T12:00:00-03:00",
                "description": long_remote_summary,
                "skills": ["SQL", "Oracle", "APIs REST", "Splunk", "ITIL"],
            },
            {
                "title": "Analista de Suporte N2 - Cartoes",
                "company": "LiveFail403Co",
                "url": fail_url,
                "source": "remotar",
                "work_model": "remote",
                "city": "Brasil",
                "published_date": "2026-12-06T11:50:00-03:00",
                "description": long_remote_summary,
                "skills": ["SQL", "Oracle", "APIs REST", "Splunk", "ITIL"],
            },
        ]
        fail_mode = {"fail": True}

        def _fetch_fail_then_recover(url, timeout=10, max_bytes=2500000):
            if url == fail_url and fail_mode["fail"]:
                return _make_fetch_result(
                    "",
                    status="error",
                    method="http-html",
                    error="HTTPError: HTTP 403 Forbidden",
                    http_status=403,
                    liveness_status="unknown",
                    liveness_span="",
                )
            return _make_fetch_result(long_remote_summary, liveness_status="alive", location="Brasil")

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_f = Path(tmpdir)
            db_fail = tmp_f / "radar_fail.sqlite3"
            with mock.patch("enrichment.fetch_job_description", side_effect=_fetch_fail_then_recover):
                out_dir_1 = tmp_f / "out1"
                p1 = pipeline_v2.run_pipeline_v3(
                    snapshot=_make_v4_snapshot([]),
                    extra_jobs=live_extras,
                    profile=profile,
                    output_dir=out_dir_1,
                    now=REF_NOW,
                    max_age_days=7,
                    min_score=70,
                    enable_enrichment=True,
                    enable_semantic=False,
                    db_path=db_fail,
                    persist_observations=True,
                )

            self.assertEqual([j["company"] for j in p1["jobs"]], ["LiveOkCo"])
            unverified = p1.get("unverified_live_jobs") or []
            self.assertEqual([j["company"] for j in unverified], ["LiveFail403Co"])
            self.assertEqual(unverified[0]["http_status"], 403)
            resumo_txt = (out_dir_1 / "resumo.md").read_text(encoding="utf-8")
            self.assertIn("LiveFail403Co", resumo_txt)
            self.assertIn("indeterminada", resumo_txt.lower())
            with dedup_store.RadarStore(db_fail) as store:
                row = store.conn.execute(
                    "SELECT decision, liveness_status FROM job_history WHERE company = 'LiveFail403Co'"
                ).fetchone()
                self.assertEqual(dict(row)["decision"], "liveness_unverified")

            # Na rodada seguinte, com URL respondendo 200/alive, LiveFail403Co reentra e passa
            fail_mode["fail"] = False
            with mock.patch("enrichment.fetch_job_description", side_effect=_fetch_fail_then_recover):
                p2 = pipeline_v2.run_pipeline_v3(
                    snapshot=_make_v4_snapshot([]),
                    extra_jobs=live_extras,
                    profile=profile,
                    output_dir=tmp_f / "out2",
                    now=REF_NOW + timedelta(hours=2),
                    max_age_days=7,
                    min_score=70,
                    enable_enrichment=True,
                    enable_semantic=False,
                    db_path=db_fail,
                    persist_observations=True,
                )
            self.assertEqual([j["company"] for j in p2["jobs"]], ["LiveFail403Co"])

    def test_cached_job_timeout_is_retained_visibly_while_cached_alive_delivers_and_reentry_bounds(self):
        import sqlite3

        profile = profile_loader.load_profile(explicit_path=EXAMPLE_PROFILE_PATH)
        long_remote_summary = STRONG_REMOTE_DESC
        if len(long_remote_summary) < 1850:
            long_remote_summary = long_remote_summary + (" Rotina N2/N3 documentada." * 80)

        cached_timeout_url = "https://cachedtimeout.gupy.io/jobs/87001"
        cached_ok_url = "https://cachedok.gupy.io/jobs/87002"
        new_timeout_url = "https://newtimeout.gupy.io/jobs/87003"

        records = [
            {
                "title": "Analista de Suporte N2 - Cartoes",
                "company": "CachedTimeoutCo",
                "url": cached_timeout_url,
                "source": "gupy_mcp",
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-06T12:00:00-03:00",
                "skills": "SQL · Oracle · APIs REST · Splunk · ITIL",
            },
            {
                "title": "Analista de Suporte N2 - Cartoes",
                "company": "CachedAliveCo",
                "url": cached_ok_url,
                "source": "gupy_mcp",
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-06T11:55:00-03:00",
                "skills": "SQL · Oracle · APIs REST · Splunk · ITIL",
            },
            {
                "title": "Analista de Suporte N2 - Cartoes",
                "company": "NewTimeoutCo",
                "url": new_timeout_url,
                "source": "remotar",
                "work_model": "remote",
                "city": "Brasil",
                "pub": "2026-12-06T11:50:00-03:00",
                "skills": "SQL · Oracle · APIs REST · Splunk · ITIL",
            },
        ]
        new_timeout_extra = {
            "title": "Analista de Suporte N2 - Cartoes",
            "company": "NewTimeoutCo",
            "url": new_timeout_url,
            "source": "remotar",
            "work_model": "remote",
            "city": "Brasil",
            "published_date": "2026-12-06T11:50:00-03:00",
            "description": long_remote_summary,
            "skills": ["SQL", "Oracle", "APIs REST", "Splunk", "ITIL"],
        }

        mode = {"cached_timeout_fails": True}

        def _fetch(url, timeout=10, max_bytes=2500000):
            if url == cached_timeout_url and mode["cached_timeout_fails"]:
                raise TimeoutError("Read timed out")
            if url == new_timeout_url:
                raise TimeoutError("Read timed out")
            return _make_fetch_result(long_remote_summary, liveness_status="alive", location="Brasil")

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            desc_db = tmp / "desc.sqlite3"
            radar_db = tmp / "radar.sqlite3"
            conn = sqlite3.connect(str(desc_db))
            try:
                conn.executescript(
                    """
                    CREATE TABLE job_descriptions (
                        job_uid TEXT PRIMARY KEY, source TEXT NOT NULL, native_id TEXT NOT NULL DEFAULT '',
                        title TEXT NOT NULL DEFAULT '', company TEXT NOT NULL DEFAULT '',
                        url TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
                        description_sha256 TEXT NOT NULL DEFAULT '', content_kind TEXT NOT NULL DEFAULT '',
                        status TEXT NOT NULL DEFAULT 'fetched', http_status INTEGER DEFAULT 200,
                        error TEXT NOT NULL DEFAULT '', attempts INTEGER NOT NULL DEFAULT 1,
                        first_seen_at TEXT NOT NULL DEFAULT '', last_seen_at TEXT NOT NULL DEFAULT '',
                        checked_at TEXT NOT NULL DEFAULT '', fetched_at TEXT NOT NULL DEFAULT '',
                        next_attempt_at TEXT NOT NULL DEFAULT '', parser_version TEXT NOT NULL DEFAULT '1'
                    );
                    CREATE VIRTUAL TABLE job_descriptions_fts USING fts5(
                        job_uid UNINDEXED, source, title, company, description, url UNINDEXED
                    );
                    """
                )
                for uid, comp, u in (
                    ("gupy:87001", "CachedTimeoutCo", cached_timeout_url),
                    ("gupy:87002", "CachedAliveCo", cached_ok_url),
                ):
                    conn.execute(
                        "INSERT INTO job_descriptions (job_uid, source, native_id, title, company, url, description, status) "
                        "VALUES (?, 'gupy', ?, 'Analista de Suporte N2 - Cartoes', ?, ?, ?, 'fetched')",
                        (uid, uid.split(":")[1], comp, u, long_remote_summary),
                    )
                conn.commit()
            finally:
                conn.close()

            with mock.patch("enrichment.fetch_job_description", side_effect=_fetch):
                out1 = tmp / "out1"
                p1 = pipeline_v2.run_pipeline_v3(
                    snapshot=_make_v4_snapshot(records[:2]),
                    extra_jobs=[new_timeout_extra],
                    profile=profile,
                    output_dir=out1,
                    now=REF_NOW,
                    max_age_days=7,
                    min_score=70,
                    enable_enrichment=True,
                    enable_semantic=False,
                    db_path=radar_db,
                    descriptions_db=desc_db,
                    persist_observations=True,
                )

            self.assertEqual([j["company"] for j in p1["jobs"]], ["CachedAliveCo"])
            held_cos = {j["company"] for j in (p1.get("unverified_live_jobs") or [])}
            self.assertEqual(held_cos, {"CachedTimeoutCo", "NewTimeoutCo"})
            resumo_1 = (out1 / "resumo.md").read_text(encoding="utf-8")
            self.assertIn("CachedTimeoutCo", resumo_1)
            self.assertIn("NewTimeoutCo", resumo_1)
            with dedup_store.RadarStore(radar_db) as store:
                decs = {
                    row["company"]: dict(row)
                    for row in store.conn.execute("SELECT company, decision, reentry_attempts FROM job_history").fetchall()
                }
            self.assertEqual(decs["CachedAliveCo"]["decision"], "recommended")
            self.assertEqual(decs["CachedTimeoutCo"]["decision"], "liveness_unverified")
            self.assertEqual(decs["NewTimeoutCo"]["decision"], "liveness_unverified")

            # Reentradas com timeout repetido respeitam o teto MAX_AWAITING_AI_ATTEMPTS=3 e nunca entregam sem fetch vivo
            for h in (2, 4, 6, 8):
                with mock.patch("enrichment.fetch_job_description", side_effect=_fetch):
                    p_retry = pipeline_v2.run_pipeline_v3(
                        snapshot=_make_v4_snapshot(records[:2]),
                        extra_jobs=[new_timeout_extra],
                        profile=profile,
                        output_dir=tmp / f"out_{h}",
                        now=REF_NOW + timedelta(hours=h),
                        max_age_days=7,
                        min_score=70,
                        enable_enrichment=True,
                        enable_semantic=False,
                        db_path=radar_db,
                        descriptions_db=desc_db,
                        persist_observations=True,
                    )
                self.assertEqual(p_retry["jobs"], [])

            with dedup_store.RadarStore(radar_db) as store:
                row_ct = store.conn.execute(
                    "SELECT reentry_attempts, decision FROM job_history WHERE company = 'CachedTimeoutCo'"
                ).fetchone()
                self.assertEqual(row_ct["decision"], "liveness_unverified")
                self.assertEqual(row_ct["reentry_attempts"], dedup_store.MAX_AWAITING_AI_ATTEMPTS)

            # Cenario extra: reentrada antes do teto quando o ATS volta a responder 200/alive -> entrega normalmente
            mode["cached_timeout_fails"] = False
            with dedup_store.RadarStore(radar_db) as store:
                store.conn.execute(
                    "UPDATE job_history SET reentry_attempts = 1 WHERE company = 'CachedTimeoutCo'"
                )
                store.conn.commit()
            with mock.patch("enrichment.fetch_job_description", side_effect=_fetch):
                p_rec = pipeline_v2.run_pipeline_v3(
                    snapshot=_make_v4_snapshot(records[:2]),
                    extra_jobs=[],
                    profile=profile,
                    output_dir=tmp / "out_rec",
                    now=REF_NOW + timedelta(hours=10),
                    max_age_days=7,
                    min_score=70,
                    enable_enrichment=True,
                    enable_semantic=False,
                    db_path=radar_db,
                    descriptions_db=desc_db,
                    persist_observations=True,
                )
            self.assertEqual([j["company"] for j in p_rec["jobs"]], ["CachedTimeoutCo"])

    def test_cielo_and_shopee_inhire_blocked_even_below_70_reentry_revalidates_and_cached_never_gets_remote_badge(self):
        profile = profile_loader.load_profile(EXAMPLE_PROFILE_PATH)
        cielo_url = "https://cielo.inhire.app/tecnologia/vagas/431bdd69-1989-4dab-9c4e-ea5b681759ae/analista-de-sustentacao-de-sistemas-pleno-or-matera"
        shopee_url = "https://shopee.inhire.app/vagas/e6b2ece9-c2c5-4e78-8d7f-0e6145be8685/pessoa-pessoa-analista-jr-de-excelencia-operacional"
        remote_ok_url = "https://remoto.inhire.app/vagas/11111111-1111-4111-8111-111111111111/analista-suporte-n2"
        cached_only_url = "https://cacheco.gupy.io/jobs/8888888"
        jp_hybrid_url = "https://localjp.gupy.io/jobs/9999999"

        cielo_summary = (
            "Sustentacao e operacao de sistemas PIX na Cielo com plataforma Matera, SQL, "
            "APIs REST, gestao de incidentes e conciliacoes financeiras. "
            + ("Detalhamento tecnico de sustentacao e operacao PIX. " * 25)
        )
        shopee_summary = (
            "Gestao de backlog, SLA, indicadores TMA/TMR/NPS, RCA (analise de causa raiz), "
            "testes e homologacao e atendimento de tickets criticos. "
            + ("Fluxo de excelencia operacional e qualidade. " * 25)
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            radar_db = tmp / "radar.sqlite3"
            desc_db = tmp / "descriptions.sqlite3"

            # Semeia estado pre-correcao no banco: Cielo e Shopee salvas como below_min_score (60/62)
            # sob scoring_version anterior e com secao remoto_br / liveness unknown
            with dedup_store.RadarStore(radar_db) as store:
                for u, comp, title, city, sc, d in (
                    (cielo_url, "Cielo", "Analista de Sustentacao de Sistemas Pleno", "Barueri", 60, cielo_summary),
                    (shopee_url, "Shopee", "Analista Jr de Excelencia Operacional", "São Paulo", 62, shopee_summary),
                ):
                    store.record_job_observation(
                        {
                            "title": title,
                            "company": comp,
                            "url": u,
                            "section": "remoto_br",
                            "work_model": "remote",
                            "city": city,
                            "source": "remotar",
                            "description": d,
                            "published_at": REF_NOW.isoformat(),
                            "liveness_status": "unknown",
                        },
                        decision="below_min_score",
                        score=sc,
                        track_winner="A",
                        seen_at=REF_NOW.isoformat(),
                    )
                    store.conn.execute(
                        "UPDATE job_history SET scoring_version = '2026-12-23-r1' WHERE company = ?",
                        (comp,),
                    )
                store.conn.commit()

            records = [
                {
                    "title": "Analista de Sustentacao de Sistemas Pleno",
                    "company": "Cielo",
                    "url": cielo_url,
                    "source": "remotar",
                    "work_model": "remote",
                    "city": "Barueri",
                    "pub": REF_NOW.isoformat(),
                    "skills": "SQL · APIs REST · Incidentes",
                },
                {
                    "title": "Analista Jr de Excelencia Operacional",
                    "company": "Shopee",
                    "url": shopee_url,
                    "source": "remotar",
                    "work_model": "remote",
                    "city": "São Paulo",
                    "pub": REF_NOW.isoformat(),
                    "skills": "RCA · SLA · Backlog",
                },
                {
                    "title": "Analista de Suporte N2 Pagamentos",
                    "company": "RemoteLegitCo",
                    "url": remote_ok_url,
                    "source": "inhire",
                    "work_model": "remote",
                    "city": "BR",
                    "pub": REF_NOW.isoformat(),
                    "skills": "SQL · Oracle · APIs REST",
                },
                {
                    "title": "Analista de Suporte N2 CacheCo",
                    "company": "CacheTimeoutCo2",
                    "url": cached_only_url,
                    "source": "gupy",
                    "work_model": "remote",
                    "city": "Brasil",
                    "pub": REF_NOW.isoformat(),
                    "skills": "SQL · Oracle · APIs REST",
                },
                {
                    "title": "Analista de Suporte N2 Presencial",
                    "company": "HybridJPCo",
                    "url": jp_hybrid_url,
                    "source": "gupy",
                    "work_model": "hybrid",
                    "city": "Cabedelo",
                    "pub": REF_NOW.isoformat(),
                    "skills": "SQL · Oracle · APIs REST",
                },
            ]

            import sqlite3 as _sq
            desc_conn = _sq.connect(desc_db)
            try:
                desc_conn.executescript(
                    """
                    CREATE TABLE job_descriptions (
                        job_uid TEXT PRIMARY KEY, source TEXT NOT NULL, native_id TEXT NOT NULL,
                        title TEXT NOT NULL DEFAULT '', company TEXT NOT NULL DEFAULT '',
                        url TEXT NOT NULL DEFAULT '', description TEXT NOT NULL DEFAULT '',
                        description_len INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'fetched',
                        http_status INTEGER DEFAULT NULL, method TEXT NOT NULL DEFAULT '',
                        error TEXT NOT NULL DEFAULT '', attempts INTEGER NOT NULL DEFAULT 1,
                        first_seen_at TEXT NOT NULL DEFAULT '', last_seen_at TEXT NOT NULL DEFAULT '',
                        checked_at TEXT NOT NULL DEFAULT '', fetched_at TEXT NOT NULL DEFAULT '',
                        next_attempt_at TEXT NOT NULL DEFAULT '', parser_version TEXT NOT NULL DEFAULT '1'
                    );
                    CREATE VIRTUAL TABLE job_descriptions_fts USING fts5(
                        job_uid UNINDEXED, source, title, company, description, url UNINDEXED
                    );
                    """
                )
                desc_conn.execute(
                    "INSERT INTO job_descriptions (job_uid, source, native_id, title, company, url, description, status) "
                    "VALUES ('gupy:8888888', 'gupy', '8888888', 'Analista de Suporte N2 CacheCo', 'CacheTimeoutCo2', ?, ?, 'fetched')",
                    (cached_only_url, STRONG_REMOTE_DESC),
                )
                desc_conn.commit()
            finally:
                desc_conn.close()

            def _fetch(url, timeout=10, max_bytes=2500000):
                if "431bdd69" in url:
                    return _make_fetch_result(
                        description=cielo_summary + " Modelo Hibrido em Barueri. Available to work on the hybrid model at Barueri?",
                        status="enriched",
                        method="inhire-api",
                        http_status=200,
                        liveness_status="alive",
                        location="Barueri, SP, BR",
                        work_model="hybrid",
                    )
                if "e6b2ece9" in url:
                    return _make_fetch_result(
                        description="Adotamos um modelo de trabalho hibrido em Sao Paulo. " + shopee_summary,
                        status="enriched",
                        method="inhire-api",
                        http_status=200,
                        liveness_status="alive",
                        location="São Paulo, SP, BR",
                        work_model="hybrid",
                    )
                if "11111111" in url:
                    return _make_fetch_result(
                        description=STRONG_REMOTE_DESC,
                        status="enriched",
                        method="inhire-api",
                        http_status=200,
                        liveness_status="alive",
                        location="BR",
                        work_model="remote",
                    )
                if "9999999" in url:
                    return _make_fetch_result(
                        description=STRONG_LOCAL_JP_DESC,
                        status="enriched",
                        method="gupy-api",
                        http_status=200,
                        liveness_status="alive",
                        location="Cabedelo, PB",
                        work_model="hybrid",
                    )
                return _make_fetch_result(
                    description="",
                    status="error",
                    method="http",
                    http_status=504,
                    liveness_status="unknown",
                    error="Timeout",
                )

            # Gemini tenta promover tudo se chegar nele (para provar que Gemini nao ressuscita barradas)
            def _fake_eval(finalists, profile_arg, **kwargs):
                for j in finalists:
                    j["score"] = 85
                    j["score_method"] = "radar_v3_hybrid"
                    j["semantic_evaluated"] = True
                return finalists

            with (
                mock.patch("enrichment.fetch_job_description", side_effect=_fetch),
                mock.patch("semantic_evaluator.evaluate_finalists_gemini", side_effect=_fake_eval),
            ):
                out_dir = tmp / "out"
                payload = pipeline_v2.run_pipeline_v3(
                    snapshot=_make_v4_snapshot(records),
                    extra_jobs=[],
                    profile=profile,
                    output_dir=out_dir,
                    now=REF_NOW + timedelta(hours=4),
                    max_age_days=7,
                    min_score=70,
                    enable_enrichment=True,
                    enable_semantic=True,
                    semantic_limit=10,
                    db_path=radar_db,
                    descriptions_db=desc_db,
                    persist_observations=True,
                )

            delivered_companies = [j["company"] for j in payload["jobs"]]
            self.assertIn("RemoteLegitCo", delivered_companies)
            self.assertIn("HybridJPCo", delivered_companies)
            self.assertNotIn("Cielo", delivered_companies)
            self.assertNotIn("Shopee", delivered_companies)
            self.assertNotIn("CacheTimeoutCo2", delivered_companies)

            unverified = payload.get("unverified_live_jobs") or []
            cache_items = [j for j in unverified if j["company"] == "CacheTimeoutCo2"]
            self.assertEqual(len(cache_items), 1)
            # cached sem fetch ao vivo NUNCA ganha selo remoto
            self.assertNotEqual(cache_items[0].get("section"), "remoto_br")
            self.assertFalse(cache_items[0].get("modality_verified", True))

            with dedup_store.RadarStore(radar_db) as store:
                for comp in ("Cielo", "Shopee"):
                    row = store.conn.execute(
                        "SELECT decision, work_model FROM job_history WHERE company = ?",
                        (comp,),
                    ).fetchone()
                    self.assertIsNotNone(row)
                    self.assertEqual(row["decision"], "gate_rejected")

    def test_jobspy_indeed_401_complete_desc_goes_to_gemini_without_loop_and_negatives_stay_held(self):
        profile = profile_loader.load_profile(EXAMPLE_PROFILE_PATH)
        complete_desc = (
            "Atuacao 100% remota no Brasil em Suporte Tecnico N2/N3, sustentacao de sistemas "
            "criticos, operacoes de cartoes e pagamentos, APIs REST/Postman, SQL/Oracle, Splunk, "
            "Datadog, Grafana, gestao de incidentes, RCA, GMUD e ITIL v3. "
        ) * 16
        self.assertGreaterEqual(len(complete_desc), scoring_v3.SHORT_FULL_DESC_MIN_CHARS)
        short_desc = (
            "Vaga remota de Analista de Suporte N2/N3 com SQL Oracle, APIs REST, Splunk, "
            "operacoes de cartoes, gestao de incidentes e ITIL. "
        ) * 4
        self.assertLess(len(short_desc), scoring_v3.SHORT_FULL_DESC_MIN_CHARS)

        approve_url = "https://br.indeed.com/viewjob?jk=indeed401ok01"
        reject_url = "https://br.indeed.com/viewjob?jk=indeed401no02"
        forbidden_url = "https://br.indeed.com/viewjob?jk=indeed403no04"
        gupy_401_url = "https://gupy401co.gupy.io/jobs/99001"

        extras = [
            {
                "title": "Analista de Suporte N2 - Cartoes",
                "company": "IndeedApproveCo",
                "source": "jobspy_indeed",
                "work_model": "remote",
                "city": "",
                "country": "BR",
                "market": "BR",
                "published_date": REF_NOW.date().isoformat(),
                "url": approve_url,
                "description": complete_desc,
            },
            {
                "title": "Analista de Suporte N2 - Cartoes",
                "company": "IndeedRejectCo",
                "source": "jobspy_indeed",
                "work_model": "remote",
                "city": "",
                "country": "BR",
                "market": "BR",
                "published_date": REF_NOW.date().isoformat(),
                "url": reject_url,
                "description": complete_desc,
            },
            {
                "title": "Analista de Suporte N2 - Cartoes",
                "company": "Indeed403Co",
                "source": "jobspy_indeed",
                "work_model": "remote",
                "city": "",
                "country": "BR",
                "market": "BR",
                "published_date": REF_NOW.date().isoformat(),
                "url": forbidden_url,
                "description": complete_desc,
            },
            {
                "title": "Analista de Suporte N2 - Cartoes",
                "company": "Gupy401Co",
                "source": "gupy",
                "work_model": "remote",
                "city": "",
                "country": "BR",
                "market": "BR",
                "published_date": REF_NOW.date().isoformat(),
                "url": gupy_401_url,
                "description": complete_desc,
            },
        ]

        def _fetch(url: str, timeout: int = 10, max_bytes: int = 2500000) -> dict:
            if url == forbidden_url:
                return {
                    "status": "error",
                    "method": "",
                    "error": "HTTPError: HTTP Error 403: Forbidden",
                    "description": "",
                    "http_status": 403,
                    "liveness_status": "unknown",
                    "liveness_span": "",
                    "liveness_reason": "http_403",
                }
            return {
                "status": "error",
                "method": "",
                "error": "HTTPError: HTTP Error 401: Unauthorized",
                "description": "",
                "http_status": 401,
                "liveness_status": "unknown",
                "liveness_span": "",
                "liveness_reason": "http_401",
            }

        fake_client = _FakeGeminiClient(
            {
                "IndeedApproveCo": {
                    "score": 78,
                    "track_winner": "A",
                    "track_scores": {"A": 78, "B": 72, "C": 70},
                    "evidence_spans": ["Operacoes de Cartoes, SQL/Oracle, APIs REST e Splunk"],
                    "gaps": [],
                    "rationale_ptbr": "Aderencia confirmada em suporte N2 de cartoes, SQL/Oracle e APIs REST.",
                },
                "IndeedRejectCo": {
                    "score": 52,
                    "track_winner": "A",
                    "track_scores": {"A": 52, "B": 48, "C": 45},
                    "evidence_spans": ["Suporte Tecnico N2/N3"],
                    "gaps": ["Escopo gerencial fora do alvo"],
                    "rationale_ptbr": "Escopo distante do perfil principal.",
                },
            }
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            import sqlite3

            tmp = Path(tmpdir)
            radar_db = tmp / "radar.sqlite3"
            desc_db = tmp / "descriptions.sqlite3"
            conn = sqlite3.connect(desc_db)
            conn.executescript(
                """
                CREATE TABLE job_descriptions (
                    job_uid TEXT PRIMARY KEY,
                    source TEXT,
                    native_id TEXT,
                    title TEXT,
                    company TEXT,
                    url TEXT,
                    description TEXT,
                    status TEXT
                );
                CREATE VIRTUAL TABLE job_descriptions_fts USING fts5(
                    job_uid UNINDEXED, source, title, company, description, url UNINDEXED
                );
                """
            )
            conn.commit()
            conn.close()

            with mock.patch("enrichment.fetch_job_description", side_effect=_fetch):
                p1 = pipeline_v2.run_pipeline_v3(
                    snapshot=_make_v4_snapshot([]),
                    extra_jobs=extras,
                    profile=profile,
                    output_dir=tmp / "out1",
                    now=REF_NOW,
                    max_age_days=7,
                    min_score=70,
                    enable_enrichment=True,
                    enable_semantic=True,
                    semantic_limit=12,
                    gemini_client=fake_client,
                    db_path=radar_db,
                    descriptions_db=desc_db,
                    persist_observations=True,
                )

            called_prompts = [str(c.get("input") or "") for c in fake_client.interactions.calls]
            self.assertTrue(any("IndeedApproveCo" in p for p in called_prompts))
            self.assertTrue(any("IndeedRejectCo" in p for p in called_prompts))
            self.assertFalse(any("Indeed403Co" in p for p in called_prompts))
            self.assertFalse(any("Gupy401Co" in p for p in called_prompts))

            delivered = {j["company"] for j in p1["jobs"]}
            self.assertEqual(delivered, set())
            unverified = {j["company"]: j for j in (p1.get("unverified_live_jobs") or [])}
            self.assertEqual(set(unverified), {"IndeedApproveCo", "Indeed403Co", "Gupy401Co"})
            self.assertEqual(unverified["IndeedApproveCo"]["score_method"], "radar_v3_hybrid")
            self.assertEqual(unverified["IndeedApproveCo"]["score"], 78)
            self.assertEqual(unverified["Indeed403Co"]["score_method"], "radar_v3_deterministic")
            self.assertEqual(unverified["Gupy401Co"]["score_method"], "radar_v3_deterministic")
            self.assertEqual(
                p1["unverified_live_count"],
                p1["description_cache"]["finalists_unverified_held"],
            )

            with dedup_store.RadarStore(radar_db) as store:
                rows = {
                    row["company"]: dict(row)
                    for row in store.conn.execute(
                        "SELECT company, decision, score_method, last_score FROM job_history"
                    ).fetchall()
                }
            self.assertEqual(rows["IndeedApproveCo"]["decision"], "liveness_unverified")
            self.assertEqual(rows["IndeedApproveCo"]["score_method"], "radar_v3_hybrid")
            self.assertEqual(rows["IndeedApproveCo"]["last_score"], 78)
            self.assertEqual(rows["IndeedRejectCo"]["decision"], "below_min_score")
            self.assertEqual(rows["IndeedRejectCo"]["score_method"], "radar_v3_hybrid")
            self.assertEqual(rows["IndeedRejectCo"]["last_score"], 52)
            self.assertEqual(rows["Indeed403Co"]["decision"], "liveness_unverified")
            self.assertEqual(rows["Indeed403Co"]["score_method"], "radar_v3_deterministic")
            self.assertEqual(rows["Gupy401Co"]["decision"], "liveness_unverified")
            self.assertEqual(rows["Gupy401Co"]["score_method"], "radar_v3_deterministic")

            # Segunda rodada: IndeedApproveCo ja foi avaliada pelo Gemini nesta versao -> NAO chama Gemini de novo
            fake_client_r2 = _FakeGeminiClient({})
            with mock.patch("enrichment.fetch_job_description", side_effect=_fetch):
                pipeline_v2.run_pipeline_v3(
                    snapshot=_make_v4_snapshot([]),
                    extra_jobs=extras,
                    profile=profile,
                    output_dir=tmp / "out2",
                    now=REF_NOW + timedelta(hours=2),
                    max_age_days=7,
                    min_score=70,
                    enable_enrichment=True,
                    enable_semantic=True,
                    semantic_limit=12,
                    gemini_client=fake_client_r2,
                    db_path=radar_db,
                    descriptions_db=desc_db,
                    persist_observations=True,
                )
            called_r2 = [str(c.get("input") or "") for c in fake_client_r2.interactions.calls]
            self.assertFalse(any("IndeedApproveCo" in p for p in called_r2))
            self.assertFalse(any("IndeedRejectCo" in p for p in called_r2))
            with dedup_store.RadarStore(radar_db) as store:
                row_r2 = store.conn.execute(
                    "SELECT decision, score_method, last_score FROM job_history WHERE company = 'IndeedApproveCo'"
                ).fetchone()
            self.assertEqual(dict(row_r2), {"decision": "liveness_unverified", "score_method": "radar_v3_hybrid", "last_score": 78})

        # Matriz direta do helper para todos os negativos e tipos invalidos
        base_ok = {
            "source": "jobspy_indeed",
            "liveness_status": "unknown",
            "http_status": 401,
            "score": 75,
            "description": complete_desc,
        }
        self.assertTrue(pipeline_v2.is_indeed_401_complete_desc_for_gemini(base_ok))
        for bad_override in (
            {"description": short_desc},
            {"http_status": "401"},
            {"http_status": True},
            {"http_status": 403},
            {"source": "gupy"},
            {"liveness_status": "alive"},
            {"liveness_status": "dead_http_404"},
            {"liveness_status": "dead_soft_404"},
        ):
            self.assertFalse(
                pipeline_v2.is_indeed_401_complete_desc_for_gemini({**base_ok, **bad_override}),
                msg=f"Esperava False para override={bad_override!r}",
            )


if __name__ == "__main__":
    unittest.main()
