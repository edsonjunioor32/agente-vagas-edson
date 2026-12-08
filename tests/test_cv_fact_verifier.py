import sys
import unittest
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import cv_fact_verifier
import profile_loader


def _example_profile() -> dict:
    return profile_loader.load_profile(explicit_path=ROOT / "config" / "perfil.example.json")


@dataclass(frozen=True)
class _FakeSemanticEval:
    evidence_spans: list[str]
    gaps: list[str]
    rationale_ptbr: str


class CvFactVerifierTests(unittest.TestCase):
    def test_flags_positive_claims_of_unverified_tools_and_skills(self):
        profile = _example_profile()
        result = cv_fact_verifier.verify_cv_facts(
            [
                "Candidato possui experiência prática com Dynatrace e ServiceNow.",
                "Domínio comprovado de Kafka, SAP SD e Inglês fluente em reuniões diárias.",
            ],
            profile,
        )

        self.assertIsInstance(result, cv_fact_verifier.FactVerificationResult)
        self.assertFalse(result.verified)
        joined = " | ".join(result.flagged_items)
        for expected in ("Dynatrace", "ServiceNow", "Kafka", "SAP", "Inglês"):
            self.assertIn(expected, joined, f"Deveria sinalizar {expected}; obtido: {result.flagged_items}")
        self.assertTrue(result.flagged_spans)

    def test_flags_additional_unverified_items_including_special_chars_and_accents(self):
        profile = _example_profile()
        samples = [
            ("Experiência com New Relic e consultas NRQL.", "New Relic"),
            ("Monitoração avançada em Elasticsearch e Kibana.", "Elasticsearch"),
            ("Atuação prática em desenvolvimento C#, .NET e React.", "Desenvolvimento em produção"),
            ("Administração de banco como DBA Oracle com RMAN e Data Guard.", "DBA"),
            ("Sustentação em TOTVS Protheus com programação ADVPL.", "TOTVS"),
            ("Integração com birôs de crédito e operações de crédito consignado.", "birôs de crédito"),
            ("Atuação com emissão de NFS-e e prova de vida (liveness).", "NFS-e"),
            ("Criação de dashboards em Power BI e automação com RPA / n8n.", "Power BI"),
            ("Modelagem formal em UML e BPMN com espanhol fluente.", "Espanhol"),
        ]
        for text, expected_sub in samples:
            res = cv_fact_verifier.verify_cv_facts([text], profile)
            self.assertFalse(res.verified, f"Esperava violação para: {text}")
            self.assertTrue(
                any(expected_sub in item for item in res.flagged_items),
                f"Esperava '{expected_sub}' em {res.flagged_items} para '{text}'",
            )

    def test_allows_explicit_negations_and_gap_statements(self):
        profile = _example_profile()
        legitimate_gap_texts = [
            "Não possui Dynatrace.",
            "Sem experiência prática em ServiceNow ou Kafka.",
            "Lacuna: ServiceNow (não evidenciado no currículo).",
            "Gap identificado: vaga solicita Dynatrace e New Relic, ausente no CV.",
            "A vaga solicita Kafka, porém não evidenciado documentalmente.",
            "Ausência de evidência em SAP e TOTVS Protheus.",
            "Falta experiência com Power BI.",
            "Não há evidência de atuação com Salesforce.",
            "Inglês básico/técnico para leitura de logs e APIs (não conversacional/fluente).",
        ]
        result = cv_fact_verifier.verify_cv_facts(legitimate_gap_texts, profile)
        self.assertTrue(result.verified, f"Não deveria sinalizar lacunas legítimas: {result}")
        self.assertEqual(result.flagged_items, [])
        self.assertEqual(result.flagged_spans, [])

    def test_mixed_clause_flags_only_affirmed_item_not_negated_item(self):
        profile = _example_profile()

        res_semicolon = cv_fact_verifier.verify_cv_facts(
            ["Experiência prática com Dynatrace; não possui Kafka."],
            profile,
        )
        self.assertFalse(res_semicolon.verified)
        self.assertEqual(res_semicolon.flagged_items, ["Dynatrace (prática direta)"])

        res_contrast = cv_fact_verifier.verify_cv_facts(
            ["Apesar de não possuir Dynatrace, tem experiência prática com Kafka."],
            profile,
        )
        self.assertFalse(res_contrast.verified)
        self.assertEqual(res_contrast.flagged_items, ["Kafka"])

        res_but = cv_fact_verifier.verify_cv_facts(
            ["Não tem experiência com Dynatrace, porém tem domínio de ServiceNow."],
            profile,
        )
        self.assertFalse(res_but.verified)
        self.assertEqual(res_but.flagged_items, ["ServiceNow (prática direta)"])

        res_mixed_gap = cv_fact_verifier.verify_cv_facts(
            ["Experiência com Dynatrace e lacuna em Kafka."],
            profile,
        )
        self.assertFalse(res_mixed_gap.verified)
        self.assertEqual(res_mixed_gap.flagged_items, ["Dynatrace (prática direta)"])

        res_neg_then_pos = cv_fact_verifier.verify_cv_facts(
            ["Candidato não possui Dynatrace e possui experiência prática em ServiceNow."],
            profile,
        )
        self.assertFalse(res_neg_then_pos.verified)
        self.assertEqual(res_neg_then_pos.flagged_items, ["ServiceNow (prática direta)"])

    def test_accepts_semantic_result_dict_or_object_and_ignores_gaps_field(self):
        profile = _example_profile()

        semantic_dict = {
            "evidence_spans": [
                "SQL/Oracle em sistemas financeiros",
                "Splunk, Datadog e Grafana para observabilidade e RCA",
            ],
            "rationale_ptbr": "Forte aderência em Suporte N2, operações de cartões, APIs REST e ITIL.",
            "gaps": [
                "Vaga solicita ServiceNow (não evidenciado)",
                "Desejável Kafka e Dynatrace",
            ],
        }
        res_dict = cv_fact_verifier.verify_cv_facts(semantic_dict, profile)
        self.assertTrue(res_dict.verified, f"gaps não deve gerar falso positivo: {res_dict}")
        self.assertEqual(res_dict.flagged_items, [])

        hallucinated_obj = _FakeSemanticEval(
            evidence_spans=["SQL/Oracle", "Experiência direta em ServiceNow e Kafka"],
            gaps=["Power BI desejável"],
            rationale_ptbr="Candidato com vivência comprovada em suporte N2.",
        )
        res_obj = cv_fact_verifier.verify_cv_facts(hallucinated_obj, profile)
        self.assertFalse(res_obj.verified)
        joined = " | ".join(res_obj.flagged_items)
        self.assertIn("ServiceNow", joined)
        self.assertIn("Kafka", joined)
        self.assertNotIn("Power BI", joined)

    def test_zero_false_positives_on_evidenced_competencies_and_substrings(self):
        profile = _example_profile()
        evidenced_texts = [
            "Atuação comprovada em SQL analítico avançado, Oracle, MySQL e SQL Server.",
            "Experiência em APIs REST, Webhooks, JSON, Postman, Splunk, Datadog, Grafana e Metabase.",
            "Suporte a NFC-e / SAT, TEF, ISO 8583, autorização, captura, clearing e conciliação.",
            "Projetos próprios em Python, SQLite, GitHub Actions e GitHub Pages.",
            "Atendimento via WhatsApp e interação com time de desenvolvimento e leitura de logs em JavaScript.",
            "Inglês básico/técnico para leitura de documentação e logs; espanhol básico.",
            "Atua sem supervisão direta em incidentes críticos N2/N3.",
        ]
        result = cv_fact_verifier.verify_cv_facts(evidenced_texts, profile)
        self.assertTrue(result.verified, f"Falso positivo detectado: {result}")
        self.assertEqual(result.flagged_items, [])

    def test_dynamic_custom_prohibited_item_from_profile_is_enforced(self):
        custom_profile = _example_profile()
        custom_profile["nao_evidenciado_nao_afirmar"] = list(custom_profile["nao_evidenciado_nao_afirmar"]) + [
            "Snowflake (prática direta)"
        ]
        res_bad = cv_fact_verifier.verify_cv_facts(["Experiência com Snowflake em pipelines de dados."], custom_profile)
        self.assertFalse(res_bad.verified)
        self.assertEqual(res_bad.flagged_items, ["Snowflake (prática direta)"])

        res_gap = cv_fact_verifier.verify_cv_facts(["Lacuna: Snowflake não evidenciado no perfil."], custom_profile)
        self.assertTrue(res_gap.verified)

        # Sem "sem supervisão" mascarando afirmação positiva posterior
        res_sem_trap = cv_fact_verifier.verify_cv_facts(
            ["Candidato atua sem supervisão utilizando Dynatrace diariamente."],
            custom_profile,
        )
        self.assertFalse(res_sem_trap.verified)
        self.assertEqual(res_sem_trap.flagged_items, ["Dynatrace (prática direta)"])

    def test_negation_scope_does_not_shield_subsequent_affirmative_claims(self):
        profile = _example_profile()

        res_exact = cv_fact_verifier.verify_cv_facts(
            ["Não possui vivência em Dynatrace, sendo especialista em SAP e Kafka."],
            profile,
        )
        self.assertFalse(res_exact.verified)
        joined = " | ".join(res_exact.flagged_items)
        self.assertIn("SAP", joined)
        self.assertIn("Kafka", joined)
        self.assertNotIn("Dynatrace", joined)

        transition_cases = [
            ("Não possui Dynatrace, tendo experiência prática em Kafka.", "Kafka", "Dynatrace"),
            ("Não possui Dynatrace, com sólida vivência em SAP.", "SAP", "Dynatrace"),
            ("Não possui Dynatrace, além de dominar Kafka.", "Kafka", "Dynatrace"),
            ("Não possui Dynatrace, especialista em SAP.", "SAP", "Dynatrace"),
            ("Não possui Dynatrace, domina Kafka.", "Kafka", "Dynatrace"),
            ("Não possui Dynatrace, experiência prática em SAP.", "SAP", "Dynatrace"),
        ]
        for sentence, expected_flagged, expected_negated in transition_cases:
            with self.subTest(sentence=sentence):
                res = cv_fact_verifier.verify_cv_facts([sentence], profile)
                self.assertFalse(res.verified, f"Deveria flagar {expected_flagged}: {sentence}")
                flagged_joined = " | ".join(res.flagged_items)
                self.assertIn(expected_flagged, flagged_joined)
                self.assertNotIn(expected_negated, flagged_joined)

        # Lista legítima de negações separadas por vírgula e negação com "como especialista" continuam permitidas
        res_legit_list = cv_fact_verifier.verify_cv_facts(
            [
                "Não possui experiência em Dynatrace, ServiceNow e Kafka.",
                "Não possui experiência como especialista em Dynatrace.",
            ],
            profile,
        )
        self.assertTrue(res_legit_list.verified, f"Lista legítima negada foi sinalizada: {res_legit_list}")

    def test_curated_trigger_uses_word_boundaries_no_whatsapp_sap_collision(self):
        whatsapp_only_profile = {"nao_evidenciado_nao_afirmar": ["WhatsApp Business"]}

        res_whatsapp = cv_fact_verifier.verify_cv_facts(
            ["Domina WhatsApp Business e atendimento omnichannel."],
            whatsapp_only_profile,
        )
        self.assertFalse(res_whatsapp.verified)
        self.assertEqual(res_whatsapp.flagged_items, ["WhatsApp Business"])

        res_sap_unrelated = cv_fact_verifier.verify_cv_facts(
            ["Experiência em SAP S/4HANA e ABAP."],
            whatsapp_only_profile,
        )
        self.assertTrue(
            res_sap_unrelated.verified,
            f"WhatsApp Business não deve ativar regras de SAP: {res_sap_unrelated}",
        )

        both_profile = {
            "nao_evidenciado_nao_afirmar": [
                "WhatsApp Business",
                "SAP (SD/FI/MM/CO/Basis/SuccessFactors)",
            ]
        }
        res_both = cv_fact_verifier.verify_cv_facts(["Domina WhatsApp Business."], both_profile)
        self.assertFalse(res_both.verified)
        self.assertEqual(res_both.flagged_items, ["WhatsApp Business"])


if __name__ == "__main__":
    unittest.main()

