#!/usr/bin/env python3
"""Verificador factual anti-alucinação (verify_cv_facts) do Radar v3."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class FactVerificationResult:
    verified: bool
    flagged_items: list[str]
    flagged_spans: list[str]


_AFFIRMATIVE_DICT_KEYS = (
    "evidence_spans",
    "rationale_ptbr",
    "reasons",
    "strengths",
    "pontos_fortes",
    "justificativa",
    "summary",
    "resumo",
)

_GAP_DICT_KEYS = frozenset({"gaps", "lacunas", "missing", "nao_evidenciado"})


def _norm(value: str) -> str:
    text = str(value or "").lower().strip()
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", text)


def _compile_term(term: str) -> re.Pattern[str]:
    normalized = _norm(term)
    escaped = re.escape(normalized).replace(r"\ ", r"\s+")
    return re.compile(rf"(?<![a-z0-9_]){escaped}(?![a-z0-9_])")


def _compile_raw(pattern: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![a-z0-9_])(?:{pattern})(?![a-z0-9_])")


# Regras curadas de alta precisão indexadas por gatilho normalizado do item em nao_evidenciado_nao_afirmar.
_CURATED_ITEM_RULES: tuple[tuple[tuple[str, ...], tuple[re.Pattern[str], ...]], ...] = (
    (("dynatrace",), (_compile_term("dynatrace"),)),
    (("new relic", "nrql"), (_compile_term("new relic"), _compile_term("newrelic"), _compile_term("nrql"))),
    (("servicenow",), (_compile_term("servicenow"), _compile_term("service now"))),
    (
        ("elasticsearch", "kibana"),
        (_compile_term("elasticsearch"), _compile_term("elastic search"), _compile_term("kibana"), _compile_term("elk stack")),
    ),
    (("intercom",), (_compile_term("intercom"),)),
    (("kafka",), (_compile_term("kafka"), _compile_term("apache kafka"))),
    (
        ("nfs-e", "nfse"),
        (
            _compile_term("nfs-e"),
            _compile_term("nfse"),
            _compile_term("nota fiscal de servico"),
            _compile_term("notas fiscais de servico"),
        ),
    ),
    (("liveness",), (_compile_term("liveness"), _compile_term("prova de vida"))),
    (
        ("biros de credito", "buros de credito", "bureau de credito"),
        (
            _compile_term("biros de credito"),
            _compile_term("biro de credito"),
            _compile_term("buros de credito"),
            _compile_term("buro de credito"),
            _compile_term("bureau de credito"),
            _compile_term("bureaus de credito"),
            _compile_term("serasa experian"),
            _compile_term("boa vista scpc"),
        ),
    ),
    (("credito consignado", "consignado"), (_compile_term("credito consignado"), _compile_term("consignado"))),
    (
        ("contabilidade", "folha de pagamento"),
        (
            _compile_term("contabilidade"),
            _compile_term("contabil"),
            _compile_term("folha de pagamento"),
            _compile_term("esocial"),
            _compile_term("escrituracao fiscal"),
            _compile_term("obrigacoes fiscais"),
            _compile_term("rotina fiscal"),
            _compile_term("rotinas fiscais"),
            _compile_term("erp fiscal"),
            _compile_term("modulo fiscal"),
            _compile_term("area fiscal"),
            _compile_term("suporte fiscal"),
            _compile_term("tributario"),
            _compile_term("tributaria"),
        ),
    ),
    (
        ("power bi", "excel avancado"),
        (
            _compile_term("power bi"),
            _compile_term("powerbi"),
            _compile_term("excel avancado"),
            _compile_term("macros excel"),
            _compile_term("vba excel"),
            _compile_term("dax"),
        ),
    ),
    (
        ("ci-cd avancados", "cloud / linux"),
        (
            _compile_raw(r"cloud\s+avancad\w*"),
            _compile_raw(r"linux\s+avancad\w*"),
            _compile_raw(r"ci[\s/\-]cd\s+avancad\w*"),
            _compile_raw(r"devops\s+avancad\w*"),
            _compile_raw(r"administracao\s+(?:de\s+)?linux"),
            _compile_raw(r"arquitetura\s+cloud"),
            _compile_term("kubernetes"),
            _compile_term("terraform"),
        ),
    ),
    (
        ("desenvolvimento em producao",),
        (
            _compile_raw(r"desenvolvimento\s+em\s+producao"),
            _compile_raw(r"desenvolvimento\s+(?:de\s+software|backend|back-end|frontend|front-end|full[\s-]?stack)"),
            _compile_raw(r"desenvolvedor(?:a)?\s+(?:java|\.net|c#|c\+\+|node|react|angular|backend|frontend|full[\s-]?stack)"),
            _compile_term("java"),
            _compile_term(".net"),
            _compile_term("dotnet"),
            _compile_term("c#"),
            _compile_term("csharp"),
            _compile_term("c++"),
            _compile_term("node.js"),
            _compile_term("nodejs"),
            _compile_term("node js"),
            _compile_term("react"),
            _compile_term("reactjs"),
            _compile_term("angular"),
        ),
    ),
    (
        ("dba", "rman", "data guard"),
        (
            _compile_term("dba"),
            _compile_term("rman"),
            _compile_term("oracle rac"),
            _compile_term("data guard"),
            _compile_term("dataguard"),
            _compile_term("backup/restore"),
            _compile_term("backup e restore"),
            _compile_raw(r"tuning\s+avancad\w*"),
            _compile_term("administracao de banco de dados"),
        ),
    ),
    (
        ("sap",),
        (
            _compile_term("sap"),
            _compile_term("successfactors"),
            _compile_term("abap"),
            _compile_term("s/4hana"),
            _compile_term("s4hana"),
        ),
    ),
    (
        ("totvs", "protheus", "datasul", "advpl"),
        (
            _compile_term("totvs"),
            _compile_term("protheus"),
            _compile_term("datasul"),
            _compile_term("advpl"),
            _compile_term("fluig"),
        ),
    ),
    (("salesforce",), (_compile_term("salesforce"),)),
    (
        ("rpa", "n8n"),
        (
            _compile_term("rpa"),
            _compile_term("n8n"),
            _compile_term("uipath"),
            _compile_term("automation anywhere"),
            _compile_term("blue prism"),
        ),
    ),
    (("uml", "bpmn"), (_compile_term("uml"), _compile_term("bpmn"))),
    (
        ("ingles intermediario", "ingles avancado", "ingles fluente"),
        (
            _compile_raw(r"ingles\s+(?:intermediario|avancado|fluente|conversacional|b1|b2|c1|c2)"),
            _compile_raw(r"(?:fluencia|fluente|avancado|intermediario|conversacao)\s+(?:em|no)\s+ingles"),
            _compile_raw(r"(?:fluent|advanced|intermediate|conversational)\s+english"),
            _compile_raw(r"english\s+(?:fluent|advanced|intermediate|conversational|b1|b2|c1|c2)"),
        ),
    ),
    (
        ("espanhol avancado", "espanhol fluente"),
        (
            _compile_raw(r"espanhol\s+(?:avancado|fluente|c1|c2)"),
            _compile_raw(r"(?:fluencia|fluente|avancado)\s+(?:em|no)\s+espanhol"),
            _compile_raw(r"(?:fluent|advanced)\s+spanish"),
            _compile_raw(r"spanish\s+(?:fluent|advanced|c1|c2)"),
        ),
    ),
)

_COMPILED_CURATED_ITEM_RULES: tuple[tuple[tuple[re.Pattern[str], ...], tuple[re.Pattern[str], ...]], ...] = tuple(
    (tuple(_compile_term(trigger) for trigger in triggers), patterns)
    for triggers, patterns in _CURATED_ITEM_RULES
)

_DYNAMIC_STOPWORDS = frozenset({"de", "da", "do", "em", "como", "core", "pratica", "direta", "formal", "avancado", "avancados"})

_SENTENCE_SPLIT_RE = re.compile(r"(?:(?<=[.!?;])\s+|\n+|\s+[—–]\s+|\s+\|\s+)")
_CONTRAST_SPLIT_RE = re.compile(
    r"(?:,\s+(?=(?:mas|por[eé]m|contudo|entretanto|todavia|enquanto|embora|apesar\s+de|"
    r"j[aá]\s+(?:que|com|tem|possui|domina|atua|atuou|trabalhou|utiliza|usa)|"
    r"sendo|tendo|atuando|trabalhando|utilizando|usando|operando|desenvolvendo|administrando|"
    r"dominando|demonstrando|comprovando|evidenciando|apresentando|possuindo|"
    r"al[eé]m\s+de|com|especialista|domina|dom[ií]nio|experi[eê]ncia|viv[eê]ncia|atua[cç][aã]o|"
    r"proficiente|fluente|certificad[oa]|habilidade|conhecimento|s[oó]lid[oa]|forte|apenas|somente|s[oó]|"
    r"tem|possui|atua|atuou|trabalhou|trabalha|utiliza|usa|opera|desenvolve|administra|"
    r"comprova|evidencia|apresenta|[eé]\s+(?:especialista|fluente|proficiente|certificad[oa]|refer[eê]ncia))\b)|"
    r"\s+(?=(?:mas|por[eé]m|contudo|entretanto|todavia|embora)\b)|"
    r"\s+e\s+(?=(?:lacunas?|gaps?)\s+(?:em|de|com|no|na|identificad\w*)\b)|"
    r"\s+e\s+(?=(?:tamb[eé]m\s+)?(?:tem|possui|domina|atua|atuou|trabalhou|trabalha|utiliza|usa|"
    r"opera|desenvolve|administra|comprova|evidencia|apresenta|sendo|tendo|"
    r"[eé]\s+(?:especialista|fluente|proficiente))\b))",
    flags=re.IGNORECASE,
)

_AFFIRMATIVE_SHIFT_RE = re.compile(
    r"(?:\b(?:sendo|tendo|alem\s+de|domina|dominando)\b|"
    r",\s*(?:com|especialista|experiencia|vivencia|atuacao|dominio|possui|tem|atua|atuando|"
    r"trabalhando|utiliza|utilizando|usa|usando|opera|operando|desenvolvendo|administrando|"
    r"proficiente|fluente|certificad[oa])\b)"
)

_PRE_NEGATION_RE = re.compile(
    r"(?:\bnao\s+(?:possui|possuir|tem|ter|ha|existe|apresenta|atua|atuou|trabalhou|trabalha|domina|conhece|"
    r"utiliza|usa|opera|desenvolve|administra|comprova|evidencia|evidenciad\w*|comprovad\w*|consta|atende|cobre|"
    r"e\s+fluente|fala|possui\s+experiencia|tem\s+experiencia)\b|"
    r"\bnunca\s+(?:atuou|trabalhou|usou|utilizou|desenvolveu|operou|teve)\b|"
    r"\bsem\s+(?:experiencia|vivencia|pratica|dominio|evidencia|atuacao|conhecimento|comprovacao|uso)\b|"
    r"\bausencia\s+de\b|"
    r"\bfalta(?:\s+de)?\s+(?:experiencia|vivencia|dominio|evidencia|conhecimento|pratica)\b|"
    r"\bcarece\s+de\b|"
    r"\b(?:lacunas?|gaps?|ponto(?:s)?\s+de\s+atencao|ponto(?:s)?\s+fraco(?:s)?)\s*(?:[:\-–]|\b(?:identificad\w*|e|sao|de|em|com)\b)|"
    r"\bnao\s+(?:evidenciad\w*|comprovad\w*|consta)\b)"
)

_IMMEDIATE_SEM_RE = re.compile(r"\bsem\s+(?:[\w\-]+\s+){0,1}$")

_POST_NEGATION_RE = re.compile(
    r"(?:\bnao\s+(?:evidenciad\w*|comprovad\w*|consta\w*|possui|tem|atua|domina|apresenta|ha|existe|conversacional|fluente)\b|"
    r"\bsem\s+(?:evidencia|experiencia|comprovacao|pratica)\b|"
    r"\bausente\s+no\s+(?:cv|perfil|curriculo)\b|"
    r"\(\s*(?:lacuna|gap)\s*\)|"
    r"[:\-]\s*(?:lacuna|gap)\b|"
    r"\b(?:e|eh|sao|como)\s+(?:uma\s+)?(?:lacuna|gap)\b)"
)

_JOB_REQUIREMENT_FRAMING_RE = re.compile(
    r"(?:\b(?:a\s+)?vaga\s+(?:exige|pede|solicita|requer|menciona|busca|cobra)\b|"
    r"\brequisito(?:\s+desejavel|\s+obrigatorio)?(?:\s+da\s+vaga)?\s*[:\-])"
)

_PURE_FOLLOWUP_NEGATION_RE = re.compile(
    r"^(?:mas|porem|contudo|entretanto|todavia)\s+"
    r"(?:(?:o\s+)?candidato\s+)?(?:nao\s+(?:possui|tem|evidenciad\w*|comprovad\w*|consta|atende)|"
    r"sem\s+(?:evidencia|experiencia|pratica)|ausente\b)"
)


def _patterns_for_item(raw_item: str) -> list[re.Pattern[str]]:
    item_norm = _norm(raw_item)
    if not item_norm:
        return []

    for trigger_patterns, patterns in _COMPILED_CURATED_ITEM_RULES:
        if any(trigger_re.search(item_norm) for trigger_re in trigger_patterns):
            return list(patterns)

    cleaned = re.sub(r"\([^)]*\)", " ", item_norm)
    parts = [part.strip() for part in re.split(r"[/,;]", cleaned) if part.strip()]
    dynamic: list[re.Pattern[str]] = []
    for part in parts:
        if len(part) >= 2 and part not in _DYNAMIC_STOPWORDS:
            dynamic.append(_compile_term(part))
    return dynamic


def _extract_affirmative_texts(source: Any) -> list[str]:
    if source is None:
        return []
    if isinstance(source, str):
        return [source] if source.strip() else []
    if isinstance(source, (list, tuple)):
        texts: list[str] = []
        for entry in source:
            texts.extend(_extract_affirmative_texts(entry))
        return texts
    if isinstance(source, dict):
        texts = []
        for key in _AFFIRMATIVE_DICT_KEYS:
            if key in source and key not in _GAP_DICT_KEYS:
                texts.extend(_extract_affirmative_texts(source[key]))
        return texts
    # Suporte a objetos/dataclasses como SemanticEvaluation (ignora gaps explicitamente)
    texts = []
    for attr in _AFFIRMATIVE_DICT_KEYS:
        if hasattr(source, attr):
            texts.extend(_extract_affirmative_texts(getattr(source, attr)))
    return texts


def _split_clauses(text: str) -> list[str]:
    clauses: list[str] = []
    for sentence in _SENTENCE_SPLIT_RE.split(text.strip()):
        sentence = sentence.strip()
        if not sentence:
            continue
        for piece in _CONTRAST_SPLIT_RE.split(sentence):
            piece = piece.strip()
            if piece:
                clauses.append(piece)
    return clauses


def _is_negated_in_clause(
    clause_norm: str,
    match_start: int,
    match_end: int,
    next_clause_norm: str = "",
) -> bool:
    before = clause_norm[:match_start]
    after = clause_norm[match_end:]

    last_neg: re.Match[str] | None = None
    for neg_match in _PRE_NEGATION_RE.finditer(before):
        last_neg = neg_match
    if last_neg is not None:
        tail = before[last_neg.end():]
        if not _AFFIRMATIVE_SHIFT_RE.search(tail):
            return True
    if _IMMEDIATE_SEM_RE.search(before):
        return True
    if _POST_NEGATION_RE.search(after):
        return True
    if _JOB_REQUIREMENT_FRAMING_RE.search(clause_norm) and next_clause_norm:
        if _PURE_FOLLOWUP_NEGATION_RE.search(next_clause_norm):
            return True
    return False


def verify_cv_facts(
    affirmative_texts: list[str] | str | dict[str, Any] | object,
    profile: dict[str, Any],
) -> FactVerificationResult:
    """Valida textos afirmativos contra profile['nao_evidenciado_nao_afirmar']."""
    prohibited_items = (
        profile.get("nao_evidenciado_nao_afirmar")
        if isinstance(profile, dict)
        else None
    ) or []
    if not prohibited_items:
        return FactVerificationResult(verified=True, flagged_items=[], flagged_spans=[])

    compiled_rules: list[tuple[str, list[re.Pattern[str]]]] = []
    for raw_item in prohibited_items:
        if not isinstance(raw_item, str) or not raw_item.strip():
            continue
        patterns = _patterns_for_item(raw_item)
        if patterns:
            compiled_rules.append((raw_item, patterns))

    texts = _extract_affirmative_texts(affirmative_texts)
    flagged_items: list[str] = []
    flagged_spans: list[str] = []
    seen_items: set[str] = set()
    seen_spans: set[str] = set()

    for raw_text in texts:
        clauses = _split_clauses(raw_text)
        norm_clauses = [_norm(clause) for clause in clauses]
        for idx, clause in enumerate(clauses):
            clause_norm = norm_clauses[idx]
            next_clause_norm = norm_clauses[idx + 1] if idx + 1 < len(norm_clauses) else ""
            if not clause_norm:
                continue

            for item_label, patterns in compiled_rules:
                for pattern in patterns:
                    hit = False
                    for match in pattern.finditer(clause_norm):
                        if not _is_negated_in_clause(
                            clause_norm, match.start(), match.end(), next_clause_norm
                        ):
                            hit = True
                            break
                    if hit:
                        if item_label not in seen_items:
                            seen_items.add(item_label)
                            flagged_items.append(item_label)
                        if clause not in seen_spans:
                            seen_spans.add(clause)
                            flagged_spans.append(clause)
                        break

    return FactVerificationResult(
        verified=len(flagged_items) == 0,
        flagged_items=flagged_items,
        flagged_spans=flagged_spans,
    )
