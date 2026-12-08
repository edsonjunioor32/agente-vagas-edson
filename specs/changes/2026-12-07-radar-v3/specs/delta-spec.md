# Delta Spec — `Radar v3` (`2026-12-07-radar-v3`)

Especificação comportamental em formato **Delta (`MODIFIED` / `ADDED` / `REMOVED`)** com cenários objetivos **`Dado / Quando / Então`** (zero critérios subjetivos). Todo requisito abaixo mapeia diretamente para tarefas executáveis em [`tasks.md`](../tasks.md).

---

## 1. `MODIFIED Requirements`

### MOD-01 — Decodificação Completa do Snapshot v4 (`decode_snapshot` e `canonical`)
- **Antes:** `src/pipeline.py::decode_snapshot()` lê apenas 14 arrays do snapshot compacto v4 (`title`, `cmp`, `src`, `wm`, `city`, `co`, `mk`, `pub`, `seen`, `url`, `sk`, `area`, `sen`, `ct`) e ignora 17 campos presentes em `public-data/data/vagas.json` (`schema_version: 4`).
- **Depois:** `decode_snapshot()` e `canonical()` continuam consumindo `todas-as-vagas` em modo **100% read-only**, mas passam a decodificar explicitamente `pcd`, `exp`, `status`, `type`, `publication_type`, `smin`, `smax` e `cur` (resolvido via `dict["currency"]`), mantendo compatibilidade com snapshots antigos que omitam esses campos.

**Cenários Verificáveis:**
1. **Dado** um snapshot compacto v4 contendo `jobs.pcd=[1, 0]`, `jobs.exp=["2026-12-01", "2027-01-15"]`, `jobs.status=["closed", "public_search"]`, `jobs.type=["vacancy_type_talent_pool", "vacancy_type_effective"]`, `jobs.publication_type=["candidate_mcp", ""]`, `jobs.smin=[None, 8000]`, `jobs.smax=[None, 11000]`, `jobs.cur=[0, 1]` e `dict.currency=["", "BRL"]`;
   **Quando** `decode_snapshot(sample)` e `canonical(row)` forem executados;
   **Então** o item 0 expõe `pcd=True`, `expires_at="2026-12-01"`, `job_status="closed"`, `vacancy_type="vacancy_type_talent_pool"`, `publication_type="candidate_mcp"` e o item 1 expõe `pcd=False`, `salary_min=8000`, `salary_max=11000`, `salary_currency="BRL"`.
2. **Dado** um snapshot v3 legado sem as chaves `pcd`, `exp`, `status`, `type`, `publication_type`, `smin`, `smax`, `cur` (como o fixture existente de `tests/test_pipeline.py`);
   **Quando** `decode_snapshot(sample)` for executado;
   **Então** não lança exceção e atribui padrões seguros (`pcd=False`, `expires_at=""`, `job_status=""`, `vacancy_type=""`, `salary_min=None`, `salary_max=None`, `salary_currency=""`).

---

### MOD-02 — Janela Temporal e Particionamento Geográfico (Decisão Q1=A)
- **Antes:** `MAX_AGE_DAYS=60` e `ONLY_REMOTE=true` binário (ou aceita só remoto sem diferenciar Grande João Pessoa/PB, ou mistura presencial/híbrido do país inteiro).
- **Depois:**
  - **Padrão temporal:** **`MAX_AGE_DAYS=7`** (7 dias corridos) com suporte a extensão opcional para **14 dias** via CLI `--max-age-days 14` ou env `MAX_AGE_DAYS=14`.
  - **Particionamento geográfico em 2 seções:**
    - `section="remoto_br"`: vagas **estritamente 100% Remoto Brasil** (`country`/`market` BR ou compatível com Brasil remoto, sem exigência presencial/híbrido).
    - `section="grande_joao_pessoa"`: vagas presenciais ou híbridas explicitamente localizadas em `João Pessoa`, `Cabedelo`, `Bayeux` ou `Santa Rita` (`PB`).
  - Vagas presenciais/híbridas fora da Grande João Pessoa/PB são descartadas antes da ranqueação.

**Cenários Verificáveis:**
1. **Dado** `now = 2026-12-07T12:00:00-03:00` e janela padrão `max_age_days=7`;
   **Quando** entram duas vagas remotas BR: vaga A publicada em `2026-12-02` (5 dias) e vaga B publicada em `2026-11-28` (9 dias);
   **Então** vaga A é aceita em `section="remoto_br"` e vaga B é descartada por janela temporal; ao reexecutar com `--max-age-days 14`, ambas passam na janela temporal.
2. **Dado** três vagas publicadas há 2 dias: (1) Remota BR, (2) Híbrida em `Cabedelo - PB`, (3) Híbrida em `São Paulo - SP`;
   **Quando** `classify_section(job)` for executado;
   **Então** vaga (1) recebe `section="remoto_br"`, vaga (2) recebe `section="grande_joao_pessoa"` e vaga (3) retorna `None` (descartada por modalidade/localização inelegível).

---

### MOD-03 — Enriquecedor Limpo, Extrator Greenhouse e Liveness Real (`src/enrichment.py`)
- **Antes:** suporta apenas API específica da InHire + `json-ld` + `html-text` capturando todo texto visível (incluindo menus, botões e rodapés de privacidade), não consulta Greenhouse `?content=true`, mantém vagas com erro HTTP `404` no ranking e não detecta soft-404.
- **Depois:**
  1. **Limpeza de ruído HTML:** `VisibleTextParser` / `clean_html_text` ignora subárvores de `<nav>`, `<header>`, `<footer>`, `<aside>`, `<form>`, `<button>`, `<script>`, `<style>`, `<noscript>`, `<svg>`, `<template>` e remove boilerplate recorrente (ex.: termos de privacidade Compleo, `"Candidatar-me agora"`, `"Compartilhe:"`, aviso de cookies).
  2. **Extrator Greenhouse `?content=true`:** URLs `boards.greenhouse.io/<board>/jobs/<id>` e `job-boards.greenhouse.io/<board>/jobs/<id>` consultam o endpoint JSON oficial `https://boards-api.greenhouse.io/v1/boards/<board>/jobs/<id>?content=true`, extraindo descrição HTML limpa + metadados de localização (`enrichment_method="greenhouse-api"`).
  3. **Descarte HTTP 404/410:** respostas `HTTPError` com código `404` ou `410` definem `liveness_status="dead_http_404"`, `enrichment_status="closed_http_404"` e excluem a vaga das candidatas elegíveis.
  4. **Detecção de Soft-404 (Gupy / LinkedIn / genérico):** mesmo com HTTP `200 OK`, se o corpo HTML/JSON contiver padrões conhecidos de vaga encerrada/removida (ex.: Gupy `"esta vaga não está mais disponível"`, `"vaga encerrada"`, `"não encontramos a vaga"`, `"applications are closed"`; LinkedIn `"no longer accepting applications"`, `"não aceita mais candidaturas"`, `"essa vaga expirou"`), define `liveness_status="dead_soft_404"` com o `span` literal capturado e bloqueia a vaga.

**Cenários Verificáveis:**
1. **Dado** um HTML Compleo com `<header>Trabalhe Conosco</header><nav>Todas as Vagas</nav><main>Descrição real da vaga de suporte N2...</main><footer>Ao clicar você CONCORDA com a política de privacidade do COMPLEO</footer>`;
   **Quando** `extract_description_from_html(html)` for executado;
   **Então** a descrição retornada contém o texto de `<main>` e **não** contém `"Trabalhe Conosco"`, `"Todas as Vagas"` nem `"política de privacidade do COMPLEO"`.
2. **Dado** a URL `https://job-boards.greenhouse.io/empresa/jobs/1234567`;
   **Quando** `parse_greenhouse_url(url)` for chamado;
   **Então** retorna `("empresa", "1234567")` e `fetch_greenhouse_description` consulta `https://boards-api.greenhouse.io/v1/boards/empresa/jobs/1234567?content=true` retornando `method="greenhouse-api"` e texto decodificado.
3. **Dado** um retorno mockado `HTTPError(code=404)` no enriquecimento;
   **Quando** `enrich_jobs()` processar a vaga;
   **Então** `job["liveness_status"] == "dead_http_404"` e a vaga é eliminada no Estágio 2 (Hard-Constraint Gate) sem entrar no output final.
4. **Dado** um retorno HTTP `200` de uma página Gupy contendo `"Ops! Esta vaga não está mais disponível para candidaturas."` ou LinkedIn contendo `"No longer accepting applications"`;
   **Quando** `detect_soft_404(body, url)` for executado;
   **Então** retorna `(True, "<trecho literal encontrado>")` e `job["liveness_status"] == "dead_soft_404"`.

---

### MOD-04 — Deduplicação Multi-Chave Persistente com Preservação de Nível (SQLite WAL+FTS5)
- **Antes:** `key = norm(job["url"]) or f"{norm(job['title'])}|{norm(job['company'])}"` apenas em memória por execução; não remove query strings/barras finais, não decodifica IDs nativos e não persiste histórico.
- **Depois:** `src/dedup_store.py` gera um conjunto ordenado de **5 chaves canônicas** persistidas em `data/radar.sqlite3` (modo WAL + FTS5):
  1. `url_norm`: esquema + host + path em *lowercase*, sem query string (`?utm_...`), sem fragmento (`#...`) e sem barra final (`/`).
  2. `gupy_id`: extração e decodificação Base64 **respeitando *case-sensitivity* antes de qualquer `.lower()`** (ex.: payload `jobId` em URLs Gupy `.../jobs/<id>` ou tokens Base64 preservando maiúsculas/minúsculas).
  3. `linkedin_id`: extração do ID numérico de URLs LinkedIn (`/jobs/view/(\d+)` ou `currentJobId=(\d+)`).
  4. `inhire_uuid`: extração do UUID da vaga InHire (`/vagas/([0-9a-fA-F-]{36})`).
  5. `cross_board_key`: `(empresa_norm, titulo_norm_com_nivel)` preservando explicitamente tokens de nível (`n1`, `n2`, `n3`, `l1`, `l2`, `l3`, `jr`/`junior`, `pl`/`pleno`, `sr`/`senior`, `especialista`, `lider`/`supervisor`) para **nunca** colidir vagas distintas da mesma empresa.
  - Suporta bootstrap idempotente das listas históricas `<SCRATCH_DIR>/master_blacklist_urls.json` (4.376 URLs) e `<SCRATCH_DIR>/all_seen_urls.json` (2.783 URLs) no SQLite local.

**Cenários Verificáveis:**
1. **Dado** duas URLs da mesma vaga: `https://empresa.gupy.io/jobs/9876543/?utm_source=linkedin` e `https://empresa.gupy.io/jobs/9876543`;
   **Quando** `extract_dedup_keys()` for executado;
   **Então** ambas produzem exatamente o mesmo `url_norm` (`https://empresa.gupy.io/jobs/9876543`) e o mesmo `gupy_id`, sendo deduplicadas.
2. **Dado** uma URL Gupy com identificador Base64 contendo letras maiúsculas e minúsculas (ex.: `eyJqb2JJZCI6MTIzNDV9`);
   **Quando** `extract_dedup_keys()` extrair `gupy_id`;
   **Então** a decodificação ocorre **antes** de `.lower()` e extrai `12345` sem corromper o Base64.
3. **Dado** duas vagas da mesma empresa `"Dock"`: `"Analista de Suporte N1"` e `"Analista de Suporte N2"`;
   **Quando** `extract_dedup_keys()` gerar `cross_board_key`;
   **Então** produzem chaves distintas (`dock|analista de suporte n1` vs `dock|analista de suporte n2`) e **não** colidem.
4. **Dado** `master_blacklist_urls.json` (4.376 URLs) e `all_seen_urls.json` (2.783 URLs) importados via `store.bootstrap_historical_lists()`;
   **Quando** o bootstrap for executado duas vezes consecutivas;
   **Então** a segunda execução é idempotente (zero erros de duplicidade, contagens consistentes) e qualquer URL constante nessas listas é marcada como já vista/blacklisted.

---

### MOD-05 — Scoring Conservador Dirigido por Perfil (`>= 70%`, Sem Prior 75%)
- **Antes:** `scoring_v2.py` ignora o arquivo `perfil.json`, usa listas hardcoded e aplica `score = round(observed_fit * confidence + 75 * (1 - confidence))`, inflando vagas sem descrição (`description == ""`) acima de 80%.
- **Depois:**
  - Todo peso de cargo, competências evidenciadas, domínio e trilhas A/B/C é dirigido pelo perfil carregado (`src/profile_loader.py`: `config/local/perfil_mestre_edson.json` localmente, ou fallback sanitizado `config/perfil.example.json` / `perfil.json` no CI).
  - **Proibição de inflação por ausência de dados:** vagas com `description == ""` (e sem `skills` suficientes) têm `coverage < 50%` e **teto determinístico estrito `<= 55%`** (nunca alcançam o piso de recomendação `>= 70%` apenas pelo título).
  - O piso conservador padrão de recomendação passa a ser **`MIN_SCORE=70`** (configurável via env/CLI para auditorias).

**Cenários Verificáveis:**
1. **Dado** uma vaga `"Analista de Suporte à Aplicações N2"` com `description=""`, `skills=""`, `seniority=""`;
   **Quando** `score_deterministic_v3(job, profile)` for executado;
   **Então** `score <= 55` (nunca `>= 70`) e `reasons` informa explicitamente ausência de descrição integral impedindo recomendação conservadora.
2. **Dado** uma vaga `"Analista de Suporte N2 — Operações de Cartões"` com descrição integral comprovando SQL, Oracle, APIs REST, Webhooks, Splunk, Datadog, RCA, ITIL, ISO 8583, autorização e conciliação;
   **Quando** `score_deterministic_v3(job, profile)` for executado;
   **Então** `score >= 70`, `coverage >= 80`, `track_winner in {"A", "B", "C"}` e `evidence_spans` lista os termos/evidências observados.

---

### MOD-06 — Contrato de Saída Retrocompatível e Atualização do Workflow CI
- **Antes:** `.github/workflows/vagas.yml` fixa `MAX_AGE_DAYS="60"`, `MIN_SCORE="35"` e valida `assert all(j.get("score_method") == "observed_evidence_v3" ...)`; `output/resumo.md` não separa seções geográficas nem traz justificativa multi-CV.
- **Depois:**
  - `output/vagas_ranqueadas.json` **preserva 100% dos campos consumidos por `docs/app.js`** (`generated_at`, `count`, `enrichment`, `jobs[]` com `title`, `company`, `url`, `source`, `work_model`, `city`, `published_at_br`, `score`, `coverage`, `observed_fit`, `reasons`, `enrichment_status`, `enrichment_method`, `contract_types`) e **adiciona**:
    - `score_method`: `"radar_v3_hybrid"` (quando avaliado no Estágio 3 Gemini) ou `"radar_v3_deterministic"` (quando em degradação determinística/CI sem chave);
    - `section`: `"remoto_br"` | `"grande_joao_pessoa"`;
    - `track_winner`: `"A"` | `"B"` | `"C"`;
    - `hard_gate`: `{"passed": true, "violations": []}`;
    - `evidence_spans`: `list[str]`;
    - `gaps`: `list[str]`;
    - `cv_facts_verified`: `bool`;
    - `liveness_status`: `"alive"` | `"unverified"`.
  - `output/resumo.md` agrupa claramente **Seção 1 — 100% Remoto Brasil (`remoto_br`)** e **Seção 2 — Grande João Pessoa/PB (`grande_joao_pessoa`)**, exibindo trilha vencedora, evidências, lacunas e **URL completa por extenso** (`https://...`, nunca link mascarado sem URL visível).
  - `.github/workflows/vagas.yml` atualiza defaults para `MAX_AGE_DAYS="7"`, `MIN_SCORE="70"` (com input opcional no `workflow_dispatch`), atualiza `py_compile` para os módulos v3 e valida `j.get("score_method") in {"radar_v3_hybrid", "radar_v3_deterministic"}`, rodando verde mesmo sem `GEMINI_API_KEY`.

**Cenários Verificáveis:**
1. **Dado** a execução de `python src/pipeline_v2.py` sem `GEMINI_API_KEY` e sem `config/local/`;
   **Quando** o pipeline conclui e gera `output/vagas_ranqueadas.json`, `output/vagas_ranqueadas.csv` e `output/resumo.md`;
   **Então** todos os asserts do workflow passam com `exit code 0`, todo item tem `score_method == "radar_v3_deterministic"`, todos os campos lidos por `docs/app.js` existem e todas as URLs em `output/resumo.md` aparecem por extenso.

---

## 2. `ADDED Requirements`

### ADD-01 — Estágio 2: Hard-Constraint Gate Bloqueante Pré-Score Citando `span`
Antes de atribuir qualquer nota final, `src/hard_gate.py::evaluate_hard_gate(job, profile, section, reference_date)` valida **8 regras**:

1. **`hc_modalidade_inelegivel` (Modalidade Inelegível / Falso Remoto):** bloqueia se `section == "remoto_br"` e a descrição/título exigir presencial ou híbrido (ex.: `"oportunidade híbrida em São Paulo"`, `"100% presencial"`, `"modelo híbrido 3x por semana"`, `"residir em São Paulo/SP"`), ou se `section is None`. Não bloqueia vagas válidas na seção secundária `grande_joao_pessoa`.
2. **`hc_idioma_obrigatorio` (Idioma Obrigatório > Básico):** bloqueia quando houver exigência **obrigatória** de inglês intermediário/avançado/fluente/conversacional ou espanhol avançado/fluente. **Separação obrigatórios vs desejáveis:** menções dentro de blocos `"Diferenciais"`, `"Desejável"`, `"Nice to have"`, `"Será um plus"` **não** disparam bloqueio.
3. **`hc_dev_producao` (Desenvolvimento em Produção Obrigatório):** bloqueia vagas cujo escopo principal ou requisito obrigatório seja desenvolver software em produção em `Java`, `.NET`, `C#`, `C++`, `Node.js`, `React`, `Angular` (ex.: título `"Desenvolvedor..."` ou requisito obrigatório `"experiência em desenvolvimento backend .NET/C#"`). Não bloqueia vagas de Suporte/Sustentação que apenas mencionam `"interação com time de desenvolvimento"` ou `"leitura de logs de microsserviços"`.
4. **`hc_dba_puro` (DBA Puro):** bloqueia vagas de administração de banco de dados puro (`DBA`, `RMAN`, `Oracle RAC`, `Data Guard`, `backup/restore`, `tuning avançado de instância`). Não bloqueia vagas de Suporte N2 que pedem `"SQL / Oracle para consultas e investigação"`.
5. **`hc_erp_fiscal_contabil` (ERP Fiscal/Contábil/SAP/TOTVS/Salesforce Core):** bloqueia vagas centradas em `SAP (SD/FI/MM/CO/Basis/SuccessFactors)`, `TOTVS Protheus/Datasul/ADVPL`, `Salesforce` como plataforma core ou rotina `contábil/fiscal/folha de pagamento`.
6. **`hc_tipo_vaga_inelegivel` (Tipo de Vaga Inelegível):** bloqueia `estágio`, `jovem aprendiz`, `trainee`, `banco de talentos` (`vacancy_type == "vacancy_type_talent_pool"` ou texto) e **vaga exclusiva PcD** (`pcd == True` com indicador exclusivo ou texto `"vaga exclusiva para pessoas com deficiência"` / `"exclusiva PcD"`).
7. **`hc_vaga_inativa` (Vaga Encerrada / Expirada / 404 / Soft-404):** bloqueia se `liveness_status in {"dead_http_404", "dead_soft_404"}`, se `job_status` indicar fechamento (`"closed"`, `"expired"`, `"inactive"`) ou se `expires_at` for anterior à `reference_date`.
8. **Regra *"Silence is never treated as failure"*:** a ausência de menção explícita a idioma, modalidade interna ou ferramentas opcionais **nunca** gera violação no Hard-Constraint Gate.

Toda violação retornada DEVE conter `{rule_id, reason, span}` onde `span` é uma **substring literal não vazia** extraída do texto da vaga (ou metadado estruturado v4, ex.: `"metadata:exp=2026-11-01"`).

**Cenários Verificáveis:**
1. **Dado** a vaga real NTConsult #1 (`work_model="remote"`, descrição contendo `"oportunidade híbrida em São Paulo"`);
   **Quando** `evaluate_hard_gate()` for executado com `section="remoto_br"`;
   **Então** retorna `passed=False`, violação `rule_id="hc_modalidade_inelegivel"` com `span` contendo `"oportunidade híbrida em São Paulo"`.
2. **Dado** duas vagas: (A) `"Requisitos obrigatórios: Inglês avançado para reuniões diárias"` e (B) `"Diferenciais: Inglês intermediário ou avançado será um plus"`;
   **Quando** `evaluate_hard_gate()` for executado;
   **Então** vaga (A) falha com `rule_id="hc_idioma_obrigatorio"` citando `"Inglês avançado"`, enquanto vaga (B) retorna `passed=True`.
3. **Dado** uma vaga de `"Analista de Suporte N2"` que não menciona idioma algum, não menciona dev nem DBA;
   **Quando** `evaluate_hard_gate()` for executado;
   **Então** retorna `passed=True` (regra *"Silence is never treated as failure"*).
4. **Dado** uma vaga com `title="Analista de Suporte N2 - SQL/Oracle"` sem menção a RMAN/RAC/Data Guard vs uma vaga `"DBA Oracle Sênior - RMAN, Data Guard e RAC"`;
   **Quando** `evaluate_hard_gate()` for executado;
   **Então** a primeira retorna `passed=True` e a segunda falha com `rule_id="hc_dba_puro"` citando o trecho literal.

---

### ADD-02 — Estágio 3: Avaliador Semântico Multi-CV (`google-genai`) + `verify_cv_facts` + Fallback Determinístico
- Atua **exclusivamente** sobre as **10–30 finalistas** (configurável via `SEMANTIC_LIMIT`, padrão `25`) aprovadas nos Estágios 1 e 2.
- Usa o SDK oficial **`google-genai`** (`client.interactions.create`, `store=False`, structured JSON output) com modelo configurável por `GEMINI_MODEL` (padrão `gemini-3.5-flash-lite`), avaliando aderência conservadora (`0–100`) contra as **3 trilhas de CV (A/B/C)** do perfil carregado.
- Retorna: `score`, `track_winner` (`"A"` | `"B"` | `"C"`), `track_scores` (`{"A": int, "B": int, "C": int}`), `evidence_spans` (evidências comprovadas), `gaps` (lacunas reais) e `rationale_ptbr`.
- **Checagem Factual Anti-Alucinação (`src/cv_fact_verifier.py::verify_cv_facts`):**
  - Inspeciona `evidence_spans`, `rationale_ptbr` e `reasons` afirmativos contra cada termo de `profile["nao_evidenciado_nao_afirmar"]`.
  - Se o texto **afirmar** que o candidato possui qualquer item proibido (ex.: `"candidato possui experiência direta com Dynatrace"` ou `"domínio de Kafka"`), marca `cv_facts_verified=False`, registra `hallucination_flags` e faz fallback/sanitização determinística da justificativa (nunca publica afirmação falsa).
  - Menções em `gaps` (ex.: `"Lacuna: vaga pede Dynatrace, não evidenciado no CV"`) são **permitidas** e não geram falso positivo.
- **Degradação Segura:** se `GEMINI_API_KEY` estiver ausente, pacote `google-genai` não estiver instalado, `--no-llm` estiver ativo ou a API lançar erro/timeout, cai automaticamente para o resultado do Estágio 1/2 (`score_method="radar_v3_deterministic"`, `cv_facts_verified=True`) sem interromper o pipeline.

**Cenários Verificáveis:**
1. **Dado** `GEMINI_API_KEY=""` (ambiente CI padrão);
   **Quando** `evaluate_finalists_gemini(finalists, profile)` for executado;
   **Então** nenhuma chamada de rede é feita, todos os itens preservam `score_method="radar_v3_deterministic"`, `track_winner in {"A", "B", "C"}` e `cv_facts_verified=True`.
2. **Dado** uma resposta mockada do Gemini afirmando `"Edson tem experiência direta em ServiceNow e Kafka"`;
   **Quando** `verify_cv_facts(semantic_result, profile)` for executado;
   **Então** retorna `verified=False`, lista `"ServiceNow"` e `"Kafka"` em `flagged_items` e impede publicação do texto alucinado.
3. **Dado** uma resposta mockada do Gemini com `evidence_spans=["SQL/Oracle na Dock e Matera", "Splunk e Datadog na Dock"]` e `gaps=["Vaga solicita ServiceNow (não evidenciado)"]`;
   **Quando** `verify_cv_facts(semantic_result, profile)` for executado;
   **Então** retorna `verified=True` e `flagged_items=[]`.

---

### ADD-03 — Conectores Cirúrgicos Opcionais (Execução Local)
- Ativados exclusivamente sob demanda via flag CLI `--local-connectors` (ou `--connectors gupy_mcp,jobspy,watchlist,devops_brasil,remotar`), **desabilitados por padrão no CI diário**.
- Todos convertem seus registros para o mesmo contrato `canonical()` e passam pelo mesmo funil Estágio 1 → Deduplicação → Enriquecimento → Estágio 2 (Gate) → Estágio 3:
  1. **`gupy_mcp_adapter`:** lê/normaliza resultados JSON exportados/retornados pelo MCP Gupy / `gupy-candidate-suite`.
  2. **`jobspy_adapter`:** executa/normaliza resultados do `jobspy-suite` com queries cirúrgicas de Suporte N2/N3, Sustentação de Sistemas, Application Support e Operações de Cartões/Pagamentos (cobrindo a lacuna do `collect_linkedin.py`).
  3. **`ats_watchlist`:** clientes HTTP leves (stdlib) para Watchlist Fintech/Pagamentos & ATS diretos (**InHire**, **Greenhouse `?content=true`**, **Workday**, **Oracle**) alimentados por catálogo configurável filtrado BR (inspirado nos seeds de `kalil0321/ats-scrapers` e `Riley-Dorrington/job-board-aggregator`).
  4. **`github_devops_brasil`:** lê issues abertas recentes do repositório público `DevOps-Brasil/Vagas` via API pública do GitHub.
  5. **`remotar`:** coleta listagens recentes do portal **Remotar** (inspirado em `mhenrique94/jobscouter`).

**Cenários Verificáveis:**
1. **Dado** fixtures JSON/HTML mockados para cada um dos 5 conectores (`gupy_mcp`, `jobspy`, `ats_watchlist`, `devops_brasil`, `remotar`);
   **Quando** cada adaptador for chamado;
   **Então** todos retornam listas de dicts válidos no schema `canonical()` com `title`, `company`, `url`, `source`, `work_model`, `city`, `published_date` e `description`, sem falhar caso um conector específico esteja offline (isolamento de falha por conector).

---

### ADD-04 — Tracker/CRM Local em SQLite (`data/radar.sqlite3`, Gitignored) + CLI
- Banco local `data/radar.sqlite3` (sempre gitignored) configurado com `PRAGMA journal_mode=WAL` e tabela virtual `FTS5` (`jobs_fts`) para busca instantânea por título, empresa, descrição e motivos.
- **Anti-Ghost / Repostagem:** registra `first_seen_at`, `last_seen_at`, `first_published_at` e `seen_count`; vagas republicadas após `> 21` dias ou com `seen_count >= 3` em URLs distintas com mesmo `(empresa_norm, titulo_norm_com_nivel)` recebem flag `is_repost=True` e `repost_count`.
- **Auditoria do Gate:** persiste na tabela `gate_audit_log` cada vaga descartada no Estágio 2 com `rule_id`, `reason` e `span` literal.
- **Funil Pessoal de Candidaturas:** tabela `applications` com estados válidos `nova`, `salva`, `aplicada`, `entrevista`, `descartada`, `track_used` (`A`/`B`/`C`), notas e timestamps.
- **CLI Local (`src/crm_cli.py`):** comandos `bootstrap`, `search`, `list`, `set-status`, `repost-report`, `gate-report`.

**Cenários Verificáveis:**
1. **Dado** um banco temporário inicializado por `RadarStore(tmp_db_path)`;
   **Quando** a mesma vaga é ingerida na execução 1 (`2026-11-10`) e reaparece sob nova URL na execução 2 (`2026-12-06`) com o mesmo `cross_board_key`;
   **Então** `first_published_at` preserva `2026-11-10`, `repost_count == 2` e `is_repost == True`.
2. **Dado** uma vaga salva no SQLite e atualizada via `python src/crm_cli.py --db <tmp> set-status <job_key> aplicada --track B --note "Enviado via Gupy"`;
   **Quando** `python src/crm_cli.py --db <tmp> list --status aplicada` for executado;
   **Então** retorna exit code `0` e exibe a vaga com status `aplicada` e trilha `B`.

---

## 3. `REMOVED Requirements`

### REM-01 — Remoção do Prior Inflacionário de 75% para Vagas Sem Descrição
- **Comportamento removido:** fórmula `score = round(observed_fit * confidence + 75 * (1 - confidence))` em `src/scoring_v2.py` (linhas 140–141) que elevava vagas com `description == ""` para `>= 80%`.
- **Plano de compatibilidade:** o motor v3 (`src/scoring_v3.py`) substitui a fórmula pelo cálculo conservador sem prior artificial (`MOD-05`). Para não quebrar testes legados que importam diretamente `src/scoring_v2.py` durante a transição, `src/scoring_v2.py` é mantido apenas se necessário ou atualizado de forma rastreada na tarefa `T7` junto com `tests/test_scoring_v2.py` / `tests/test_scoring_v3.py`.

### REM-02 — Remoção de Regras Hardcoded Desconectadas do Perfil (`perfil.json` Morto)
- **Comportamento removido:** listas hardcoded `ROLE_GROUPS` e `SKILL_GROUPS` ignorando completamente o arquivo de perfil passado para `score_job(job, profile)`.
- **Plano de migração:** o motor v3 lê competências, cargos-alvo, trilhas A/B/C, restrições e lista anti-alucinação a partir de `src/profile_loader.py` (com fallback seguro para `config/perfil.example.json` / `perfil.json` quando `config/local/perfil_mestre_edson.json` não existir no runner público).
