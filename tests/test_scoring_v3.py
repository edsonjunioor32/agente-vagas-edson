import copy
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import cv_fact_verifier
import profile_loader


def _example_profile() -> dict:
    return profile_loader.load_profile(explicit_path=ROOT / "config" / "perfil.example.json")


class ScoringV3Tests(unittest.TestCase):
    def setUp(self):
        self.profile = _example_profile()

    def test_empty_or_short_description_never_inflates_above_conservative_cap(self):
        import scoring_v3

        empty_job = {
            "title": "Analista de Suporte à Aplicações N2",
            "company": "Fintech Exemplo",
            "work_model": "remote",
            "city": "Brasil",
            "description": "",
            "skills": [],
            "seniority": "",
            "categories": [],
        }
        score, reasons = scoring_v3.score_deterministic_v3(empty_job, self.profile)

        self.assertLessEqual(score, 45, f"Descrição vazia sem skills deve ficar <= 45; obtido {score}")
        self.assertLess(empty_job["coverage"], 50)
        self.assertEqual(empty_job["score"], score)
        self.assertEqual(empty_job["score_method"], "radar_v3_deterministic")
        self.assertIn(empty_job["track_winner"], {"A", "B", "C"})
        self.assertTrue(
            any("descrição" in r.lower() for r in reasons),
            f"reasons deve sinalizar ausência de descrição: {reasons}",
        )

        short_with_skills_job = {
            "title": "Analista de Suporte N2 - Cartões",
            "company": "Fintech Exemplo",
            "work_model": "remote",
            "city": "Brasil",
            "description": "Vaga remota para suporte N2 com SQL.",
            "skills": ["SQL", "Oracle", "APIs REST", "Splunk"],
            "seniority": "Pleno",
        }
        short_score, _ = scoring_v3.score_deterministic_v3(short_with_skills_job, self.profile)
        self.assertLessEqual(short_score, 55, f"Descrição < 120 chars nunca deve atingir >= 70; obtido {short_score}")

    def test_strong_full_description_scores_above_70_and_populates_contract_fields(self):
        import scoring_v3

        strong_job = {
            "title": "Analista de Suporte N2 - Operações de Cartões",
            "company": "Fintech Exemplo",
            "work_model": "remote",
            "city": "Brasil",
            "section": "remoto_br",
            "seniority": "Pleno",
            "skills": ["SQL", "Oracle", "APIs REST", "Splunk", "ITIL"],
            "description": (
                "Buscamos Analista de Suporte Técnico N2 para atuação 100% remota em operações de cartões "
                "e meios de pagamento. Principais atividades: investigação de incidentes em autorização, "
                "captura, clearing e conciliação Visa/Mastercard/Elo, faturas e embossing; "
                "análise com SQL e Oracle; consumo e testes de APIs REST, Webhooks e JSON com Postman; "
                "monitoramento em Splunk e Datadog; análise de causa raiz (RCA), gestão de SLA, ITIL v3 e Jira. "
                "Diferenciais: conhecimento em Kafka e Dynatrace. "
                + ("Atendimento estruturado em níveis de escalonamento e conformidade operacional. " * 20)
            ),
        }
        score, reasons = scoring_v3.score_deterministic_v3(strong_job, self.profile)

        self.assertGreaterEqual(score, 70, f"Vaga altamente aderente deveria atingir >= 70; obtido {score} ({reasons})")
        self.assertGreaterEqual(strong_job["coverage"], 80)
        self.assertEqual(strong_job["score_method"], "radar_v3_deterministic")
        self.assertEqual(strong_job["track_winner"], "A")
        self.assertEqual(set(strong_job["track_scores"].keys()), {"A", "B", "C"})
        self.assertEqual(strong_job["track_scores"]["A"], max(strong_job["track_scores"].values()))
        self.assertTrue(strong_job["matched_evidence"])
        self.assertTrue(strong_job["evidence_spans"])
        self.assertTrue(strong_job["cv_facts_verified"])

        # Gaps devem detectar itens de nao_evidenciado_nao_afirmar citados como diferenciais
        gaps_joined = " | ".join(strong_job["gaps"]).lower()
        self.assertIn("kafka", gaps_joined)
        self.assertIn("dynatrace", gaps_joined)

        # Nenhuma evidência afirmativa ou motivo pode violar verify_cv_facts
        verification = cv_fact_verifier.verify_cv_facts(
            {
                "evidence_spans": strong_job["evidence_spans"],
                "reasons": reasons,
            },
            self.profile,
        )
        self.assertTrue(verification.verified, f"Scoring determinístico não pode alucinar: {verification}")

    def test_select_best_track_differentiates_tracks_a_b_and_c(self):
        import scoring_v3

        job_a = {
            "title": "Analista de Operações de Cartões e Pagamentos",
            "work_model": "remote",
            "seniority": "Pleno",
            "description": (
                "Atuação em operações de cartões, ISO 8583, autorização, captura, clearing, "
                "conciliação Visa/Mastercard/Elo, faturas, embossing, BaaS, TEF e integrações de APIs REST."
            ),
        }
        winner_a, scores_a = scoring_v3.select_best_track_deterministic(job_a, self.profile)
        self.assertEqual(winner_a, "A", f"Esperava Trilha A; obtido {winner_a} ({scores_a})")

        job_b = {
            "title": "Especialista em Sustentação de Sistemas N2/N3",
            "work_model": "remote",
            "seniority": "Sênior",
            "description": (
                "Atuação sênior/especialista em sustentação de sistemas críticos N2/N3 em fintechs, "
                "análise de causa raiz (RCA) complexa, SQL analítico avançado em Oracle e SQL Server, "
                "sustentação de microsserviços, APIs REST, Splunk, Datadog, Grafana, liderança e mentoria técnica."
            ),
        }
        winner_b, scores_b = scoring_v3.select_best_track_deterministic(job_b, self.profile)
        self.assertEqual(winner_b, "B", f"Esperava Trilha B; obtido {winner_b} ({scores_b})")

        job_c = {
            "title": "Analista de Suporte N2 - Gestão de Incidentes e Aplicações",
            "work_model": "remote",
            "seniority": "Pleno",
            "description": (
                "Atuação direta em Suporte N2 e Application Support com foco em gestão de incidentes, "
                "ITSM (Jira, Zendesk, Freshdesk, Topdesk), ITIL v3, GMUD, controle de SLA, gestão de backlog, "
                "runbooks, atendimento técnico a clientes, testes e homologação de sistemas."
            ),
        }
        winner_c, scores_c = scoring_v3.select_best_track_deterministic(job_c, self.profile)
        self.assertEqual(winner_c, "C", f"Esperava Trilha C; obtido {winner_c} ({scores_c})")

    def test_profile_changes_directly_affect_score_and_matched_evidence(self):
        import scoring_v3

        job = {
            "title": "Analista de Suporte N2 - Operações de Cartões",
            "work_model": "remote",
            "seniority": "Pleno",
            "description": (
                "Suporte N2 remoto em operações de cartões, ISO 8583, autorização, clearing, "
                "conciliação Visa/Mastercard/Elo, SQL, Oracle, APIs REST, Webhooks, Postman, "
                "Splunk, Datadog, Jira, ITIL v3 e RCA."
            ),
        }

        score_full, _ = scoring_v3.score_deterministic_v3(dict(job), self.profile)

        stripped_profile = copy.deepcopy(self.profile)
        stripped_profile["competencias_evidenciadas"] = {
            "outra_area": ["Fotografia Digital", "Edição de Vídeo", "Design Gráfico"]
        }
        stripped_profile["experiencias_comprovadas"] = []
        stripped_profile["projetos_proprios"] = []
        stripped_profile["cargos_alvo_prioritarios"] = ["Editor de Vídeo Sênior"]

        job_stripped = dict(job)
        score_stripped, _ = scoring_v3.score_deterministic_v3(job_stripped, stripped_profile)

        self.assertGreater(
            score_full - score_stripped,
            30,
            f"Score deve refletir o perfil (cheio={score_full}, alterado={score_stripped})",
        )
        self.assertEqual(job_stripped["matched_evidence"], [])

        # Adicionar competência customizada no perfil deve pontuar em vaga correspondente
        custom_profile = copy.deepcopy(self.profile)
        custom_profile["competencias_evidenciadas"]["custom_domain"] = [
            "Open Finance Brasil",
            "Pix Automático",
            "Mensageria RabbitMQ",
        ]
        custom_job = {
            "title": "Analista de Suporte N2 - Open Finance",
            "work_model": "remote",
            "seniority": "Pleno",
            "description": (
                "Atuação 100% remota em suporte técnico N2 focado em Open Finance Brasil, "
                "Pix Automático, integrações de APIs REST e mensageria RabbitMQ, "
                "com análise de incidentes críticos, controle de SLA, documentação técnica "
                "e suporte contínuo a instituições participantes. "
                + ("Fluxos contínuos de triagem, registro e acompanhamento de rotinas operacionais. " * 22)
            ),
        }
        custom_score, _ = scoring_v3.score_deterministic_v3(custom_job, custom_profile)
        base_score, _ = scoring_v3.score_deterministic_v3(dict(custom_job), self.profile)
        self.assertGreater(custom_score, base_score)
        self.assertTrue(any("Open Finance" in e for e in custom_job["matched_evidence"]))

    def test_medium_short_description_under_180_without_skills_stays_capped_at_55(self):
        import scoring_v3

        medium_short_job = {
            "title": "Analista de Suporte N2 - Operações de Cartões",
            "work_model": "remote",
            "seniority": "Pleno",
            "skills": [],
            "description": (
                "Suporte técnico N2 focado em operações de cartões, SQL, APIs REST e gestão de incidentes "
                "com controle de SLA e atendimento a clientes corporativos."
            ),
        }
        self.assertGreaterEqual(len(medium_short_job["description"]), 120)
        self.assertLess(len(medium_short_job["description"]), 180)
        score, reasons = scoring_v3.score_deterministic_v3(medium_short_job, self.profile)
        self.assertLessEqual(score, 55)
        self.assertLess(medium_short_job["coverage"], 50)
        self.assertTrue(any("descrição curta" in r.lower() for r in reasons))

    def test_prescore_candidate_ranks_relevant_jobs_above_irrelevant_without_inflating(self):
        import scoring_v3

        target_job = {
            "title": "Analista de Suporte N2 - Pagamentos e APIs",
            "company": "Fintech Exemplo",
            "work_model": "remote",
            "skills": ["SQL", "APIs REST", "Splunk"],
            "description": "",
        }
        irrelevant_job = {
            "title": "Executivo de Vendas B2B",
            "company": "Varejo Exemplo",
            "work_model": "remote",
            "skills": ["CRM", "Prospecção"],
            "description": "",
        }

        s_target = scoring_v3.prescore_candidate(target_job, self.profile)
        s_irrelevant = scoring_v3.prescore_candidate(irrelevant_job, self.profile)

        self.assertGreater(s_target, s_irrelevant)
        self.assertLessEqual(s_target, 55, f"prescore sem descrição não pode inflar >= 70; obtido {s_target}")
        self.assertLessEqual(s_irrelevant, 25)

    def test_profile_min_score_and_off_target_long_description_cap(self):
        import scoring_v3

        self.assertEqual(scoring_v3.get_min_score_from_profile(self.profile), 70)

        marketing_job = {
            "title": "Gerente de Marketing Digital e Tráfego Pago",
            "company": "Agência Exemplo",
            "work_model": "remote",
            "seniority": "Sênior",
            "description": (
                "Responsável por campanhas de mídia paga, Google Ads, Meta Ads, SEO, "
                "produção de conteúdo para redes sociais, branding institucional, "
                "gestão de influenciadores e funil de aquisição B2C em todo o Brasil."
            ),
        }
        result = scoring_v3.evaluate_deterministic_v3(marketing_job, self.profile)
        self.assertLessEqual(result.score, 25)
        self.assertEqual(result.matched_evidence, [])
        payload = result.to_dict()
        self.assertEqual(payload["score_method"], "radar_v3_deterministic")
        self.assertTrue(payload["cv_facts_verified"])

    def test_detect_gaps_uses_word_boundary_matching_for_triggers(self):
        import scoring_v3

        custom_profile = copy.deepcopy(self.profile)
        custom_profile["nao_evidenciado_nao_afirmar"] = [
            "WhatsApp Business",
            "Intercomunicação",
            "DBaaS Gerenciado",
        ]
        # Contém aliases curados de sap/intercom/dba, mas nenhum dos itens reais acima
        job_unrelated = {
            "title": "Analista de Suporte N2",
            "work_model": "remote",
            "description": (
                "Vaga remota de suporte N2 mencionando ABAP, S/4HANA, Intercom, RMAN e Oracle RAC "
                "além de SQL, APIs REST e gestão de incidentes com SLA definido."
            ),
        }
        res = scoring_v3.evaluate_deterministic_v3(job_unrelated, custom_profile)
        self.assertEqual(
            res.gaps,
            [],
            f"Substring trigger ('sap' em 'whatsapp', 'intercom' em 'intercomunicacao', 'dba' em 'dbaas') não pode disparar gap falso: {res.gaps}",
        )

        # Quando a vaga menciona literalmente 'WhatsApp Business', o gap dinâmico funciona
        job_whatsapp = {
            "title": "Analista de Suporte N2",
            "work_model": "remote",
            "description": (
                "Atuação remota em suporte N2 com atendimento via WhatsApp Business, SQL, APIs REST "
                "e gestão de incidentes para clientes corporativos."
            ),
        }
        res_wa = scoring_v3.evaluate_deterministic_v3(job_whatsapp, custom_profile)
        self.assertTrue(any("WhatsApp Business" in g for g in res_wa.gaps), f"Esperava gap WhatsApp Business: {res_wa.gaps}")

    def test_compile_phrase_and_profile_extraction_are_lru_cached_and_respect_mutations(self):
        import scoring_v3

        self.assertTrue(hasattr(scoring_v3._compile_phrase, "cache_info"))
        self.assertTrue(hasattr(scoring_v3._compile_profile_competencies_cached, "cache_info"))
        self.assertTrue(hasattr(scoring_v3._compile_profile_gaps_cached, "cache_info"))

        scoring_v3._compile_phrase.cache_clear()
        scoring_v3._compile_profile_competencies_cached.cache_clear()
        scoring_v3._compile_profile_gaps_cached.cache_clear()

        p1 = scoring_v3._compile_phrase("apis rest")
        p2 = scoring_v3._compile_phrase("apis rest")
        self.assertIs(p1, p2)
        self.assertGreaterEqual(scoring_v3._compile_phrase.cache_info().hits, 1)

        profile_copy = copy.deepcopy(self.profile)
        for idx in range(3):
            job = {
                "title": f"Analista de Suporte N2 #{idx}",
                "work_model": "remote",
                "description": (
                    "Suporte técnico N2 com SQL, Oracle, APIs REST, Splunk, Datadog, ITIL, "
                    "e menção desejável a Kafka e ServiceNow."
                ),
            }
            scoring_v3.evaluate_deterministic_v3(job, profile_copy)

        self.assertGreaterEqual(scoring_v3._compile_profile_competencies_cached.cache_info().hits, 2)
        self.assertGreaterEqual(scoring_v3._compile_profile_gaps_cached.cache_info().hits, 2)

        # Mutação in-place do mesmo dict do perfil não pode servir cache obsoleto
        profile_copy["competencias_evidenciadas"]["custom_cache_check"] = ["Protocolo QuantumPay"]
        profile_copy["nao_evidenciado_nao_afirmar"].append("ZeppelinBI")
        mutated_job = {
            "title": "Analista de Suporte N2",
            "work_model": "remote",
            "description": (
                "Atuação remota em suporte N2 com Protocolo QuantumPay, SQL, APIs REST, "
                "gestão de incidentes e dashboards em ZeppelinBI."
            ),
        }
        res_mut = scoring_v3.evaluate_deterministic_v3(mutated_job, profile_copy)
        self.assertIn("Protocolo QuantumPay", res_mut.matched_evidence)
        self.assertTrue(any("ZeppelinBI" in g for g in res_mut.gaps))

    def test_off_profile_tech_and_business_roles_never_inflate_deterministically(self):
        import scoring_v3

        generic_rich_desc = (
            "Atuacao 100% remota no Brasil utilizando SQL, APIs REST, logs, monitoramento, "
            "observabilidade, Jira, gestao de incidentes, causa raiz, automacao, documentacao, "
            "mentoria tecnica e integracoes com equipes multidisciplinares. "
            + ("Acompanhamento de fluxos operacionais e conformidade tecnica em ambiente corporativo. " * 20)
        )
        off_profile_titles = [
            "Especialista Citrix (N3)",
            "Engenheiro de Dados SR - Líder Técnico",
            "Cientista de Dados Especialista - Prevenção à Fraude",
            "Analista de Operações de Marketing",
            "Analista de Sistemas ERP Sênior",
            "Especialista de Desenvolvimento (Engenharia Fintech)",
            "Especialista de Arquitetura II",
            "[Cyber] Especialista de Resposta a Incidentes - DFIR",
            "[Cyber] Coordenação em Operações de Segurança - SOC-MDR",
            "IAM Continuous Assurance Engineer (Brazil based only)",
            "AI Engineer | Remoto",
            "Staff AI Engineer – Forward Deployed (FDE)",
            "PMO Sênior de Projetos Estratégicos e Gestão da Mudança",
            "Sr Technical Product Manager",
            "Líder de Projetos Pleno - Dados",
            "Especialista de Negócios - Produtos Financeiros",
            "Associate de Gestão de Performance de Carteiras e Hedge",
            "Analista Sênior de Gestão | Soluções e Produtos Digitais",
            "Especialista de Prevenção à Fraude I",
            "Analista de dados/Gis - Especialista",
            "Analytics Engineer Pleno - CRM",
            "Customer Success Onboarding",
        ]
        for title in off_profile_titles:
            title_norm = scoring_v3._norm(title)
            res = scoring_v3.evaluate_deterministic_v3(
                {
                    "title": title,
                    "company": "Empresa Teste",
                    "work_model": "remote",
                    "city": "Brasil",
                    "description": generic_rich_desc,
                    "skills": ["SQL", "APIs REST", "Jira"],
                },
                self.profile,
            )
            if scoring_v3._is_non_target_role(title_norm, 0):
                self.assertLessEqual(
                    res.score,
                    25,
                    f"Cargo non_target não pode inflar > 25%: {title!r} recebeu {res.score}% ({res.reasons})",
                )
            else:
                self.assertLessEqual(
                    res.score,
                    62,
                    f"Cargo fora do perfil com requisitos fortes deve respeitar teto 62%: {title!r} recebeu {res.score}% ({res.reasons})",
                )
                self.assertLess(
                    res.score,
                    70,
                    f"Cargo fora do perfil não pode inflar >= 70%: {title!r} recebeu {res.score}% ({res.reasons})",
                )

        legit_titles = [
            "Pessoa Analista de Suporte Pleno",
            "Application Support Analyst",
            "Analista de Sustentação de Sistemas N2/N3",
            "Senior Developer Support Engineer",
            "Analista de Infraestrutura e Suporte",
        ]
        for title in legit_titles:
            res = scoring_v3.evaluate_deterministic_v3(
                {
                    "title": title,
                    "company": "Fintech Teste",
                    "work_model": "remote",
                    "city": "Brasil",
                    "description": generic_rich_desc,
                    "skills": ["SQL", "APIs REST", "Jira"],
                },
                self.profile,
            )
            self.assertGreaterEqual(
                res.score,
                70,
                f"Cargo aderente ao perfil não pode perder pontuação: {title!r} recebeu {res.score}% ({res.reasons})",
            )

    def test_is_non_target_role_covers_erp_variants_and_oracle_fusion_titles(self):
        import scoring_v3

        non_target_titles = [
            "Analista de Integrações ERP Sênior (Oracle Fusion)",
            "Analista de Sistemas ERP Sênior",
            "Consultor de Implantação ERP",
            "Especialista de Suporte ERP",
            "Analista de Sustentação ERP",
            "Consultor Oracle Cloud ERP",
            "Especialista Oracle Integration Cloud",
            "Analista OIC Gen3",
        ]
        for title in non_target_titles:
            title_norm = scoring_v3._norm(title)
            self.assertTrue(
                scoring_v3._is_non_target_role(title_norm, 0),
                f"_is_non_target_role deveria retornar True para {title!r}",
            )

        res_oracle_fusion = scoring_v3.evaluate_deterministic_v3(
            {
                "title": "Analista de Integrações ERP Sênior (Oracle Fusion)",
                "company": "Empresa Teste",
                "work_model": "remote",
                "city": "Brasil",
                "description": (
                    "Atuação 100% remota em integrações corporativas com Oracle Fusion Cloud ERP, "
                    "Oracle Integration Cloud, OIC Gen3, APIs REST, webhooks e logs."
                ),
            },
            self.profile,
        )
        self.assertLessEqual(res_oracle_fusion.score, 25)

        self.assertFalse(
            scoring_v3._is_non_target_role(scoring_v3._norm("Analista de Suporte N2 - SQL / Oracle"), 24)
        )

    def test_oracle_disambiguation_avoids_oracle_erp_while_matching_oracle_database(self):
        import scoring_v3

        profile_comps = scoring_v3._extract_profile_competencies(self.profile)

        # Texto que menciona apenas Oracle ERP proprietário NÃO pode casar "SQL / Oracle" nem "Oracle"
        erp_only_text = scoring_v3._norm(
            "Atuação com Oracle Fusion Cloud ERP, Oracle Integration Cloud, Oracle ERP, "
            "Oracle EBS, Oracle E-Business Suite, Oracle OIC, Oracle PeopleSoft, Oracle JD Edwards e Oracle NetSuite."
        )
        matched_erp, _ = scoring_v3._match_competencies(erp_only_text, profile_comps)
        self.assertNotIn("SQL / Oracle", matched_erp)
        self.assertNotIn("Oracle", matched_erp)
        self.assertNotIn("SQL / Oracle / MySQL / SQL Server", matched_erp)

        res_erp = scoring_v3.evaluate_deterministic_v3(
            {
                "title": "Analista de Suporte N2",
                "work_model": "remote",
                "description": (
                    "Atendimento a chamados corporativos no ambiente Oracle Fusion Cloud ERP e "
                    "integrações via Oracle Integration Cloud com monitoramento de filas e SLA."
                ),
            },
            self.profile,
        )
        self.assertNotIn("SQL / Oracle", res_erp.matched_evidence)
        self.assertNotIn("Oracle", res_erp.matched_evidence)

        # Texto com SQL / Oracle, Oracle Database, Oracle 19c e consultas em Oracle deve continuar dando match
        for db_phrase in (
            "SQL / Oracle",
            "Oracle Database",
            "Oracle 19c",
            "consultas em Oracle",
        ):
            db_text = scoring_v3._norm(f"Suporte N2 com {db_phrase} e APIs REST.")
            matched_db, _ = scoring_v3._match_competencies(db_text, profile_comps)
            self.assertIn(
                "SQL / Oracle",
                matched_db,
                f"Esperava match de 'SQL / Oracle' para {db_phrase!r}; obtido {matched_db}",
            )
            self.assertIn(
                "Oracle",
                matched_db,
                f"Esperava match de 'Oracle' para {db_phrase!r}; obtido {matched_db}",
            )

        res_db = scoring_v3.evaluate_deterministic_v3(
            {
                "title": "Analista de Suporte N2 - SQL / Oracle",
                "work_model": "remote",
                "description": (
                    "Atuação 100% remota em sustentação N2 com investigações em SQL / Oracle e Oracle Database, "
                    "testes de APIs REST, Splunk, Datadog, ITIL e gestão de incidentes com SLA."
                ),
            },
            self.profile,
        )
        self.assertIn("SQL / Oracle", res_db.matched_evidence)
        self.assertIn("Oracle", res_db.matched_evidence)

    def test_role_pts_zero_strong_requirements_unlocks_semantic_cap_62_and_passes_fact_check(self):
        import scoring_v3

        job_strong_0_gaps = {
            "title": "Analista Sênior de Gestão | Soluções e Produtos Digitais",
            "company": "Fintech Teste",
            "work_model": "remote",
            "city": "Brasil",
            "seniority": "Pleno",
            "skills": ["SQL", "APIs REST", "Jira"],
            "description": (
                "Atuação 100% remota no Brasil utilizando SQL, Oracle, APIs REST, Webhooks, "
                "Postman, Splunk, Datadog, ITIL v3, gestão de incidentes, análise de causa raiz (RCA), "
                "monitoramento, logs, observabilidade e automação com equipes multidisciplinares."
            ),
        }
        res_0 = scoring_v3.evaluate_deterministic_v3(job_strong_0_gaps, self.profile)
        self.assertGreaterEqual(len(res_0.matched_evidence), 6)
        self.assertEqual(len(res_0.gaps), 0)
        self.assertGreaterEqual(res_0.score, 55, f"Deveria liberar piso >= 55: {res_0.score} ({res_0.reasons})")
        self.assertLessEqual(res_0.score, 62, f"Deveria respeitar teto <= 62: {res_0.score} ({res_0.reasons})")
        self.assertLess(res_0.score, scoring_v3.DEFAULT_MIN_SCORE)
        self.assertIn(
            "Título fora dos cargos-alvo, mas requisitos fortes liberados para análise semântica (teto 62%)",
            res_0.reasons,
        )
        verification_0 = cv_fact_verifier.verify_cv_facts(
            {"evidence_spans": res_0.evidence_spans, "reasons": res_0.reasons},
            self.profile,
        )
        self.assertTrue(verification_0.verified, f"verify_cv_facts falhou: {verification_0}")

        job_strong_2_gaps = {
            "title": "Analista Sênior de Gestão | Soluções e Produtos Digitais",
            "company": "Fintech Teste",
            "work_model": "remote",
            "city": "Brasil",
            "seniority": "Pleno",
            "skills": ["SQL", "APIs REST", "Jira"],
            "description": (
                "Atuação 100% remota no Brasil utilizando SQL, Oracle, APIs REST, Webhooks, "
                "Postman, Splunk, Datadog, ITIL v3, gestão de incidentes e análise de causa raiz (RCA). "
                "Diferenciais desejáveis: Kafka e Dynatrace."
            ),
        }
        res_2 = scoring_v3.evaluate_deterministic_v3(job_strong_2_gaps, self.profile)
        self.assertGreaterEqual(len(res_2.matched_evidence), 6)
        self.assertEqual(len(res_2.gaps), 2)
        self.assertGreaterEqual(res_2.score, 55, f"Com 2 gaps ainda deve liberar >= 55: {res_2.score} ({res_2.reasons})")
        self.assertLessEqual(res_2.score, 62)
        verification_2 = cv_fact_verifier.verify_cv_facts(
            {"evidence_spans": res_2.evidence_spans, "reasons": res_2.reasons},
            self.profile,
        )
        self.assertTrue(verification_2.verified, f"verify_cv_facts falhou: {verification_2}")

    def test_role_pts_zero_weak_requirements_or_three_plus_gaps_stays_capped_at_45(self):
        import scoring_v3

        weak_job = {
            "title": "Analista Sênior de Gestão | Soluções e Produtos Digitais",
            "company": "Empresa Teste",
            "work_model": "remote",
            "city": "Brasil",
            "seniority": "Pleno",
            "skills": ["Jira", "Postman"],
            "description": (
                "Atuação 100% remota em rotinas operacionais de sistemas corporativos, "
                "acompanhamento de chamados no Jira e validação básica de requisições no Postman junto às áreas de negócio, "
                "alinhamento de demandas internas e elaboração de relatórios gerenciais periódicos."
            ),
        }
        res_weak = scoring_v3.evaluate_deterministic_v3(weak_job, self.profile)
        self.assertLess(len(res_weak.matched_evidence), 6)
        self.assertLess(res_weak.fit_points, 55)
        self.assertLessEqual(res_weak.score, 45, f"Requisitos fracos devem ficar <= 45: {res_weak.score} ({res_weak.reasons})")
        self.assertFalse(any("teto 62%" in r for r in res_weak.reasons))

        three_gaps_job = {
            "title": "Analista Sênior de Gestão | Soluções e Produtos Digitais",
            "company": "Empresa Teste",
            "work_model": "remote",
            "city": "Brasil",
            "seniority": "Pleno",
            "skills": ["SQL", "APIs REST", "Jira"],
            "description": (
                "Atuação 100% remota no Brasil utilizando SQL, Oracle, APIs REST, Webhooks, "
                "Postman, Splunk, Datadog, ITIL v3, gestão de incidentes e causa raiz (RCA). "
                "Requisitos adicionais: Kafka, Dynatrace e ServiceNow."
            ),
        }
        res_3gaps = scoring_v3.evaluate_deterministic_v3(three_gaps_job, self.profile)
        self.assertGreaterEqual(len(res_3gaps.matched_evidence), 6)
        self.assertGreaterEqual(len(res_3gaps.gaps), 3)
        self.assertLessEqual(res_3gaps.score, 45, f">= 3 gaps deve manter teto 45%: {res_3gaps.score} ({res_3gaps.reasons})")
        self.assertFalse(any("teto 62%" in r for r in res_3gaps.reasons))

    def test_non_target_pattern_stays_capped_at_25_even_with_strong_requirements(self):
        import scoring_v3

        non_target_strong = {
            "title": "AI Engineer | Remoto",
            "company": "Fintech Teste",
            "work_model": "remote",
            "city": "Brasil",
            "seniority": "Sênior",
            "skills": ["SQL", "APIs REST", "Jira"],
            "description": (
                "Atuação 100% remota no Brasil utilizando SQL, Oracle, APIs REST, Webhooks, "
                "Postman, Splunk, Datadog, ITIL v3, gestão de incidentes, análise de causa raiz (RCA), "
                "logs, observabilidade e automação sem nenhuma lacuna adicional."
            ),
        }
        res = scoring_v3.evaluate_deterministic_v3(non_target_strong, self.profile)
        self.assertGreaterEqual(len(res.matched_evidence), 6)
        self.assertEqual(len(res.gaps), 0)
        self.assertLessEqual(res.score, 25, f"non_target deve manter teto 25%: {res.score} ({res.reasons})")
        self.assertIn("Cargo fora das funções-alvo do perfil (teto conservador aplicado)", res.reasons)
        self.assertFalse(any("teto 62%" in r for r in res.reasons))

    def test_expanded_english_and_adjacent_roles_score_without_breaking_existing(self):
        import scoring_v3

        expanded_profile = copy.deepcopy(self.profile)
        expanded_roles = [
            "Technical Support Engineer / Support Analyst",
            "Production Support Analyst / TechOps Analyst",
            "Incident Manager / Problem Manager",
            "IT Support Specialist / Service Desk Analyst",
            "Payments Operations Analyst / Card Operations",
            "Integrations Support Analyst / API Support",
            "Analista Funcional de Sistemas (Sustentação)",
            "Analista de Monitoramento de Sistemas / NOC / Command Center",
        ]
        expanded_profile["cargos_alvo_prioritarios"].extend(expanded_roles)

        new_titles = [
            "Sr Staff Technical Incident Manager",
            "Technical Support Engineer",
            "Production Support Analyst",
            "IT Support Specialist",
            "Payments Operations Analyst",
            "Integrations Support Analyst",
            "Analista de Command Center",
            "NOC Analyst",
            "Analista Funcional de Sistemas",
            "Analista de Monitoramento de Sistemas",
        ]
        rich_desc = (
            "Atuação 100% remota no Brasil com SQL, Oracle, APIs REST, Webhooks, Postman, "
            "Splunk, Datadog, ITIL v3, Jira, gestão de incidentes e análise de causa raiz (RCA). "
            + ("Atuação alinhada aos procedimentos operacionais e acompanhamento contínuo de demandas. " * 22)
        )
        for title in new_titles:
            title_norm = scoring_v3._norm(title)
            role_pts, role_label = scoring_v3._role_score_from_profile(title_norm, expanded_profile)
            self.assertGreater(role_pts, 0, f"Novo cargo deveria pontuar: {title!r}")
            self.assertTrue(role_label)
            self.assertFalse(scoring_v3._is_non_target_role(title_norm))

            res = scoring_v3.evaluate_deterministic_v3(
                {
                    "title": title,
                    "company": "Fintech Teste",
                    "work_model": "remote",
                    "city": "Brasil",
                    "seniority": "Pleno",
                    "skills": ["SQL", "APIs REST", "Jira"],
                    "description": rich_desc,
                },
                expanded_profile,
            )
            self.assertGreaterEqual(res.score, 70, f"Novo cargo aderente deveria atingir >= 70: {title!r} -> {res.score}% ({res.reasons})")

        for existing_title in (
            "Analista de Suporte N2",
            "Application Support Analyst",
            "Analista de Operações de Cartões",
        ):
            title_norm = scoring_v3._norm(existing_title)
            base_pts, _ = scoring_v3._role_score_from_profile(title_norm, self.profile)
            expanded_pts, _ = scoring_v3._role_score_from_profile(title_norm, expanded_profile)
            self.assertGreaterEqual(expanded_pts, base_pts, f"Cargo existente perdeu pontuação: {existing_title!r}")
            self.assertGreaterEqual(expanded_pts, 24, f"Cargo existente com pontuação baixa: {existing_title!r}")

        # Regressão: títulos genéricos / outras carreiras DEVEM ficar com role_pts == 0 e nunca >= 70
        negative_regression_titles = [
            "Financial Analyst",
            "Business Analyst",
            "QA Analyst",
            "Operations Analyst",
            "IT Auditor",
            "IT Manager",
            "Production Manager",
            "Customer Service Representative",
            "Call Center Agent",
            "Service Delivery Manager",
            "Problem Solver",
            "Credit Card Fraud Analyst",
            "Analista Funcional Financeiro",
            "Analista Funcional de RH",
            "Analista de Monitoramento de Fraude",
            "Analista de Testes Automatizados",
        ]
        for neg_title in negative_regression_titles:
            title_norm = scoring_v3._norm(neg_title)
            role_pts, _ = scoring_v3._role_score_from_profile(title_norm, expanded_profile)
            self.assertEqual(
                role_pts,
                0,
                f"Título genérico/outra carreira não pode receber role_pts > 0: {neg_title!r} -> {role_pts}",
            )
            res_neg = scoring_v3.evaluate_deterministic_v3(
                {
                    "title": neg_title,
                    "company": "Empresa Teste",
                    "work_model": "remote",
                    "city": "Brasil",
                    "seniority": "Pleno",
                    "skills": ["SQL", "APIs REST", "Jira"],
                    "description": rich_desc,
                },
                expanded_profile,
            )
            if scoring_v3._is_non_target_role(title_norm):
                self.assertLessEqual(
                    res_neg.score,
                    25,
                    f"non_target deveria ficar <= 25: {neg_title!r} -> {res_neg.score}% ({res_neg.reasons})",
                )
            else:
                self.assertLessEqual(
                    res_neg.score,
                    62,
                    f"Cargo fora do perfil deveria respeitar teto <= 62: {neg_title!r} -> {res_neg.score}% ({res_neg.reasons})",
                )
            self.assertLess(
                res_neg.score,
                70,
                f"Cargo fora do perfil nunca pode atingir >= 70: {neg_title!r} -> {res_neg.score}%",
            )

        # Short description com role_pts == 0 e requisitos fortes não deve emitir reason de liberação semântica
        short_strong = scoring_v3.evaluate_deterministic_v3(
            {
                "title": "Service Delivery Manager",
                "work_model": "remote",
                "skills": ["SQL", "Oracle", "APIs REST", "Splunk", "Datadog", "ITIL"],
                "description": "Atuação remota com SQL, Oracle, APIs REST, Splunk, Datadog e ITIL.",
            },
            expanded_profile,
        )
        self.assertLess(len("Atuação remota com SQL, Oracle, APIs REST, Splunk, Datadog e ITIL."), 120)
        self.assertLessEqual(short_strong.score, 55)
        self.assertFalse(any("teto 62%" in r for r in short_strong.reasons))

        # Cargo non_target continua bloqueado mesmo após expansão
        pm_res = scoring_v3.evaluate_deterministic_v3(
            {
                "title": "Sr Technical Product Manager",
                "work_model": "remote",
                "description": rich_desc,
                "skills": ["SQL", "APIs REST", "Jira"],
            },
            expanded_profile,
        )
        self.assertLessEqual(pm_res.score, 25)

    def test_recalibracao_b_dedup_mod6_short_desc_cap69_and_exec_cap25(self):
        import scoring_v3

        # 1. Dedup: citar apenas "SQL" + "Liderança" + "RCA" não pode multiplicar para 8+ hits
        dedup_job = {
            "title": "Analista Funcional",
            "company": "DedupCo",
            "work_model": "remote",
            "city": "Brasil",
            "section": "remoto_br",
            "description": (
                "Atuação remota com consultas SQL, liderança técnica e análise de causa raiz (RCA). "
                + ("Contexto operacional de sustentação corporativa sem novos requisitos técnicos. " * 25)
            ),
        }
        res_dedup = scoring_v3.evaluate_deterministic_v3(dedup_job, self.profile)
        stems = scoring_v3._unique_competency_stems(res_dedup.matched_evidence)
        self.assertEqual(stems.count("sql"), 1, f"SQL não deve contar múltiplas vezes: {stems}")
        self.assertEqual(stems.count("lideranca"), 1, f"Liderança não deve contar em duplicidade: {stems}")
        self.assertEqual(stems.count("rca"), 1, f"RCA não deve contar em duplicidade: {stems}")
        # Acrescentar variações redundantes de SQL/Liderança no texto não aumenta fit_points
        redundant_job = {
            **dedup_job,
            "description": dedup_job["description"] + " SQL Server PL/SQL queries SQL liderança.",
        }
        res_red = scoring_v3.evaluate_deterministic_v3(redundant_job, self.profile)
        self.assertEqual(res_red.fit_points, res_dedup.fit_points)

        # 2. Modalidade: mod 10 -> 6 em remoto_br, grande_joao_pessoa 5, outros/fallback 3
        self.assertEqual(scoring_v3._modality_points({"section": "remoto_br", "work_model": "remote"}), (6, True))
        self.assertEqual(scoring_v3._modality_points({"section": "grande_joao_pessoa", "work_model": "hybrid"}), (5, True))
        self.assertEqual(scoring_v3._modality_points({}), (3, False))

        # 2b. Dedup com fronteira de palavra não colide SQLite com SQL nem fabrica stem SQL para Oracle isolado
        self.assertEqual(scoring_v3._competency_stem("SQLite (projetos próprios)"), "sqlite")
        self.assertEqual(scoring_v3._competency_stem("Apigee"), "apigee")
        oracle_only = scoring_v3._unique_competency_stems(
            ["SQL / Oracle", "Oracle"],
            body_norm="atuacao com oracle database",
        )
        self.assertEqual(oracle_only, ["oracle"])

        # 2c. Boost role >= 16 (round * 1.25 até 34), sem boost para role < 16
        role_boosted = scoring_v3.evaluate_deterministic_v3(
            {
                "title": "Analista de Suporte N2 - Operações de Cartões",
                "work_model": "remote",
                "description": "Atuação remota em suporte técnico N2 com APIs REST. " + ("Contexto operacional contínuo. " * 60),
            },
            self.profile,
        )
        self.assertTrue(any("(34/34)" in r for r in role_boosted.reasons), role_boosted.reasons)
        raw_p, _ = scoring_v3._role_score_from_profile(
            scoring_v3._norm("Especialista de Engenharia e Suporte a Ferramentas Network"), self.profile
        )
        self.assertGreater(raw_p, 0)
        self.assertLess(raw_p, 16)
        unboosted_res = scoring_v3.evaluate_deterministic_v3(
            {
                "title": "Especialista de Engenharia e Suporte a Ferramentas Network",
                "work_model": "remote",
                "description": "Atuação remota com APIs REST. " + ("Contexto operacional contínuo. " * 60),
            },
            self.profile,
        )
        self.assertTrue(any(f"({raw_p}/34)" in r for r in unboosted_res.reasons), unboosted_res.reasons)

        # 3. Descrição curta (< 1800 chars) fica travada <= 69 para Gemini decidir; >= 1800 chars libera >= 70
        core_text = (
            "Buscamos Analista de Suporte Técnico N2 para operações de cartões e pagamentos. "
            "SQL, Oracle, APIs REST, Webhooks, Postman, Splunk, Datadog, Grafana, RCA, GMUD, ITIL v3, Jira e Zendesk."
        )
        short_desc = (core_text + " ") * 4  # < 1800 chars
        self.assertLess(len(short_desc), 1800)
        long_desc = short_desc + (" Detalhes adicionais de rotina N2/N3, runbooks e SLA de sustentação." * 20)
        self.assertGreaterEqual(len(long_desc), 1800)

        short_res = scoring_v3.evaluate_deterministic_v3(
            {
                "title": "Analista de Suporte N2 - Operações de Cartões",
                "company": "ShortDescCo",
                "work_model": "remote",
                "city": "Brasil",
                "section": "remoto_br",
                "seniority": "Pleno",
                "skills": ["SQL", "Oracle", "APIs REST", "Splunk", "ITIL"],
                "description": short_desc,
            },
            self.profile,
        )
        long_res = scoring_v3.evaluate_deterministic_v3(
            {
                "title": "Analista de Suporte N2 - Operações de Cartões",
                "company": "LongDescCo",
                "work_model": "remote",
                "city": "Brasil",
                "section": "remoto_br",
                "seniority": "Pleno",
                "skills": ["SQL", "Oracle", "APIs REST", "Splunk", "ITIL"],
                "description": long_desc,
            },
            self.profile,
        )
        self.assertLessEqual(short_res.score, 69, f"Descrição < 1800 chars deve ficar <= 69; obtido {short_res.score}")
        self.assertGreaterEqual(short_res.score, 55)
        self.assertGreaterEqual(long_res.score, 70, f"Descrição >= 1800 chars com match forte deve atingir >= 70; obtido {long_res.score}")

        # 4. Trava executiva Director / Head / VP / CISO em <= 25
        for exec_title in (
            "Director, Site Reliability Engineering",
            "Head de Operações",
            "VP of Engineering",
            "Chief Information Security Officer CISO",
        ):
            exec_res = scoring_v3.evaluate_deterministic_v3(
                {
                    "title": exec_title,
                    "company": "ExecCo",
                    "work_model": "remote",
                    "city": "Brasil",
                    "section": "remoto_br",
                    "seniority": "Senior",
                    "skills": ["SQL", "Oracle", "APIs REST", "Splunk", "ITIL"],
                    "description": long_desc,
                },
                self.profile,
            )
            self.assertLessEqual(exec_res.score, 25, f"Cargo executivo deve travar em <= 25: {exec_title} -> {exec_res.score}")

    def test_executive_cap_applies_only_to_title_core_and_matches_claude_probes(self):
        import scoring_v3

        long_desc = (
            "Atuação 100% remota no Brasil em Suporte Técnico N2/N3 e Sustentação de Sistemas "
            "com SQL analítico, Oracle, APIs REST, Webhooks, Splunk, Datadog, RCA, GMUD e ITIL v3. "
            + ("Processo estruturado de incidentes com runbooks e documentação técnica. " * 25)
        )
        # Os 14+ probes nao-executivos do veredito #2285: 0 falsos positivos permitidos
        non_exec_probes = (
            "Analista de Suporte N2 (reporta ao Head de Suporte)",
            "Analista de Suporte N2",
            "Coordenador de Suporte",
            "Supervisor de Suporte N2",
            "Gerente de Incidentes",
            "Chief of Staff",
            "Analista de Suporte - Headset e Periféricos",
            "Headhunter de TI",
            "Analista de Overhead de Custos",
            "Analista de Suporte N2 - Diretoria de Tecnologia",
            "Analista de Serviços de Diretório (AD)",
            "Analista de Serviços de Diretório (Active Directory)",
            "Analista de Suporte N2 - Cliente VP Bank",
            "Analista de Suporte N2 – Head Office",
            "Analista Cisco N2",
            "CISOmatic Support Analyst",
            "Analista de Suporte N2 para time do CIO",
            "Analista de Suporte N2 / Head Office",
            "Analista de Suporte N2 [reporta ao Head de Suporte]",
        )
        for title in non_exec_probes:
            norm_title = scoring_v3._norm(title)
            self.assertFalse(
                scoring_v3._is_non_target_role(norm_title),
                f"Falso positivo na trava executiva para probe: {title}",
            )
            res = scoring_v3.evaluate_deterministic_v3(
                {
                    "title": title,
                    "company": "ProbeCo",
                    "work_model": "remote",
                    "city": "Brasil",
                    "section": "remoto_br",
                    "seniority": "Pleno",
                    "skills": ["SQL", "Oracle", "APIs REST", "Splunk", "ITIL"],
                    "description": long_desc,
                },
                self.profile,
            )
            self.assertGreater(res.score, 25, f"Probe não-executivo não pode cair para <=25: {title} -> {res.score}")

        # Casos executivos reais no núcleo do título DEVEM travar em <= 25
        exec_titles = (
            "Director, Site Reliability Engineering",
            "Head de Suporte Técnico",
            "VP of Customer Support",
            "Chief Information Security Officer",
            "Diretor de Tecnologia",
            "Diretora de Suporte e Operações",
            "100% Remoto - Head de Operações",
            "[REMOTO] - Director of Support",
            "Chief Information & Security Officer",
            "CISO",
        )
        for title in exec_titles:
            norm_title = scoring_v3._norm(title)
            self.assertTrue(
                scoring_v3._is_non_target_role(norm_title),
                f"Esperava trava executiva no núcleo para: {title}",
            )
            res = scoring_v3.evaluate_deterministic_v3(
                {
                    "title": title,
                    "company": "ExecProbeCo",
                    "work_model": "remote",
                    "city": "Brasil",
                    "section": "remoto_br",
                    "seniority": "Senior",
                    "skills": ["SQL", "Oracle", "APIs REST", "Splunk", "ITIL"],
                    "description": long_desc,
                },
                self.profile,
            )
            self.assertLessEqual(res.score, 25, f"Título executivo real deve travar em <=25: {title} -> {res.score}")


if __name__ == "__main__":
    unittest.main()
