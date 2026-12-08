# Constitution — Charter de Governança (`agente-vagas-edson` / Radar v3)

Este Charter estabelece os invariantes arquiteturais, éticos, de privacidade e de compatibilidade **não negociáveis** na evolução brownfield do repositório público `edsonjunioor32/agente-vagas-edson` para o motor **Radar v3**.

---

## 1. Propósito e Escopo de Governança

Evoluir o pipeline automatizado existente (`src/`, `tests/`, `.github/workflows/vagas.yml` e GitHub Pages em `docs/`) para um motor híbrido de 3 estágios, auditável e conservador de triagem de vagas, matching multi-trilha (3 CVs) e CRM local em SQLite — sem quebrar contratos públicos nem vazar dados privados.

---

## 2. Stack Aprovada e Restrições de Execução

- **Linguagem principal:** Python 3.11+ / 3.12 (compatível com Windows local e runner `ubuntu-latest` do GitHub Actions).
- **Núcleo CI (zero-dependency obrigatório no modo determinístico):** biblioteca padrão Python + SQLite nativo (`sqlite3` com WAL e FTS5).
- **Camada semântica opcional (Estágio 3):** SDK oficial **`google-genai`** (nunca o legado `google-generativeai`), ativado apenas quando `GEMINI_API_KEY` estiver configurada e o pacote instalado, com degradação determinística segura caso contrário.
- **Frontend público:** HTML/CSS/JS estático em `docs/` (`docs/app.js` consumindo `output/vagas_ranqueadas.json`), preservado retrocompatível.

---

## 3. Princípios Não Negociáveis

### Princípio 1 — Invariante de Privacidade em Repositório Público
- O repositório `edsonjunioor32/agente-vagas-edson` é **público** e publica `docs/` no GitHub Pages.
- **Proibido** versionar: PII pessoal (telefone, e-mail), caminhos absolutos com nome de usuário do sistema local (`C:\Users\...`), segredos/tokens/`.env`, perfil privado completo (`config/local/`), bancos SQLite pessoais (`data/`), blacklists pessoais ou histórico privado de candidaturas.
- **Proibido** gravar documentação técnica interna dentro de `docs/` (usar `specs/` e `docs-dev/`).
- Somente `config/perfil.example.json` (sanitizado) e o contrato público de saída (`output/`) são versionáveis.

### Princípio 2 — Compatibilidade Retroativa (GitHub Pages, CI e Testes)
- O contrato base de `output/vagas_ranqueadas.json` consumido por `docs/app.js` (`generated_at`, `count`, `enrichment`, `jobs[]` com `title`, `company`, `url`, `source`, `work_model`, `city`, `published_at_br`, `score`, `coverage`, `observed_fit`, `reasons`, `enrichment_status`, `enrichment_method`, `contract_types`) deve ser preservado — novos campos do Radar v3 são **estritamente aditivos**.
- A atualização do assert em `.github/workflows/vagas.yml` deve manter validação rigorosa de integridade e permitir execução limpa em CI sem `GEMINI_API_KEY`.
- A suíte existente (`tests/test_pipeline.py`, `tests/test_scoring_v2.py`, `tests/test_enrichment.py`) deve ser preservada ou evoluída explicitamente conforme os deltas em `specs/`, mantendo regressão zero.

### Princípio 3 — Veracidade Documental (Zero Alucinação de CV)
- A fonte única da verdade do candidato é o perfil mestre carregado (`config/local/perfil_mestre_edson.json` em execução local, com fallback controlado no CI).
- É terminantemente proibido fabricar, inferir ou inflar experiências, cargos, métricas, certificações ou domínios técnicos.
- Todo output semântico (Estágio 3) deve passar por **`verify_cv_facts`**, garantindo que nenhum item de `nao_evidenciado_nao_afirmar` seja atribuído ao candidato em justificativas, pontos fortes ou recomendações de trilha.

### Princípio 4 — Aderência Conservadora (`>= 70%`) & Hard-Constraint Gate
- **Eliminação do prior inflacionário:** vagas sem descrição (`description == ""`) não podem mais receber prior neutro de 75% nem alcançar recomendação `>= 70%` apenas pelo título.
- **Hard-Constraint Gate pré-score:** toda vaga é validada antes de qualquer nota numérica; violações explícitas obrigatórias bloqueiam imediatamente citando o trecho literal (`span`).
- **Regra de Silêncio (*"Silence is never treated as failure"*):** ausência de menção a item opcional ou não obrigatório nunca bloqueia automaticamente; violação explícita obrigatória bloqueia sem exceção.
- **Política geográfica e temporal:** padrão estrito **100% Remoto Brasil (janela `<= 7` dias corridos)**, com seção secundária separada para **Grande João Pessoa/PB** (`João Pessoa`, `Cabedelo`, `Bayeux`, `Santa Rita`) e extensão opcional para `14` dias via flag/parâmetro.

### Princípio 5 — Isolamento Estritamente Read-Only sobre `todas-as-vagas`
- O ecossistema `todas-as-vagas` (`public-data/data/vagas.json` schema v4 e clone local) é consumido em modo **100% read-only**.
- Zero alterações em código, branches, workflows ou checkpoints de `todas-as-vagas` durante este ciclo.
- Isolamento absoluto contra arquivos não relacionados em `<SCRATCH_DIR>` (ex.: `historico_interacoes.json` do Instagram e clone divergente `<SCRATCH_DIR>/todas-as-vagas`).

### Princípio 6 — Qualidade, TDD em *Public Seams* e Lei de Ferro
- Toda regra do Hard-Constraint Gate, detector de HTTP 404/soft-404, extrator Greenhouse/HTML limpo, deduplicador multi-chave (incluindo Base64 *case-sensitive* da Gupy e preservação N1/N2/N3), avaliador híbrido/fallback e `verify_cv_facts` deve ter testes unitários determinísticos cobrindo *public seams* e casos de borda.
- **Lei de Ferro da Verificação:** nenhuma afirmação de conclusão é válida sem rodar comandos frescos no turno atual, ler toda a saída e apresentar a evidência real.

### Princípio 7 — Anti-Spam, Segurança (`AgentShield`) e Padrão Windows
- **Zero auto-apply em massa:** candidatura final é sempre decisão e ação humana.
- **Zero segredos:** nunca ler indevidamente, logar ou commitar chaves de API, cookies ou `.env`.
- **Guardrails `/careful`:** confirmação explícita antes de ações destrutivas.
- **Ambiente Windows:** comandos compatíveis com **Windows PowerShell 5.1** (sem `&&`/`||`) e arquivos textuais em **UTF-8 sem BOM**.
