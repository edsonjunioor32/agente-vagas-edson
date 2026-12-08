# Design Técnico — `Radar v3` (`2026-12-07-radar-v3`)

Desenho arquitetural enxuto para a evolução brownfield de `edsonjunioor32/agente-vagas-edson`, alinhado às [`ADR-001`](../../adrs/ADR-001-evolucao-brownfield-publico-vs-privado.md), [`ADR-002`](../../adrs/ADR-002-motor-hibrido-3-estagios-e-fontes-cirurgicas.md), [`constitution.md`](../../../constitution.md) e [`GLOSSARY.md`](../../../GLOSSARY.md).

---

## 1. Visão Arquitetural e Fluxo de Dados

```mermaid
flowchart TD
    S0["Snapshot Publico todas-as-vagas (v4 Read-Only)"] --> ING["Ingestao e Normalizacao (src/pipeline.py)"]
    LOC["Conectores Cirurgicos Locais Opcionais (src/connectors/)"] -. "Flag --local-connectors (local)" .-> ING
    PROF["Profile Loader (src/profile_loader.py)"] --> ST1
    PROF --> ST2
    PROF --> ST3

    ING --> WIN["Janela Temporal 7d/14d + Secao remoto_br / grande_joao_pessoa"]
    WIN --> DEDUP["Deduplicador Multi-Chave SQLite WAL+FTS5 (src/dedup_store.py)"]
    DEDUP --> ST1["Estagio 1: Pre-Filtro Deterministico Config-Driven (src/scoring_v3.py)"]
    ST1 --> ENR["Enriquecedor Limpo + Greenhouse API + Anti-404/Soft-404 (src/enrichment.py)"]
    ENR --> ST2["Estagio 2: Hard-Constraint Gate Bloqueante citando span (src/hard_gate.py)"]

    ST2 -- "Bloqueada + span" --> LOG["Auditoria gate_audit_log (SQLite local)"]
    ST2 -- "Aprovada (10-30 finalistas)" --> ST3["Estagio 3: Gemini google-genai Multi-CV A/B/C (src/semantic_evaluator.py)"]
    ST3 --> VER["Verificador Factual verify_cv_facts (src/cv_fact_verifier.py)"]
    ST2 -. "Sem GEMINI_API_KEY (CI)" .-> DET["Fallback Deterministico radar_v3_deterministic"]

    VER --> OUT["Saida Retrocompativel output/vagas_ranqueadas.json, .csv, resumo.md"]
    DET --> OUT
    OUT --> PAGES["GitHub Pages docs/app.js (Retrocompativel + Patch Seguranca Cirurgico)"]
    OUT --> CRM["CRM Local SQLite + CLI (src/crm_cli.py)"]
```

---

## 2. Módulos e *Public Seams* (`src/`)

### 2.1 `src/profile_loader.py` (Novo)
Responsável por carregar e validar o perfil sem misturar dados privados ao CI público.
```python
def resolve_profile_path(explicit_path: str | Path | None = None, root: Path | None = None) -> Path: ...
def validate_profile_schema(profile: dict) -> list[str]: ...
def load_profile(explicit_path: str | Path | None = None, root: Path | None = None) -> dict: ...
```
- **Ordem de resolução:**
  1. `--profile` ou env `RADAR_PROFILE_PATH` (se informado, falha explícita se não existir);
  2. `config/local/perfil_mestre_edson.json` (se existir localmente — gitignored);
  3. `config/perfil.example.json` (fallback versionado no CI);
  4. `perfil.json` (fallback legado com adaptador para o schema v3).

### 2.2 `src/pipeline.py` (Modificado — Preserva *Public Seams* Existentes)
Mantém todas as funções existentes (`decode_snapshot`, `canonical`, `parse_date`, `is_remote`, `norm`, `load_json_url`) e adiciona:
```python
GRANDE_JOAO_PESSOA_CITIES = ("joao pessoa", "cabedelo", "bayeux", "santa rita")

def classify_section(job: dict, local_cities: tuple[str, ...] = GRANDE_JOAO_PESSOA_CITIES) -> str | None:
    """Retorna 'remoto_br', 'grande_joao_pessoa' ou None (descartar)."""

def is_within_window(published: datetime | None, now: datetime, max_age_days: int = 7) -> bool:
    """Valida janela de 7 dias (padrao) ou 14 dias (fallback explicito)."""
```
- `decode_snapshot` passa a extrair também: `pcd` (`bool(at("pcd", index, 0))`), `expires_at` (`at("exp", index, "")`), `job_status` (`at("status", index, "")`), `vacancy_type` (`at("type", index, "")`), `publication_type` (`at("publication_type", index, "")`), `salary_min` (`at("smin", index, None)`), `salary_max` (`at("smax", index, None)`), `salary_currency` (`lookup("currency", at("cur", index))`).

### 2.3 `src/enrichment.py` (Modificado)
```python
def clean_html_text(html_text: str) -> str: ...
def parse_greenhouse_url(url: str) -> tuple[str, str] | None: ...
def fetch_greenhouse_description(url: str, timeout: int = 10, max_bytes: int = 2500000) -> dict | None: ...
def detect_soft_404(body: str, url: str = "") -> tuple[bool, str]: ...
def fetch_job_description(url: str, timeout: int = 10, max_bytes: int = 2500000) -> dict: ...
def enrich_jobs(jobs: list[dict], score_fn, limit: int = 40, workers: int = 6,
                timeout: int = 10, max_bytes: int = 2500000, max_attempts: int = 1) -> dict: ...
```
- **Retorno de `fetch_*` enriquecido (retrocompatível):**
  `{"status": str, "method": str, "error": str, "description": str, "http_status": int | None, "liveness_status": "alive" | "dead_http_404" | "dead_soft_404" | "unknown", "liveness_span": str}`.
- **Ordem de extratores em `fetch_job_description`:**
  1. `fetch_inhire_description` (API InHire + checagem de HTTP 404/410 e `status` encerrado no JSON);
  2. `fetch_greenhouse_description` (Boards API `?content=true` + HTTP 404/410);
  3. `fetch_generic_description` (verifica HTTP 404/410 → verifica `detect_soft_404` no corpo HTTP 200 → `json-ld` → `clean_html_text` sem `nav`/`header`/`footer`/`aside`/boilerplate).

### 2.4 `src/hard_gate.py` (Novo — Estágio 2)
```python
@dataclass(frozen=True)
class GateViolation:
    rule_id: str
    reason: str
    span: str  # trecho literal obrigatorio

@dataclass(frozen=True)
class GateResult:
    passed: bool
    violations: list[GateViolation]

def evaluate_hard_gate(
    job: dict,
    profile: dict,
    section: str | None = None,
    reference_date: date | None = None,
) -> GateResult: ...
```
- **Separação Obrigatório vs Desejável (para idioma e stack):** segmenta o texto da descrição por cabeçalhos comuns em PT-BR e EN (`"Diferenciais"`, `"Desejável"`, `"Desejáveis"`, `"Nice to have"`, `"Será um diferencial"`, `"Plus"` vs `"Requisitos"`, `"Obrigatório"`, `"Qualificações"`, `"Must have"`). Um hit de inglês intermediário/avançado/fluente que apareça **exclusivamente** no bloco de diferenciais/desejáveis **não** gera violação.
- **Invariante *"Silence is never treated as failure"*:** nenhum silêncio de campo opcional aciona `GateViolation`.

### 2.5 `src/scoring_v3.py` (Novo — Estágio 1 e Fallback Determinístico)
```python
def select_best_track_deterministic(job: dict, profile: dict) -> tuple[str, dict[str, int]]:
    """Retorna (track_winner 'A'|'B'|'C', {'A': int, 'B': int, 'C': int})."""

def score_deterministic_v3(job: dict, profile: dict) -> tuple[int, list[str]]:
    """Calcula aderencia conservadora dirigida pelo perfil, SEM prior 75% para desc vazia."""
```
- **Regra anti-inflação:** se `len(description) < 180` e `not skills`, aplica teto máximo `55` (nunca atinge `MIN_SCORE=70` apenas pelo título).
- **Saída anotada no `job`:** `score`, `coverage`, `observed_fit`, `score_method="radar_v3_deterministic"`, `track_winner`, `track_scores`, `evidence_spans`, `gaps`, `cv_facts_verified=True`.

### 2.6 `src/cv_fact_verifier.py` (Novo — Verificação Anti-Alucinação)
```python
@dataclass(frozen=True)
class FactVerificationResult:
    verified: bool
    flagged_items: list[str]
    flagged_spans: list[str]

def verify_cv_facts(
    affirmative_texts: list[str],
    profile: dict,
) -> FactVerificationResult: ...
```
- Normaliza cada item de `profile["nao_evidenciado_nao_afirmar"]` em padrões/aliases de alta precisão (ex.: `dynatrace`, `new relic`, `nrql`, `servicenow`, `elasticsearch`, `kibana`, `intercom`, `kafka`, `nfs-e`, `liveness`, `buros de credito`, `consignado`, `power bi`, `sap`, `totvs`, `protheus`, `datasul`, `advpl`, `salesforce`, `rpa`, `n8n`, `uml`, `bpmn`, `ingles fluente/avancado/intermediario`, `espanhol avancado/fluente`, `dba`, `rman`, `data guard`).
- Verifica **somente textos afirmativos** (`evidence_spans`, justificativas de pontos fortes, `reasons` positivos). Ignora expressões de negação explícita (`"não possui"`, `"sem experiência em"`, `"não evidenciado"`, `"lacuna"`) e nunca verifica a lista `gaps` como afirmação positiva.

### 2.7 `src/semantic_evaluator.py` (Novo — Estágio 3 com `google-genai`)
```python
@dataclass(frozen=True)
class SemanticEvaluation:
    score: int
    track_winner: str           # "A" | "B" | "C"
    track_scores: dict[str, int]
    evidence_spans: list[str]
    gaps: list[str]
    rationale_ptbr: str
    cv_facts_verified: bool
    score_method: str           # "radar_v3_hybrid" | "radar_v3_deterministic"

def evaluate_finalists_gemini(
    finalists: list[dict],
    profile: dict,
    limit: int = 25,
    model: str | None = None,
    enabled: bool = True,
    client=None,
) -> list[dict]: ...
```
- **Integração SDK Atual:** usa exclusivamente **`from google import genai`** (`google-genai >= 3.5.0`) via `client.interactions.create(model=model, input=prompt, system_instruction=sys_inst, response_format=schema, store=False)` com modelo padrão `os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")` (nunca `google-generativeai` nem `gemini-2.5-*`/`gemini-2.0-*`).
- **Injeção de dependência (`client=None`):** permite 100% de testes unitários determinísticos com mock sem chamadas externas.
- **Pós-checagem obrigatória:** todo retorno passa por `verify_cv_facts()`. Se `verified=False`, registra alerta em `hallucination_flags`, descarta o texto afirmativo alucinado e faz fallback seguro para os motivos determinísticos (ou rebaixa `score` para o mínimo entre determinístico e semântico).

### 2.8 `src/dedup_store.py` (Novo — Deduplicação Multi-Chave + SQLite WAL/FTS5)
```python
@dataclass(frozen=True)
class DedupKeys:
    url_norm: str
    gupy_id: str | None
    linkedin_id: str | None
    inhire_uuid: str | None
    cross_board_key: str

def extract_dedup_keys(url: str, company: str = "", title: str = "") -> DedupKeys: ...

class RadarStore:
    def __init__(self, db_path: str | Path): ...
    def bootstrap_historical_lists(self, blacklist_path: Path | None, seen_path: Path | None) -> dict: ...
    def is_seen_or_blacklisted(self, keys: DedupKeys) -> tuple[bool, str]: ...
    def upsert_job(self, job: dict, keys: DedupKeys, seen_at: str) -> dict: ...
    def record_gate_rejection(self, job: dict, keys: DedupKeys, gate_result: GateResult, rejected_at: str) -> None: ...
    def set_application_status(self, job_key: str, status: str, track_used: str = "", note: str = "") -> None: ...
    def search_fts(self, query: str, limit: int = 20) -> list[dict]: ...
    def list_reposts(self, min_seen_count: int = 2) -> list[dict]: ...
```

### 2.9 `src/connectors/` (Novo — Conectores Cirúrgicos Locais Opcionais)
- `src/connectors/base.py`: protocolo `JobConnector` (`name: str`, `fetch(limit: int) -> list[dict]`) e wrapper resiliente `run_connectors(connectors)` que captura falhas individuais sem derrubar o pipeline.
- `src/connectors/gupy_mcp_adapter.py`: normaliza dumps/respostas JSON do MCP Gupy / `gupy-candidate-suite`.
- `src/connectors/jobspy_adapter.py`: wrapper/leitor para resultados do `jobspy-suite` com queries Suporte N2/N3, Sustentação, Application Support, Cartões/Pagamentos.
- `src/connectors/ats_watchlist.py`: clientes HTTP stdlib (InHire, Greenhouse `?content=true`, Workday, Oracle) consumindo watchlist configurável (seeds BR filtrados de `kalil0321/ats-scrapers` e `Riley-Dorrington/job-board-aggregator`).
- `src/connectors/github_devops_brasil.py`: leitura de issues recentes de `DevOps-Brasil/Vagas`.
- `src/connectors/remotar.py`: coleta leve do portal Remotar.

---

## 3. Schema SQLite Local (`data/radar.sqlite3`, Gitignored)

Configuração obrigatória na abertura da conexão:
```sql
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;
PRAGMA synchronous = NORMAL;
```

Tabelas:
```sql
CREATE TABLE IF NOT EXISTS seen_urls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key_type TEXT NOT NULL,          -- 'url_norm' | 'gupy_id' | 'linkedin_id' | 'inhire_uuid' | 'cross_board_key'
    key_value TEXT NOT NULL,
    origin TEXT NOT NULL,            -- 'master_blacklist' | 'all_seen' | 'pipeline_run'
    raw_url TEXT DEFAULT '',
    first_seen_at TEXT NOT NULL,
    UNIQUE(key_type, key_value)
);

CREATE TABLE IF NOT EXISTS job_history (
    job_key TEXT PRIMARY KEY,        -- cross_board_key ou url_norm canônico
    url_norm TEXT NOT NULL,
    gupy_id TEXT,
    linkedin_id TEXT,
    inhire_uuid TEXT,
    cross_board_key TEXT NOT NULL,
    title TEXT NOT NULL,
    company TEXT NOT NULL,
    source TEXT DEFAULT '',
    section TEXT DEFAULT '',
    work_model TEXT DEFAULT '',
    city TEXT DEFAULT '',
    description TEXT DEFAULT '',
    first_published_at TEXT DEFAULT '',
    last_published_at TEXT DEFAULT '',
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    seen_count INTEGER NOT NULL DEFAULT 1,
    distinct_url_count INTEGER NOT NULL DEFAULT 1,
    is_repost INTEGER NOT NULL DEFAULT 0,
    last_score INTEGER DEFAULT 0,
    score_method TEXT DEFAULT '',
    track_winner TEXT DEFAULT '',
    liveness_status TEXT DEFAULT 'unknown'
);

CREATE TABLE IF NOT EXISTS gate_audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_key TEXT NOT NULL,
    url_norm TEXT NOT NULL,
    title TEXT NOT NULL,
    company TEXT NOT NULL,
    rule_id TEXT NOT NULL,
    reason TEXT NOT NULL,
    span TEXT NOT NULL,
    rejected_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS applications (
    job_key TEXT PRIMARY KEY,
    status TEXT NOT NULL CHECK(status IN ('nova','salva','aplicada','entrevista','descartada')),
    track_used TEXT DEFAULT '',      -- 'A' | 'B' | 'C' | ''
    note TEXT DEFAULT '',
    updated_at TEXT NOT NULL,
    FOREIGN KEY(job_key) REFERENCES job_history(job_key)
);

CREATE VIRTUAL TABLE IF NOT EXISTS jobs_fts USING fts5(
    job_key UNINDEXED,
    title,
    company,
    description,
    section,
    tokenize='unicode61 remove_diacritics 2'
);
```

---

## 4. Contrato JSON v3 Retrocompatível (`output/vagas_ranqueadas.json`)

Preserva todos os campos lidos por `docs/app.js` e adiciona os campos v3.

> **Exceção cirúrgica de segurança em `docs/app.js` (`apex-review-qa` Eixo 1):** `docs/index.html` e `docs/styles.css` permanecem **100% intocados byte-a-byte**; em `docs/app.js`, foi aprovada exclusivamente a blindagem de segurança sem alteração de layout ou contrato (`[H2]` validação `safeHttpUrl()` restringindo links a `http:`/`https:`, `[M10]` renomeação para `cleanText()` e *null-safety* em `els.status`/`els.emptyState`).

```json
{
  "generated_at": "2026-12-07T14:00:00-03:00",
  "schema_version": "3.0",
  "count": 12,
  "sections": {
    "remoto_br": 10,
    "grande_joao_pessoa": 2
  },
  "enrichment": {
    "attempted": 40,
    "enriched": 32,
    "failed": 8,
    "dead_404": 3,
    "dead_soft_404": 2,
    "methods": {
      "greenhouse-api": 6,
      "inhire-api": 10,
      "json-ld": 11,
      "html-text": 5
    }
  },
  "hard_gate": {
    "evaluated": 40,
    "passed": 18,
    "blocked": 22,
    "by_rule": {
      "hc_modalidade_inelegivel": 7,
      "hc_idioma_obrigatorio": 6,
      "hc_vaga_inativa": 5,
      "hc_dev_producao": 4
    }
  },
  "jobs": [
    {
      "id": "",
      "title": "Analista de Suporte N2 — Operações de Cartões",
      "company": "Fintech Exemplo",
      "url": "https://empresa.gupy.io/jobs/9876543",
      "source": "gupy",
      "work_model": "remote",
      "city": "Brasil",
      "state": "",
      "country": "BR",
      "market": "BR",
      "published_date": "2026-12-05",
      "published_at_br": "2026-12-05T12:00:00-03:00",
      "description": "...",
      "skills": ["SQL", "Oracle", "APIs REST", "Splunk", "ITIL"],
      "categories": ["Suporte, Atendimento e CS"],
      "contract_types": ["CLT"],
      "seniority": "Pleno",
      "coverage": 95,
      "observed_fit": 86,
      "fit_points": 86,
      "covered_points": 100,
      "score": 84,
      "score_method": "radar_v3_hybrid",
      "section": "remoto_br",
      "track_winner": "A",
      "track_scores": {"A": 84, "B": 79, "C": 76},
      "hard_gate": {"passed": true, "violations": []},
      "evidence_spans": [
        "Atuação com autorização, clearing e conciliação de cartões",
        "Investigação com SQL/Oracle, APIs REST e logs em Splunk"
      ],
      "gaps": ["Desejável experiência com Kafka (não evidenciado)"],
      "cv_facts_verified": true,
      "liveness_status": "alive",
      "is_repost": false,
      "reasons": [
        "Trilha vencedora: A (84%)",
        "Evidências: cartões/pagamentos, SQL/Oracle, APIs REST, Splunk, ITIL",
        "Lacunas: Kafka (desejável)"
      ],
      "enrichment_attempts": 1,
      "enrichment_status": "enriched",
      "enrichment_method": "json-ld",
      "enrichment_error": "",
      "description_length": 2450
    }
  ]
}
```

---

## 5. Estratégia de Privacidade: CI Público vs Execução Local

| Dimensão | GitHub Actions (CI Público) | Execução Local (Máquina Privada) |
|---|---|---|
| **Perfil carregado** | `config/perfil.example.json` (sanitizado) ou `perfil.json` | `config/local/perfil_mestre_edson.json` (gitignored) |
| **Banco SQLite / Blacklist** | Desabilitado ou efêmero em memória (nenhum `.sqlite3` commitado) | `data/radar.sqlite3` (WAL+FTS5, gitignored) + bootstrap 4.376 + 2.783 URLs |
| **Estágio 3 Gemini** | Degradação determinística (`radar_v3_deterministic`) caso `GEMINI_API_KEY` não exista como GitHub Secret | Ativo com `GEMINI_API_KEY` local (`radar_v3_hybrid`) |
| **Conectores Cirúrgicos** | Desabilitados por padrão (apenas snapshot v4 read-only) | Ativáveis via `--local-connectors` |
| **Saída Publicada** | `output/vagas_ranqueadas.{json,csv}`, `output/resumo.md` (zero PII, zero paths locais) | Mesmo formato + sincronização no CRM SQLite local |
| **Pasta `docs/`** | Exclusiva do GitHub Pages — zero artefatos de engenharia; `docs/index.html` e `docs/styles.css` 100% intocados byte-a-byte; exceção cirúrgica de segurança aprovada no `apex-review-qa` Eixo 1 apenas em `docs/app.js` (`[H2]` `safeHttpUrl`, `[M10]` `cleanText` e *null-safety*) | Mesma regra |

---

## 6. Mapa de Referências GitHub Adotadas / Inspiradas

| Componente Radar v3 | Repositório(s) de Referência | Padrão Adotado (Respeitando Licenças) |
|---|---|---|
| Estágio 2 (Hard-Constraint Gate + `span` + *"Silence is never treated as failure"*) | `sliday/resume-job-matcher`, `leo-holanda/vagometro` *(conceitual — GPL-3.0, zero cópia de código)* | Bloqueio pré-score citando trecho literal; silêncio opcional nunca reprova. |
| Estágio 3 (Batch Gemini + `verify_cv_facts` + `check-liveness` + `detect-reposts`) | `career-ops-hq/career-ops` (MIT) | Avaliação semântica focada nas finalistas + guarda factual anti-alucinação + verificação real de vaga ativa. |
| Anti-Ghost `first_published` em SQLite | `hkedia08/ghostless` | Persistência de `first_seen`/`first_published` e contagem de republicações. |
| Seeds multi-ATS BR & Conectores leves | `kalil0321/ats-scrapers` (MIT), `Riley-Dorrington/job-board-aggregator` (MIT), `danielhagever/job-board-apis` | Watchlist Fintech/ATS direto (InHire, Greenhouse `?content=true`, Workday, Oracle) sem Selenium. |
| Fontes complementares BR | `DevOps-Brasil/Vagas` (MIT), `mhenrique94/jobscouter` (MIT) | Cobertura do board `DevOps-Brasil/Vagas` e coletor **Remotar**. |
| Prompts PT-BR de perfil mestre | `R238Company/meu-emprego-novo` (MIT) | Estrutura de prompts claros em PT-BR ancorados em evidências. |
