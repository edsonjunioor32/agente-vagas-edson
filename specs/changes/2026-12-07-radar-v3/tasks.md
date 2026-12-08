# Tasks — Grafo Vertical *Tracer-Bullet* (`2026-12-07-radar-v3`)

Plano executável de fatias verticais ponta a ponta conforme `apex-spec`.
- **Regra de Complexidade:** todas as 14 tarefas (`T1–T14`) estão decompostas em complexidade **`<= 5/10`** (zero tarefas `>= 7/10`).
- **Estratégia de Execução (`apex-build` + Ring):** tarefas em lanes independentes podem executar em paralelo via subagentes/worktrees assim que suas dependências `blocked-by` estiverem concluídas.

---

## Mapa de Lanes Paralelas

| Lane | Foco | Tarefas |
|---|---|---|
| **Lane Core** | Fundação de perfil, ingestão v4 e orquestração CI/output | `T1`, `T2`, `T11` |
| **Lane A — Persistência** | Deduplicador multi-chave, SQLite WAL+FTS5, CRM CLI e auditoria privacidade | `T10`, `T14` |
| **Lane B — Enriquecimento** | Limpeza HTML, Greenhouse `?content=true`, descarte HTTP 404/410 e soft-404 | `T3`, `T4` |
| **Lane C — Triagem** | Hard-Constraint Gate (`span`) e Scoring Determinístico Conservador v3 | `T5`, `T6`, `T7` |
| **Lane D — Semântica** | `verify_cv_facts` e Avaliador Semântico Multi-CV (`google-genai`) | `T8`, `T9` |
| **Lane E — Conectores** | Conectores cirúrgicos locais opcionais (Gupy MCP, JobSpy, Watchlist ATS, DevOps-Brasil, Remotar) | `T12`, `T13` |

---

## Lista Executável de Tarefas (Fatias Verticais)

- [x] **T1 — Implementar loader de perfil configurável e validador de schema público/privado**
  - **Complexidade:** `3/10` | **Depende de (`blocked-by`):** nenhuma | **Libera (`blocks`):** T2, T5, T7, T8 | **Lane:** Lane Core
  - **Public seam / Arquivos prováveis:** `src/profile_loader.py` (`resolve_profile_path`, `validate_profile_schema`, `load_profile`), `tests/test_profile_loader.py`
  - **Critério de aceite verificável:** `python -m unittest tests.test_profile_loader -v` passa cobrindo: (1) carregamento de `config/local/perfil_mestre_edson.json` quando presente, (2) fallback automático para `config/perfil.example.json` quando `config/local/` estiver ausente (simulando CI), (3) fallback legado para `perfil.json`, e (4) erro explícito quando faltar chave obrigatória (`trilhas_cv`, `competencias_evidenciadas`, `nao_evidenciado_nao_afirmar`, `hard_constraints_rejeicao`).

- [x] **T2 — Decodificar campos v4 read-only e particionar janela temporal (7d/14d) + seções geográficas**
  - **Complexidade:** `4/10` | **Depende de (`blocked-by`):** T1 | **Libera (`blocks`):** T10, T11 | **Lane:** Lane Core
  - **Public seam / Arquivos prováveis:** `src/pipeline.py` (`decode_snapshot`, `canonical`, `classify_section`, `is_within_window`), `tests/test_pipeline.py`
  - **Critério de aceite verificável:** `python -m unittest tests.test_pipeline -v` passa com todos os testes originais preservados + novos testes comprovando: decodificação de `pcd`, `exp`, `status`, `type`, `publication_type`, `smin`, `smax`, `cur` (`dict["currency"]`); rejeição de vagas `> 7d` no modo padrão e aceitação até `14d` com parâmetro `max_age_days=14`; classificação correta em `remoto_br`, `grande_joao_pessoa` (`João Pessoa`, `Cabedelo`, `Bayeux`, `Santa Rita`) e `None` para presencial/híbrido fora da Paraíba.

- [x] **T3 — Limpar ruído HTML no enriquecedor e adicionar extrator Greenhouse `?content=true`**
  - **Complexidade:** `4/10` | **Depende de (`blocked-by`):** nenhuma | **Libera (`blocks`):** T4, T13 | **Lane:** Lane B — Enriquecimento
  - **Public seam / Arquivos prováveis:** `src/enrichment.py` (`clean_html_text`, `extract_description_from_html`, `parse_greenhouse_url`, `fetch_greenhouse_description`, `fetch_job_description`), `tests/test_enrichment.py`
  - **Critério de aceite verificável:** `python -m unittest tests.test_enrichment -v` passa com todos os 7 testes originais + novos testes provando remoção de `<nav>`, `<header>`, `<footer>`, `<aside>` e boilerplate Compleo (`"Candidatar-me agora"`, `"política de privacidade do COMPLEO"`), além de parse e extração mockada de `boards-api.greenhouse.io/v1/boards/<board>/jobs/<id>?content=true` retornando `method="greenhouse-api"`.

- [x] **T4 — Implementar verificação real de liveness (descarte HTTP 404/410 + detector soft-404 Gupy/LinkedIn)**
  - **Complexidade:** `4/10` | **Depende de (`blocked-by`):** T3 | **Libera (`blocks`):** T5, T10, T11 | **Lane:** Lane B — Enriquecimento
  - **Public seam / Arquivos prováveis:** `src/enrichment.py` (`detect_soft_404`, `fetch_inhire_description`, `fetch_generic_description`, `enrich_jobs`, `summarize_enrichment`), `tests/test_enrichment.py`
  - **Critério de aceite verificável:** `python -m unittest tests.test_enrichment -v` passa provando que: (1) `HTTPError` 404 e 410 gravam `liveness_status="dead_http_404"` e incrementam `dead_404` em `summarize_enrichment`; (2) corpos HTTP 200 de Gupy (`"Esta vaga não está mais disponível"`) e LinkedIn (`"No longer accepting applications"`) retornam `liveness_status="dead_soft_404"` com `liveness_span` literal e incrementam `dead_soft_404`.

- [x] **T5 — Implementar Hard-Constraint Gate Parte 1 (modalidade/falso remoto, idioma, tipo/PcD e liveness) citando `span`**
  - **Complexidade:** `5/10` | **Depende de (`blocked-by`):** T1, T4 | **Libera (`blocks`):** T6, T11 | **Lane:** Lane C — Triagem
  - **Public seam / Arquivos prováveis:** `src/hard_gate.py` (`GateViolation`, `GateResult`, `evaluate_hard_gate`), `tests/test_hard_gate.py`
  - **Critério de aceite verificável:** `python -m unittest tests.test_hard_gate -v` passa provando bloqueio com `span` literal não vazio para: (1) falso remoto (fixture real NTConsult `"oportunidade híbrida em São Paulo"`), (2) idioma obrigatório > básico vs aceitação quando está em seção `"Diferenciais"`/`"Desejável"`, (3) estágio/aprendiz/banco de talentos/PcD exclusivo (`pcd=True` ou texto), (4) vaga expirada (`exp < reference_date`), fechada, 404 ou soft-404, e (5) aprovação quando campos opcionais estão ausentes (*"Silence is never treated as failure"*).

- [x] **T6 — Implementar Hard-Constraint Gate Parte 2 (dev em produção, DBA puro e ERP fiscal/SAP/TOTVS/Salesforce core) com `span`**
  - **Complexidade:** `4/10` | **Depende de (`blocked-by`):** T5 | **Libera (`blocks`):** T7, T11 | **Lane:** Lane C — Triagem
  - **Public seam / Arquivos prováveis:** `src/hard_gate.py` (regras `hc_dev_producao`, `hc_dba_puro`, `hc_erp_fiscal_contabil`), `tests/test_hard_gate.py`
  - **Critério de aceite verificável:** `python -m unittest tests.test_hard_gate -v` passa bloqueando com `span` literal vagas de desenvolvimento em produção (`Java`/`.NET`/`C#`/`React`), DBA puro (`RMAN`/`RAC`/`Data Guard`/`tuning`) e ERP fiscal/SAP/TOTVS/Salesforce core, **sem** bloquear falsamente vagas legítimas de Suporte N2 que citam `SQL/Oracle` para diagnóstico ou interface com squads de desenvolvimento.

- [x] **T7 — Implementar Scoring Determinístico Conservador v3 (sem prior 75%, dirigido por perfil e seleção Multi-Trilha A/B/C)**
  - **Complexidade:** `5/10` | **Depende de (`blocked-by`):** T1, T6 | **Libera (`blocks`):** T9, T11 | **Lane:** Lane C — Triagem
  - **Public seam / Arquivos prováveis:** `src/scoring_v3.py` (`score_deterministic_v3`, `select_best_track_deterministic`), `tests/test_scoring_v3.py`, `tests/test_scoring_v2.py`
  - **Critério de aceite verificável:** `python -m unittest tests.test_scoring_v3 tests.test_scoring_v2 -v` passa provando: (1) vaga com `description=""` e `skills=""` recebe `score <= 55` (zero inflação por prior 75%); (2) vaga aderente com descrição completa atinge `>= 70%`, seleciona `track_winner` coerente entre `A`/`B`/`C` e popula `evidence_spans` e `gaps`; (3) alteração de competências no perfil carregado reflete diretamente na pontuação (fim do `perfil.json` morto).

- [x] **T8 — Implementar verificador factual anti-alucinação (`verify_cv_facts`) contra `nao_evidenciado_nao_afirmar`**
  - **Complexidade:** `3/10` | **Depende de (`blocked-by`):** T1 | **Libera (`blocks`):** T9 | **Lane:** Lane D — Semântica
  - **Public seam / Arquivos prováveis:** `src/cv_fact_verifier.py` (`FactVerificationResult`, `verify_cv_facts`), `tests/test_cv_fact_verifier.py`
  - **Critério de aceite verificável:** `python -m unittest tests.test_cv_fact_verifier -v` passa provando detecção (`verified=False`) quando textos afirmativos atribuem qualquer item de `nao_evidenciado_nao_afirmar` (ex.: `Dynatrace`, `ServiceNow`, `Kafka`, `SAP`, `Inglês fluente`), e aprovação (`verified=True`) quando esses mesmos termos aparecem apenas em `gaps` ou em cláusula explícita de ausência (`"não evidenciado"`).

- [x] **T9 — Implementar avaliador semântico Estágio 3 (`google-genai`) nas finalistas + degradação determinística segura**
  - **Complexidade:** `5/10` | **Depende de (`blocked-by`):** T7, T8 | **Libera (`blocks`):** T11 | **Lane:** Lane D — Semântica
  - **Public seam / Arquivos prováveis:** `src/semantic_evaluator.py` (`SemanticEvaluation`, `evaluate_finalists_gemini`), `tests/test_semantic_evaluator.py`
  - **Critério de aceite verificável:** `python -m unittest tests.test_semantic_evaluator -v` passa (100% determinístico com cliente mockado) cobrindo: (1) avaliação das top `10–30` finalistas via `google-genai` (`interactions.create`, `store=False`) retornando `score_method="radar_v3_hybrid"`, `track_winner`, `evidence_spans` e `gaps`; (2) bloqueio/sanitização automática via `verify_cv_facts` quando o mock alucina item proibido; (3) degradação limpa para `score_method="radar_v3_deterministic"` sem `GEMINI_API_KEY`, com `--no-llm` ou diante de exceção/timeout de API.

- [x] **T10 — Implementar deduplicador multi-chave e armazenamento SQLite local (WAL+FTS5, bootstrap histórico e detecção de repostagem)**
  - **Complexidade:** `5/10` | **Depende de (`blocked-by`):** T2, T4 | **Libera (`blocks`):** T11, T12, T14 | **Lane:** Lane A — Persistência
  - **Public seam / Arquivos prováveis:** `src/dedup_store.py` (`DedupKeys`, `extract_dedup_keys`, `RadarStore`), `tests/test_dedup_store.py`
  - **Critério de aceite verificável:** `python -m unittest tests.test_dedup_store -v` passa provando: (1) URL normalizada sem query/barra final; (2) Base64 Gupy decodificado respeitando *case-sensitivity* antes de `.lower()`; (3) LinkedIn numeric ID e InHire UUID; (4) `cross_board_key` preservando N1 vs N2 vs N3 sem colisão; (5) modo `WAL` + busca `FTS5`; (6) bootstrap idempotente de fixtures no formato de `master_blacklist_urls.json` e `all_seen_urls.json`; (7) marcação `is_repost=True` preservando `first_published_at`.

- [x] **T11 — Integrar funil ponta a ponta v3 em `src/pipeline_v2.py`, gerar saídas retrocompatíveis e atualizar `.github/workflows/vagas.yml`**
  - **Complexidade:** `5/10` | **Depende de (`blocked-by`):** T2, T4, T5, T6, T7, T9, T10 | **Libera (`blocks`):** T12, T13, T14 | **Lane:** Lane Core
  - **Public seam / Arquivos prováveis:** `src/pipeline_v2.py`, `.github/workflows/vagas.yml`, `tests/test_pipeline_v3_e2e.py`
  - **Critério de aceite verificável:** `python -m unittest discover -s tests -v` passa 100%, incluindo teste ponta a ponta offline gerando `vagas_ranqueadas.json`, `vagas_ranqueadas.csv` e `resumo.md`: confirma zero HTTP 404/soft-404, zero falsos remotos, separação `remoto_br` vs `grande_joao_pessoa`, URL completa por extenso em `resumo.md`, 100% dos campos consumidos por `docs/app.js` presentes e validação compatível com os asserts de `.github/workflows/vagas.yml` rodando sem `GEMINI_API_KEY`.

- [x] **T12 — Implementar conectores cirúrgicos locais Lote 1 (Gupy MCP, JobSpy e `DevOps-Brasil/Vagas`)**
  - **Complexidade:** `5/10` | **Depende de (`blocked-by`):** T10, T11 | **Libera (`blocks`):** T14 | **Lane:** Lane E — Conectores
  - **Public seam / Arquivos prováveis:** `src/connectors/base.py`, `src/connectors/gupy_mcp_adapter.py`, `src/connectors/jobspy_adapter.py`, `src/connectors/github_devops_brasil.py`, `tests/test_connectors_batch1.py`
  - **Critério de aceite verificável:** `python -m unittest tests.test_connectors_batch1 -v` passa com fixtures reais/mockados provando normalização para `canonical()`, filtro de queries Suporte/Sustentação/Pagamentos, isolamento de erro por conector e ativação exclusiva via `--local-connectors` (inativo no CI padrão).

- [x] **T13 — Implementar conectores cirúrgicos locais Lote 2 (Watchlist Fintech/ATS Direto + Remotar)**
  - **Complexidade:** `5/10` | **Depende de (`blocked-by`):** T3, T11 | **Libera (`blocks`):** T14 | **Lane:** Lane E — Conectores
  - **Public seam / Arquivos prováveis:** `src/connectors/ats_watchlist.py`, `src/connectors/remotar.py`, `config/watchlist.example.json`, `tests/test_connectors_batch2.py`
  - **Critério de aceite verificável:** `python -m unittest tests.test_connectors_batch2 -v` passa com respostas HTTP mockadas para InHire, Greenhouse `?content=true`, Workday, Oracle e Remotar, filtrando registros BR e degradando com segurança caso algum endpoint retorne erro/timeout.

- [x] **T14 — Implementar CLI local do CRM/Tracker SQLite (`src/crm_cli.py`) e teste automatizado de privacidade pré-PR**
  - **Complexidade:** `4/10` | **Depende de (`blocked-by`):** T10, T11, T12, T13 | **Libera (`blocks`):** nenhuma | **Lane:** Lane A — Persistência
  - **Public seam / Arquivos prováveis:** `src/crm_cli.py`, `tests/test_crm_cli.py`, `tests/test_repo_privacy.py`
  - **Critério de aceite verificável:** `python -m unittest discover -s tests -v` passa com exit code `0`, cobrindo subcomandos CLI (`bootstrap`, `search`, `list`, `set-status`, `repost-report`, `gate-report`) em banco temporário e garantindo via `tests/test_repo_privacy.py` que nenhum arquivo versionado contém caminhos locais de usuário, tokens/chaves, `config/local/` ou `data/` rastreados.

---

## Gate de Saída do `apex-spec`

- [x] Todo requisito em `delta-spec.md` possui cenário verificável `Dado / Quando / Então` (zero critérios subjetivos).
- [x] Escopo OUT está explícito em `proposal.md` para barrar *scope creep* na revisão.
- [x] Nenhuma tarefa executável ficou com complexidade `>= 7/10` (máximo `5/10`, 14 fatias verticais em 6 lanes).
- [x] Decisões de fronteira (Q1=A, Q2=B, Q3=A, Q4=A) formalizadas em `ADR-001` e `ADR-002`.
- [x] Nenhum arquivo de `src/`, `tests/`, `docs/` ou `.github/workflows/` foi modificado durante a fase de especificação.
