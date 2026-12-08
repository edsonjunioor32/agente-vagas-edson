# AGENTS.md — Regras Locais do Repositório `agente-vagas-edson` (Radar v3)

Este documento estabelece as regras operacionais específicas do repositório **Agente de Vagas / Radar v3 (`edsonjunioor32/agente-vagas-edson`)**, unificando o **Apex Engineering OS v2** e o protocolo **Ring (`ring:using-ring`)**. Em caso de conflito, as regras mais específicas deste repositório prevalecem sobre as diretrizes globais.

---

## 1. Fluxo de Engenharia Brownfield (Apex v2 + Ring)

### 1.1 Escala Adaptativa Apex (0–3)
- **Nível 0 (Direto):** ajuste pontual e inequívoco em até 3 arquivos → executar direto e validar com evidência fresca (`python -m unittest discover -s tests -v`).
- **Nível 1 (Quick Spec):** bug ou pequena melhoria delimitada → inspecionar código/fonte real → critérios curtos → implementar com TDD/debugging de causa raiz → validar.
- **Nível 2 (Feature / Brownfield — fluxo principal deste repositório):** `apex-discovery` → `apex-spec` (OpenSpec Brownfield: `/explore` + `proposal.md` + `delta-spec.md` + `design.md` + `tasks.md`) → `apex-build` (TDD vertical em *public seams*) → `apex-review-qa` (review em 2 eixos) → `apex-compound`.
- **Nível 3 (Evolução Estrutural / Multi-Módulo):** adiciona *Idea Assessment*, ADRs formais em `specs/adrs/`, `constitution.md`, `GLOSSARY.md`, grafo de tarefas com complexidade `<= 5/10` por fatia executável e lanes paralelas isoladas.

### 1.2 Protocolo Ring (`ring:using-ring`)
- **Gate de Delegação `> 3` Arquivos:** qualquer operação de pesquisa ampla, refatoração, implementação ou auditoria que toque ou analise mais de 3 arquivos deve ser delegada a subagentes com contexto limpo e escopo bem delimitado.
- **Orquestração Paralela:** frentes independentes (ex.: coletores distintos, review de Standards/AgentShield vs Spec Fidelity, suítes de testes em módulos desacoplados) devem rodar em paralelo sempre que não houver escrita concorrente no mesmo arquivo.

---

## 2. Fronteira Crítica — Repositório Público vs Dados Privados

`edsonjunioor32/agente-vagas-edson` é um repositório **PÚBLICO** com **GitHub Pages ativo** servindo diretamente a pasta `docs/` a partir da branch `main`.

1. **Exclusividade da pasta `docs/` (GitHub Pages):**
   - A pasta `docs/` (`index.html`, `app.js`, `styles.css`) é **exclusiva do site público GitHub Pages**.
   - **NUNCA** colocar especificações, ADRs, auditorias ou documentação interna de engenharia dentro de `docs/`. Usar sempre `specs/` (OpenSpec/ADRs) e `docs-dev/` (referências técnicas de engenharia).
2. **Isolamento de Dados Privados (`.gitignore`):**
   - **NUNCA** versionar dados pessoais/PII (telefone, e-mail pessoal), caminhos absolutos locais do Windows com nome de usuário (`C:\Users\...`), arquivos `.env`, bancos SQLite pessoais (`data/`), blacklists locais ou o perfil privado (`config/local/`).
   - O perfil privado reside exclusivamente em `config/local/perfil_mestre_edson.json` (gitignored); apenas o template sanitizado `config/perfil.example.json` (e o fallback legado `perfil.json`) é versionado.
   - Toda documentação versionada em `specs/` e `docs-dev/` deve usar placeholders portáveis (`<LOCAL_WORKSPACE>`, `<SCRATCH_DIR>`).
3. **Degradação Segura no CI (GitHub Actions):**
   - O workflow `.github/workflows/vagas.yml` roda diariamente sem segredos obrigatórios. Quando `GEMINI_API_KEY` ou `config/local/` não estiverem disponíveis no runner público, o motor v3 deve degradar de forma determinística e auditável sem quebrar o pipeline nem o contrato consumido por `docs/app.js`.

---

## 3. Os 7 Invariantes Obrigatórios do Projeto

1. **Consumo Estritamente Read-Only do `todas-as-vagas`:**
   - O snapshot público `https://raw.githubusercontent.com/edsonjunioor32/todas-as-vagas/public-data/data/vagas.json` (schema v4) e o clone local `<LOCAL_WORKSPACE>/todas-as-vagas` são **somente leitura**.
   - **Proibido** modificar branches, commits, workflows, scripts ou checkpoints do `todas-as-vagas` durante este ciclo.

2. **Zero Alucinação de Currículo (Veracidade Documental):**
   - Só é permitido afirmar competências, ferramentas, empresas e entregas comprovadas no perfil ativo (`competencias_evidenciadas` e `experiencias_comprovadas`).
   - É estritamente proibido atribuir ao candidato qualquer item listado em `nao_evidenciado_nao_afirmar` — validado automaticamente pelo verificador `verify_cv_facts`.

3. **Hard-Constraint Gate Bloqueante Antes de Qualquer Score:**
   - Toda vaga deve passar pelo **Hard-Constraint Gate** bloqueante **antes** do cálculo de qualquer nota numérica.
   - Nunca mascarar ou compensar uma violação obrigatória (modalidade inelegível/falso remoto, idioma obrigatório acima de básico, dev em produção, DBA puro, ERP fiscal/contábil/SAP/TOTVS/Salesforce core, estágio/aprendiz/banco de talentos/PcD exclusivo, vaga encerrada/404/soft-404) com score alto.
   - Toda rejeição pelo gate deve citar o trecho literal (`span`) da vaga que disparou o bloqueio; a regra *"Silence is never treated as failure"* aplica-se **somente** a requisitos opcionais ou não mencionados.

4. **Verificação Real de Vaga Ativa (Anti-HTTP-404 e Anti-Soft-404):**
   - Nunca manter no ranking vagas cujo enriquecimento retornou HTTP `404`/`410`.
   - Nunca confiar apenas no status HTTP `200`: validar o corpo HTML/JSON contra padrões de **soft-404 da Gupy** e encerramento/expiração do **LinkedIn** e demais ATS.

5. **Deduplicação Multi-Chave com Preservação de Nível:**
   - Combinar no SQLite local (`data/radar.sqlite3`, WAL+FTS5, gitignored):
     1. URL normalizada em *lowercase* sem *query string* e sem barra final;
     2. Decodificação Base64 *case-sensitive* do ID da Gupy (antes de `.lower()`);
     3. ID numérico do LinkedIn e UUID da InHire;
     4. Par *cross-board* `(empresa_norm, titulo_norm_com_nivel)` preservando N1/N2/N3 e senioridade para nunca colidir vagas distintas (ex.: Suporte N1 vs Suporte N2).

6. **Isolamento Absoluto em `<SCRATCH_DIR>`:**
   - Nunca ingerir arquivos de outros projetos presentes em `<SCRATCH_DIR>` (especialmente `historico_interacoes.json`, que é log do Instagram, e o clone divergente UI-only `<SCRATCH_DIR>/todas-as-vagas`).

7. **Compatibilidade Windows PowerShell 5.1, UTF-8 sem BOM e Zero Segredos:**
   - Comandos de automação e documentação devem ser compatíveis com **Windows PowerShell 5.1** (usar `;` e checar `$LASTEXITCODE`, nunca `&&`/`||`).
   - Todos os arquivos de código, configuração e documentação devem ser gravados em **UTF-8 sem BOM** (exceto exportações CSV explicitamente consumidas pelo Excel quando aplicável).
   - **Zero segredos** (API keys, tokens, cookies, `.env`) em código, testes, relatórios, commits ou logs.

---

## 4. Verificação, Debugging e Segurança

- **Lei de Ferro da Verificação:** nunca declarar entrega concluída sem rodar comandos frescos no turno atual (ex.: `python -m unittest discover -s tests -v`), ler a saída completa e apresentar evidência objetiva.
- **Lei de Ferro do Debugging:** nunca aplicar patch sem reproduzir, investigar e comprovar a causa raiz.
- **Guardrails `/careful`:** confirmar explicitamente antes de comandos destrutivos (`Remove-Item -Recurse -Force`, `git reset --hard`, `git clean -fdx`, `DROP`/`TRUNCATE`/`DELETE` sem `WHERE`). Proibido `git push -f` na `main` ou `irm ... | iex`.
- **Comunicação:** pt-BR claro e objetivo, separando fatos comprovados, hipóteses, decisões, riscos e pendências.
