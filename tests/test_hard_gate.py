import sys
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import profile_loader
import scoring_v3


def _example_profile() -> dict:
    return profile_loader.load_profile(explicit_path=ROOT / "config" / "perfil.example.json")


def _base_remote_job(**overrides) -> dict:
    job = {
        "title": "Analista de Suporte N2 - Operações de Cartões",
        "company": "Fintech Exemplo",
        "url": "https://empresa.gupy.io/jobs/9876543",
        "source": "gupy",
        "work_model": "remote",
        "city": "Brasil",
        "state": "",
        "country": "BR",
        "market": "BR",
        "published_date": "2026-12-05",
        "description": (
            "Atuação 100% remota em sustentação N2 de operações de cartões, "
            "investigação de incidentes com SQL/Oracle, APIs REST, Webhooks, "
            "análise de logs em Splunk e Datadog, gestão de SLA e ITIL."
        ),
        "skills": ["SQL", "Oracle", "APIs REST", "Splunk", "ITIL"],
        "seniority": "Pleno",
        "contract_types": ["CLT"],
        "pcd": False,
        "expires_at": "2026-12-30",
        "job_status": "public_search",
        "vacancy_type": "vacancy_type_effective",
        "liveness_status": "alive",
        "liveness_span": "",
    }
    job.update(overrides)
    return job


class HardGatePart1Tests(unittest.TestCase):
    def setUp(self):
        self.profile = _example_profile()
        self.ref_date = date(2026, 12, 7)

    # --- T5.1: hc_vaga_inativa ---

    def test_blocks_dead_http_404_and_soft_404_with_literal_span(self):
        import hard_gate

        job_404 = _base_remote_job(
            liveness_status="dead_http_404",
            liveness_span="HTTP 404",
            http_status=404,
        )
        res_404 = hard_gate.evaluate_hard_gate(job_404, self.profile, section="remoto_br", reference_date=self.ref_date)
        self.assertIsInstance(res_404, hard_gate.GateResult)
        self.assertFalse(res_404.passed)
        rule_ids = [v.rule_id for v in res_404.violations]
        self.assertIn("hc_vaga_inativa", rule_ids)
        v_404 = next(v for v in res_404.violations if v.rule_id == "hc_vaga_inativa")
        self.assertIn("404", v_404.span)
        self.assertTrue(v_404.span.strip())

        job_soft = _base_remote_job(
            liveness_status="dead_soft_404",
            liveness_span="Esta vaga não está mais disponível para candidaturas",
        )
        res_soft = hard_gate.evaluate_hard_gate(job_soft, self.profile, section="remoto_br", reference_date=self.ref_date)
        self.assertFalse(res_soft.passed)
        v_soft = next(v for v in res_soft.violations if v.rule_id == "hc_vaga_inativa")
        self.assertEqual(v_soft.span, "Esta vaga não está mais disponível para candidaturas")

    def test_blocks_closed_job_status_and_expired_date(self):
        import hard_gate

        job_closed = _base_remote_job(job_status="closed")
        res_closed = hard_gate.evaluate_hard_gate(job_closed, self.profile, section="remoto_br", reference_date=self.ref_date)
        self.assertFalse(res_closed.passed)
        v_closed = next(v for v in res_closed.violations if v.rule_id == "hc_vaga_inativa")
        self.assertIn("closed", v_closed.span.lower())

        job_expired = _base_remote_job(expires_at="2026-11-30")
        res_exp = hard_gate.evaluate_hard_gate(job_expired, self.profile, section="remoto_br", reference_date=self.ref_date)
        self.assertFalse(res_exp.passed)
        v_exp = next(v for v in res_exp.violations if v.rule_id == "hc_vaga_inativa")
        self.assertIn("2026-11-30", v_exp.span)

    def test_silence_on_unknown_liveness_and_missing_expires_never_blocks(self):
        import hard_gate

        job = _base_remote_job(
            liveness_status="unknown",
            liveness_span="",
            expires_at="",
            job_status="",
        )
        res = hard_gate.evaluate_hard_gate(job, self.profile, section="remoto_br", reference_date=self.ref_date)
        self.assertTrue(res.passed, f"Silence não deve bloquear: {res.violations}")
        self.assertEqual(res.violations, [])

    # --- T5.2: hc_modalidade_inelegivel ---

    def test_blocks_false_remote_ntconsult_fixture_citing_literal_span(self):
        import hard_gate

        job = _base_remote_job(
            company="NTConsult",
            work_model="remote",
            description=(
                "Venha atuar como Analista de Suporte N2! "
                "Esta é uma oportunidade híbrida em São Paulo com foco em sustentação de sistemas."
            ),
        )
        res = hard_gate.evaluate_hard_gate(job, self.profile, section="remoto_br", reference_date=self.ref_date)
        self.assertFalse(res.passed)
        v = next(v for v in res.violations if v.rule_id == "hc_modalidade_inelegivel")
        self.assertIn("híbrida em São Paulo", v.span)

    def test_blocks_false_remote_variants_flex_office_weekly_and_residence(self):
        import hard_gate

        variants = [
            "Atuação em modelo flex office com ida ao escritório em Campinas.",
            "Necessário comparecimento presencial em São Paulo 2x por semana.",
            "Obrigatório residir em SP para atuação técnica.",
            "Responsável por atendimento presencial aos clientes na matriz.",
        ]
        for desc in variants:
            job = _base_remote_job(work_model="remote", description=desc)
            res = hard_gate.evaluate_hard_gate(job, self.profile, section="remoto_br", reference_date=self.ref_date)
            self.assertFalse(res.passed, f"Esperava bloqueio de falso remoto para: {desc}")
            v = next(v for v in res.violations if v.rule_id == "hc_modalidade_inelegivel")
            self.assertTrue(v.span.strip())
            self.assertIn(v.span, desc)

    def test_does_not_false_positive_on_gupy_vale_transporte_or_hybrid_cloud(self):
        import hard_gate

        job = _base_remote_job(
            work_model="remote",
            description=(
                "Vaga 100% remoto para todo o Brasil. Atuação com sustentação em nuvem híbrida "
                "e integração de APIs REST. Benefícios: plano de saúde, vale-refeição, vale-transporte e Gympass."
            ),
        )
        res = hard_gate.evaluate_hard_gate(job, self.profile, section="remoto_br", reference_date=self.ref_date)
        self.assertTrue(res.passed, f"Não deve bloquear vale-transporte/nuvem híbrida: {res.violations}")

    def test_allows_onsite_or_hybrid_in_grande_joao_pessoa_and_blocks_outside_pb(self):
        import hard_gate

        for city in ("João Pessoa - PB", "Cabedelo - PB", "Bayeux - PB", "Santa Rita - PB"):
            local_job = _base_remote_job(
                work_model="hybrid",
                city=city,
                state="PB",
                description="Atuação em modelo híbrido em João Pessoa para suporte N2 e sustentação de aplicações.",
            )
            res = hard_gate.evaluate_hard_gate(
                local_job,
                self.profile,
                section="grande_joao_pessoa",
                reference_date=self.ref_date,
            )
            self.assertTrue(res.passed, f"Deveria aprovar Grande JP ({city}): {res.violations}")

        sp_job = _base_remote_job(
            work_model="hybrid",
            city="São Paulo - SP",
            state="SP",
            description="Atuação híbrida em São Paulo.",
        )
        res_sp = hard_gate.evaluate_hard_gate(sp_job, self.profile, section=None, reference_date=self.ref_date)
        self.assertFalse(res_sp.passed)
        self.assertIn("hc_modalidade_inelegivel", [v.rule_id for v in res_sp.violations])

    def test_blocks_foreign_market_mena_usa_eu(self):
        import hard_gate

        for country, market, city in (
            ("US", "US", "Austin, USA"),
            ("AE", "MENA", "Dubai"),
            ("DE", "EU", "Berlin, Germany"),
        ):
            foreign_job = _base_remote_job(country=country, market=market, city=city)
            res = hard_gate.evaluate_hard_gate(foreign_job, self.profile, section="remoto_br", reference_date=self.ref_date)
            self.assertFalse(res.passed, f"Deveria bloquear mercado estrangeiro {country}/{market}")
            v = next(v for v in res.violations if v.rule_id == "hc_modalidade_inelegivel")
            self.assertTrue(v.span.strip())

    # --- T5.3: hc_idioma_obrigatorio ---

    def test_blocks_mandatory_english_above_basic_and_allows_desirable_or_technical(self):
        import hard_gate

        job_mandatory = _base_remote_job(
            description=(
                "Requisitos obrigatórios: Experiência com SQL e APIs REST. "
                "Inglês avançado para reuniões diárias com o time global."
            )
        )
        res_mand = hard_gate.evaluate_hard_gate(job_mandatory, self.profile, section="remoto_br", reference_date=self.ref_date)
        self.assertFalse(res_mand.passed)
        v = next(v for v in res_mand.violations if v.rule_id == "hc_idioma_obrigatorio")
        self.assertIn("Inglês avançado", v.span)

        job_desirable = _base_remote_job(
            description=(
                "Requisitos obrigatórios: SQL, APIs REST e gestão de incidentes.\n"
                "Diferenciais:\n"
                "- Inglês intermediário ou avançado será um plus.\n"
                "- Conhecimento em Grafana."
            )
        )
        res_des = hard_gate.evaluate_hard_gate(job_desirable, self.profile, section="remoto_br", reference_date=self.ref_date)
        self.assertTrue(res_des.passed, f"Idioma em Diferenciais não deve bloquear: {res_des.violations}")
        self.assertTrue(res_des.warnings, "Deveria registrar aviso não-bloqueante para idioma desejável")

        job_desirable_inline = _base_remote_job(
            description=(
                "Requisitos: SQL, APIs REST e ITIL. "
                "Desejável: Inglês fluente ou avançado para documentação internacional. "
                "Benefícios: VR e plano de saúde."
            )
        )
        res_inline = hard_gate.evaluate_hard_gate(job_desirable_inline, self.profile, section="remoto_br", reference_date=self.ref_date)
        self.assertTrue(res_inline.passed, f"Idioma após Desejável: inline não deve bloquear: {res_inline.violations}")

        job_technical = _base_remote_job(
            description="Requisitos obrigatórios: SQL, APIs REST e inglês técnico/básico para leitura de logs."
        )
        res_tech = hard_gate.evaluate_hard_gate(job_technical, self.profile, section="remoto_br", reference_date=self.ref_date)
        self.assertTrue(res_tech.passed, f"Inglês técnico/básico não deve bloquear: {res_tech.violations}")

    def test_allows_english_under_sera_um_plus_and_plus_section_headers(self):
        import hard_gate

        plus_descriptions = [
            "Requisitos obrigatorios: SQL.\nSerá um plus:\n- Inglês avançado.",
            "Requisitos obrigatórios: SQL e APIs REST.\nSerá plus:\n- Inglês intermediário.",
            "Requisitos obrigatórios: SQL e Splunk.\nÉ um plus:\n- Inglês fluente.",
        ]
        for desc in plus_descriptions:
            job = _base_remote_job(description=desc)
            res = hard_gate.evaluate_hard_gate(job, self.profile, section="remoto_br", reference_date=self.ref_date)
            self.assertTrue(res.passed, f"Idioma em bloco 'Será um plus' não deve bloquear ({desc}): {res.violations}")
            self.assertTrue(res.warnings, f"Deveria registrar warning para idioma desejável ({desc})")

    def test_latam_alone_is_not_treated_as_brazil_in_br_tokens(self):
        import hard_gate

        self.assertEqual(hard_gate._BR_TOKENS, frozenset({"br", "brasil", "brazil"}))
        self.assertNotIn("latam", hard_gate._BR_TOKENS)

        latam_foreign = _base_remote_job(country="LATAM, AR", market="LATAM", city="LATAM")
        res_foreign = hard_gate.evaluate_hard_gate(
            latam_foreign, self.profile, section="remoto_br", reference_date=self.ref_date
        )
        self.assertFalse(res_foreign.passed)
        self.assertIn("hc_modalidade_inelegivel", [v.rule_id for v in res_foreign.violations])

        latam_city_only = _base_remote_job(work_model="", state="", city="LATAM", country="LATAM", market="LATAM")
        res_city = hard_gate.evaluate_hard_gate(
            latam_city_only, self.profile, section=None, reference_date=self.ref_date
        )
        self.assertFalse(res_city.passed)
        self.assertIn("hc_modalidade_inelegivel", [v.rule_id for v in res_city.violations])

    def test_blocks_language_in_title_and_mandatory_spanish_fluent(self):
        import hard_gate

        for title in (
            "Technical Support Analyst (Fluent English)",
            "Analista de Suporte N2 - BILÍNGUE ESPANHOL",
            "Analista de Sustentação (inglês avançado)",
        ):
            job = _base_remote_job(title=title)
            res = hard_gate.evaluate_hard_gate(job, self.profile, section="remoto_br", reference_date=self.ref_date)
            self.assertFalse(res.passed, f"Deveria bloquear idioma no título: {title}")
            v = next(v for v in res.violations if v.rule_id == "hc_idioma_obrigatorio")
            self.assertTrue(v.span.strip())

        job_es = _base_remote_job(
            description="Requisitos obrigatórios: Experiência em suporte N2 e espanhol fluente para atendimento LATAM."
        )
        res_es = hard_gate.evaluate_hard_gate(job_es, self.profile, section="remoto_br", reference_date=self.ref_date)
        self.assertFalse(res_es.passed)
        self.assertIn("hc_idioma_obrigatorio", [v.rule_id for v in res_es.violations])

    # --- T5.4: hc_tipo_vaga_inelegivel ---

    def test_blocks_talent_pool_internship_apprentice_and_exclusive_pcd(self):
        import hard_gate

        cases = [
            _base_remote_job(vacancy_type="vacancy_type_talent_pool"),
            _base_remote_job(title="Banco de Talentos - Suporte Técnico"),
            _base_remote_job(title="Estágio em Suporte Técnico N2"),
            _base_remote_job(title="Jovem Aprendiz de TI"),
            _base_remote_job(title="Analista de Suporte N2 (PcD)", pcd=True),
            _base_remote_job(
                description="Esta é uma vaga exclusiva para PcD (obrigatório laudo médico). Atuação em suporte N2.",
                pcd=True,
            ),
            _base_remote_job(
                description="Vaga afirmativa PcD para Analista de Suporte Técnico remoto.",
                pcd=True,
            ),
        ]
        for job in cases:
            res = hard_gate.evaluate_hard_gate(job, self.profile, section="remoto_br", reference_date=self.ref_date)
            self.assertFalse(res.passed, f"Deveria bloquear tipo de vaga inelegível: {job['title']}")
            v = next(v for v in res.violations if v.rule_id == "hc_tipo_vaga_inelegivel")
            self.assertTrue(v.span.strip())

    def test_allows_gupy_pcd_flag_when_not_exclusive(self):
        import hard_gate

        job_gupy_flag = _base_remote_job(
            source="gupy",
            pcd=True,
            description=(
                "Atuação 100% remota em Suporte N2 com SQL, APIs REST e Splunk. "
                "Vaga também elegível para PcD."
            ),
        )
        res = hard_gate.evaluate_hard_gate(job_gupy_flag, self.profile, section="remoto_br", reference_date=self.ref_date)
        self.assertTrue(res.passed, f"Gupy pcd=True não exclusivo não deve bloquear: {res.violations}")

        job_gupy_flag_silent = _base_remote_job(source="gupy", pcd=True)
        res_silent = hard_gate.evaluate_hard_gate(job_gupy_flag_silent, self.profile, section="remoto_br", reference_date=self.ref_date)
        self.assertTrue(res_silent.passed, f"Gupy pcd=True sem marcador exclusivo não deve bloquear: {res_silent.violations}")

    def test_blocks_pcd_flag_true_with_isolated_pcd_token_in_title(self):
        import hard_gate

        job_pcd_title = _base_remote_job(
            title="Analista de Suporte N2 PcD",
            pcd=True,
        )
        res = hard_gate.evaluate_hard_gate(job_pcd_title, self.profile, section="remoto_br", reference_date=self.ref_date)
        self.assertFalse(res.passed, "pcd=True com palavra isolada PcD no título deve bloquear")
        v = next(v for v in res.violations if v.rule_id == "hc_tipo_vaga_inelegivel")
        self.assertEqual(v.span, "PcD")

        job_pcd_inclusive_title = _base_remote_job(
            title="Analista de Suporte N2 (também para PcD)",
            pcd=True,
        )
        res_inc = hard_gate.evaluate_hard_gate(
            job_pcd_inclusive_title, self.profile, section="remoto_br", reference_date=self.ref_date
        )
        self.assertTrue(res_inc.passed, f"Título explicitamente inclusivo não deve bloquear: {res_inc.violations}")

    # --- T5.5: Silence is never treated as failure + to_dict serialization ---

    def test_silence_on_minimal_job_passes_and_serializes_to_dict(self):
        import hard_gate

        minimal_job = {
            "title": "Analista de Suporte N2",
            "company": "Empresa Exemplo",
            "description": "Atuação com atendimento técnico N2, investigação de incidentes e consultas SQL.",
        }
        res = hard_gate.evaluate_hard_gate(minimal_job, self.profile)
        self.assertTrue(res.passed, f"Silêncio de campos opcionais não deve bloquear: {res.violations}")
        payload = res.to_dict()
        self.assertEqual(payload, {"passed": True, "violations": []})
        self.assertIs(hard_gate.HardGateResult, hard_gate.GateResult)


class HardGatePart2Tests(unittest.TestCase):
    def setUp(self):
        self.profile = _example_profile()
        self.ref_date = date(2026, 12, 7)

    # --- T6.1: hc_dev_producao ---

    def test_blocks_production_dev_titles_and_mandatory_coding_requirements(self):
        import hard_gate

        blocked_cases = [
            _base_remote_job(title="Analista de Sustentação .NET/C#"),
            _base_remote_job(title="Desenvolvedor Backend Java Pleno"),
            _base_remote_job(
                title="Analista de Sustentação de Sistemas",
                description=(
                    "Requisitos obrigatórios: Experiência com desenvolvimento em Java, "
                    "React e TypeScript para evolução de aplicações."
                ),
            ),
            _base_remote_job(
                title="Analista de Suporte N3",
                description=(
                    "Responsabilidades: Atuar na correção de código em produção em C# e .NET "
                    "e publicação de hotfixes no repositório."
                ),
            ),
            _base_remote_job(
                title="Analista de Sistemas",
                description=(
                    "Requisitos obrigatórios: Programação em Node.js e desenvolvimento de microsserviços."
                ),
            ),
        ]
        for job in blocked_cases:
            res = hard_gate.evaluate_hard_gate(job, self.profile, section="remoto_br", reference_date=self.ref_date)
            self.assertFalse(res.passed, f"Esperava bloqueio hc_dev_producao para: {job['title']} / {job['description']}")
            v = next(v for v in res.violations if v.rule_id == "hc_dev_producao")
            self.assertTrue(v.span.strip())

    def test_allows_support_jobs_mentioning_dev_team_logs_apis_scripts_or_dev_differentials(self):
        import hard_gate

        safe_cases = [
            _base_remote_job(
                title="Analista de Suporte N2 - Sustentação de Aplicações",
                description=(
                    "Atuação em suporte N2 com leitura de logs de microsserviços, "
                    "testes de APIs REST com Postman e JSON, interação com time de desenvolvimento "
                    "para escalonamento de bugs e testes nos ambientes de desenvolvimento e homologação."
                ),
            ),
            _base_remote_job(
                title="Especialista em Sustentação de Sistemas N2/N3",
                description=(
                    "Requisitos obrigatórios: SQL analítico, Oracle, Splunk, Datadog, ITIL e RCA. "
                    "Criação de scripts auxiliares em Python para automação de suporte.\n"
                    "Diferenciais:\n"
                    "- Conhecimentos em Java, .NET ou Node.js será um diferencial."
                ),
            ),
        ]
        for job in safe_cases:
            res = hard_gate.evaluate_hard_gate(job, self.profile, section="remoto_br", reference_date=self.ref_date)
            self.assertTrue(res.passed, f"Falso positivo hc_dev_producao: {res.violations}")

    # --- T6.2: hc_dba_puro ---

    def test_blocks_pure_dba_roles_and_sgbd_admin_requirements(self):
        import hard_gate

        dba_cases = [
            _base_remote_job(title="DBA Oracle Sênior - RMAN, Data Guard e RAC"),
            _base_remote_job(
                title="Especialista em Banco de Dados",
                description=(
                    "Requisitos obrigatórios: Administração de SGBD Oracle, gestão de tablespaces, "
                    "rotinas de backup e recovery com RMAN e tuning de instância em produção."
                ),
            ),
            _base_remote_job(
                title="Analista de Infraestrutura de Dados",
                description=(
                    "Requisitos: Experiência com Oracle RAC, Data Guard e políticas de backup/restore."
                ),
            ),
        ]
        for job in dba_cases:
            res = hard_gate.evaluate_hard_gate(job, self.profile, section="remoto_br", reference_date=self.ref_date)
            self.assertFalse(res.passed, f"Esperava bloqueio hc_dba_puro para: {job['title']}")
            v = next(v for v in res.violations if v.rule_id == "hc_dba_puro")
            self.assertTrue(v.span.strip())

    def test_allows_investigative_sql_on_oracle_sql_server_and_mysql(self):
        import hard_gate

        safe_sql_job = _base_remote_job(
            title="Analista de Suporte N2 - SQL/Oracle",
            description=(
                "Requisitos obrigatórios: SQL investigativo, consultas complexas e auditoria de dados "
                "em bancos Oracle, SQL Server e MySQL. Acionamento do time de DBA em incidentes críticos.\n"
                "Diferenciais: Noções de tuning de consultas."
            ),
        )
        res = hard_gate.evaluate_hard_gate(safe_sql_job, self.profile, section="remoto_br", reference_date=self.ref_date)
        self.assertTrue(res.passed, f"SQL investigativo não deve acionar hc_dba_puro: {res.violations}")

    # --- T6.3: hc_erp_fiscal_contabil ---

    def test_blocks_fiscal_accounting_sap_totvs_and_salesforce_core(self):
        import hard_gate

        blocked_cases = [
            _base_remote_job(
                title="Analista de Suporte Fiscal e Contábil",
                description="Atendimento em rotinas de SPED Fiscal, eSocial, folha de pagamento e Sistema Domínio.",
            ),
            _base_remote_job(
                title="Consultor SAP SD/FI Pleno",
                description="Sustentação de módulos SAP FI, CO, MM e integrações S/4HANA.",
            ),
            _base_remote_job(
                title="Analista de Suporte TOTVS Protheus",
                description="Atuação em sustentação TOTVS Protheus, Datasul e customizações em ADVPL.",
            ),
            _base_remote_job(
                title="Analista de Suporte Salesforce",
                description="Administração da plataforma Salesforce Service Cloud e suporte ao CRM.",
            ),
        ]
        for job in blocked_cases:
            res = hard_gate.evaluate_hard_gate(job, self.profile, section="remoto_br", reference_date=self.ref_date)
            self.assertFalse(res.passed, f"Esperava bloqueio hc_erp_fiscal_contabil para: {job['title']}")
            v = next(v for v in res.violations if v.rule_id == "hc_erp_fiscal_contabil")
            self.assertTrue(v.span.strip())

    def test_allows_servicenow_and_rpa_n8n_in_hard_gate_and_surfaces_as_scoring_gaps(self):
        import hard_gate

        servicenow_job = _base_remote_job(
            title="Analista de Suporte N2 - ServiceNow",
            description=(
                "Requisitos obrigatórios: Administração e sustentação de chamados na plataforma ServiceNow ITSM, "
                "além de consultas SQL/Oracle, análise de APIs REST, logs em Splunk e processos ITIL."
            ),
        )
        rpa_job = _base_remote_job(
            title="Analista de Suporte e Automação RPA / n8n",
            description=(
                "Requisitos obrigatórios: Manutenção de fluxos em n8n e rotinas RPA em UiPath, "
                "sustentação N2 com SQL, APIs REST, Webhooks e gestão de incidentes ITIL."
            ),
        )
        for job, expected_gap in ((servicenow_job, "servicenow"), (rpa_job, "rpa")):
            res = hard_gate.evaluate_hard_gate(job, self.profile, section="remoto_br", reference_date=self.ref_date)
            self.assertTrue(res.passed, f"{expected_gap} não deve sofrer hard-block em hc_erp_fiscal_contabil: {res.violations}")
            det = scoring_v3.evaluate_deterministic_v3(job, self.profile)
            gaps_joined = " | ".join(det.gaps).lower()
            self.assertIn(expected_gap, gaps_joined, f"{expected_gap} deve aparecer em gaps no scoring_v3: {det.gaps}")

    def test_evaluate_hard_gate_presegments_description_once_per_job(self):
        import hard_gate

        job = _base_remote_job(
            description=(
                "Requisitos obrigatórios: SQL, Oracle, APIs REST, Splunk e ITIL.\n"
                "Diferenciais:\n"
                "- Conhecimento em Grafana e inglês intermediário."
            )
        )
        with mock.patch.object(
            hard_gate,
            "_split_mandatory_vs_desirable_folded",
            wraps=hard_gate._split_mandatory_vs_desirable_folded,
        ) as spy_split:
            res = hard_gate.evaluate_hard_gate(job, self.profile, section="remoto_br", reference_date=self.ref_date)
            self.assertTrue(res.passed)
            self.assertEqual(spy_split.call_count, 1)

    def test_allows_nfce_sat_generic_erp_alternative_itsm_list_and_differentials(self):
        import hard_gate

        safe_cases = [
            _base_remote_job(
                title="Analista de Suporte N2 - ERP e Automação Comercial",
                description=(
                    "Suporte técnico N2 a ERP comercial, TEF, NFC-e, SAT e meios de pagamento. "
                    "Atendimento via ferramentas de ITSM (Jira, Zendesk, Freshdesk ou ServiceNow)."
                ),
            ),
            _base_remote_job(
                title="Analista de Sustentação N2 - Sistemas Financeiros",
                description=(
                    "Requisitos obrigatórios: Sistemas financeiros e regulatórios, SQL, APIs REST e RCA.\n"
                    "Diferenciais:\n"
                    "- Vivência com Salesforce, ServiceNow ou automação em n8n."
                ),
            ),
        ]
        for job in safe_cases:
            res = hard_gate.evaluate_hard_gate(job, self.profile, section="remoto_br", reference_date=self.ref_date)
            self.assertTrue(res.passed, f"Falso positivo hc_erp_fiscal_contabil: {res.violations}")

    def test_summarize_hard_gate_counts_passed_blocked_and_by_rule(self):
        import hard_gate

        ok_res = hard_gate.evaluate_hard_gate(_base_remote_job(), self.profile, section="remoto_br", reference_date=self.ref_date)
        bad_dba = hard_gate.evaluate_hard_gate(
            _base_remote_job(title="DBA Oracle - RMAN e RAC"),
            self.profile,
            section="remoto_br",
            reference_date=self.ref_date,
        )
        bad_404 = hard_gate.evaluate_hard_gate(
            _base_remote_job(liveness_status="dead_http_404", liveness_span="HTTP 404"),
            self.profile,
            section="remoto_br",
            reference_date=self.ref_date,
        )
        summary = hard_gate.summarize_hard_gate([ok_res, bad_dba, bad_404])
        self.assertEqual(summary["evaluated"], 3)
        self.assertEqual(summary["passed"], 1)
        self.assertEqual(summary["blocked"], 2)
        self.assertEqual(summary["by_rule"].get("hc_dba_puro"), 1)
        self.assertEqual(summary["by_rule"].get("hc_vaga_inativa"), 1)

    def test_blocks_entirely_english_descriptions_and_live_qa_dev_architecture_titles(self):
        import hard_gate

        all_english = _base_remote_job(
            title="Application Support Analyst (Remote)",
            description=(
                "We are looking for an Application Support Analyst to join our global technology team. "
                "You will be responsible for investigating production incidents, collaborating with our "
                "engineering and product teams, monitoring microservices, and ensuring service level "
                "agreements are met across our enterprise platforms. Your responsibilities include "
                "troubleshooting SQL queries, reviewing API payloads, and documenting root cause analyses."
            ),
        )
        res_en = hard_gate.evaluate_hard_gate(all_english, self.profile, section="remoto_br", reference_date=self.ref_date)
        self.assertFalse(res_en.passed)
        self.assertIn("hc_idioma_obrigatorio", [v.rule_id for v in res_en.violations])

        # PT-BR job with English technical terms (Application Support, SQL, APIs, Splunk, RCA) must NOT false positive
        pt_with_tech_en = _base_remote_job(
            title="Application Support Analyst N2 - Meios de Pagamento",
            description=(
                "Buscamos profissional para atuar com Application Support e Production Support em plataformas "
                "críticas de pagamentos. Você será responsável pela investigação de incidentes com SQL, "
                "análise de logs no Splunk e Datadog, testes de APIs REST no Postman e elaboração de RCA e runbooks "
                "para nossa equipe de operações no Brasil."
            ),
        )
        res_pt = hard_gate.evaluate_hard_gate(pt_with_tech_en, self.profile, section="remoto_br", reference_date=self.ref_date)
        self.assertTrue(res_pt.passed, f"Falso positivo em vaga PT-BR com termos técnicos em inglês: {res_pt.violations}")

        dev_arch_titles = [
            "Analista Sistemas Sr I Java",
            "Senior Platform Engineer, APIs & Workflow Automation",
            "Especialista de Arquitetura de TI II",
            "[Cyber] Analista em Segurança de Aplicações Pleno - AppSec",
        ]
        for t in dev_arch_titles:
            res = hard_gate.evaluate_hard_gate(
                _base_remote_job(title=t),
                self.profile,
                section="remoto_br",
                reference_date=self.ref_date,
            )
            self.assertFalse(res.passed, f"Esperava bloqueio hc_dev_producao para título: {t}")
            self.assertIn("hc_dev_producao", [v.rule_id for v in res.violations])

    # --- Regressões do piloto ao vivo (HTML entities, ADS graduação, encaminhamento atendimento presencial) ---

    def test_unescapes_html_entities_before_gate_and_emits_readable_spans(self):
        import hard_gate

        # Caso real InHire: entidades HTML mascaravam "aplicações" em requisito de dev produção
        inhire_dev_job = _base_remote_job(
            title="Analista de Sistemas Web",
            description=(
                "Responsabilidades:&nbsp;Desenvolver, evoluir e manter aplica&ccedil;&otilde;es web e mobile "
                "utilizando React, React Native e Node.js com integra&ccedil;&atilde;o de APIs."
            ),
        )
        res_dev = hard_gate.evaluate_hard_gate(
            inhire_dev_job, self.profile, section="remoto_br", reference_date=self.ref_date
        )
        self.assertFalse(res_dev.passed, "Descrição InHire com entidades HTML para dev produção deve bloquear")
        v_dev = next(v for v in res_dev.violations if v.rule_id == "hc_dev_producao")
        self.assertIn("aplicações", v_dev.span.lower())
        self.assertNotIn("&ccedil;", v_dev.span)
        self.assertNotIn("&otilde;", v_dev.span)
        self.assertNotIn("&nbsp;", v_dev.span)

        # Entidades HTML também no título (idioma obrigatório) e falso remoto na descrição
        html_title_lang = _base_remote_job(
            title="Analista de Suporte N2 - Ingl&ecirc;s Avan&ccedil;ado",
        )
        res_lang = hard_gate.evaluate_hard_gate(
            html_title_lang, self.profile, section="remoto_br", reference_date=self.ref_date
        )
        self.assertFalse(res_lang.passed)
        v_lang = next(v for v in res_lang.violations if v.rule_id == "hc_idioma_obrigatorio")
        self.assertEqual(v_lang.span, "Inglês Avançado")

        html_false_remote = _base_remote_job(
            description="Oportunidade h&iacute;brida em S&atilde;o&nbsp;Paulo para suporte N2.",
        )
        res_rem = hard_gate.evaluate_hard_gate(
            html_false_remote, self.profile, section="remoto_br", reference_date=self.ref_date
        )
        self.assertFalse(res_rem.passed)
        v_rem = next(v for v in res_rem.violations if v.rule_id == "hc_modalidade_inelegivel")
        self.assertIn("híbrida em São Paulo", v_rem.span)
        self.assertNotIn("&iacute;", v_rem.span)
        self.assertNotIn("&nbsp;", v_rem.span)

        # Caso seguro com entidades HTML em vaga legítima de suporte remoto
        html_safe_job = _base_remote_job(
            title="Analista de Sustenta&ccedil;&atilde;o N2 - Opera&ccedil;&otilde;es",
            description=(
                "Atua&ccedil;&atilde;o 100% remota em sustenta&ccedil;&atilde;o N2 de opera&ccedil;&otilde;es "
                "de cart&otilde;es, consultas SQL/Oracle, APIs REST e an&aacute;lise de logs no Splunk."
            ),
        )
        res_safe = hard_gate.evaluate_hard_gate(
            html_safe_job, self.profile, section="remoto_br", reference_date=self.ref_date
        )
        self.assertTrue(res_safe.passed, f"Vaga legítima com entidades HTML não deve bloquear: {res_safe.violations}")

    def test_allows_ads_degree_mention_while_keeping_real_dev_producao_blocked(self):
        import hard_gate

        safe_degree_cases = [
            _base_remote_job(
                description=(
                    "Requisitos obrigatórios: Graduação em Análise e Desenvolvimento de Sistemas, "
                    "Ciência da Computação ou áreas correlatas. Experiência com suporte N2, SQL, APIs REST e ITIL."
                )
            ),
            _base_remote_job(
                description=(
                    "Formação acadêmica: Superior completo ou cursando em Análise e Desenvolvimento de Sistemas (ADS). "
                    "Atuação com sustentação de sistemas críticos e observabilidade em Splunk e Datadog."
                )
            ),
            _base_remote_job(
                description=(
                    "Requisitos:\n"
                    "- Análise e Desenvolvimento de Sistemas ou Sistemas de Informação\n"
                    "- Consultas SQL/Oracle e gestão de incidentes ITIL."
                )
            ),
            _base_remote_job(
                description=(
                    "Formação: Curso Técnico em Desenvolvimento de Sistemas ou graduação em TI. "
                    "Suporte técnico N2 a plataformas SaaS."
                )
            ),
        ]
        for job in safe_degree_cases:
            res = hard_gate.evaluate_hard_gate(job, self.profile, section="remoto_br", reference_date=self.ref_date)
            self.assertTrue(res.passed, f"Formação ADS não deve acionar hc_dev_producao: {res.violations}")

        still_blocked_cases = [
            _base_remote_job(
                description=(
                    "Requisitos obrigatórios: Graduação em Análise e Desenvolvimento de Sistemas. "
                    "Atuação com desenvolvimento de software e APIs em produção."
                )
            ),
            _base_remote_job(
                description=(
                    "Graduação em Análise e Desenvolvimento de Sistemas e experiência em desenvolvimento de sistemas em produção."
                )
            ),
            _base_remote_job(
                description=(
                    "Requisitos: Sólida vivência em desenvolvimento de sistemas web e correção de bugs no código-fonte."
                )
            ),
        ]
        for job in still_blocked_cases:
            res = hard_gate.evaluate_hard_gate(job, self.profile, section="remoto_br", reference_date=self.ref_date)
            self.assertFalse(res.passed, f"Requisito real de dev produção deve continuar bloqueado: {job['description']}")
            self.assertIn("hc_dev_producao", [v.rule_id for v in res.violations])

    def test_allows_ticket_routing_to_onsite_support_while_blocking_real_onsite_roles(self):
        import hard_gate

        safe_routed_cases = [
            # Caso real Stefanini (Service Desk 100% remoto)
            _base_remote_job(
                company="Stefanini",
                title="Analista de Service Desk N2 (100% Remoto)",
                description=(
                    "Atuação 100% remota em Service Desk. Identificar, registrar e encaminhar chamados "
                    "relacionados a hardware, software, infraestrutura, solicitações de serviços, "
                    "atendimento presencial e recuperação de dados."
                ),
            ),
            _base_remote_job(
                description=(
                    "Vaga 100% remota. Responsável por escalonar chamados para a equipe de suporte presencial "
                    "quando houver falha física de hardware."
                )
            ),
            _base_remote_job(
                description=(
                    "Atendimento remoto N2: direcionar demandas para atendimento presencial nas filiais quando necessário."
                )
            ),
            _base_remote_job(
                description=(
                    "Suporte técnico remoto com responsabilidade de acionar suporte presencial de campo em incidentes críticos."
                )
            ),
            _base_remote_job(
                description=(
                    "Atuação remota: abrir chamados para atendimento presencial na unidade do cliente."
                )
            ),
            _base_remote_job(
                description=(
                    "Service Desk remoto: transferir chamados de atendimento presencial para o time de field service."
                )
            ),
        ]
        for job in safe_routed_cases:
            res = hard_gate.evaluate_hard_gate(job, self.profile, section="remoto_br", reference_date=self.ref_date)
            self.assertTrue(
                res.passed,
                f"Encaminhamento de chamados para atendimento presencial não deve bloquear: {res.violations}",
            )

        still_blocked_onsite_cases = [
            _base_remote_job(
                description="Responsável por atendimento presencial aos clientes na matriz."
            ),
            _base_remote_job(
                description="Prestar suporte presencial na sede em São Paulo aos usuários internos."
            ),
            _base_remote_job(
                description="Escalonar chamados críticos para N3. Realizar atendimento presencial na sede em São Paulo."
            ),
            _base_remote_job(
                description="Encaminhar chamados para N3 e realizar atendimento presencial aos usuários na matriz."
            ),
        ]
        for job in still_blocked_onsite_cases:
            res = hard_gate.evaluate_hard_gate(job, self.profile, section="remoto_br", reference_date=self.ref_date)
            self.assertFalse(
                res.passed,
                f"Atendimento presencial do próprio analista deve continuar bloqueado: {job['description']}",
            )
            self.assertIn("hc_modalidade_inelegivel", [v.rule_id for v in res.violations])

    def test_blocks_oracle_erp_proprietary_by_title_and_mandatory_desc(self):
        import hard_gate

        blocked_cases = [
            _base_remote_job(
                title="Analista de Integrações ERP Sênior (Oracle Fusion)",
                description="Atuação 100% remota em integrações corporativas e sustentação de rotinas.",
            ),
            _base_remote_job(
                title="Analista de Sistemas Corporativos",
                description=(
                    "Requisitos obrigatórios: Vivência sólida com Oracle Fusion Cloud ERP, "
                    "construção de integrações no OIC Gen3 e cargas via FBDI no Oracle."
                ),
            ),
            _base_remote_job(
                title="Analista de Sustentação N2",
                description="Requisitos obrigatórios: Suporte a Oracle Integration Cloud e cargas FBDI para módulos financeiros.",
            ),
            _base_remote_job(
                title="Analista de Aplicações Corporativas",
                description="Requisitos obrigatórios: Experiência com Oracle EBS e E-Business Suite.",
            ),
            _base_remote_job(
                title="Analista de Sistemas Corporativos",
                description="Requisitos obrigatórios: Atuação com OIC Gen3 e integrações REST.",
            ),
            _base_remote_job(
                title="Consultor Técnico JD Edwards",
                description="Sustentação de módulos financeiros e integrações corporativas.",
            ),
            _base_remote_job(
                title="Analista de Suporte NetSuite",
                description="Administração e sustentação de fluxos no ERP.",
            ),
        ]
        for job in blocked_cases:
            res = hard_gate.evaluate_hard_gate(job, self.profile, section="remoto_br", reference_date=self.ref_date)
            self.assertFalse(res.passed, f"Esperava bloqueio hc_erp_fiscal_contabil para: {job['title']} / {job['description']}")
            v = next(v for v in res.violations if v.rule_id == "hc_erp_fiscal_contabil")
            self.assertTrue(v.span.strip())

    def test_allows_sql_oracle_database_plsql_and_desirable_oracle_fusion(self):
        import hard_gate

        safe_cases = [
            _base_remote_job(
                title="Analista de Suporte N2 - SQL / Oracle",
                description=(
                    "Atuação 100% remota em suporte N2 e sustentação de sistemas financeiros. "
                    "Requisitos obrigatórios: Consultas investigativas em SQL / Oracle, Oracle Database, "
                    "leitura de pacotes PL/SQL, APIs REST, Splunk e ITIL."
                ),
            ),
            _base_remote_job(
                title="Analista de Sustentação N2 - Pagamentos",
                description=(
                    "Requisitos obrigatórios: SQL / Oracle, Oracle Database, PL/SQL, APIs REST e gestão de incidentes.\n"
                    "Diferenciais:\n"
                    "- Conhecimento em Oracle Fusion Cloud ERP, Oracle Integration Cloud e OIC Gen3."
                ),
            ),
            _base_remote_job(
                title="Analista de Suporte Técnico N2",
                description=(
                    "Requisitos: Consultas SQL em Oracle Database, APIs REST e Datadog. "
                    "Desejável: vivência prévia com Oracle Fusion."
                ),
            ),
        ]
        for job in safe_cases:
            res = hard_gate.evaluate_hard_gate(job, self.profile, section="remoto_br", reference_date=self.ref_date)
            self.assertTrue(
                res.passed,
                f"SQL/Oracle Database ou Oracle Fusion apenas desejável não deve bloquear: {res.violations}",
            )

    def test_blocks_solfacil_cielo_hybrid_outside_jp_and_allows_remote_br_and_hybrid_jp(self):
        import hard_gate

        solfacil_hybrid = {
            "title": "Coordenador(a) de Gestão de Identidade e Suporte Técnico",
            "company": "Solfácil",
            "url": "https://solfacil.inhire.app/vagas/f763bf41-9b28-408d-b20e-fe14d96bd95a/coordenador-a-de-gestao-de-identidade-e-suporte-tecnico",
            "work_model": "hybrid",
            "city": "São Paulo, SP, BR",
            "location_complement": "3x por semana ao lado do metrô Faria Lima",
            "description": "Liderar a operação de Service Desk N1/N2, ITIL e Gestão de Identidade e Acessos.",
        }
        cielo_hybrid = {
            "title": "Analista de TEF Sênior",
            "company": "Cielo",
            "url": "https://cielo.inhire.app/tecnologia/vagas/2b0e5846-89c9-4d3d-b712-f4fca42d0c00/analista-de-tef-senior",
            "work_model": "hybrid",
            "city": "Barueri, SP, BR",
            "description": "Suporte técnico especializado N2/N3 em TEF, ISO 8583 e gestão de incidentes.",
        }
        solides_hybrid_or_remote = _base_remote_job(
            title="Dev Ops SR",
            description=(
                "Atuação em infraestrutura AWS e observabilidade. "
                "Nossa modalidade de atuação é híbrida ou remota a depender da necessidade."
            ),
        )
        # Complemento presencial 3x/semana sozinho deve barrar mesmo se work_model vier contaminado como remote
        complement_only = _base_remote_job(
            title="Coordenador(a) de Gestão de Identidade e Suporte Técnico",
            work_model="remote",
            city="São Paulo",
            location_complement="3x por semana ao lado do metrô Faria Lima",
            description="Liderar a operação de Service Desk N1/N2, ITIL e Gestão de Identidades.",
        )

        for blocked in (solfacil_hybrid, cielo_hybrid, solides_hybrid_or_remote, complement_only):
            res = hard_gate.evaluate_hard_gate(blocked, self.profile, section="remoto_br", reference_date=self.ref_date)
            self.assertFalse(res.passed, f"Esperava bloqueio hc_modalidade_inelegivel para {blocked['title']}")
            self.assertEqual(res.violations[0].rule_id, "hc_modalidade_inelegivel")

        hybrid_jp = {
            "title": "Analista de Suporte N2",
            "company": "Empresa JP",
            "url": "https://empresajp.inhire.app/vagas/11111111-1111-1111-1111-111111111111/suporte-n2",
            "work_model": "hybrid",
            "city": "João Pessoa, PB",
            "description": "Atuação híbrida 2x por semana em João Pessoa - PB para suporte N2 SQL e APIs.",
        }
        res_jp = hard_gate.evaluate_hard_gate(hybrid_jp, self.profile, section=None, reference_date=self.ref_date)
        self.assertTrue(res_jp.passed, f"Híbrida em João Pessoa deve passar: {res_jp.violations}")

        incomplete_remote = {
            "title": "Analista de Suporte N2",
            "company": "Empresa Sem Meta",
            "url": "https://semmeta.gupy.io/jobs/999001",
            "work_model": "",
            "city": "Brasil",
            "description": "Suporte técnico N2 em APIs REST, SQL Oracle e gestão de incidentes.",
        }
        res_inc = hard_gate.evaluate_hard_gate(incomplete_remote, self.profile, section=None, reference_date=self.ref_date)
        self.assertTrue(res_inc.passed, f"Remoto BR com metadado incompleto não deve cair: {res_inc.violations}")

    def test_blocks_ewave_cielo_text_hybrid_semipresencial_and_keeps_legit_remote_and_jp(self):
        import hard_gate

        ewave_text = _base_remote_job(
            title="Analista de TI - NOC (REMOTO)",
            work_model="remote",
            city="Brasil",
            description=(
                "Atuação em monitoramento NOC, SQL, Oracle e Jira. "
                "Número de vagas: 2 Lugar de trabalho: Indaiatuba, SP Regime de contratação de tipo Prestador "
                "Turnos do Folguista: 6x2, sendo 2 dias no turno 1."
            ),
        )
        cielo_text = _base_remote_job(
            title="Analista de TEF Sênior",
            work_model="remote",
            city="Brasil",
            description="Local: Barueri/SP. Modelo de trabalho: Híbrido para atuação em TEF e ISO 8583.",
        )
        modelo_hibrido_no_accent = _base_remote_job(
            title="Analista de Suporte Técnico N2",
            work_model="remote",
            city="Brasil",
            description="Modelo de trabalho: Hibrido com atuação em suporte de sistemas e SQL.",
        )
        english_hybrid = _base_remote_job(
            title="Technical Support Analyst",
            work_model="remote",
            city="Brasil",
            description="Hybrid, 3 days per week in office. Strong SQL and APIs troubleshooting.",
        )
        semipresencial = _base_remote_job(
            title="Analista de Sustentação N2",
            work_model="remote",
            city="Brasil",
            description="Regime semipresencial com plantão N2 e atendimento via Jira.",
        )
        local_sp_label = _base_remote_job(
            title="Analista de Suporte (REMOTO)",
            work_model="remote",
            city="Brasil",
            description="Local de trabalho: São Paulo/SP. Sustentação de sistemas e bancos SQL.",
        )
        indaiatuba_brasil_label = _base_remote_job(
            title="Analista de TI - NOC (REMOTO)",
            work_model="remote",
            city="Brasil",
            description="Lugar de trabalho: Indaiatuba, SP, Brasil. Turno 6x2.",
        )
        av_paulista_label = _base_remote_job(
            title="Analista de Suporte (REMOTO)",
            work_model="remote",
            city="Brasil",
            description="Local de trabalho: Av. Paulista, 1000 - São Paulo/SP.",
        )
        nuvem_plus_hybrid_sentence = _base_remote_job(
            title="Analista de Suporte N2",
            work_model="remote",
            city="Brasil",
            description="Suporte em nuvem híbrida. Trabalho híbrido em São Paulo.",
        )

        for blocked in (
            ewave_text,
            cielo_text,
            modelo_hibrido_no_accent,
            english_hybrid,
            semipresencial,
            local_sp_label,
            indaiatuba_brasil_label,
            av_paulista_label,
            nuvem_plus_hybrid_sentence,
        ):
            res = hard_gate.evaluate_hard_gate(blocked, self.profile, section="remoto_br", reference_date=self.ref_date)
            self.assertFalse(res.passed, f"Esperava bloqueio hc_modalidade_inelegivel para {blocked['description']}")
            self.assertEqual(res.violations[0].rule_id, "hc_modalidade_inelegivel")

        legit_cases = [
            ("Local de trabalho: Remoto.", None, "Brasil"),
            ("Local de trabalho: São Paulo - SP (100% remoto).", None, "Brasil"),
            ("Local de trabalho: Escritório virtual, se desejar atuar de casa.", None, "Brasil"),
            ("Nosso escritório fica em São Paulo. Vaga 100% remota.", None, "Brasil"),
            ("Atuação com hybrid cloud, hybrid IT e 100% remote (not hybrid) para todo o Brasil.", None, "Brasil"),
            ("Modelo de trabalho: Híbrido em João Pessoa - PB se necessário.", "grande_joao_pessoa", "João Pessoa"),
            ("Modelo de trabalho: Híbrido para atuação em suporte N2.", None, "João Pessoa"),
            ("Presencial em Cabedelo - PB com SQL e suporte N2.", None, "Brasil"),
            ("Híbrido em João Pessoa/PB com atendimento N2 e ITIL.", None, "Brasil"),
        ]
        for desc_ok, explicit_sec, city_val in legit_cases:
            job_ok = _base_remote_job(
                work_model="remote",
                city=city_val,
                description=desc_ok,
            )
            res_ok = hard_gate.evaluate_hard_gate(
                job_ok, self.profile, section=explicit_sec, reference_date=self.ref_date
            )
            self.assertTrue(res_ok.passed, f"Não deveria bloquear caso legítimo {desc_ok!r}: {res_ok.violations}")

    def test_allows_explicit_negated_hybrid_en_pt_without_opening_cross_clause_bypass(self):
        import hard_gate

        negated_ok = (
            ("Remote - not hybrid", "Vaga 100% remota no Brasil."),
            ("Analista de Suporte N2", "This is not a hybrid role, 100% remote across Brazil."),
            ("Analista de Suporte N2", "Work setup: non-hybrid, full remote position."),
            ("Analista de Suporte N2", "Atuação 100% remota: não é híbrido nem presencial."),
            ("Analista de Suporte N2", "Trabalho 100% remoto no Brasil, sem regime híbrido."),
            ("Analista de Suporte N2", "Modelo 100% remoto (não híbrido), sem modelo híbrido."),
            ("Analista de Suporte N2", "100% remota, nem presencial nem híbrida em São Paulo."),
            ("Analista de Suporte N2", "Atuação remota em TI. Trabalho presencial não é exigido."),
        )
        for title, desc in negated_ok:
            job = _base_remote_job(title=title, work_model="remote", city="Brasil", description=desc)
            res = hard_gate.evaluate_hard_gate(job, self.profile, section="remoto_br", reference_date=self.ref_date)
            self.assertTrue(res.passed, f"Negação explícita não deveria bloquear ({title} | {desc}): {res.violations}")

        cross_clause_must_block = (
            ("Analista de Suporte N2", "Esta não é uma vaga para front-end, modelo de trabalho: híbrido em SP."),
            ("Analista de Suporte N2", "Trabalho presencial não é exigido na entrevista, mas atuação em regime híbrido 3x por semana."),
            ("Analista de Suporte N2", "Atendimento remoto nos chamados; work is hybrid, not fully remote."),
            ("Analista de Suporte N2", "Não é presencial na sede A. Local: Barueri/SP. Modelo de trabalho: Híbrido."),
            ("Analista de Suporte N2", "Não é presencial e modelo híbrido em São Paulo."),
            ("Analista de Suporte N2", "Sem regime presencial: modelo híbrido em São Paulo."),
            ("Analista de Suporte N2", "Vaga não presencial - atuação híbrida em São Paulo."),
            ("Analista de Suporte N2", "Não é presencial e exige 3x por semana no escritório."),
            ("Analista de Suporte N2", "Sem trabalho presencial e com modelo híbrido em São Paulo."),
            ("Analista de Suporte N2", "No on-site work and hybrid model in Chicago."),
            ("Analista de Suporte N2", "Modelo híbrido não é exigido apenas em projetos internos."),
        )
        for title, desc in cross_clause_must_block:
            job = _base_remote_job(title=title, work_model="remote", city="Brasil", description=desc)
            res = hard_gate.evaluate_hard_gate(job, self.profile, section="remoto_br", reference_date=self.ref_date)
            self.assertFalse(res.passed, f"Híbrido afirmado com negação em outra cláusula deve bloquear: {desc}")
            self.assertEqual(res.violations[0].rule_id, "hc_modalidade_inelegivel")

    def test_blocks_linkedin_non_pb_city_without_remote_confirmation_and_allows_verified_cases(self):
        import hard_gate

        abc_desc = (
            "ESPECIALISTA DE SRE - SUSTENTAÇÃO Banco ABC Brasil São Paulo, SP. "
            "Buscamos um(a) Especialista em Sustentação de Infraestrutura para atuar com AWS, "
            "Linux, observabilidade e incidentes N1/N2. "
            "Benefícios: Vale Refeição; Auxílio Home Office; Auxílio Infraestrutura para Home Office; "
            "TotalPass; Day Off anual. "
            + ("Experiência em operação crítica de serviços financeiros. " * 10)
        )
        abc_job = _base_remote_job(
            title="ESPECIALISTA DE SRE - SUSTENTAÇÃO",
            company="Banco ABC Brasil",
            url="https://www.linkedin.com/jobs/view/4475733232",
            source="linkedin",
            work_model="remote",
            city="São Paulo, São Paulo, Brazil",
            description=abc_desc,
            enrichment_method="html-text",
        )
        res_abc = hard_gate.evaluate_hard_gate(
            abc_job, self.profile, section="remoto_br", reference_date=self.ref_date
        )
        self.assertFalse(res_abc.passed, f"Banco ABC LinkedIn SP sem confirmação remota deveria bloquear: {res_abc}")
        self.assertEqual(res_abc.violations[0].rule_id, "hc_modalidade_inelegivel")

        # 1. LinkedIn SP com texto remoto inequívoco -> PASSA
        li_unequiv = _base_remote_job(
            title="Analista de Suporte N2",
            company="Fintech SP",
            url="https://www.linkedin.com/jobs/view/9990001112",
            source="linkedin",
            work_model="remote",
            city="São Paulo, São Paulo, Brazil",
            description="Vaga 100% remota no Brasil. " + abc_desc,
            enrichment_method="html-text",
        )
        self.assertTrue(
            hard_gate.evaluate_hard_gate(li_unequiv, self.profile, section="remoto_br", reference_date=self.ref_date).passed
        )

        # 2. LinkedIn SP com confirmação json-ld TELECOMMUTE -> PASSA
        li_jsonld = _base_remote_job(
            title="Analista de Suporte N2",
            company="Fintech SP",
            url="https://www.linkedin.com/jobs/view/9990001113",
            source="linkedin",
            work_model="remote",
            city="São Paulo, São Paulo, Brazil",
            description=abc_desc,
            enrichment_method="json-ld",
            modality_confirmed_by_source=True,
        )
        self.assertTrue(
            hard_gate.evaluate_hard_gate(li_jsonld, self.profile, section="remoto_br", reference_date=self.ref_date).passed
        )

        # 2b. LinkedIn SP com json-ld SEM TELECOMMUTE (modality_confirmed_by_source=False) -> BLOQUEIA
        li_jsonld_unconfirmed = _base_remote_job(
            title="Analista de Suporte N2",
            company="Fintech SP",
            url="https://www.linkedin.com/jobs/view/9990001116",
            source="jobspy_linkedin",
            work_model="remote",
            city="São Paulo, São Paulo, Brazil",
            description=abc_desc,
            enrichment_method="json-ld",
            modality_confirmed_by_source=False,
        )
        self.assertFalse(
            hard_gate.evaluate_hard_gate(li_jsonld_unconfirmed, self.profile, section="remoto_br", reference_date=self.ref_date).passed
        )

        # 2c. Cidade com negacao explícita ("São Paulo, SP (não remoto)") não é genérica/remota
        li_neg_city = _base_remote_job(
            title="Analista de Suporte N2",
            company="Fintech SP",
            url="https://www.linkedin.com/jobs/view/9990001117",
            source="linkedin",
            work_model="remote",
            city="São Paulo, SP (não remoto)",
            description=abc_desc,
            enrichment_method="html-text",
        )
        self.assertFalse(
            hard_gate.evaluate_hard_gate(li_neg_city, self.profile, section="remoto_br", reference_date=self.ref_date).passed
        )

        # 2d. Rótulo explícito "Modalidade: Remoto." -> PASSA
        li_label = _base_remote_job(
            title="Analista de Suporte N2",
            company="Fintech SP",
            url="https://www.linkedin.com/jobs/view/9990001118",
            source="linkedin",
            work_model="remote",
            city="São Paulo, São Paulo, Brazil",
            description="Modalidade: Remoto. " + abc_desc,
            enrichment_method="html-text",
        )
        self.assertTrue(
            hard_gate.evaluate_hard_gate(li_label, self.profile, section="remoto_br", reference_date=self.ref_date).passed
        )

        # 3. LinkedIn na Grande João Pessoa/PB -> PASSA
        li_jp = _base_remote_job(
            title="Analista de Suporte N2",
            company="Tech JP",
            url="https://www.linkedin.com/jobs/view/9990001114",
            source="linkedin",
            work_model="hybrid",
            city="João Pessoa, PB",
            description=abc_desc,
            enrichment_method="html-text",
        )
        self.assertTrue(
            hard_gate.evaluate_hard_gate(li_jp, self.profile, section="grande_joao_pessoa", reference_date=self.ref_date).passed
        )

        # 4. LinkedIn pré-enriquecimento com descrição curta (< 400 chars) -> PASSA para não matar antes do fetch
        li_short = _base_remote_job(
            title="Analista de Suporte N2",
            company="Fintech SP",
            url="https://www.linkedin.com/jobs/view/9990001115",
            source="linkedin",
            work_model="remote",
            city="São Paulo, São Paulo, Brazil",
            description="Sustentação de sistemas N2 e SQL.",
            enrichment_method="",
        )
        self.assertTrue(
            hard_gate.evaluate_hard_gate(li_short, self.profile, section="remoto_br", reference_date=self.ref_date).passed
        )


if __name__ == "__main__":
    unittest.main()
