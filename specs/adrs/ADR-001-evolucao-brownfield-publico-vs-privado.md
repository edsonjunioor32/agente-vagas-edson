# ADR-001 — Evolução Brownfield em `agente-vagas-edson` com Fronteira Estrita Público vs Privado

- **Status:** Aceito (Decisões Q2=B e Q4=A fechadas pelo usuário em 2026-12-07)
- **Data:** 2026-12-07
- **Decisores:** Edson Paiva Jr. (Product Owner) · Arquiteto Brownfield (`Apex Spec`)
- **Contexto Relacionado:** [`constitution.md`](../../constitution.md), [`specs/changes/2026-12-07-radar-v3/proposal.md`](../changes/2026-12-07-radar-v3/proposal.md)

---

## 1. Contexto

O repositório público `edsonjunioor32/agente-vagas-edson` já possui infraestrutura produtiva ativa:
- **GitHub Pages ativo** servindo o painel público diretamente da pasta `docs/` na branch `main` (`docs/index.html`, `docs/app.js`, `docs/styles.css`).
- **Pipeline diário no GitHub Actions** (`.github/workflows/vagas.yml`, cron `0 11 * * *`) que executa `python -m unittest discover -s tests -v`, roda `python src/pipeline_v2.py`, valida o contrato de `output/vagas_ranqueadas.json` e faz commit automático em `output/`.
- **Suíte de 25 testes unitários** passando (`test_pipeline.py`, `test_scoring_v2.py`, `test_enrichment.py`).
- **Consumo upstream** do snapshot público `edsonjunioor32/todas-as-vagas/public-data/data/vagas.json` (schema v4, 306–317 fontes, 73.749 vagas observadas em 07/12/2026).

Ao mesmo tempo, a auditoria da execução de `2026-12-06` revelou **8 bugs estruturais** no motor v2 (detalhados na ADR-002 e em `proposal.md`) e a necessidade de introduzir dados pessoais sensíveis de operação (perfil completo com 3 trilhas de CV, blacklist local de 4.376 URLs, histórico de 2.783 URLs vistas, banco SQLite CRM pessoal e chave opcional `GEMINI_API_KEY`).

---

## 2. Opções Avaliadas

| Opção | Descrição | Prós | Contras / Riscos |
|---|---|---|---|
| **Opção A — Greenfield Isolado (`radar-vagas-edson`)** | Criar repositório privado do zero e aposentar `agente-vagas-edson`. | Liberdade total de layout e privacidade nativa. | Desperdiça pipeline CI diário ativo, 25 testes e GitHub Pages já publicados; duplica código de ingestão/enriquecimento. |
| **Opção B — Evolução Brownfield em `agente-vagas-edson` (Escolhida)** | Evoluir o motor v3 diretamente em `agente-vagas-edson`, preservando CI, Pages e contratos públicos, isolando rigorosamente artefatos privados via `.gitignore`. | Reaproveita CI diário, 25 testes e painel `docs/`; entrega evolução incremental segura em feature branch; zero duplicação de pipelines. | Exige disciplina rígida de privacidade por ser repositório público com GitHub Pages em `docs/`. |
| **Opção C — Modificar o upstream `todas-as-vagas`** | Embutir regras pessoais do candidato dentro do agregador público `todas-as-vagas`. | Menos repositórios para operar. | Mistura agregador genérico multiusuário com regras/PII pessoais; viola isolamento operacional e risco de regressão nas 300+ fontes. |

---

## 3. Decisão

Adotar a **Opção B (Evolução Brownfield em `agente-vagas-edson`)** combinada com **Q4=A (consumo 100% read-only de `todas-as-vagas`)**:

1. **Segregação rígida de diretórios:**
   - `docs/` permanece **exclusiva do GitHub Pages** (`index.html`, `app.js`, `styles.css`). Nenhuma documentação interna de engenharia é gravada em `docs/`.
   - Documentação interna e especificações vivem em **`specs/`** (OpenSpec + ADRs) e **`docs-dev/`** (levantamentos e inventários técnicos sanitizados).
2. **Segregação rígida Público vs Privado (`.gitignore` como primeira linha de defesa):**
   - **Gitignored (nunca versionados):** `config/local/` (onde reside `config/local/perfil_mestre_edson.json`), `data/` (onde reside `data/radar.sqlite3` e caches locais), `.env`, `.env.*`, `*.sqlite3*`, `*.db*`, `*.log`, `.venv/`, `venv/`, `Thumbs.db`.
   - **Versionados e sanitizados:** `config/perfil.example.json` (template com o mesmo schema sem PII nem caminhos absolutos locais), `specs/`, `docs-dev/`, `AGENTS.md`, `constitution.md`, `GLOSSARY.md` (sempre usando `<LOCAL_WORKSPACE>` e `<SCRATCH_DIR>`).
3. **Execução Dual (CI Público vs Execução Local Privada):**
   - No **GitHub Actions (CI público)**: executa sem `config/local/`, sem `data/radar.sqlite3` pessoal e opcionalmente sem `GEMINI_API_KEY`, usando fallback controlado (`config/perfil.example.json` ou `perfil.json`) e degradando para modo determinístico auditável sem quebrar `docs/app.js`.
   - Na **máquina local**: carrega `config/local/perfil_mestre_edson.json`, aplica deduplicação persistente + bootstrap da blacklist/seen em `data/radar.sqlite3`, habilita Estágio 3 com `GEMINI_API_KEY` e conectores cirúrgicos locais opcionais.
4. **Upstream Read-Only:** zero alterações em `todas-as-vagas` durante este ciclo; o `agente-vagas-edson` apenas lê `public-data/data/vagas.json` (schema v4 completo).

---

## 4. Consequências e Guardrails

- **Positivas:** preserva o painel público no GitHub Pages e a rotina diária no GitHub Actions sem custo adicional de infraestrutura; permite evolução segura via branch `feat/radar-v3-apex-spec` com rollback trivial.
- **Negativas / Trade-offs:** exige verificação sistemática contra vazamento de PII ou caminhos locais antes de qualquer commit/PR.
- **Guardrails obrigatórios:**
  - `git check-ignore -v config/local/perfil_mestre_edson.json` deve confirmar exclusão antes de qualquer commit.
  - Teste automatizado de higiene em `tests/` (previsto na tarefa `T14`) varre arquivos rastreados pelo Git em busca de caminhos absolutos de usuário, tokens/chaves e arquivos proibidos.
  - `output/vagas_ranqueadas.json` mantém retrocompatibilidade total nos campos consumidos por `docs/app.js`; novos campos v3 são estritamente aditivos.
