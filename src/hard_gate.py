#!/usr/bin/env python3
"""Estágio 2 do Radar v3: Hard-Constraint Gate bloqueante pré-score citando span literal."""

from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from enrichment import CLOSED_JOB_STATUSES, DEAD_HTTP_CODES, DEAD_LIVENESS_STATUSES
from pipeline import (
    BR_TZ,
    GRANDE_JOAO_PESSOA_CITIES,
    _has_unequivocal_remote_text,
    _is_generic_or_remote_city,
    classify_section,
    is_linkedin_job,
    is_remote,
    norm,
    parse_date,
)

# Regras oficiais do Hard-Constraint Gate (alinhadas a config/perfil.example.json e delta-spec.md)
GATE_RULE_IDS: tuple[str, ...] = (
    "hc_vaga_inativa",
    "hc_modalidade_inelegivel",
    "hc_idioma_obrigatorio",
    "hc_tipo_vaga_inelegivel",
    "hc_dev_producao",
    "hc_dba_puro",
    "hc_erp_fiscal_contabil",
)

_RULE_ID_ALIASES: dict[str, str] = {
    "hc_tipo_vaga_excluido": "hc_tipo_vaga_inelegivel",
    "hc_erp_fiscal_nao_evidenciado": "hc_erp_fiscal_contabil",
}

_BR_TOKENS = frozenset({"br", "brasil", "brazil"})
_EXPLICIT_FOREIGN_MARKERS = frozenset({
    "us", "usa", "eua", "united states", "estados unidos", "mena", "emea",
    "eu", "europe", "europa", "uk", "united kingdom", "great britain", "england",
    "pt", "portugal", "ca", "canada", "de", "germany", "alemanha", "fr", "france",
    "es", "spain", "espanha", "it", "italy", "nl", "netherlands", "ie", "ireland",
    "au", "australia", "nz", "ae", "uae", "dubai", "saudi arabia", "in", "india",
    "apac", "ar", "argentina", "cl", "chile", "mx", "mexico", "co", "colombia",
    "uy", "uruguay", "pe", "peru",
})

_NON_PB_LOCATION_TOKENS = (
    "sao paulo", "sp", "rio de janeiro", "rj", "belo horizonte", "mg",
    "minas gerais", "curitiba", "pr", "parana", "porto alegre", "rs",
    "rio grande do sul", "florianopolis", "sc", "santa catarina", "campinas",
    "barueri", "alphaville", "osasco", "recife", "pernambuco", "fortaleza",
    "ceara", "salvador", "ba", "bahia", "brasilia", "df", "distrito federal",
    "goiania", "goias", "natal", "maceio", "aracaju", "sergipe",
    "manaus", "belem", "vitoria", "espirito santo", "cuiaba", "campo grande",
    "sao luis", "maranhao", "teresina", "piaui", "rondonia", "acre",
    "amapa", "roraima", "tocantins", "indaiatuba",
    "campina grande", "patos",
)
_NON_PB_UF_CODES = (
    "ac", "al", "am", "ap", "ba", "ce", "df", "es", "go", "ma", "mg", "ms", "mt",
    "pa", "pe", "pi", "pr", "rj", "rn", "ro", "rr", "rs", "sc", "se", "sp", "to",
)
_NON_PB_UF_SUFFIX_FOLDED_RE = re.compile(
    r"(?:[-,/]\s*|\(\s*)(?:" + "|".join(_NON_PB_UF_CODES) + r")"
    r"(?=\s*(?:\)|$|[.\n;|,/\-]|brasil|brazil|regime|turno|modelo|escala|atuacao|remoto|hibrid|presencial|\d))"
)
_NON_PB_UF_UPPER_ORIGINAL_RE = re.compile(
    r"(?:[-,/(\s])(?:" + "|".join(code.upper() for code in _NON_PB_UF_CODES) + r")"
    r"(?=\s*(?:\)|$|[.\n;|,/\-]|Brasil|Brazil|Regime|Turno|Modelo|Escala|Atua|Remot|Hibrid|Híbrid|Presencial|\d))"
)

_FOREIGN_DESC_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:us|usa|eu|uk|emea|mena)\s+only\b"),
    re.compile(r"\bonly\s+(?:for\s+)?(?:us|usa|eu|uk|emea|mena|united\s+states|europe)\b"),
    re.compile(r"\bwork\s+authorization\s+in\s+the\s+(?:us|usa|united\s+states|eu|uk)\b"),
    re.compile(r"\bbased\s+in\s+(?:the\s+)?(?:us|usa|united\s+states|europe|uk|portugal|canada|mena|emea)\b"),
    re.compile(r"\b(?:candidates?|residents?)\s+(?:located|based)\s+in\s+(?:the\s+)?(?:us|usa|eu|europe|mena|emea)\b"),
)

_FALSE_REMOTE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:oportunidade|vaga|atuacao|trabalho|modelo|regime|formato|posicao)\s+"
        r"hibrid[oa](?:\s+(?:em|na|no|para)\s+[a-z0-9\s/\-]{2,40})?"
    ),
    re.compile(
        r"\bmodalidade(?:\s+de\s+(?:atuacao|trabalho))?\s+(?:(?:e|eh)\s+)?hibrid[oa](?:\s+ou\s+remot[oa])?\b"
    ),
    re.compile(r"\bhibrid[oa]\s+ou\s+remot[oa]\b"),
    re.compile(r"\b(?:presencial|remot[oa])\s+ou\s+hibrid[oa]\b"),
    re.compile(
        r"\bhibrid[oa]\s+(?:em|na|no)\s+[a-z0-9\s/\-]{2,35}"
    ),
    re.compile(r"\bhibrid[oa]\s*[:(\-]\s*\d+\s*x\b"),
    re.compile(r"\b(?:modelo|regime|formato|trabalho|atuacao|vaga|100%)\s+presencial(?:\s+(?:em|na|no)\s+[a-z0-9\s/\-]{2,35})?"),
    re.compile(r"\bpresencial\s+(?:em|na|no)\s+[a-z0-9\s/\-]{2,35}"),
    re.compile(r"\b(?:atendimento|suporte)\s+presencial(?:\s+(?:em|na|no|aos?)\s+[a-z0-9\s/\-]{2,35})?"),
    re.compile(
        r"\b(?:modelo|regime|formato|modalidade)(?:\s+de\s+(?:trabalho|atuacao|contratacao))?\s*[:\-–—]?\s*"
        r"(?:hibrid[oa]|hybrid|semi[\s-]?presencial|presencial)\b"
    ),
    re.compile(r"\bsemi[\s-]?presencial\b"),
    re.compile(r"\bhybrid\b"),
    re.compile(r"\b(?:escala|turno)\s+(?:\d+x\d+\s+)?presencial\b"),
    re.compile(r"\bflex\s*office\b"),
    re.compile(r"\b(?:[1-5]\s*x|uma\s+vez|duas\s+vezes|tres\s+vezes|quatro\s+vezes)\s+(?:por|na)\s+semana(?:\s+(?:no\s+escritorio|presencial\w*))?"),
    re.compile(r"\b\d+\s+dias?\s+(?:presenciais|no\s+escritorio|por\s+semana\s+no\s+escritorio)\b"),
    re.compile(r"\b(?:ida|idas|comparecimento|comparecer)\s+(?:ao\s+escritorio|presencial\w*)"),
    re.compile(r"\b(?:on[\s-]?site|in[\s-]?office)\s+(?:in|at|role|position|required)\b"),
    re.compile(
        r"\b(?:residir|morar|residencia(?:\s+obrigatoria)?|disponibilidade\s+para\s+residir)\s+"
        r"(?:em|na|no)\s+(?:regiao\s+(?:de|metropolitana\s+de)\s+|grande\s+)?"
        r"[a-z0-9\s/\-]{2,35}"
    ),
    re.compile(r"\bapenas\s+(?:para\s+)?residentes\s+(?:em|de|da|do)\s+[a-z0-9\s/\-]{2,35}"),
)

_COMPLEMENT_MODALITY_PATTERNS: tuple[re.Pattern[str], ...] = (
    *_FALSE_REMOTE_PATTERNS,
    re.compile(r"\b(?:hibrid[oa]|hybrid|presencial|on[\s_-]?site|onsite|in[\s_-]?office)\b"),
)

_NON_REMOTE_WM_TOKENS: tuple[str, ...] = (
    "hibrid", "hybrid", "presencial", "on-site", "on_site", "onsite", "in-office", "in_office",
)

_HYBRID_TECH_FALSE_POSITIVE_RE = re.compile(
    r"\b(?:(?:nuvem|cloud|arquitetura|infraestrutura|ambiente|rede|sistema|banco|dados|solucao|modelo\s+de\s+dados)\s+hibrid[oa]|"
    r"hybrid[\s-]+(?:cloud|multi[\s-]?cloud|it|ai|identity|active\s+directory|exchange|integration|"
    r"architecture|infrastructure|environment|network|data|solution|system|app|mobile)|"
    r"(?:cloud|multi[\s-]?cloud|architecture|infrastructure|environment|network)[\s-]+hybrid)\b"
)
_MODALITY_HEAD_TOKEN_RE = re.compile(
    r"\b(?:hibrid[oa]|hybrid|semi[\s-]?presencial|presencial|on[\s_-]?site|onsite|in[\s_-]?office)\b"
)
_NEGATION_SUBCLAUSE_BREAK_RE = re.compile(
    r"(?:[\n.;!?|•,:()]|\s+(?:-|–|—|/)\s+|\b(?:mas|porem|entretanto|contudo|todavia|but|however|while|whereas|e|and)\b)"
)
_EN_NEGATED_PREFIX_RE = re.compile(
    r"(?:\b(?:not(?:\s+(?:even\s+)?(?:a|an|in\s+a|really\s+a))?|never(?:\s+(?:a|an))?|no|without|neither|nor|isn't(?:\s+a)?|isnt(?:\s+a)?)\s+"
    r"(?:(?:a|an|any|work|job|role|model|setup|format|arrangement)\s+)*|"
    r"\bnon[\s-])$"
)
_PT_NEGATED_PREFIX_RE = re.compile(
    r"\b(?:nao(?:\s+(?:e|eh|sera|seja|somos|atuamos|trabalhamos|exige|exigimos|ha|tem|possui|adotamos|seguimos))?"
    r"(?:\s+(?:um|uma|o|a|de|em|no|na|como|nem))?|"
    r"sem(?:\s+(?:exigencia\s+de|necessidade\s+de|atuacao))?|nem)\s+"
    r"(?:(?:regime|modelo|formato|modalidade|trabalho|atuacao|vaga|oportunidade|deslocamento|ida|comparecimento|de|em|para)\s*[:\-–—]?\s*)*$"
)
_POSTPOSED_NEGATED_SUFFIX_RE = re.compile(
    r"^\s*(?:nao\s+(?:e|eh|sera)\s+(?:exigid[oa]|obrigatori[oa]|necessari[oa])|nao\s+exigid[oa]|not\s+required)"
    r"(?:\s+(?:para\s+(?:a|esta)\s+vaga|nesta\s+vaga))?(?=\s*(?:$|[.,;!?\n|)]))"
)
_WORKPLACE_LOCATION_LABEL_RE = re.compile(
    r"\b(?:lugar|local|localidade|cidade|endereco)\s+(?:de\s+)?(?:trabalho|atuacao|da\s+vaga)\s*[:\-–—]\s*(?P<loc>[^\n;|]{2,75})"
)
_WORKPLACE_SENTENCE_SPLIT_RE = re.compile(r"(?<!\bav)(?<!\bdr)(?<!\bnr)(?<!\bsr)\.\s+")
_WORKPLACE_REMOTE_OK_RE = re.compile(
    r"\b(?:remot[eoa]|home\s*-?\s*office|anywhere|qualquer\s+(?:lugar|cidade|regiao)|todo\s+o\s+brasil)\b"
)
_ROUTING_TO_ONSITE_RE = re.compile(
    r"\b(?:"
    r"(?:encaminhar|encaminhamento|direcionar|direcionamento|escalonar|escalonamento|"
    r"acionar|acionamento|transferir|transferencia|rotear|roteamento)"
    r"(?:\s+(?:de\s+|os\s+|as\s+)?(?:chamados?|tickets?|incidentes?|solicitacoes|demandas?|ocorrencias?))?|"
    r"(?:abrir|abertura\s+de)\s+(?:chamados?|tickets?|incidentes?|solicitacoes|ordens?\s+de\s+servico)\s+(?:de|para)"
    r")\b"
)
_ONSITE_SELF_EXECUTION_RE = re.compile(
    r"\b(?:realizar|realizacao|prestar|prestacao|executar|execucao|fazer|"
    r"atuar|atuacao|efetuar|fornecer|oferecer|responsavel\s+por|"
    r"comparecer|comparecimento|visitas?\s+tecnicas?|deslocamento)\b"
)

# Segmentação de seções Obrigatório vs Desejável (funciona com \n e em texto corrido)
_SECTION_HEADER_RE = re.compile(
    r"(?:^|(?<=[\n.!?;]))\s*"
    r"(?P<header>"
    r"(?:requisitos?\s+(?:desejaveis|opcionais|diferenciais)|"
    r"conhecimentos?\s+(?:desejaveis|opcionais|diferenciais)|"
    r"habilidades?\s+desejaveis|"
    r"sera\s+(?:um\s+)?(?:grande\s+)?(?:diferencial|plus)|"
    r"serao\s+(?:considerados?\s+)?(?:diferenciais|plus)|"
    r"(?:e|eh|seria)\s+(?:um\s+)?(?:grande\s+)?(?:diferencial|plus)|"
    r"o\s+que\s+(?:conta\s+pontos|e\s+um\s+(?:diferencial|plus)|sera\s+(?:um\s+)?(?:diferencial|plus))|"
    r"diferenciais?|desejave(?:l|is)|desirable|nice[\s-]+to[\s-]+have|plus|bonus|"
    r"requisitos?\s+(?:obrigatorios|minimos|basicos|tecnicos|essenciais)?|"
    r"qualificacoes(?:\s+obrigatorias)?|"
    r"o\s+que\s+(?:voce\s+precisa|buscamos|esperamos)|"
    r"must[\s-]+have|mandatory|required(?:\s+qualifications|\s+skills)?|requirements?|"
    r"responsabilidades|principais\s+atividades|atividades|atribuicoes|"
    r"beneficios|o\s+que\s+oferecemos|sobre\s+a\s+(?:vaga|empresa))"
    r")\s*[:\-–]?"
    r"(?=\s|$|\n)"
)

_DESIRABLE_HEADER_KEYWORDS = (
    "diferencia",
    "desejave",
    "opcional",
    "opcionais",
    "desirable",
    "nice to have",
    "nice-to-have",
    "plus",
    "bonus",
    "conta pontos",
)

_INLINE_DESIRABLE_RE = re.compile(
    r"\b(?:desejavel|desejaveis|diferencial|diferenciais|sera\s+(?:um\s+)?diferencial|"
    r"seria\s+(?:um\s+)?diferencial|(?:e|eh|sera|seria)\s+(?:um\s+)?plus|nice[\s-]+to[\s-]+have|"
    r"opcional|nao\s+obrigatori[oa]|nao\s+e\s+obrigatori[oa]|bonus|preferencial)\b"
)

_INLINE_MANDATORY_OVERRIDE_RE = re.compile(
    r"(?<!nao\s)(?<!não\s)\b(?:obrigatori[oa]|mandatori[oa]|imprescindivel|indispensavel|exigid[oa]|must[\s-]+have|required)\b"
)

# Regras de idioma (Inglês > básico, Espanhol >= avançado/fluente/bilíngue)
_ENGLISH_BLOCK_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\bingles\s+(?:em\s+nivel\s+|nivel\s+)?"
        r"(?:intermediario|intermediaria|avancado|avancada|fluente|conversacional|conversacao|bilingue|nativo|b1|b2|c1|c2)"
        r"(?:\s+(?:ou|a|/)\s+(?:intermediario|avancado|fluente|conversacional|b2|c1|c2))?"
    ),
    re.compile(
        r"\b(?:fluencia|fluente|avancado|intermediario|conversacao)\s+(?:em|no)\s+ingles\b"
    ),
    re.compile(
        r"\b(?:fluent|advanced|intermediate|upper[\s-]?intermediate|conversational|bilingual|native|business)\s+english\b"
    ),
    re.compile(
        r"\benglish\s*[:(\-]?\s*(?:fluent|advanced|intermediate|upper[\s-]?intermediate|conversational|bilingual|native|required|b1|b2|c1|c2)\b"
    ),
    re.compile(
        r"\b(?:reunioes|atendimento|comunicacao|conversacao)\s+(?:diarias?\s+)?(?:em|no)\s+ingles\b"
    ),
    re.compile(r"\b(?:written\s+and\s+spoken|spoken\s+and\s+written)\s+english\b"),
    re.compile(r"\bworking\s+proficiency\s+in\s+english\b"),
)

_ENGLISH_SAFE_CLAUSE_RE = re.compile(
    r"\bingles\s+(?:basico|tecnico|instrumental|para\s+leitura|basico/tecnico|tecnico/basico)\b|"
    r"\b(?:basic|technical|reading)\s+english\b|"
    r"\bleitura\s+(?:tecnica\s+)?(?:de\s+documentacao\s+|de\s+logs\s+)?em\s+ingles\b|"
    r"\bnao\s+(?:exige|requer|precisa\s+de)\s+ingles\b"
)

_SPANISH_BLOCK_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\bespanhol\s+(?:em\s+nivel\s+|nivel\s+)?"
        r"(?:avancado|avancada|fluente|conversacional|conversacao|bilingue|nativo|c1|c2)"
    ),
    re.compile(r"\bbilingue\s*(?:[:/\-]\s*)?espanhol\b"),
    re.compile(r"\b(?:fluencia|fluente|avancado)\s+(?:em|no)\s+espanhol\b"),
    re.compile(r"\b(?:fluent|advanced|bilingual|native)\s+spanish\b"),
    re.compile(r"\bspanish\s*[:(\-]?\s*(?:fluent|advanced|bilingual|native|c1|c2)\b"),
    re.compile(r"\b(?:atendimento|reunioes|comunicacao)\s+(?:em|no)\s+espanhol\b"),
)

_TITLE_BILINGUAL_PATTERN = re.compile(
    r"\b(?:bilingue|bilingual)\s*(?:[:/\-]\s*)?(?:ingles|english|espanhol|spanish|en|es)?\b"
)

_EN_STOPWORD_RE = re.compile(
    r"\b(?:the|and|with|you|will|our|your|for|that|this|have|are|from|we|team|role|"
    r"responsibilities|requirements|qualifications|skills|looking|join|across|ensure|including|must|should)\b"
)
_PT_STOPWORD_RE = re.compile(
    r"\b(?:para|com|que|voce|sua|seu|nossa|nosso|equipe|vaga|experiencia|conhecimento|"
    r"requisitos|responsabilidades|atuacao|empresa|sistemas|dados|sobre|pela|pelo|como|mais|ser|esta|nos|atuar)\b"
)

# Regras de tipo de vaga (T5.4)
_EXCLUDED_VACANCY_TYPES = frozenset({
    "vacancy_type_talent_pool",
    "talent_pool",
    "banco_de_talentos",
    "banco de talentos",
    "vacancy_type_internship",
    "internship",
    "estagio",
    "vacancy_type_apprentice",
    "apprentice",
    "aprendiz",
    "jovem_aprendiz",
    "vacancy_type_trainee",
    "trainee",
    "pcd_only",
    "exclusive_pcd",
    "exclusiva_pcd",
    "afirmativa_pcd",
})

_TALENT_POOL_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bbanco\s+de\s+talentos\b"),
    re.compile(r"\btalent\s+pool\b"),
    re.compile(r"\bpool\s+de\s+talentos\b"),
    re.compile(r"\bcadastro\s+(?:de\s+)?reserva\b"),
)

_INTERN_TITLE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bestagi[oa]s?\b"),
    re.compile(r"\bestagiari[oa]s?\b"),
    re.compile(r"\bjovem\s+aprendiz\b"),
    re.compile(r"\bmenor\s+aprendiz\b"),
    re.compile(r"\baprendiz(?:agem)?\b"),
    re.compile(r"\btrainees?\b"),
    re.compile(r"\binternship\b"),
    re.compile(r"\b(?:summer|tech|support|it)\s+intern\b"),
)

_INTERN_DESC_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:vaga|oportunidade|programa)\s+de\s+estagio\b"),
    re.compile(r"\b(?:vaga|oportunidade|programa)\s+(?:de\s+)?(?:jovem|menor)\s+aprendiz\b"),
    re.compile(r"\bprograma\s+de\s+trainee\b"),
)

_PCD_INCLUSIVE_RE = re.compile(
    r"\b(?:tambem\s+(?:para|elegivel\s+para|aberta\s+para)\s+(?:pessoas\s+com\s+deficiencia|pcd)|"
    r"(?:vaga|oportunidade|todas\s+as\s+(?:nossas\s+)?vagas)\s+(?:tambem\s+)?(?:sao\s+|e\s+)?(?:elegive(?:l|is)|abertas?|inclusivas?)\s+(?:para|a)\s+(?:pessoas\s+com\s+deficiencia|pcd)|"
    r"aceita\s+pcd|elegivel\s+para\s+pcd|aberta\s+para\s+pcd)\b"
)

_PCD_EXCLUSIVE_TITLE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"[\(\[\-/]\s*pcd\s*[\)\]]?"),
    re.compile(r"\b(?:vaga|oportunidade)?\s*(?:exclusiva|afirmativa)\s*(?:para\s+)?(?:pcd|pessoas\s+com\s+deficiencia)\b"),
    re.compile(r"\bvaga\s+pcd\b"),
    re.compile(r"\bpessoas\s+com\s+deficiencia\b"),
)

_PCD_ISOLATED_TITLE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bpcd\b"),
)

_PCD_EXCLUSIVE_DESC_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:vaga|oportunidade|posicao)\s+exclusiva(?:mente)?\s+(?:para\s+|a\s+)?(?:pcd|pessoas\s+com\s+deficiencia)\b"),
    re.compile(r"\bexclusiva(?:mente)?\s+(?:para\s+|a\s+)?(?:pcd|pessoas\s+com\s+deficiencia)\b"),
    re.compile(r"\b(?:vaga|oportunidade|posicao)\s+afirmativa\s+(?:para\s+|a\s+)?(?:pcd|pessoas\s+com\s+deficiencia)\b"),
    re.compile(r"\bafirmativa\s+pcd\b"),
    re.compile(r"\bdestinada\s+exclusivamente\s+(?:a|para)\s+(?:pessoas\s+com\s+deficiencia|pcd)\b"),
    re.compile(r"\b(?:somente|apenas)\s+(?:candidatos?\s+)?(?:pcd|pessoas\s+com\s+deficiencia)\b"),
    re.compile(r"\bobrigatorio\s+laudo\s+(?:medico|caracterizador)\b"),
    re.compile(r"\blaudo\s+(?:medico|caracterizador\s+de\s+deficiencia)\s+obrigatorio\b"),
)

# --- Regras T6: Dev produção, DBA puro e ERP fiscal/contábil/SAP/TOTVS/Salesforce core ---
_PROD_STACK_TOKEN = (
    r"(?:(?<![a-z0-9])\.net(?![a-z0-9])|(?<![a-z0-9])c#(?![a-z0-9])|(?<![a-z0-9])c\+\+(?![a-z0-9])|"
    r"\b(?:java|dotnet|csharp|node\.?js|nodejs|react|reactjs|angular|typescript|"
    r"spring\s+boot|asp\.net|delphi|php|golang|ruby\s+on\s+rails|kotlin|swift)\b)"
)

_DEV_TITLE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:desenvolvedor(?:a)?|software\s+engineer|engenheir[oa]\s+de\s+software|"
        r"platform\s+engineer|site\s+reliability\s+engineer|devops\s+engineer|"
        r"cloud\s+engineer|data\s+engineer|ml\s+engineer|security\s+engineer|"
        r"programador(?:a)?|full[\s-]?stack|front[\s-]?end|back[\s-]?end|mobile\s+developer|"
        r"analista\s+desenvolvedor(?:a)?|appsec|seguranca\s+de\s+aplicacoes)\b"
    ),
    re.compile(r"\b(?:arquiteto|arquiteta|arquitetura)\s+(?:de\s+)?(?:ti|software|solucoes|sistemas|cloud|dados)\b"),
    re.compile(rf"\b(?:sustentacao|suporte|analista\s+(?:de\s+)?sistemas)\b.{{0,28}}{_PROD_STACK_TOKEN}"),
    re.compile(rf"\b(?:dev|developer|tech\s+lead)\s+{_PROD_STACK_TOKEN}"),
)

_DEV_DESC_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:desenvolvimento|programacao|codificacao)\s+"
        r"(?:de\s+software|de\s+sistemas|de\s+aplicacoes|de\s+microsservicos|de\s+apis|"
        r"de\s+novas\s+funcionalidades|backend|back[\s-]?end|frontend|front[\s-]?end|"
        r"full[\s-]?stack|mobile|em\s+producao)\b"
    ),
    re.compile(
        rf"\b(?:desenvolvimento|programacao|codificacao|manutencao\s+(?:evolutiva|corretiva)(?:\s+e\s+(?:evolutiva|corretiva))?|"
        rf"experiencia(?:\s+comprovada|\s+solida|\s+obrigatoria)?|solidos\s+conhecimentos|dominio)\s+"
        rf"(?:em|com|de|na|no)\s+(?:[a-z0-9/\s,\-()]{{0,35}}?)?{_PROD_STACK_TOKEN}"
    ),
    re.compile(
        r"\b(?:correcao|corrigir|manutencao|alteracao)\s+(?:de\s+)?(?:codigo(?:\s+em\s+producao)?|bugs?\s+no\s+codigo(?:[\s-]fonte)?)"
    ),
    re.compile(
        r"\bdesenvolver(?:(?:\s*,\s*|\s+e\s+)(?:evoluir|manter|implementar|projetar|construir|criar|sustentar|otimizar|testar)){0,3}"
        r"\s+(?:novas?\s+funcionalidades|aplicacoes|sistemas|apis|microsservicos|software|codigo)\b"
    ),
)

_DEV_DEGREE_MATCHES = frozenset({"desenvolvimento de sistemas", "desenvolvimento de software"})
_DEV_DEGREE_PRECEDING_RE = re.compile(
    r"(?:\banalise\s+(?:e|&)\s+$|"
    r"\b(?:graduacao|formacao(?:\s+academica)?|ensino\s+superior|"
    r"superior(?:\s+(?:completo|incompleto|cursando|em\s+andamento))?|"
    r"bacharelado|tecnologo|curso\s+tecnico|tecnico|pos[\s-]?graduacao|"
    r"cursando|estudante)\s+(?:(?:completo|incompleto|em\s+andamento)\s+)?(?:em|de)\s+$|"
    r"\b(?:graduacao|formacao(?:\s+academica)?|curso|cursos)\s*:\s*$)"
)

_DEV_SAFE_CONTEXT_RE = re.compile(
    r"\b(?:interacao|interface|alinhamento|acionar|acionamento|escalonamento|reportar\s+bugs?)\s+"
    r"(?:com\s+|para\s+|ao\s+)?(?:o\s+|a\s+)?(?:time|equipe|squads?)\s+de\s+(?:desenvolvimento|engenharia)\b|"
    r"\bambientes?\s+de\s+desenvolvimento(?:\s+e\s+homologacao)?\b|"
    r"\b(?:scripts?\s+(?:auxiliares?|de\s+automacao)|automacao\s+de\s+suporte)\b|"
    r"\bleitura\s+de\s+logs\b"
)

_DBA_TITLE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:dba|database\s+administrator|administrador(?:a)?\s+de\s+bancos?\s+de\s+dados)\b"),
)

_DBA_DESC_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bdba\b"),
    re.compile(r"\b(?:rman|oracle\s+rac|data\s*guard|tablespaces?)\b"),
    re.compile(r"\b(?:administracao|administrar|instalacao\s+e\s+configuracao)\s+(?:de\s+)?(?:sgbd|bancos?\s+de\s+dados)\b"),
    re.compile(r"\b(?:tuning\s+(?:de\s+instancia|avancado|de\s+sgbd|de\s+bancos?\s+de\s+dados)|performance\s+tuning\s+de\s+(?:sgbd|oracle|sql\s+server|bancos?))\b"),
    re.compile(r"\b(?:rotinas?\s+de\s+|politicas?\s+de\s+)?backup\s*(?:/|\s+e\s+)\s*(?:restore|recovery)\b"),
    re.compile(r"\b(?:alta\s+disponibilidade|replicacao|failover)\s+(?:de\s+)?(?:bancos?\s+de\s+dados|sgbd|oracle|sql\s+server)\b"),
)

_DBA_SAFE_LIAISON_RE = re.compile(
    r"\b(?:interacao|interface|acionamento|acionar|alinhamento|escalonamento|apoio)\s+"
    r"(?:com\s+|do\s+|ao\s+)?(?:o\s+|a\s+)?(?:time|equipe)\s+de\s+dba\b"
)

_ERP_FISCAL_TITLE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:fiscal|contabil|contabilidade|folha\s+de\s+pagamento|tributari[oa]|sped|esocial|departamento\s+pessoal)\b"),
    re.compile(r"\b(?:sap|abap|s/?4hana|successfactors)\b"),
    re.compile(r"\b(?:totvs|protheus|datasul|advpl|fluig)\b"),
    re.compile(r"\bsalesforce\b"),
    re.compile(r"\b(?:oracle\s+(?:fusion|cloud\s+erp|erp\s+cloud|erp|integration\s+cloud|ebs|e-business\s+suite|oic)|peoplesoft|jd\s+edwards|netsuite)\b"),
)

_ERP_FISCAL_DESC_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Fiscal / Contábil / Folha (sem bloquear NFC-e / SAT / TEF / ERP comercial genérico)
    re.compile(r"\b(?:sped(?:\s+(?:fiscal|contabil))?|esocial|e-social|efd[\s-]reinf|efd\s+contribuicoes|dctf|dirf)\b"),
    re.compile(
        r"\b(?:folha\s+de\s+pagamento|escrituracao\s+fiscal|obrigacoes\s+(?:fiscais|acessorias)|"
        r"consultoria\s+(?:fiscal|contabil)|suporte\s+(?:fiscal|contabil)|"
        r"rotinas?\s+(?:fiscais|contabeis)|modulo\s+(?:fiscal|contabil)|"
        r"fechamento\s+contabil|apuracao\s+de\s+impostos|departamento\s+pessoal)\b"
    ),
    re.compile(r"\b(?:sistema\s+dominio|dominio\s+(?:sistemas|contabil|fiscal))\b"),
    # SAP
    re.compile(
        r"\b(?:sap\s+(?:sd|fi|mm|co|pp|wm|qm|pm|hcm|hr|basis|ecc|s/?4hana|b1|business\s+one|cpi|pi|po|bw|ariba)|"
        r"abap|s/?4hana|s4hana|successfactors)\b"
    ),
    re.compile(
        r"\b(?:sustentacao|suporte|consultor(?:ia)?|modulos?|erp|"
        r"experiencia(?:\s+obrigatoria)?\s+(?:em|com)|atuacao\s+(?:em|com)|dominio\s+(?:de|em))\s+sap\b"
    ),
    # TOTVS Protheus / Datasul / ADVPL
    re.compile(r"\b(?:totvs\s+(?:protheus|datasul|rm|fluig|logix)|protheus|datasul|advpl|fluig)\b"),
    re.compile(r"\b(?:sustentacao|suporte|analista|consultor(?:ia)?|erp|experiencia\s+(?:em|com))\s+totvs\b"),
    # Salesforce core
    re.compile(
        r"\b(?:salesforce\s+(?:admin|service\s+cloud|sales\s+cloud|marketing\s+cloud|commerce\s+cloud|crm|platform|developer)|"
        r"administrador(?:a)?\s+(?:de\s+)?salesforce|sustentacao\s+salesforce|suporte\s+salesforce|"
        r"plataforma\s+salesforce|crm\s+salesforce|experiencia(?:\s+obrigatoria)?\s+(?:em|com)\s+salesforce|"
        r"dominio\s+(?:de|em)\s+salesforce|lightning\s+web\s+components)\b"
    ),
    # Oracle ERP proprietário (sem bloquear SQL / Oracle, Oracle Database ou PL/SQL)
    re.compile(
        r"\b(?:oracle\s+(?:fusion(?:\s+cloud(?:\s+erp)?)?|cloud\s+erp|erp(?:\s+cloud)?|"
        r"integration\s+cloud|ebs|e-business\s+suite|oic(?:\s+gen\s*3)?)|"
        r"e-business\s+suite|peoplesoft|jd\s+edwards|netsuite|oic\s+gen\s*3)\b"
    ),
    re.compile(r"\b(?:oracle\b[^.\n;]{0,80}\bfbdi|fbdi\b[^.\n;]{0,80}\boracle)\b"),
)


@dataclass(frozen=True)
class GateViolation:
    rule_id: str
    reason: str
    span: str

    def __post_init__(self) -> None:
        if not str(self.rule_id or "").strip():
            raise ValueError("GateViolation.rule_id não pode ser vazio.")
        if not str(self.reason or "").strip():
            raise ValueError("GateViolation.reason não pode ser vazio.")
        if not str(self.span or "").strip():
            raise ValueError("GateViolation.span deve conter um trecho literal não vazio.")

    def to_dict(self) -> dict[str, str]:
        return {
            "rule_id": self.rule_id,
            "reason": self.reason,
            "span": self.span,
        }


@dataclass(frozen=True)
class GateResult:
    passed: bool
    violations: list[GateViolation]
    warnings: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "violations": [violation.to_dict() for violation in self.violations],
        }


HardGateResult = GateResult


@dataclass(frozen=True)
class _TextSegment:
    text: str
    is_desirable: bool


@dataclass(frozen=True)
class _FoldedText:
    original: str
    folded: str
    index_map: list[int]


@dataclass(frozen=True)
class _PreparedClause:
    text: _FoldedText
    section_is_desirable: bool
    is_desirable: bool


@dataclass(frozen=True)
class _PreparedJobContext:
    title: _FoldedText
    description: _FoldedText
    clauses: tuple[_PreparedClause, ...]
    location_complement: _FoldedText = field(
        default_factory=lambda: _FoldedText(original="", folded="", index_map=[])
    )


def _clean_html_text(value: Any) -> str:
    """Decodifica entidades HTML (&aacute;, &ccedil;, &nbsp;, etc.) antes das regras do gate."""
    text = str(value or "")
    if not text:
        return ""
    for _ in range(2):
        if "&" not in text:
            break
        unescaped = html.unescape(text)
        if unescaped == text:
            break
        text = unescaped
    if "\xa0" in text:
        text = text.replace("\xa0", " ")
    return text


def _build_ascii_fold_map(original: str) -> tuple[str, list[int]]:
    """Retorna (texto minúsculo sem acentos, mapa de índice dobrado -> índice original)."""
    folded_chars: list[str] = []
    index_map: list[int] = []
    for idx, ch in enumerate(original):
        decomposed = unicodedata.normalize("NFKD", ch)
        base = "".join(c for c in decomposed if not unicodedata.combining(c)).lower()
        for folded_ch in base:
            folded_chars.append(folded_ch)
            index_map.append(idx)
    return "".join(folded_chars), index_map


def _fold_text(original: str) -> _FoldedText:
    if not original:
        return _FoldedText(original="", folded="", index_map=[])
    folded, index_map = _build_ascii_fold_map(original)
    return _FoldedText(original=original, folded=folded, index_map=index_map)


def _slice_original(original: str, index_map: list[int], start: int, end: int) -> str:
    if end <= start or not index_map or start >= len(index_map):
        return ""
    orig_start = index_map[start]
    orig_end = index_map[min(end - 1, len(index_map) - 1)] + 1
    return original[orig_start:orig_end].strip()


def _find_literal_match_folded(
    folded_text: _FoldedText,
    patterns: tuple[re.Pattern[str], ...],
    exclude_predicate=None,
) -> str | None:
    if not folded_text.original:
        return None
    for pattern in patterns:
        for match in pattern.finditer(folded_text.folded):
            if exclude_predicate is not None and exclude_predicate(folded_text.folded, match):
                continue
            span = _slice_original(folded_text.original, folded_text.index_map, match.start(), match.end())
            if span:
                return span
    return None


def _find_literal_match(
    original: str,
    patterns: tuple[re.Pattern[str], ...],
    exclude_predicate=None,
) -> str | None:
    cleaned = _clean_html_text(original)
    if not cleaned:
        return None
    return _find_literal_match_folded(_fold_text(cleaned), patterns, exclude_predicate=exclude_predicate)


def _split_mandatory_vs_desirable_folded(desc_ft: _FoldedText) -> list[_TextSegment]:
    """Segmenta texto já dobrado em blocos preservando substrings literais e flag is_desirable."""
    description = desc_ft.original
    if not description or not description.strip():
        return []
    folded = desc_ft.folded
    index_map = desc_ft.index_map
    headers = list(_SECTION_HEADER_RE.finditer(folded))
    if not headers:
        return [_TextSegment(text=description, is_desirable=False)]

    segments: list[_TextSegment] = []
    cursor = 0
    current_desirable = False

    for match in headers:
        header_start = match.start("header")
        if header_start > cursor:
            piece = _slice_original(description, index_map, cursor, header_start)
            if piece:
                segments.append(_TextSegment(text=piece, is_desirable=current_desirable))
        header_text = match.group("header").strip()
        current_desirable = any(kw in header_text for kw in _DESIRABLE_HEADER_KEYWORDS)
        cursor = match.end()

    if cursor < len(folded):
        tail = _slice_original(description, index_map, cursor, len(folded))
        if tail:
            segments.append(_TextSegment(text=tail, is_desirable=current_desirable))

    return segments or [_TextSegment(text=description, is_desirable=False)]


def _split_mandatory_vs_desirable(description: str) -> list[_TextSegment]:
    """Segmenta texto em blocos preservando substrings literais e flag is_desirable."""
    if not description or not description.strip():
        return []
    return _split_mandatory_vs_desirable_folded(_fold_text(description))


def _split_clauses_literal(text: str) -> list[str]:
    parts = re.split(r"(?:[\n;]+|(?<=[.!?])\s+)", text)
    return [part.strip() for part in parts if part and part.strip()]


def _clause_is_desirable(clause_folded: str, section_is_desirable: bool) -> bool:
    if _INLINE_DESIRABLE_RE.search(clause_folded):
        return True
    if section_is_desirable:
        if _INLINE_MANDATORY_OVERRIDE_RE.search(clause_folded):
            return False
        return True
    return False


def _prepare_job_context(job: dict[str, Any]) -> _PreparedJobContext:
    """Pré-dobra título/descrição/complemento e pré-segmenta cláusulas uma única vez por vaga."""
    title_ft = _fold_text(_clean_html_text(job.get("title")))
    desc_ft = _fold_text(_clean_html_text(job.get("description")))
    comp_ft = _fold_text(_clean_html_text(job.get("location_complement")))
    prepared_clauses: list[_PreparedClause] = []
    for segment in _split_mandatory_vs_desirable_folded(desc_ft):
        for clause in _split_clauses_literal(segment.text):
            clause_ft = _fold_text(clause)
            prepared_clauses.append(
                _PreparedClause(
                    text=clause_ft,
                    section_is_desirable=segment.is_desirable,
                    is_desirable=_clause_is_desirable(clause_ft.folded, segment.is_desirable),
                )
            )
    return _PreparedJobContext(
        title=title_ft,
        description=desc_ft,
        clauses=tuple(prepared_clauses),
        location_complement=comp_ft,
    )


def _scan_mandatory_clauses(
    clauses: tuple[_PreparedClause, ...],
    patterns: tuple[re.Pattern[str], ...],
    exclude_predicate=None,
) -> str | None:
    """Varre cláusulas obrigatórias pré-segmentadas retornando o primeiro span literal encontrado."""
    for clause in clauses:
        if clause.is_desirable:
            continue
        span = _find_literal_match_folded(clause.text, patterns, exclude_predicate=exclude_predicate)
        if span:
            return span
    return None


def _is_truthy_flag(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "sim", "yes", "y"}
    return False


def _enabled_rules(profile: dict[str, Any] | None) -> set[str]:
    enabled = set(GATE_RULE_IDS)
    if not isinstance(profile, dict):
        return enabled
    constraints = profile.get("hard_constraints_rejeicao")
    if not isinstance(constraints, list):
        return enabled
    for item in constraints:
        if not isinstance(item, dict):
            continue
        raw_id = str(item.get("id") or "").strip()
        canonical_id = _RULE_ID_ALIASES.get(raw_id, raw_id)
        if canonical_id in enabled and item.get("enabled") is False:
            enabled.discard(canonical_id)
    return enabled


def _local_cities_from_profile(profile: dict[str, Any] | None) -> tuple[str, ...]:
    if isinstance(profile, dict):
        candidate = profile.get("candidato")
        if isinstance(candidate, dict):
            raw_cities = candidate.get("elegibilidade_local_opcional")
            if isinstance(raw_cities, list):
                cleaned = tuple(norm(c) for c in raw_cities if str(c).strip())
                if cleaned:
                    return cleaned
    return GRANDE_JOAO_PESSOA_CITIES


def _resolve_reference_date(reference_date: date | datetime | None) -> date:
    if isinstance(reference_date, datetime):
        return reference_date.date()
    if isinstance(reference_date, date):
        return reference_date
    return datetime.now(BR_TZ).date()


def _check_vaga_inativa(job: dict[str, Any], ref_date: date) -> GateViolation | None:
    liveness_status = norm(job.get("liveness_status", ""))
    liveness_span = str(job.get("liveness_span") or "").strip()
    enrichment_status = norm(job.get("enrichment_status", ""))
    http_status = job.get("http_status")

    if liveness_status in DEAD_LIVENESS_STATUSES:
        if liveness_status == "dead_http_404":
            span = liveness_span or (f"HTTP {http_status}" if http_status in DEAD_HTTP_CODES else "HTTP 404/410")
            return GateViolation(
                rule_id="hc_vaga_inativa",
                reason="Vaga retornou HTTP 404/410 no enriquecimento.",
                span=span,
            )
        span = liveness_span or str(job.get("liveness_reason") or "liveness_status=dead_soft_404")
        return GateViolation(
            rule_id="hc_vaga_inativa",
            reason="Vaga detectada como encerrada (soft-404).",
            span=span,
        )

    if http_status in DEAD_HTTP_CODES:
        return GateViolation(
            rule_id="hc_vaga_inativa",
            reason="Vaga retornou HTTP 404/410.",
            span=f"HTTP {http_status}",
        )

    if enrichment_status in {"closed_http_404", "closed_soft_404"}:
        span = liveness_span or f"enrichment_status={enrichment_status}"
        return GateViolation(
            rule_id="hc_vaga_inativa",
            reason="Vaga marcada como encerrada durante enriquecimento.",
            span=span,
        )

    raw_status = str(job.get("job_status") or job.get("status") or "").strip()
    if raw_status and norm(raw_status) in CLOSED_JOB_STATUSES:
        return GateViolation(
            rule_id="hc_vaga_inativa",
            reason="Metadado de status indica vaga encerrada ou expirada.",
            span=f"metadata:status={raw_status}",
        )

    raw_exp = str(job.get("expires_at") or job.get("exp") or "").strip()
    if raw_exp:
        exp_dt = parse_date(raw_exp)
        if exp_dt is not None and exp_dt.date() < ref_date:
            return GateViolation(
                rule_id="hc_vaga_inativa",
                reason=f"Data de expiração anterior à referência ({ref_date.isoformat()}).",
                span=f"metadata:exp={raw_exp}",
            )

    return None


def _is_foreign_token(raw_value: str) -> bool:
    cleaned = norm(raw_value)
    if not cleaned:
        return False
    tokens = set(re.findall(r"[a-z0-9]+", cleaned))
    if tokens.intersection(_BR_TOKENS):
        return False
    if cleaned in _EXPLICIT_FOREIGN_MARKERS or tokens.intersection(_EXPLICIT_FOREIGN_MARKERS):
        return True
    return False


def _span_mentions_local_pb(span_folded: str, local_cities: tuple[str, ...]) -> bool:
    for city in local_cities:
        if city and re.search(rf"\b{re.escape(city)}\b", span_folded):
            return True
    if re.search(r"\b(?:paraiba|grande\s+joao\s+pessoa)\b", span_folded):
        return True
    return False


def _span_mentions_non_pb_location(span_folded: str, original_span: str = "") -> bool:
    for loc in _NON_PB_LOCATION_TOKENS:
        if re.search(rf"\b{re.escape(loc)}\b", span_folded):
            return True
    if _NON_PB_UF_SUFFIX_FOLDED_RE.search(span_folded):
        return True
    if original_span and _NON_PB_UF_UPPER_ORIGINAL_RE.search(original_span):
        return True
    return False


def _same_clause_window(folded: str, pos_start: int, pos_end: int, back: int = 40, fwd: int = 35) -> str:
    prefix = _same_clause_prefix(folded, pos_start, max_lookback=back)
    tail_raw = folded[pos_end:min(len(folded), pos_end + fwd)]
    sep = re.search(r"[\n.;!?|•]", tail_raw)
    suffix = tail_raw[:sep.start()] if sep else tail_raw
    return f"{prefix}{folded[pos_start:pos_end]}{suffix}"


def _same_clause_prefix(folded: str, pos: int, max_lookback: int = 240) -> str:
    start = max(0, pos - max_lookback)
    chunk = folded[start:pos]
    last_sep = max(
        chunk.rfind("\n"),
        chunk.rfind(";"),
        chunk.rfind("."),
        chunk.rfind("!"),
        chunk.rfind("?"),
        chunk.rfind("|"),
        chunk.rfind("•"),
    )
    if last_sep != -1:
        chunk = chunk[last_sep + 1:]
    return chunk


def _is_negated_modality_match(folded: str, match: re.Match[str]) -> bool:
    """Verifica negação explícita apenas na mesma sub-cláusula que governa o match atual."""
    left_start = max(0, match.start() - 80)
    left_before = folded[left_start:match.start()]
    last_break_end = 0
    for br in _NEGATION_SUBCLAUSE_BREAK_RE.finditer(left_before):
        last_break_end = br.end()
    sub_before = left_before[last_break_end:]

    matched_slice = folded[match.start():match.end()]
    head = _MODALITY_HEAD_TOKEN_RE.search(matched_slice)
    before_head = sub_before + (matched_slice[:head.start()] if head is not None else "")
    if _EN_NEGATED_PREFIX_RE.search(before_head) or _PT_NEGATED_PREFIX_RE.search(before_head):
        return True

    tail_raw = folded[match.end():min(len(folded), match.end() + 45)]
    return bool(_POSTPOSED_NEGATED_SUFFIX_RE.search(tail_raw))


def _is_routed_onsite_mention(folded: str, match: re.Match[str]) -> bool:
    matched_text = folded[match.start():match.end()]
    effective_start = match.start()
    if re.match(r"^(?:atendimento|suporte)\s+presencial\b", matched_text):
        pass
    elif re.match(r"^presencial\b", matched_text):
        before_start = max(0, match.start() - 16)
        before_match = folded[before_start:match.start()]
        head = re.search(r"\b(?:atendimento|suporte)\s+$", before_match)
        if head is None:
            return False
        effective_start = before_start + head.start()
    else:
        return False

    prefix = _same_clause_prefix(folded, effective_start)
    last_routing: re.Match[str] | None = None
    for routing_match in _ROUTING_TO_ONSITE_RE.finditer(prefix):
        last_routing = routing_match
    if last_routing is None:
        return False
    between = prefix[last_routing.end():]
    if _ONSITE_SELF_EXECUTION_RE.search(between):
        return False
    return True


def _check_modalidade_inelegivel(
    job: dict[str, Any],
    section: str | None,
    local_cities: tuple[str, ...],
    ctx: _PreparedJobContext | None = None,
) -> GateViolation | None:
    prepared = ctx if ctx is not None else _prepare_job_context(job)

    # 1. País / mercado estrangeiro explícito (MENA, USA, EU, etc.)
    for field_name in ("country", "market"):
        raw_val = str(job.get(field_name) or "").strip()
        if raw_val and _is_foreign_token(raw_val):
            return GateViolation(
                rule_id="hc_modalidade_inelegivel",
                reason="Vaga pertence a país ou mercado fora do Brasil.",
                span=f"metadata:{field_name}={raw_val}",
            )

    raw_city = str(job.get("city") or "").strip()
    raw_state = str(job.get("state") or "").strip()
    raw_work_model = str(job.get("work_model") or "").strip()

    # Cidade estrangeira explícita (ex.: Austin, USA; Berlin, Germany; Dubai)
    if raw_city and _is_foreign_token(raw_city):
        return GateViolation(
            rule_id="hc_modalidade_inelegivel",
            reason="Localização da vaga está fora do Brasil.",
            span=raw_city,
        )

    for text_ft in (prepared.title, prepared.description, prepared.location_complement):
        foreign_desc_span = _find_literal_match_folded(text_ft, _FOREIGN_DESC_PATTERNS)
        if foreign_desc_span:
            return GateViolation(
                rule_id="hc_modalidade_inelegivel",
                reason="Descrição exige elegibilidade geográfica fora do Brasil.",
                span=foreign_desc_span,
            )

    # 2. Determinar seção efetiva respeitando "Silence is never treated as failure"
    raw_eff_sec = section if section is not None else job.get("section")
    effective_section = raw_eff_sec if raw_eff_sec in {"remoto_br", "grande_joao_pessoa"} else None
    if effective_section is None:
        if raw_work_model or raw_city or raw_state:
            # Se só temos cidade genérica "Brasil"/"Brazil" sem work_model, tratar como silêncio
            city_norm = norm(raw_city)
            if not raw_work_model and not raw_state and city_norm in _BR_TOKENS:
                effective_section = "remoto_br"
            else:
                classified = classify_section(job, local_cities=local_cities)
                if classified is None:
                    meta_parts = [p for p in (raw_work_model, raw_city, raw_state) if p]
                    span = " / ".join(meta_parts) or "metadata:modalidade_inelegivel"
                    return GateViolation(
                        rule_id="hc_modalidade_inelegivel",
                        reason="Modalidade ou localização fora da política elegível (100% Remoto BR ou Grande João Pessoa/PB).",
                        span=span,
                    )
                effective_section = classified
        else:
            effective_section = "silent"

    raw_city_norm = norm(raw_city)

    def _exclude_false_remote(folded: str, match: re.Match[str], original_text: str = "") -> bool:
        clause_window = _same_clause_window(folded, match.start(), match.end(), back=40, fwd=45)
        if _HYBRID_TECH_FALSE_POSITIVE_RE.search(clause_window):
            return True
        if _is_negated_modality_match(folded, match):
            return True
        if _is_routed_onsite_mention(folded, match):
            return True
        matched_text = folded[match.start():match.end()]
        # Menção explícita à Grande João Pessoa/PB (ou cidade do anúncio já na Grande JP sem conflito não-PB)
        non_pb_in_clause = _span_mentions_non_pb_location(clause_window)
        if _span_mentions_local_pb(clause_window, local_cities) and not non_pb_in_clause:
            return True
        if raw_city_norm and _span_mentions_local_pb(raw_city_norm, local_cities) and not non_pb_in_clause:
            return True
        # "residir em ..." só bloqueia se não for Brasil/Paraíba/Grande João Pessoa
        if matched_text.startswith(("residir", "morar", "residencia", "disponibilidade", "apenas")):
            if _span_mentions_local_pb(matched_text, local_cities) or re.search(r"\b(?:brasil|brazil)\b", matched_text):
                return True
        return False

    def _find_workplace_location_conflict(text_ft: _FoldedText) -> str | None:
        if not text_ft.original:
            return None
        for match in _WORKPLACE_LOCATION_LABEL_RE.finditer(text_ft.folded):
            raw_loc_folded = _WORKPLACE_SENTENCE_SPLIT_RE.split(match.group("loc"), maxsplit=1)[0]
            if not raw_loc_folded.strip():
                continue
            orig_span = _slice_original(
                text_ft.original,
                text_ft.index_map,
                match.start(),
                match.start("loc") + len(raw_loc_folded),
            )
            if _WORKPLACE_REMOTE_OK_RE.search(raw_loc_folded):
                continue
            if _span_mentions_local_pb(raw_loc_folded, local_cities):
                continue
            if _span_mentions_non_pb_location(raw_loc_folded, orig_span):
                return orig_span
        return None

    # 3. Seção secundária Grande João Pessoa/PB: presencial/híbrido na Grande JP é permitido
    if effective_section == "grande_joao_pessoa":
        def _exclude_local_pb_match(folded: str, match: re.Match[str]) -> bool:
            if _exclude_false_remote(folded, match):
                return True
            matched_folded = folded[match.start():match.end()]
            return not (
                _span_mentions_non_pb_location(matched_folded)
                and not _span_mentions_local_pb(matched_folded, local_cities)
            )

        for text_ft in (prepared.title, prepared.description, prepared.location_complement):
            span = _find_literal_match_folded(
                text_ft,
                _FALSE_REMOTE_PATTERNS,
                exclude_predicate=_exclude_local_pb_match,
            )
            if span:
                return GateViolation(
                    rule_id="hc_modalidade_inelegivel",
                    reason="Descrição exige atuação presencial/híbrida ou residência fora da Grande João Pessoa/PB.",
                    span=span,
                )
            workplace_span = _find_workplace_location_conflict(text_ft)
            if workplace_span:
                return GateViolation(
                    rule_id="hc_modalidade_inelegivel",
                    reason="Vaga aponta localidade de trabalho fixa fora da Grande João Pessoa/PB sem qualificador remoto.",
                    span=workplace_span,
                )
        return None

    # 4. Seção primária remoto_br (ou silêncio de metadados): detectar falso remoto no texto/complemento
    if effective_section == "remoto_br" and raw_work_model:
        wm_norm = norm(raw_work_model)
        if any(tok in wm_norm for tok in _NON_REMOTE_WM_TOKENS):
            span = f"{raw_work_model} / {raw_city}".strip(" /")
            return GateViolation(
                rule_id="hc_modalidade_inelegivel",
                reason="Metadado de modalidade contradiz política 100% remota.",
                span=span,
            )

    for text_ft in (prepared.title, prepared.description):
        span = _find_literal_match_folded(text_ft, _FALSE_REMOTE_PATTERNS, exclude_predicate=_exclude_false_remote)
        if span:
            return GateViolation(
                rule_id="hc_modalidade_inelegivel",
                reason="Vaga anunciada como remota contém exigência presencial, híbrida ou de residência (falso remoto).",
                span=span,
            )
        workplace_span = _find_workplace_location_conflict(text_ft)
        if workplace_span:
            return GateViolation(
                rule_id="hc_modalidade_inelegivel",
                reason="Vaga aponta localidade de trabalho fixa fora da Grande João Pessoa/PB sem qualificador remoto.",
                span=workplace_span,
            )

    if prepared.location_complement.original:
        comp_span = _find_literal_match_folded(
            prepared.location_complement,
            _COMPLEMENT_MODALITY_PATTERNS,
            exclude_predicate=_exclude_false_remote,
        )
        if comp_span and not _span_mentions_local_pb(prepared.location_complement.folded, local_cities):
            return GateViolation(
                rule_id="hc_modalidade_inelegivel",
                reason="Complemento de localização indica exigência presencial ou híbrida fora da Grande João Pessoa/PB.",
                span=comp_span,
            )

    if (
        is_linkedin_job(job)
        and effective_section == "remoto_br"
        and len(str(job.get("description") or "").strip()) >= 400
        and raw_city_norm
        and not _is_generic_or_remote_city(raw_city_norm)
        and _span_mentions_non_pb_location(raw_city_norm, raw_city)
        and not _span_mentions_local_pb(raw_city_norm, local_cities)
        and not _has_unequivocal_remote_text(job.get("title") or "", job.get("description") or "")
        and not bool(job.get("modality_confirmed_by_source"))
    ):
        return GateViolation(
            rule_id="hc_modalidade_inelegivel",
            reason="Vaga do LinkedIn com localidade fora da Grande João Pessoa/PB sem confirmação remota na página ou descrição.",
            span=f"linkedin:{raw_city}",
        )

    return None


def _check_idioma_obrigatorio(
    job: dict[str, Any],
    ctx: _PreparedJobContext | None = None,
) -> tuple[GateViolation | None, list[dict[str, str]]]:
    prepared = ctx if ctx is not None else _prepare_job_context(job)
    warnings: list[dict[str, str]] = []

    # 1. Idioma no título é tratado como requisito obrigatório (salvo se básico/técnico/desejável)
    if prepared.title.original:
        title_folded = prepared.title.folded
        if not _ENGLISH_SAFE_CLAUSE_RE.search(title_folded) and not _INLINE_DESIRABLE_RE.search(title_folded):
            span = _find_literal_match_folded(prepared.title, _ENGLISH_BLOCK_PATTERNS)
            if span:
                return (
                    GateViolation(
                        rule_id="hc_idioma_obrigatorio",
                        reason="Título da vaga exige inglês acima do nível básico/técnico.",
                        span=span,
                    ),
                    warnings,
                )
            span = _find_literal_match_folded(prepared.title, _SPANISH_BLOCK_PATTERNS)
            if span:
                return (
                    GateViolation(
                        rule_id="hc_idioma_obrigatorio",
                        reason="Título da vaga exige espanhol avançado/fluente/bilíngue.",
                        span=span,
                    ),
                    warnings,
                )
            span = _find_literal_match_folded(prepared.title, (_TITLE_BILINGUAL_PATTERN,))
            if span:
                return (
                    GateViolation(
                        rule_id="hc_idioma_obrigatorio",
                        reason="Título da vaga exige perfil bilíngue.",
                        span=span,
                    ),
                    warnings,
                )

    # 2. Descrição já pré-segmentada entre Obrigatórios vs Diferenciais/Desejáveis
    for clause in prepared.clauses:
        clause_folded = clause.text.folded
        is_desirable = clause.is_desirable

        en_span = _find_literal_match_folded(clause.text, _ENGLISH_BLOCK_PATTERNS)
        if en_span:
            # Se a cláusula especifica inglês básico/técnico e menciona nível maior só como desejável
            if _ENGLISH_SAFE_CLAUSE_RE.search(clause_folded) and _INLINE_DESIRABLE_RE.search(clause_folded):
                is_desirable = True
            if is_desirable:
                warnings.append({
                    "rule_id": "hc_idioma_obrigatorio",
                    "severity": "warning",
                    "reason": "Inglês acima do básico listado apenas como diferencial/desejável.",
                    "span": en_span,
                })
            else:
                return (
                    GateViolation(
                        rule_id="hc_idioma_obrigatorio",
                        reason="Requisito obrigatório de inglês acima do nível básico/técnico.",
                        span=en_span,
                    ),
                    warnings,
                )

        es_span = _find_literal_match_folded(clause.text, _SPANISH_BLOCK_PATTERNS)
        if es_span:
            if is_desirable:
                warnings.append({
                    "rule_id": "hc_idioma_obrigatorio",
                    "severity": "warning",
                    "reason": "Espanhol avançado/fluente listado apenas como diferencial/desejável.",
                    "span": es_span,
                })
            else:
                return (
                    GateViolation(
                        rule_id="hc_idioma_obrigatorio",
                        reason="Requisito obrigatório de espanhol avançado/fluente/bilíngue.",
                        span=es_span,
                    ),
                    warnings,
                )

    # 3. Descrição inteiramente em inglês (incompatível com inglês básico/técnico)
    if len(prepared.description.original) >= 180:
        en_hits = len(_EN_STOPWORD_RE.findall(prepared.description.folded))
        pt_hits = len(_PT_STOPWORD_RE.findall(prepared.description.folded))
        if en_hits >= 12 and pt_hits <= 3 and en_hits >= max(12, pt_hits * 4):
            first_snippet = " ".join(prepared.description.original.split())[:120]
            return (
                GateViolation(
                    rule_id="hc_idioma_obrigatorio",
                    reason="Descrição da vaga está inteiramente em inglês (incompatível com inglês básico/técnico).",
                    span=first_snippet,
                ),
                warnings,
            )

    return None, warnings


def _check_tipo_vaga_inelegivel(
    job: dict[str, Any],
    ctx: _PreparedJobContext | None = None,
) -> GateViolation | None:
    prepared = ctx if ctx is not None else _prepare_job_context(job)

    # 1. Metadado vacancy_type
    raw_vtype = str(job.get("vacancy_type") or "").strip()
    if raw_vtype and norm(raw_vtype) in _EXCLUDED_VACANCY_TYPES:
        return GateViolation(
            rule_id="hc_tipo_vaga_inelegivel",
            reason="Tipo de vaga excluído (banco de talentos, estágio, aprendiz ou PcD exclusivo).",
            span=f"metadata:type={raw_vtype}",
        )

    # 2. Metadado seniority / contract_types
    raw_seniority = str(job.get("seniority") or "").strip()
    if raw_seniority and _find_literal_match(raw_seniority, _INTERN_TITLE_PATTERNS):
        return GateViolation(
            rule_id="hc_tipo_vaga_inelegivel",
            reason="Senioridade de entrada excluída (estágio/aprendiz/trainee).",
            span=f"metadata:seniority={raw_seniority}",
        )

    contracts = job.get("contract_types")
    if isinstance(contracts, list):
        for ct in contracts:
            raw_ct = str(ct or "").strip()
            if raw_ct and _find_literal_match(raw_ct, _INTERN_TITLE_PATTERNS):
                return GateViolation(
                    rule_id="hc_tipo_vaga_inelegivel",
                    reason="Tipo de contrato excluído (estágio/aprendiz/trainee).",
                    span=f"metadata:contract_types={raw_ct}",
                )

    # 3. Banco de talentos (título ou descrição)
    for text_ft in (prepared.title, prepared.description):
        span = _find_literal_match_folded(text_ft, _TALENT_POOL_PATTERNS)
        if span:
            return GateViolation(
                rule_id="hc_tipo_vaga_inelegivel",
                reason="Vaga identificada como banco de talentos ou cadastro reserva.",
                span=span,
            )

    # 4. Estágio / Aprendiz / Trainee (título ou declaração explícita na descrição)
    intern_title_span = _find_literal_match_folded(prepared.title, _INTERN_TITLE_PATTERNS)
    if intern_title_span:
        return GateViolation(
            rule_id="hc_tipo_vaga_inelegivel",
            reason="Vaga de estágio, jovem aprendiz ou trainee.",
            span=intern_title_span,
        )

    intern_desc_span = _find_literal_match_folded(prepared.description, _INTERN_DESC_PATTERNS)
    if intern_desc_span:
        return GateViolation(
            rule_id="hc_tipo_vaga_inelegivel",
            reason="Descrição declara vaga de estágio, jovem aprendiz ou trainee.",
            span=intern_desc_span,
        )

    # 5. PcD exclusivo / afirmativo exclusivo (SEM bloquear Gupy disabilities=true / "também para PcD")
    if prepared.title.original and not _PCD_INCLUSIVE_RE.search(prepared.title.folded):
        pcd_title_span = _find_literal_match_folded(prepared.title, _PCD_EXCLUSIVE_TITLE_PATTERNS)
        if pcd_title_span:
            return GateViolation(
                rule_id="hc_tipo_vaga_inelegivel",
                reason="Título indica vaga exclusiva/afirmativa para PcD.",
                span=pcd_title_span,
            )
        if _is_truthy_flag(job.get("pcd")):
            pcd_isolated_span = _find_literal_match_folded(prepared.title, _PCD_ISOLATED_TITLE_PATTERNS)
            if pcd_isolated_span:
                return GateViolation(
                    rule_id="hc_tipo_vaga_inelegivel",
                    reason="Metadado pcd=True combinado com marcador PcD no título indica vaga exclusiva para PcD.",
                    span=pcd_isolated_span,
                )

    for clause in prepared.clauses:
        if _PCD_INCLUSIVE_RE.search(clause.text.folded):
            continue
        pcd_desc_span = _find_literal_match_folded(clause.text, _PCD_EXCLUSIVE_DESC_PATTERNS)
        if pcd_desc_span:
            return GateViolation(
                rule_id="hc_tipo_vaga_inelegivel",
                reason="Descrição declara vaga exclusiva/afirmativa para PcD.",
                span=pcd_desc_span,
            )

    return None


def _check_dev_producao(
    job: dict[str, Any],
    ctx: _PreparedJobContext | None = None,
) -> GateViolation | None:
    prepared = ctx if ctx is not None else _prepare_job_context(job)

    title_span = _find_literal_match_folded(prepared.title, _DEV_TITLE_PATTERNS)
    if title_span:
        return GateViolation(
            rule_id="hc_dev_producao",
            reason="Título indica escopo de desenvolvimento/programação em produção.",
            span=title_span,
        )

    def _exclude_safe_dev(folded: str, match: re.Match[str]) -> bool:
        matched_text = re.sub(r"\s+", " ", folded[match.start():match.end()]).strip()
        if matched_text in _DEV_DEGREE_MATCHES:
            before = folded[max(0, match.start() - 60):match.start()]
            if _DEV_DEGREE_PRECEDING_RE.search(before):
                return True
        window = folded[max(0, match.start() - 35):min(len(folded), match.end() + 35)]
        return _DEV_SAFE_CONTEXT_RE.search(window) is not None

    span = _scan_mandatory_clauses(prepared.clauses, _DEV_DESC_PATTERNS, exclude_predicate=_exclude_safe_dev)
    if span:
        return GateViolation(
            rule_id="hc_dev_producao",
            reason="Requisito obrigatório de desenvolvimento/programação de código em produção.",
            span=span,
        )
    return None


def _check_dba_puro(
    job: dict[str, Any],
    ctx: _PreparedJobContext | None = None,
) -> GateViolation | None:
    prepared = ctx if ctx is not None else _prepare_job_context(job)

    title_span = _find_literal_match_folded(prepared.title, _DBA_TITLE_PATTERNS)
    if title_span:
        return GateViolation(
            rule_id="hc_dba_puro",
            reason="Título indica escopo de DBA puro (administração de SGBD).",
            span=title_span,
        )

    def _exclude_dba_liaison(folded: str, match: re.Match[str]) -> bool:
        matched_text = folded[match.start():match.end()]
        if matched_text == "dba":
            window = folded[max(0, match.start() - 45):min(len(folded), match.end() + 20)]
            if _DBA_SAFE_LIAISON_RE.search(window):
                return True
        return False

    span = _scan_mandatory_clauses(prepared.clauses, _DBA_DESC_PATTERNS, exclude_predicate=_exclude_dba_liaison)
    if span:
        return GateViolation(
            rule_id="hc_dba_puro",
            reason="Requisito obrigatório de administração de SGBD / DBA puro.",
            span=span,
        )
    return None


def _check_erp_fiscal_contabil(
    job: dict[str, Any],
    ctx: _PreparedJobContext | None = None,
) -> GateViolation | None:
    prepared = ctx if ctx is not None else _prepare_job_context(job)

    title_span = _find_literal_match_folded(prepared.title, _ERP_FISCAL_TITLE_PATTERNS)
    if title_span:
        return GateViolation(
            rule_id="hc_erp_fiscal_contabil",
            reason="Título indica foco em ERP fiscal/contábil ou plataforma core não evidenciada (SAP/TOTVS/Salesforce/Oracle ERP).",
            span=title_span,
        )

    span = _scan_mandatory_clauses(prepared.clauses, _ERP_FISCAL_DESC_PATTERNS)
    if span:
        return GateViolation(
            rule_id="hc_erp_fiscal_contabil",
            reason="Escopo obrigatório em rotina fiscal/contábil ou plataforma core não evidenciada (SAP/TOTVS/Salesforce/Oracle ERP).",
            span=span,
        )
    return None


def evaluate_hard_gate(
    job: dict[str, Any],
    profile: dict[str, Any] | None = None,
    section: str | None = None,
    reference_date: date | datetime | None = None,
) -> GateResult:
    """Executa o Estágio 2 (Hard-Constraint Gate) antes de qualquer scoring final."""
    if not isinstance(job, dict):
        raise TypeError(f"job deve ser dict; recebido: {type(job).__name__}")

    enabled = _enabled_rules(profile)
    local_cities = _local_cities_from_profile(profile)
    ref_date = _resolve_reference_date(reference_date)
    ctx = _prepare_job_context(job)

    violations: list[GateViolation] = []
    warnings: list[dict[str, str]] = []

    if "hc_vaga_inativa" in enabled:
        v = _check_vaga_inativa(job, ref_date)
        if v is not None:
            violations.append(v)

    if "hc_modalidade_inelegivel" in enabled:
        v = _check_modalidade_inelegivel(job, section, local_cities, ctx=ctx)
        if v is not None:
            violations.append(v)

    if "hc_idioma_obrigatorio" in enabled:
        v, lang_warnings = _check_idioma_obrigatorio(job, ctx=ctx)
        warnings.extend(lang_warnings)
        if v is not None:
            violations.append(v)

    if "hc_tipo_vaga_inelegivel" in enabled:
        v = _check_tipo_vaga_inelegivel(job, ctx=ctx)
        if v is not None:
            violations.append(v)

    if "hc_dev_producao" in enabled:
        v = _check_dev_producao(job, ctx=ctx)
        if v is not None:
            violations.append(v)

    if "hc_dba_puro" in enabled:
        v = _check_dba_puro(job, ctx=ctx)
        if v is not None:
            violations.append(v)

    if "hc_erp_fiscal_contabil" in enabled:
        v = _check_erp_fiscal_contabil(job, ctx=ctx)
        if v is not None:
            violations.append(v)

    return GateResult(passed=len(violations) == 0, violations=violations, warnings=warnings)


def summarize_hard_gate(results: list[GateResult]) -> dict[str, Any]:
    """Sumariza métricas do Hard-Constraint Gate no formato do contrato JSON v3."""
    by_rule: dict[str, int] = {}
    passed = 0
    blocked = 0
    for res in results:
        if res.passed:
            passed += 1
        else:
            blocked += 1
            seen_in_job: set[str] = set()
            for violation in res.violations:
                if violation.rule_id not in seen_in_job:
                    seen_in_job.add(violation.rule_id)
                    by_rule[violation.rule_id] = by_rule.get(violation.rule_id, 0) + 1
    return {
        "evaluated": len(results),
        "passed": passed,
        "blocked": blocked,
        "by_rule": by_rule,
    }
