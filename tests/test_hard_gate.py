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


if __name__ == "__main__":
    unittest.main()
