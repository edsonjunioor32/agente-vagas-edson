# Proposal — Evolução Brownfield `Radar v3` em `agente-vagas-edson`

- **Change ID:** `2026-12-07-radar-v3`
- **Repositório:** `edsonjunioor32/agente-vagas-edson` (branch `feat/radar-v3-apex-spec`)
- **Classificação Apex:** Nível 3 — Evolução Arquitetural Brownfield (*OpenSpec Brownfield-First*)
- **ADRs Associadas:** [`ADR-001`](../../adrs/ADR-001-evolucao-brownfield-publico-vs-privado.md), [`ADR-002`](../../adrs/ADR-002-motor-hibrido-3-estagios-e-fontes-cirurgicas.md)
- **Status:** Especificação pronta para revisão e entrada em `apex-build`

---

## 1. Problema e Motivação (Evidências Fatuais da Auditoria de 06/12/2026)

A auditoria direta do código em `src/` e do artefato gerado `output/vagas_ranqueadas.json` (`2026-12-06T16:04:45-03:00`, 100 vagas) comprovou **8 falhas reais** que comprometem a confiabilidade operacional do pipeline atual:

| # | Falha Comprovada | Evidência Mensurada (Run 06/12/2026) | Impacto para o Candidato |
|---|---|---|---|
| 1 | **Janela temporal excessiva (`MAX_AGE_DAYS=60`)** | **59% (59/100)** das vagas têm `> 7` dias; **46% (46/100)** têm `> 14` dias (a #1 tinha 27 dias). | Perda de tempo com vagas antigas/já avançadas. |
| 2 | **Falso remoto e modalidade inelegível no topo** | Vaga #1 (NTConsult, score **98%**) traz `work_model="remote"`, mas descrição afirma *"oportunidade híbrida em São Paulo"*. | Candidaturas frustradas e ruído no Top 10. |
| 3 | **Vagas mortas HTTP 404 mantidas no Top 18 + ausência de anti-soft-404** | **3 vagas HTTP 404 no Top 18** (#12, #13 e #18) mantidas no ranking; nenhum detector de soft-404 (Gupy/LinkedIn). | Links quebrados e páginas encerradas no topo. |
| 4 | **Prior inflacionário de 75% para `description == ""`** | **37% (37/100)** das vagas sem descrição recebem `observed_fit * confidence + 75 * (1 - confidence)`, inflando notas `>= 80%` só pelo título. | Falsos positivos mascarados como alta aderência. |
| 5 | **Vazamento de idioma > básico, dev em produção, ERP/DBA/PcD** | **18/100** vagas exigem idioma acima de básico (vaga #18 tem `"(inglês avançado)"` no título); vaga #2 é `"Desenvolvedor..."`; `decode_snapshot` ignora **17 campos v4** (`pcd`, `exp`, `status`, `type`, `publication_type`, `smin`, `smax`, `cur`). | Violação direta das restrições obrigatórias do candidato. |
| 6 | **Ruído HTML no enriquecedor e ausência de Greenhouse API** | `html-text` injeta menus, botões `"Candidatar-me agora"` e rodapés de privacidade na descrição; Greenhouse sem `?content=true`. | Falsos hits lexicais e descrições sujas/incompletas. |
| 7 | **Deduplicação frágil sem estado persistente** | **5 pares duplicados** passaram por `norm(url) or title|company`; sem memória entre runs e sem importar `master_blacklist_urls.json` (4.376) e `all_seen_urls.json` (2.783). | Retrabalho diário revisando vagas já descartadas ou cross-board. |
| 8 | **`perfil.json` morto + ausência de matching multi-CV (3 trilhas)** | `scoring_v2.py` ignora o parâmetro `profile`; não escolhe entre as Trilhas A/B/C nem verifica alucinações contra `nao_evidenciado_nao_afirmar`. | Configuração desalinhada do código real e ausência de recomendação acionável de CV. |

### Resultado Mensurável Esperado
- **0%** de vagas HTTP 404/410 ou soft-404 conhecidos no ranking final.
- **0%** de vagas fora da janela padrão (`<= 7d`, ou `<= 14d` apenas quando flag explícita for informada).
- **0%** de vagas com violação explícita obrigatória passando pelo Hard-Constraint Gate sem bloqueio com `span`.
- **0%** de vagas com `description == ""` infladas para `>= 70%` por prior artificial.
- **100%** das recomendações semânticas validadas por `verify_cv_facts` (zero afirmações de itens em `nao_evidenciado_nao_afirmar`).
- **100%** de compatibilidade retroativa com `docs/app.js` e execução CI verde mesmo sem `GEMINI_API_KEY` ou `config/local/`.

---

## 2. Escopo IN (O Que Entra Neste Ciclo)

1. **Governança e Privacidade Brownfield:** `.gitignore` protegendo `config/local/` e `data/`, `config/perfil.example.json` sanitizado, `AGENTS.md`, `constitution.md`, `GLOSSARY.md`, `docs-dev/` e `specs/` (tudo fora de `docs/`).
2. **Ingestão v4 Completa (Read-Only):** decodificação dos 8 campos v4 críticos hoje ignorados (`pcd`, `exp`, `status`, `type`, `publication_type`, `smin`, `smax`, `cur`) do snapshot de `todas-as-vagas`.
3. **Política Geográfica e Temporal (Q1=A):** padrão **100% Remoto BR (`<= 7` dias)** na seção `remoto_br`, seção secundária separada `grande_joao_pessoa` (`João Pessoa`, `Cabedelo`, `Bayeux`, `Santa Rita`) e flag/env opcional para `14` dias.
4. **Enriquecedor v3 + Liveness:** remoção de ruído HTML (`nav`/`header`/`footer`/`aside`/boilerplate), extrator Greenhouse `?content=true`, descarte automático de HTTP `404`/`410` e detecção de **soft-404** (Gupy/LinkedIn).
5. **Motor Híbrido de 3 Estágios (Q3=A):**
   - Estágio 1: pré-filtro determinístico dirigido por perfil, sem prior 75%.
   - Estágio 2: **Hard-Constraint Gate bloqueante citando `span`** (7 categorias eliminatórias + regra *"Silence is never treated as failure"* para opcionais).
   - Estágio 3: avaliador semântico com **`google-genai`** nas 10–30 finalistas contra as **3 trilhas de CV (A/B/C)** com piso conservador `>= 70%`, justificativa, lacunas, `track_winner` e checagem factual **`verify_cv_facts`**, com degradação determinística segura sem `GEMINI_API_KEY`.
6. **Deduplicação Multi-Chave & Tracker/CRM Local em SQLite (`data/radar.sqlite3`, gitignored):** WAL + FTS5, 5 chaves de deduplicação (preservando N1/N2/N3 e Base64 *case-sensitive* da Gupy), bootstrap de `master_blacklist_urls.json` + `all_seen_urls.json`, `first_seen`/`first_published` (anti-ghost/repost), log de descartes do gate e funil de candidaturas via CLI.
7. **Conectores Cirúrgicos Opcionais (execução local):** adaptadores/coletores para Gupy MCP, JobSpy (Suporte/Sustentação/Pagamentos), Watchlist Fintech/ATS direto (InHire, Greenhouse `?content=true`, Workday, Oracle com seeds BR), `DevOps-Brasil/Vagas` e Remotar.
8. **Contrato de Saída Retrocompatível e CI:** atualização aditiva de `output/vagas_ranqueadas.json`, `output/vagas_ranqueadas.csv`, `output/resumo.md` (com URL completa por extenso e seções separadas) e `.github/workflows/vagas.yml`.

---

## 3. Escopo OUT (Explicitamente Fora Para Barrar *Scope Creep*)

- **Alterações em `todas-as-vagas` (Q4=A):** nenhuma edição em branches, workflows, coletores ou checkpoints de `todas-as-vagas` durante este ciclo.
- **Auto-apply em massa:** permanentemente proibido pela constituição.
- **Scraping local com Selenium/Playwright em 300+ fontes:** a coleta massiva continua delegada ao snapshot read-only do `todas-as-vagas`.
- **Reescrita visual do painel GitHub Pages (`docs/`):** não há redesenho visual nem novas telas neste ciclo; `docs/index.html` e `docs/styles.css` permanecem **100% intocados byte-a-byte**.
  > **Exceção cirúrgica de segurança aprovada (`apex-review-qa` Eixo 1):** em `docs/app.js`, foi autorizada exclusivamente a correção de endurecimento sem alteração visual ou funcional de contrato — `[H2]` validação `safeHttpUrl()` restringindo `href` a `http:`/`https:` (bloqueio contra `javascript:`/`data:`), `[M10]` renomeação de `escapeText` para `cleanText` e *null-safety* (`els.emptyState?.querySelector(...)` / `if (els.status)`) no handler de erro do DOM, mantendo 100% de compatibilidade retroativa com `output/vagas_ranqueadas.json`.
- **UI/CRM web em Docker (`Gsync/jobsync`):** fora deste ciclo; o CRM é entregue via SQLite + CLI local.
- **Versionamento de dados pessoais, SQLite, blacklists ou chaves API:** estritamente fora do Git.

---

## 4. Raio de Impacto (*Blast Radius*), Reversibilidade e Rollback

| Área / Arquivo | Tipo de Impacto | Reversibilidade | Observação |
|---|---|---|---|
| `.gitignore`, `config/perfil.example.json`, `AGENTS.md`, `constitution.md`, `GLOSSARY.md`, `docs-dev/`, `specs/` | Novo / Aditivo | *Two-way door* | Nenhuma alteração em produção ou Pages. |
| `src/pipeline.py`, `src/enrichment.py`, `src/pipeline_v2.py` | Modificado (Brownfield) | *Two-way door* | Preserva assinaturas públicas existentes e retrocompatibilidade de JSON. |
| `src/scoring_v2.py` | Preservado / Wrapper compatível | *Two-way door* | Novo motor vive em `src/scoring_v3.py`, `src/hard_gate.py`, `src/semantic_evaluator.py`, `src/cv_fact_verifier.py`. |
| `src/profile_loader.py`, `src/dedup_store.py`, `src/connectors/*`, `src/crm_cli.py` | Novo (Modular) | *Two-way door* | Desacoplados com *public seams* testados unitariamente. |
| `.github/workflows/vagas.yml` | Modificado (assert `score_method`, envs padrão `MAX_AGE_DAYS=7`, `MIN_SCORE=70`) | *Two-way door* | Só entra em produção após merge explícito da PR na `main`. |
| `docs/index.html`, `docs/styles.css` | **Intocados** (byte-a-byte) | Zero risco | Estrutura visual e estilos do GitHub Pages preservados integralmente. |
| `docs/app.js` | **Exceção cirúrgica de segurança** (`apex-review-qa` Eixo 1) | *Two-way door* | Apenas `[H2]` `safeHttpUrl` + `[M10]` `cleanText` + *null-safety* no fallback de erro, sem redesenho visual e com 100% de retrocompatibilidade com `output/vagas_ranqueadas.json`. |
| `todas-as-vagas` (upstream) | **Intocado (Read-Only)** | Zero risco | Sem acoplamento de escrita. |

### Estratégia de Rollback
1. Todo desenvolvimento ocorre na branch local `feat/radar-v3-apex-spec` (zero impacto na `main` ou no GitHub Pages antes da revisão final e aprovação humana).
2. Caso qualquer anomalia apareça após eventual merge futuro na `main`, um único `git revert` do commit/PR restaura instantaneamente o motor v2, o workflow anterior e o formato anterior de `output/` sem perda de dados locais (já que `data/radar.sqlite3` e `config/local/` são isolados fora do Git).
