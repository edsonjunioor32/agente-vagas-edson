#!/usr/bin/env python3
"""Estágio 1 e fallback determinístico do Radar v3 (scoring conservador dirigido por perfil)."""

from __future__ import annotations

import functools
import re
import unicodedata
from dataclasses import dataclass
from typing import Any

import profile_loader
from pipeline import is_remote

DEFAULT_MIN_SCORE = 70
SCORE_METHOD_DETERMINISTIC = "radar_v3_deterministic"
SKILL_BASE_MAX = 32
SKILL_GROUP_BONUS_MAX = 6
SKILL_MAX_POINTS = 38
ROLE_BOOST_MIN = 16
ROLE_BOOST_FACTOR = 1.25
ROLE_BOOST_MAX = 34
MODALITY_REMOTE_POINTS = 6
MODALITY_LOCAL_PB_POINTS = 5
MODALITY_OTHER_POINTS = 3
SHORT_FULL_DESC_MIN_CHARS = 1800
SHORT_FULL_DESC_CAP = 69

_STOPWORDS = frozenset({
    "a", "as", "o", "os", "e", "ou", "de", "da", "do", "das", "dos", "em", "na", "no",
    "nas", "nos", "para", "por", "com", "sem", "como", "foco", "amplo", "direto",
    "pratica", "direta", "projetos", "proprios", "incluindo", "exemplo", "formal",
    "core", "nivel", "sistemas", "operacoes", "gestao", "analise", "suporte",
})

_ROLE_STOPWORDS = frozenset({
    "a", "as", "o", "os", "e", "ou", "de", "da", "do", "das", "dos", "em", "na", "no",
    "para", "por", "com", "foco", "amplo", "direto",
})

_GENERIC_ROLE_TOKENS = frozenset({
    "analista", "analyst", "especialista", "specialist", "senior", "sr", "pleno", "pl",
    "junior", "jr", "lider", "lead", "coordenador", "coordenacao", "coordenadora",
    "gestao", "gestor", "gerente", "manager", "operacoes", "operacao", "operations",
    "sistemas", "sistema", "tecnologia", "ti", "it", "tech", "technical", "tecnico",
    "engenharia", "engineer", "engenheiro", "produtos", "produto", "product",
    "solucoes", "solucao", "projetos", "projeto", "negocios", "negocio",
    "dados", "data", "n1", "n2", "n3", "l1", "l2", "l3", "pessoa",
    "remoto", "remote", "hibrido", "presencial", "ii", "iii", "iv",
    "criticas", "criticos", "servicos", "servico", "service", "services", "delivery",
    "aplicacoes", "aplicacao", "application", "applications", "production",
    "problem", "problems", "card", "cards", "payments", "center", "command",
    "funcional", "monitoramento", "monitoring", "observability", "observabilidade",
    "integrations", "integracoes", "integracao", "api", "apis", "customer",
    "assistente", "auxiliar", "supervisor", "associate", "staff",
})

_NON_TARGET_ROLE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:vendas|sales|executivo\s+de\s+contas|account\s+executive|sdr|bdr|closer|prospeccao|comercial)\b"),
    re.compile(r"\b(?:marketing|social\s+media|copywriter|trafego\s+pago|seo|growth\s+marketing)\b"),
    re.compile(r"\b(?:designer|ux\s+designer|ui\s+designer|product\s+designer|motion|editor\s+de\s+video)\b"),
    re.compile(r"\b(?:recrutador|tech\s+recruiter|recursos\s+humanos|departamento\s+pessoal|advogad[oa]|juridico)\b"),
    re.compile(r"\b(?:estagi[oa]|estagiari[oa]|aprendiz|trainee)\b"),
    re.compile(r"\b(?:engenheir[oa]|analista|especialista|cientista|lider|coordenador\w*|gerente)\s+(?:de\s+)?dados\b"),
    re.compile(r"\b(?:data|analytics|ml|ai|machine\s+learning)\s+(?:engineer|scientist|analyst)\b"),
    re.compile(r"\b(?:mlops|forward\s+deployed\s+engineer|dados\s*/\s*gis)\b"),
    re.compile(r"\b(?:cyber|ciberseguranca|appsec|devsecops|dfir|soc[\s-]*mdr|pentest|red\s+team|blue\s+team|iam|seguranca\s+(?:da\s+informacao|de\s+aplicacoes|cibernetica)|operacoes\s+de\s+seguranca)\b"),
    re.compile(r"\b(?:software\s+engineer|desenvolvedor\w*|especialista\s+de\s+desenvolvimento|front[\s-]?end|back[\s-]?end|full[\s-]?stack)\b"),
    re.compile(r"\b(?:arquiteto|especialista\s+de\s+arquitetura|solutions?\s+architect)\b"),
    re.compile(r"\bcitrix\b"),
    re.compile(
        r"\b(?:analista|consultor\w*|especialista)\s+(?:(?:de|em)\s+)?"
        r"(?:(?:integrac(?:ao|oes)|sistemas?|implantacao|suporte|sustentacao)\s+)?erp\b"
    ),
    re.compile(
        r"\b(?:oracle\s+(?:fusion|cloud\s+erp|erp(?:\s+cloud)?|integration\s+cloud|ebs|e-business\s+suite|oic)|"
        r"oic\s+gen\s*3|peoplesoft|jd\s+edwards|netsuite)\b"
    ),
    re.compile(r"\b(?:pmo|product\s+manager|product\s+owner|scrum\s+master|agile\s+(?:master|coach)|lider\s+de\s+projetos|gerente\s+de\s+projetos|especialista\s+de\s+negocios|customer\s+success|onboard?ing|prevencao\s+a\s+fraude|hedge|gestao\s+de\s+performance\s+de\s+carteiras)\b"),
    re.compile(r"\b(?:qa|q\.a|quality\s+assurance|qualidade\s+de\s+software|sdet|testes?\s+automatizados?|analista\s+de\s+testes)\b"),
    re.compile(r"\b(?:engenharia\s+de\s+(?:dados|software)|dataops|tech\s+lead)\b"),
    re.compile(r"\b(?:talent\s+acquisition|people\s+(?:ops|operations)|analista\s+(?:funcional\s+)?de\s+rh|analista\s+(?:funcional\s+)?financeir[oa]|contabil|tributari[oa]|folha\s+de\s+pagamento)\b"),
    re.compile(r"\b(?:account\s+manager|revops|revenue\s+operations|sales\s+ops|sales\s+operations|gtm\s+manager|(?:business|financial|credit|treasury|hr|payroll|compliance)\s+analyst|auditor\w*|compliance|fraude|fraud|cftv|ambiental|viagens\s+e\s+reembolso|call\s+center|customer\s+service\s+representative|legal\s+(?:ops|counsel|analyst|manager))\b"),
)

_TITLE_CORE_SPLIT_RE = re.compile(r"\s+(?:-|–|—|\||para|/)\s+")
_TITLE_PREFIX_TAG_RE = re.compile(
    r"^(?:(?:100%\s+)?(?:remot[eoa]|remote|home\s+office|vaga(?:\s+remota)?|ti|tech|pcd|urgente|exclusiva)|"
    r"\[[^\]]+\])$"
)
_EXECUTIVE_NON_TARGET_ROLE_PATTERN = re.compile(
    r"\b(?:director|diretor(?:as?|es)?|head|vp|vice\s+president|chief(?:\s+[\w&-]+){1,3}\s+officer|ciso)\b"
)

# Equivalências linguísticas PT/EN ativadas SOMENTE quando a chave aparece no perfil carregado.
_PROFILE_GATED_ALIASES: dict[str, tuple[str, ...]] = {
    "apis rest": ("api rest", "apis rest", "rest api", "restful", "apis"),
    "webhooks": ("webhook", "webhooks"),
    "cartoes": ("cartao", "cartoes", "cards", "card operations", "meios de pagamento"),
    "operacoes de cartoes": ("operacoes de cartoes", "operacao de cartoes", "cartoes", "card operations"),
    "autorizacao": ("autorizacao", "authorization", "autorizador"),
    "captura": ("captura", "acquiring", "adquirencia"),
    "clearing": ("clearing", "liquidacao"),
    "conciliacao": ("conciliacao", "reconciliation"),
    "faturas": ("fatura", "faturas", "billing"),
    "embossing": ("embossing", "emissao de cartoes"),
    "baas": ("baas", "banking as a service"),
    "iso 8583": ("iso 8583", "iso8583"),
    "gestao de incidentes": ("gestao de incidentes", "incident management", "incidentes", "incidents"),
    "rca": ("rca", "analise de causa raiz", "causa raiz", "root cause analysis"),
    "application support": ("application support", "production support", "sustentacao de aplicacoes", "sustentacao de sistemas"),
    "sustentacao": ("sustentacao", "application support", "production support"),
    "suporte tecnico": ("suporte tecnico", "technical support", "support analyst", "support engineer"),
    "technical customer support": ("technical customer support", "technical support", "suporte tecnico ao cliente"),
    "microsservicos": ("microsservicos", "microsservico", "microservices", "microservice"),
    "sql": ("sql", "pl/sql", "queries sql", "consultas sql"),
    "itil": ("itil", "itil v3", "itil 4", "itsm"),
    "gmud": ("gmud", "gestao de mudancas", "change management"),
    "runbooks": ("runbook", "runbooks", "base de conhecimento"),
    "backlog": ("backlog", "gestao de backlog", "priorizacao de chamados"),
    "homologacao": ("homologacao", "testes e homologacao", "validacao em homologacao"),
    "lideranca": ("lideranca", "mentoria", "mentoria tecnica", "supervisao"),
    "observabilidade": ("observabilidade", "observability", "monitoramento", "logs"),
}

# Regras precisas para detectar itens de profile["nao_evidenciado_nao_afirmar"] como LACUNAS (gaps)
_GAP_TERM_ALIASES: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("dynatrace",), ("dynatrace",)),
    (("new relic", "nrql"), ("new relic", "newrelic", "nrql")),
    (("servicenow",), ("servicenow", "service now")),
    (("elasticsearch", "kibana"), ("elasticsearch", "elastic search", "kibana", "elk")),
    (("intercom",), ("intercom",)),
    (("kafka",), ("kafka", "apache kafka")),
    (("nfs-e", "nfse"), ("nfs-e", "nfse", "nota fiscal de servico")),
    (("liveness",), ("liveness", "prova de vida")),
    (("biros de credito", "buros de credito"), ("biro de credito", "biros de credito", "bureau de credito", "serasa experian")),
    (("credito consignado", "consignado"), ("credito consignado", "consignado")),
    (("contabilidade", "folha de pagamento"), ("sped", "esocial", "folha de pagamento", "contabilidade", "escrituracao fiscal")),
    (("power bi", "excel avancado"), ("power bi", "powerbi", "excel avancado", "dax")),
    (("cloud / linux", "ci-cd avancados"), ("kubernetes", "terraform", "linux avancado", "ci/cd avancado")),
    (("desenvolvimento em producao",), ("java", ".net", "c#", "c++", "node.js", "react", "angular")),
    (("dba", "rman", "data guard"), ("dba", "rman", "oracle rac", "data guard", "tablespace")),
    (("sap",), ("sap", "abap", "s/4hana", "successfactors")),
    (("totvs", "protheus", "datasul", "advpl"), ("totvs", "protheus", "datasul", "advpl")),
    (("salesforce",), ("salesforce",)),
    (("rpa", "n8n"), ("rpa", "n8n", "uipath", "automation anywhere")),
    (("uml", "bpmn"), ("uml", "bpmn")),
    (("ingles intermediario", "ingles avancado", "ingles fluente"), ("ingles intermediario", "ingles avancado", "ingles fluente", "fluent english", "advanced english")),
    (("espanhol avancado", "espanhol fluente"), ("espanhol avancado", "espanhol fluente", "fluent spanish")),
)

_PAREN_IGNORED_MARKERS = ("projetos proprios", "pratica direta", "exemplo", "formal")


@dataclass(frozen=True)
class DeterministicScoreResult:
    score: int
    coverage: int
    observed_fit: int
    fit_points: int
    covered_points: int
    track_winner: str
    track_scores: dict[str, int]
    matched_evidence: list[str]
    evidence_spans: list[str]
    gaps: list[str]
    reasons: list[str]
    score_method: str = SCORE_METHOD_DETERMINISTIC
    cv_facts_verified: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "score": self.score,
            "coverage": self.coverage,
            "observed_fit": self.observed_fit,
            "fit_points": self.fit_points,
            "covered_points": self.covered_points,
            "track_winner": self.track_winner,
            "track_scores": dict(self.track_scores),
            "matched_evidence": list(self.matched_evidence),
            "evidence_spans": list(self.evidence_spans),
            "gaps": list(self.gaps),
            "reasons": list(self.reasons),
            "score_method": self.score_method,
            "cv_facts_verified": self.cv_facts_verified,
        }


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return " ".join(_text(x) for x in value)
    if isinstance(value, dict):
        return " ".join(f"{k} {_text(v)}" for k, v in value.items())
    return str(value)


def _norm(value: Any) -> str:
    raw = _text(value).lower().strip()
    raw = unicodedata.normalize("NFKD", raw)
    raw = "".join(ch for ch in raw if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", raw)


@functools.lru_cache(maxsize=2048)
def _compile_phrase(phrase: str) -> re.Pattern[str]:
    escaped = re.escape(phrase).replace(r"\ ", r"\s+")
    if phrase == "oracle":
        return re.compile(
            rf"(?<![a-z0-9_]){escaped}(?![a-z0-9_])"
            r"(?!\s+(?:fusion|cloud\s+erp|erp|ebs|e-business|integration\s+cloud|oic|peoplesoft|jd\s+edwards|netsuite)\b)"
        )
    return re.compile(rf"(?<![a-z0-9_]){escaped}(?![a-z0-9_])")


def _extract_skills_list(job: dict[str, Any]) -> list[str]:
    raw = job.get("skills")
    if isinstance(raw, list):
        return [str(s).strip() for s in raw if str(s).strip()]
    if isinstance(raw, str) and raw.strip():
        return [part.strip() for part in re.split(r"[,;|·]", raw) if part.strip()]
    return []


def get_min_score_from_profile(profile: dict[str, Any] | None) -> int:
    if not isinstance(profile, dict):
        return DEFAULT_MIN_SCORE
    for item in profile.get("hard_constraints_rejeicao") or []:
        if isinstance(item, dict) and item.get("id") == "hc_score_conservador_minimo":
            raw = item.get("piso_percentual")
            try:
                val = int(raw)
                if 0 <= val <= 100:
                    return val
            except (TypeError, ValueError):
                pass
    return DEFAULT_MIN_SCORE


def _resolve_profile(profile: dict[str, Any] | None) -> dict[str, Any]:
    if isinstance(profile, dict) and profile:
        return profile
    return profile_loader.load_profile()


def _expand_skill_terms(raw_skill: str) -> list[str]:
    """Deriva termos pesquisáveis a partir exclusivamente do texto do item do perfil."""
    full_norm = _norm(raw_skill)
    if not full_norm:
        return []

    candidates: list[str] = []
    paren_contents = re.findall(r"\(([^)]*)\)", full_norm)
    outside = re.sub(r"\([^)]*\)", " ", full_norm)
    outside = re.sub(r"\s+", " ", outside).strip()

    if outside and len(outside) >= 2:
        candidates.append(outside)
        for piece in re.split(r"\s*/\s*|\s*,\s*|\s+&\s+|\s+e\s+", outside):
            piece = piece.strip()
            if len(piece) >= 2 and piece not in _STOPWORDS:
                candidates.append(piece)

    for paren in paren_contents:
        paren_clean = re.sub(r"\bincluindo\b", " ", paren).strip()
        if any(marker in paren_clean for marker in _PAREN_IGNORED_MARKERS):
            continue
        if len(paren_clean) >= 2:
            candidates.append(paren_clean)
            for piece in re.split(r"\s*/\s*|\s*,\s*", paren_clean):
                piece = piece.strip()
                if len(piece) >= 2 and piece not in _STOPWORDS:
                    candidates.append(piece)

    # Adiciona equivalências PT/EN apenas se o gatilho existir no próprio texto do perfil
    gated_extras: list[str] = []
    for trigger, aliases in _PROFILE_GATED_ALIASES.items():
        if _compile_phrase(trigger).search(full_norm):
            gated_extras.extend(aliases)

    deduped: list[str] = []
    seen: set[str] = set()
    for term in candidates + gated_extras:
        cleaned = term.strip(" -–:.")
        if len(cleaned) < 2 or cleaned in _STOPWORDS:
            continue
        if cleaned not in seen:
            seen.add(cleaned)
            deduped.append(cleaned)
    return deduped


def _profile_competencies_signature(
    profile: dict[str, Any],
) -> tuple[tuple[tuple[str, tuple[str, ...]], ...], tuple[str, ...], tuple[str, ...]]:
    comp_sig: list[tuple[str, tuple[str, ...]]] = []
    comp_map = profile.get("competencias_evidenciadas")
    if isinstance(comp_map, dict):
        for group_name, items in comp_map.items():
            if not isinstance(items, list):
                continue
            cleaned = tuple(str(raw_item or "").strip() for raw_item in items if str(raw_item or "").strip())
            if cleaned:
                comp_sig.append((str(group_name), cleaned))

    exp_sig: list[str] = []
    for exp in profile.get("experiencias_comprovadas") or []:
        if not isinstance(exp, dict):
            continue
        for raw_item in exp.get("escopo_comprovado") or []:
            label = str(raw_item or "").strip()
            if label:
                exp_sig.append(label)

    proj_sig: list[str] = []
    for proj in profile.get("projetos_proprios") or []:
        if not isinstance(proj, dict):
            continue
        for raw_item in proj.get("stack_e_praticas_comprovadas") or []:
            label = str(raw_item or "").strip()
            if label:
                proj_sig.append(label)

    return tuple(comp_sig), tuple(exp_sig), tuple(proj_sig)


@functools.lru_cache(maxsize=64)
def _compile_profile_competencies_cached(
    signature: tuple[tuple[tuple[str, tuple[str, ...]], ...], tuple[str, ...], tuple[str, ...]],
) -> tuple[tuple[str, str, tuple[re.Pattern[str], ...]], ...]:
    comp_sig, exp_sig, proj_sig = signature
    entries: list[tuple[str, str, tuple[re.Pattern[str], ...]]] = []
    seen_labels: set[str] = set()

    for group_name, items in comp_sig:
        for label in items:
            key = _norm(label)
            if not label or key in seen_labels:
                continue
            terms = _expand_skill_terms(label)
            if terms:
                seen_labels.add(key)
                entries.append((group_name, label, tuple(_compile_phrase(t) for t in terms)))

    for label in exp_sig:
        key = _norm(label)
        if not label or key in seen_labels:
            continue
        terms = _expand_skill_terms(label)
        if terms:
            seen_labels.add(key)
            entries.append(("experiencias_comprovadas", label, tuple(_compile_phrase(t) for t in terms)))

    for label in proj_sig:
        key = _norm(label)
        if not label or key in seen_labels:
            continue
        terms = _expand_skill_terms(label)
        if terms:
            seen_labels.add(key)
            entries.append(("projetos_proprios", label, tuple(_compile_phrase(t) for t in terms)))

    return tuple(entries)


def _extract_profile_competencies(
    profile: dict[str, Any],
) -> tuple[tuple[str, str, tuple[re.Pattern[str], ...]], ...]:
    """Retorna tupla cacheada de (grupo, label_original, (patterns...)) derivada 100% do perfil."""
    return _compile_profile_competencies_cached(_profile_competencies_signature(profile))


def _role_score_from_profile(title_norm: str, profile: dict[str, Any]) -> tuple[int, str]:
    """Calcula aderência de cargo (0..28) 100% dirigida por profile['cargos_alvo_prioritarios']."""
    if not title_norm:
        return 0, ""

    cargos = profile.get("cargos_alvo_prioritarios") or []
    if not isinstance(cargos, list) or not cargos:
        return 0, ""

    title_tokens = {
        tok for tok in re.findall(r"[a-z0-9]+", title_norm)
        if len(tok) >= 2 and tok not in _ROLE_STOPWORDS
    }

    best_score = 0
    best_label = ""

    for raw_cargo in cargos:
        cargo_str = str(raw_cargo or "").strip()
        cargo_norm = _norm(cargo_str)
        if not cargo_norm:
            continue

        phrases: list[str] = []
        for paren in re.findall(r"\(([^)]*)\)", cargo_norm):
            clean_p = re.sub(r"\bfoco\b", "", paren).strip()
            if len(clean_p) >= 3:
                phrases.append(clean_p)
        outside = re.sub(r"\([^)]*\)", " ", cargo_norm)
        for seg in re.split(r"\s*/\s*|\s*&\s*|\s*-\s*", outside):
            seg = re.sub(r"\s+", " ", seg).strip()
            if len(seg) >= 3:
                phrases.append(seg)

        # 1. Match de frase exata derivada do cargo-alvo do perfil
        for phrase in phrases:
            if len(phrase) >= 5 and _compile_phrase(phrase).search(title_norm):
                phrase_tokens = [t for t in re.findall(r"[a-z0-9]+", phrase) if t not in _ROLE_STOPWORDS]
                if len(phrase_tokens) == 1 and phrase_tokens[0] in _GENERIC_ROLE_TOKENS:
                    continue
                pts = 28 if len(phrase_tokens) >= 3 else 24 if len(phrase_tokens) == 2 else 18
                if pts > best_score:
                    best_score = pts
                    best_label = cargo_str

        # 2. Overlap de tokens significativos entre o título da vaga e o cargo-alvo do perfil
        cargo_tokens = {
            tok for tok in re.findall(r"[a-z0-9]+", cargo_norm)
            if len(tok) >= 2 and tok not in _ROLE_STOPWORDS
        }
        overlap = title_tokens.intersection(cargo_tokens)
        # Tokens genéricos de senioridade/área ampla sozinhos não contam como match de cargo-alvo
        meaningful_overlap = overlap - _GENERIC_ROLE_TOKENS
        if meaningful_overlap:
            non_generic_title = title_tokens - _GENERIC_ROLE_TOKENS
            ratio = len(meaningful_overlap) / max(1, min(len(non_generic_title) or len(title_tokens), 4))
            pts = min(26, round(10 + 16 * min(1.0, ratio)))
            if len(meaningful_overlap) == 1:
                pts = min(pts, 16)
            if pts > best_score:
                best_score = pts
                best_label = cargo_str

    return best_score, best_label


def _extract_title_core(title_norm: str) -> str:
    """Extrai o núcleo do cargo removendo parênteses/colchetes e qualificadores após separadores."""
    without_brackets = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", str(title_norm or ""))
    parts = [re.sub(r"\s+", " ", p).strip() for p in _TITLE_CORE_SPLIT_RE.split(without_brackets) if p.strip()]
    if not parts:
        return ""
    if len(parts) > 1 and _TITLE_PREFIX_TAG_RE.match(parts[0]):
        return parts[1]
    return parts[0]


def _is_non_target_role(title_norm: str, role_score: int = 0) -> bool:
    if any(pattern.search(title_norm) for pattern in _NON_TARGET_ROLE_PATTERNS):
        return True
    title_core = _extract_title_core(title_norm)
    return bool(title_core and _EXECUTIVE_NON_TARGET_ROLE_PATTERN.search(title_core))


_COMPETENCY_STEM_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("sql", re.compile(r"\b(?:sql(?:\s+server)?|pl/sql)\b")),
    ("oracle", re.compile(r"\boracle\b")),
    ("rca", re.compile(r"\brca\b")),
    ("python", re.compile(r"\bpython\b")),
    ("lideranca", re.compile(r"\blideranca\b")),
    ("itil", re.compile(r"\bitil\b")),
    ("github_actions", re.compile(r"\bgithub\s+actions\b")),
    ("apis", re.compile(r"\bapis?(?:\s+rest(?:ful)?)?\b")),
    ("sla_indicadores", re.compile(r"\b(?:sla|indicadores)\b")),
    ("application_support", re.compile(r"\b(?:application\s+support|production\s+support|sustentacao\s+de\s+(?:aplicacoes|sistemas))\b")),
    ("technical_support", re.compile(r"\b(?:technical\s+(?:customer\s+)?support|suporte\s+tecnico(?:\s+ao\s+cliente)?)\b")),
)


def _competency_stem(label: str, body_norm: str = "") -> str:
    base = _norm(re.sub(r"\([^)]*\)", "", str(label or ""))).strip()
    if not base:
        return ""
    matched_stems = [stem for stem, pattern in _COMPETENCY_STEM_RULES if pattern.search(base)]
    if not matched_stems:
        return base
    if len(matched_stems) == 1:
        return matched_stems[0]
    # Rótulo composto (ex.: "SQL / Oracle"): usar o stem efetivamente evidenciado no texto
    if body_norm:
        for idx, stem in enumerate(matched_stems):
            rule_pat = next(pat for s, pat in _COMPETENCY_STEM_RULES if s == stem)
            if rule_pat.search(body_norm):
                return matched_stems[idx]
    return matched_stems[0]


def _unique_competency_stems(matched_evidence: list[str], body_norm: str = "") -> list[str]:
    seen: set[str] = set()
    stems: list[str] = []
    for label in matched_evidence:
        stem = _competency_stem(label, body_norm=body_norm)
        if not stem or stem in seen:
            continue
        seen.add(stem)
        stems.append(stem)
    return stems


def _dedup_groups_count(matched_by_group: dict[str, list[str]], body_norm: str = "") -> int:
    """Conta apenas grupos distintos que possuem ao menos uma competência não redundante."""
    seen_stems: set[str] = set()
    active_groups = 0
    for labels in matched_by_group.values():
        group_has_new = False
        for label in labels:
            stem = _competency_stem(label, body_norm=body_norm)
            if not stem or stem not in seen_stems:
                if stem:
                    seen_stems.add(stem)
                group_has_new = True
        if group_has_new:
            active_groups += 1
    return active_groups


def _match_competencies(
    body_norm: str,
    profile_competencies: tuple[tuple[str, str, tuple[re.Pattern[str], ...]], ...]
    | list[tuple[str, str, list[re.Pattern[str]]]],
) -> tuple[list[str], dict[str, list[str]]]:
    matched_evidence: list[str] = []
    by_group: dict[str, list[str]] = {}
    for group_name, label, patterns in profile_competencies:
        if any(pattern.search(body_norm) for pattern in patterns):
            matched_evidence.append(label)
            by_group.setdefault(group_name, []).append(label)
    return matched_evidence, by_group


@functools.lru_cache(maxsize=64)
def _compile_profile_gaps_cached(
    prohibited_items: tuple[str, ...],
) -> tuple[tuple[str, tuple[re.Pattern[str], ...]], ...]:
    compiled: list[tuple[str, tuple[re.Pattern[str], ...]]] = []
    seen: set[str] = set()

    for item_str in prohibited_items:
        if not item_str or item_str in seen:
            continue
        item_norm = _norm(item_str)
        if not item_norm:
            continue

        patterns: tuple[re.Pattern[str], ...] = ()
        curated_found = False
        for triggers, aliases in _GAP_TERM_ALIASES:
            if any(_compile_phrase(trigger).search(item_norm) for trigger in triggers):
                curated_found = True
                patterns = tuple(_compile_phrase(alias) for alias in aliases)
                break

        if not curated_found:
            cleaned = re.sub(r"\([^)]*\)", " ", item_norm)
            parts = [
                p.strip()
                for p in re.split(r"[/,;]", cleaned)
                if len(p.strip()) >= 2 and p.strip() not in _STOPWORDS
            ]
            patterns = tuple(_compile_phrase(part) for part in parts)

        if patterns:
            seen.add(item_str)
            compiled.append((item_str, patterns))

    return tuple(compiled)


def _detect_gaps(body_norm: str, profile: dict[str, Any]) -> list[str]:
    prohibited = profile.get("nao_evidenciado_nao_afirmar") or []
    if not isinstance(prohibited, list) or not body_norm:
        return []

    prohibited_sig = tuple(str(raw_item or "").strip() for raw_item in prohibited if str(raw_item or "").strip())
    if not prohibited_sig:
        return []

    gaps: list[str] = []
    for item_str, patterns in _compile_profile_gaps_cached(prohibited_sig):
        if any(pattern.search(body_norm) for pattern in patterns):
            gaps.append(f"{item_str} (não evidenciado no perfil)")

    return gaps


def _seniority_points(job: dict[str, Any], title_norm: str) -> tuple[int, bool, str]:
    raw_sen = _norm(job.get("seniority"))
    combined = f"{title_norm} {raw_sen}".strip()
    if re.search(r"\b(?:estagi[oa]|estagiari[oa]|aprendiz|trainee)\b", combined):
        return 0, True, "nível de entrada"
    if re.search(r"\b(?:n1|l1|nivel\s+1)\b", title_norm):
        return 1, True, "nível N1"
    if re.search(r"\b(?:pleno|mid[\s-]?level|ii|n2|l2)\b", combined):
        return 8, True, "pleno / N2"
    if re.search(r"\b(?:senior|sr|especialista|specialist|iii|n3|l3|lider|supervisor|lead)\b", combined):
        return 7, True, "sênior / especialista / N3"
    if re.search(r"\b(?:junior|jr)\b", combined):
        return 4, True, "júnior"
    if raw_sen and raw_sen not in {"nao informado", "unknown"}:
        return 5, True, raw_sen
    return 4, False, "senioridade não informada"


def _modality_points(job: dict[str, Any]) -> tuple[int, bool]:
    section = _norm(job.get("section"))
    if section == "remoto_br" or is_remote(job):
        return MODALITY_REMOTE_POINTS, True
    if section == "grande_joao_pessoa":
        return MODALITY_LOCAL_PB_POINTS, True
    if _norm(job.get("work_model")) or _norm(job.get("city")):
        return MODALITY_OTHER_POINTS, True
    return MODALITY_OTHER_POINTS, False


def _job_body_norm(job: dict[str, Any]) -> str:
    return _norm(" ".join([
        _text(job.get("title")),
        _text(job.get("company")),
        _text(job.get("description")),
        _text(job.get("skills")),
        _text(job.get("categories")),
        _text(job.get("seniority")),
    ]))


def _compute_track_affinities(
    job: dict[str, Any],
    profile: dict[str, Any],
    body_norm: str,
    title_norm: str,
    matched_by_group: dict[str, list[str]],
) -> dict[str, float]:
    """Calcula afinidade bruta para cada trilha A/B/C dirigida por profile['trilhas_cv']."""
    tracks = profile_loader.get_cv_tracks(profile)
    if not tracks:
        return {"A": 0.0, "B": 0.0, "C": 0.0}

    # Sinais temáticos específicos ativados conforme o texto real de cada trilha no perfil
    track_topic_expansions: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
        (
            ("cartoes", "cartao", "pagamentos", "operacoes de cartoes"),
            (
                "cartoes", "cartao", "operacoes de cartoes", "pagamentos", "meios de pagamento",
                "iso 8583", "iso8583", "autorizacao", "captura", "clearing", "conciliacao",
                "visa", "mastercard", "elo", "faturas", "fatura", "embossing", "baas", "tef",
                "nfc-e", "sat", "integracoes", "integracao", "projetos ia",
            ),
        ),
        (
            ("especialista", "n2/n3", "n3", "rca", "sql analitico", "microsservicos", "fintechs"),
            (
                "especialista", "senior", "sr", "n3", "l3", "n2/n3", "operacoes criticas",
                "sistemas criticos", "rca", "analise de causa raiz", "sql analitico",
                "microsservicos", "microservices", "fintech", "fintechs", "lideranca",
                "mentoria", "splunk", "datadog", "grafana", "observabilidade",
            ),
        ),
        (
            ("suporte n2", "application support", "itsm", "incidentes", "backlog", "homologacao"),
            (
                "suporte n2", "analista de suporte n2", "application support", "sustentacao de aplicacoes",
                "gestao de incidentes", "incidentes", "itsm", "itil", "gmud", "sla",
                "backlog", "gestao de backlog", "testes e homologacao", "homologacao",
                "runbooks", "runbook", "jira", "zendesk", "freshdesk", "topdesk",
                "atendimento tecnico", "chamados",
            ),
        ),
    )

    group_weights_by_track: dict[str, dict[str, float]] = {
        "A": {
            "cartoes_pagamentos": 3.2,
            "dados_integracoes": 1.4,
            "suporte_sustentacao": 1.0,
            "lideranca_operacoes": 1.1,
            "automacao_ia": 1.0,
            "observabilidade_incidentes": 0.8,
            "itsm_processos": 0.7,
        },
        "B": {
            "dados_integracoes": 2.4,
            "observabilidade_incidentes": 2.4,
            "lideranca_operacoes": 2.0,
            "suporte_sustentacao": 1.3,
            "cartoes_pagamentos": 1.0,
            "itsm_processos": 0.8,
            "automacao_ia": 0.9,
        },
        "C": {
            "itsm_processos": 2.8,
            "suporte_sustentacao": 2.4,
            "observabilidade_incidentes": 1.2,
            "dados_integracoes": 1.0,
            "cartoes_pagamentos": 0.6,
            "lideranca_operacoes": 0.5,
            "infra_suporte_local": 1.0,
        },
    }

    raw_scores: dict[str, float] = {}
    for code in ("A", "B", "C"):
        track_info = tracks.get(code) or {}
        track_text = _norm(f"{track_info.get('titulo', '')} {track_info.get('foco', '')}")
        score = 0.0

        # 1. Termos extraídos diretamente do titulo/foco da trilha no perfil
        track_tokens = {
            tok for tok in re.findall(r"[a-z0-9]+", track_text)
            if len(tok) >= 2 and tok not in _STOPWORDS
        }
        for tok in track_tokens:
            if _compile_phrase(tok).search(title_norm):
                score += 2.5
            elif _compile_phrase(tok).search(body_norm):
                score += 1.0

        # 2. Expansões temáticas ativadas somente quando a trilha do perfil declara o tema
        seen_boost: set[str] = set()
        for triggers, terms in track_topic_expansions:
            if any(_compile_phrase(trigger).search(track_text) for trigger in triggers):
                for term in terms:
                    if term in seen_boost:
                        continue
                    seen_boost.add(term)
                    if _compile_phrase(term).search(title_norm):
                        score += 4.5
                    elif _compile_phrase(term).search(body_norm):
                        score += 2.2

        # 3. Competências evidenciadas casadas ponderadas por afinidade de grupo
        weights = group_weights_by_track.get(code, {})
        for group_name, hits in matched_by_group.items():
            weight = weights.get(group_name, 1.0)
            score += min(len(hits), 6) * weight

        raw_scores[code] = score

    return raw_scores


def _compute_core_evaluation(job: dict[str, Any], profile: dict[str, Any]) -> DeterministicScoreResult:
    title_norm = _norm(job.get("title"))
    description = str(job.get("description") or "").strip()
    desc_len = len(description)
    skills_list = _extract_skills_list(job)
    body_norm = _job_body_norm(job)

    profile_competencies = _extract_profile_competencies(profile)
    matched_evidence, matched_by_group = _match_competencies(body_norm, profile_competencies)
    gaps = _detect_gaps(body_norm, profile)

    raw_role_pts, role_label = _role_score_from_profile(title_norm, profile)
    non_target = _is_non_target_role(title_norm, raw_role_pts)
    role_pts = (
        min(ROLE_BOOST_MAX, round(raw_role_pts * ROLE_BOOST_FACTOR))
        if raw_role_pts >= ROLE_BOOST_MIN
        else raw_role_pts
    )

    # Pontos de competências evidenciadas (0..38) após dedup por stem
    unique_stems = _unique_competency_stems(matched_evidence, body_norm=body_norm)
    num_hits = len(unique_stems)
    distinct_groups = _dedup_groups_count(matched_by_group, body_norm=body_norm)
    if num_hits == 0:
        skill_pts = 0
    else:
        base_skill = min(SKILL_BASE_MAX, round(7 + 3.8 * (num_hits - 1)))
        group_bonus = min(SKILL_GROUP_BONUS_MAX, round(distinct_groups * 1.5))
        skill_pts = min(SKILL_MAX_POINTS, max(0, base_skill + group_bonus))

    # Pontos de domínio / alinhamento com trilhas + senioridade (0..20)
    track_affinities = _compute_track_affinities(job, profile, body_norm, title_norm, matched_by_group)
    best_affinity = max(track_affinities.values()) if track_affinities else 0.0
    domain_pts = min(12, round(best_affinity * 0.45)) if (num_hits > 0 or raw_role_pts >= 16) else 0
    sen_pts, sen_observed, sen_label = _seniority_points(job, title_norm)

    # Modalidade (0..6)
    mod_pts, mod_observed = _modality_points(job)

    # Cobertura real (SEM prior neutro de 75%)
    title_cov = 15 if title_norm else 0
    if desc_len >= 300:
        desc_cov = 55
    elif desc_len >= 180:
        desc_cov = 50
    elif desc_len >= 120:
        desc_cov = 30
    elif desc_len > 0:
        desc_cov = 15
    else:
        desc_cov = 0
    skills_cov = 15 if (skills_list or num_hits >= 3) else (8 if num_hits > 0 else 0)
    meta_cov = (10 if mod_observed else 0) + (5 if sen_observed else 0)
    coverage = max(0, min(100, title_cov + desc_cov + skills_cov + meta_cov))

    fit_points = role_pts + skill_pts + domain_pts + sen_pts + mod_pts
    covered_points = 100
    observed_fit = max(0, min(100, round(fit_points)))

    # Penalidade proporcional por lacunas (nao_evidenciado_nao_afirmar)
    gap_penalty = min(12, len(gaps) * 2)
    score = max(0, observed_fit - gap_penalty)

    reasons: list[str] = []

    semantic_release_eligible = False
    if non_target:
        score = min(score, 25)
        reasons.append("Cargo fora das funções-alvo do perfil (teto conservador aplicado)")
    elif raw_role_pts == 0:
        if (skill_pts >= 28 or num_hits >= 6) and len(gaps) <= 2:
            score = min(score, 62)
            semantic_release_eligible = True
        else:
            score = min(score, 45)

    # Regra anti-inflação (REM-01 / MOD-05 / Recalibração B): ZERO aprovação >= 70 sobre descrição curta/truncada
    description_capped = False
    if desc_len < 120:
        description_capped = True
        if len(skills_list) < 2:
            score = min(score, 45)
            coverage = min(coverage, 35)
        else:
            score = min(score, 55)
            coverage = min(coverage, 50)
        reasons.append(
            "Ausência de descrição integral impede recomendação conservadora (teto aplicado)"
        )
    elif desc_len < 180 and not skills_list:
        description_capped = True
        score = min(score, 55)
        coverage = min(coverage, 49)
        reasons.append(
            "Descrição curta sem lista de skills impede recomendação conservadora (teto aplicado)"
        )
    elif desc_len < SHORT_FULL_DESC_MIN_CHARS and score >= DEFAULT_MIN_SCORE:
        description_capped = True
        score = SHORT_FULL_DESC_CAP
        reasons.append(
            f"Descrição curta (< {SHORT_FULL_DESC_MIN_CHARS} chars) aguarda validação semântica antes de aprovação >= 70% (teto 69%)"
        )

    score = max(0, min(100, int(round(score))))
    if semantic_release_eligible and not description_capped and score >= 55:
        reasons.append(
            "Título fora dos cargos-alvo, mas requisitos fortes liberados para análise semântica (teto 62%)"
        )

    # Seleção da trilha vencedora e pontuação por trilha A/B/C calibrada ao score final
    ordered_tracks = sorted(
        ("A", "B", "C"),
        key=lambda c: (track_affinities.get(c, 0.0), -("ABC".index(c))),
        reverse=True,
    )
    track_winner = ordered_tracks[0]
    top_aff = track_affinities.get(track_winner, 0.0)
    track_scores: dict[str, int] = {}
    for code in ("A", "B", "C"):
        if code == track_winner:
            track_scores[code] = score
        else:
            diff = max(0.0, top_aff - track_affinities.get(code, 0.0))
            drop = min(18, max(1, round(diff * 0.7))) if top_aff > 0 else 0
            track_scores[code] = max(0, score - drop)

    evidence_spans = list(matched_evidence[:12])

    # Monta reasons retrocompatíveis com docs/app.js e 100% livres de alucinação
    final_reasons: list[str] = [f"Trilha vencedora: {track_winner} ({score}%)"]
    if role_label:
        final_reasons.append(f"Cargo alinhado: {role_label} ({role_pts}/34)")
    else:
        final_reasons.append("Cargo fora das funções-alvo prioritárias (0/34)")

    if matched_evidence:
        final_reasons.append(f"Evidências: {', '.join(matched_evidence[:8])}")
    else:
        final_reasons.append("Evidências: nenhuma competência comprovada encontrada no texto")

    if gaps:
        short_gaps = [g.replace(" (não evidenciado no perfil)", "") for g in gaps[:5]]
        final_reasons.append(f"Lacunas (não evidenciado): {', '.join(short_gaps)}")

    if sen_observed:
        final_reasons.append(f"Senioridade: {sen_label}")

    final_reasons.extend(reasons)
    if not description_capped:
        final_reasons.append(f"Cobertura da análise: {coverage}%")
    else:
        final_reasons.append(f"Cobertura limitada: {coverage}%")

    return DeterministicScoreResult(
        score=score,
        coverage=coverage,
        observed_fit=observed_fit,
        fit_points=fit_points,
        covered_points=covered_points,
        track_winner=track_winner,
        track_scores=track_scores,
        matched_evidence=matched_evidence,
        evidence_spans=evidence_spans,
        gaps=gaps,
        reasons=final_reasons,
        score_method=SCORE_METHOD_DETERMINISTIC,
        cv_facts_verified=True,
    )


def prescore_candidate(job: dict[str, Any], profile: dict[str, Any] | None = None) -> int:
    """Pontuação leve do Estágio 1 para ordenar candidatas antes do enriquecimento HTTP sem inflar."""
    resolved_profile = _resolve_profile(profile)
    result = _compute_core_evaluation(job, resolved_profile)
    return result.score


def select_best_track_deterministic(
    job: dict[str, Any],
    profile: dict[str, Any] | None = None,
) -> tuple[str, dict[str, int]]:
    """Retorna (track_winner 'A'|'B'|'C', {'A': int, 'B': int, 'C': int})."""
    resolved_profile = _resolve_profile(profile)
    result = _compute_core_evaluation(job, resolved_profile)
    return result.track_winner, dict(result.track_scores)


def evaluate_deterministic_v3(
    job: dict[str, Any],
    profile: dict[str, Any] | None = None,
) -> DeterministicScoreResult:
    """Avalia a vaga de forma determinística dirigida pelo perfil e retorna objeto estruturado."""
    resolved_profile = _resolve_profile(profile)
    return _compute_core_evaluation(job, resolved_profile)


def score_deterministic_v3(
    job: dict[str, Any],
    profile: dict[str, Any] | None = None,
) -> tuple[int, list[str]]:
    """Calcula aderência conservadora dirigida pelo perfil, anota campos v3 no job e retorna (score, reasons)."""
    result = evaluate_deterministic_v3(job, profile)

    job["score"] = result.score
    job["coverage"] = result.coverage
    job["observed_fit"] = result.observed_fit
    job["fit_points"] = result.fit_points
    job["covered_points"] = result.covered_points
    job["score_method"] = result.score_method
    job["track_winner"] = result.track_winner
    job["track_scores"] = dict(result.track_scores)
    job["matched_evidence"] = list(result.matched_evidence)
    job["evidence_spans"] = list(result.evidence_spans)
    job["gaps"] = list(result.gaps)
    job["cv_facts_verified"] = result.cv_facts_verified
    job["reasons"] = list(result.reasons)

    return result.score, list(result.reasons)
