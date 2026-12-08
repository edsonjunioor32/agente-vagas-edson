# Pesquisa de Repositórios GitHub — Referências para `agente-vagas-edson` (Radar v3)

Levantamento técnico consolidado em **07/12/2026** com o objetivo de identificar bibliotecas, seeds de empresas/ATS, padrões de triagem, verificadores de *liveness*/repostagem, auditoria ATS e CRM pessoal que preenchem lacunas reais frente ao ecossistema atual do `todas-as-vagas` e do `agente-vagas-edson`.

> **Nota de privacidade:** caminhos locais foram sanitizados com placeholders portáveis (`<SCRATCH_DIR>`, `<LOCAL_WORKSPACE>`) por se tratar de documentação versionada em repositório público.

---

## 1. Visão Consolidada — 15 Repositórios Recomendados + Menção #16

| # | Repositório | Estrelas | Linguagem / Stack | Licença | Último Push / Status | Lacuna que Preenche vs `todas-as-vagas` | Veredito de Uso |
|---|---|---:|---|---|---|---|---|
| 1 | [`ocodista/trampar-de-casa`](https://github.com/ocodista/trampar-de-casa) | ★ 3.085 | TypeScript | GPL-3.0 | 2025-09-21 | Referência consolidada de curadoria remota para o mercado BR | **Referência arquitetural** (curadoria remota BR; atenção à GPL-3.0, não copiar código) |
| 2 | [`leo-holanda/vagometro`](https://github.com/leo-holanda/vagometro) | ★ 129 | TypeScript | GPL-3.0 | 2026-01-06 | Referência BR de pontuação e triagem de aderência de vagas | **Inspiração de design** para a Camada 3 (triagem/score; atenção à GPL-3.0) |
| 3 | [`gupy-io/gupy-skills-candidato`](https://github.com/gupy-io/gupy-skills-candidato) | ★ 29 | Python / Skills | Não informada no levantamento | 2026-07-14 | Diretrizes e auditoria voltadas ao ecossistema de candidatura na Gupy | **Adotar na Camada 4** (auditoria ATS para vagas Gupy) |
| 4 | [`mhenrique94/jobscouter`](https://github.com/mhenrique94/jobscouter) | ★ 3 | Python / Next.js | MIT | 2026-12-05 | Cobertura **Remotar** + filtros declarativos (`filters.yaml`) + avaliação com Gemini | **Reaproveitar padrões & fonte Remotar** (Camadas 1 e 3) |
| 5 | [`DevOps-Brasil/Vagas`](https://github.com/DevOps-Brasil/Vagas) | ★ 177 | Issues / Markdown | MIT | 2026-03-30 | Board ativo no GitHub **ausente no `github_boards.py`** do `todas-as-vagas` | **Adicionar como fonte na Camada 1** (conector local opcional) |
| 6 | [`lerrua/remote-jobs-brazil`](https://github.com/lerrua/remote-jobs-brazil) | ★ 5.197 | Markdown | Não informada no levantamento | Arquivado em 2026-03-10 | Catálogo histórico extenso de empresas remotas no Brasil | **Mineração one-shot** de domínios BR para alimentar watchlist/ATS |
| 7 | [`remoteintech/remote-jobs`](https://github.com/remoteintech/remote-jobs) | ★ 41.383 | JavaScript / Markdown | ISC | 2026-12-06 | Base global ativa de empresas *remote-first* para descobrir portais/ATS | **Mineração seletiva de seeds** de empresas remotas (Camada 1) |
| 8 | [`career-ops-hq/career-ops`](https://github.com/career-ops-hq/career-ops) | ★ 87.100 | JavaScript / Node | MIT | 2026-12-07 | Pipeline completo com `README.pt-BR`, `verify-cv-facts`, `skip-blockers`, `detect-reposts`, `check-liveness` e `batch-evaluate-gemini` | **Referência principal de padrões** nas Camadas 2, 3 e 4 |
| 9 | [`sliday/resume-job-matcher`](https://github.com/sliday/resume-job-matcher) | ★ 278 | TypeScript | Não informada no levantamento | 2026-08-31 | Funil 3 estágios: pré-filtro → **Hard-Constraint Gate citando `span`** com regra *"Silence is never treated as failure"* → score ancorado 0–4 | **Modelo canônico da Camada 3** (motor de triagem em 3 estágios) |
| 10 | [`srbhr/Resume-Matcher`](https://github.com/srbhr/Resume-Matcher) | ★ 29.522 | Python | Apache-2.0 | 2026-12-06 | Otimização e comparação factual de CV (`README.pt-BR`, suporte a 100+ LLMs) | **Referência/apoio na Camada 4** em conjunto com `curriculo-ats-optimizer` |
| 11 | [`Gsync/jobsync`](https://github.com/Gsync/jobsync) | ★ 1.577 | TypeScript / Next.js / Prisma / SQLite / Docker | MIT | 2026-12-07 | CRM pessoal *self-hosted* de candidaturas + **MCP server nativo** | **Opção de UI/CRM pronta** para fase posterior (em Docker, pós-validação do núcleo) |
| 12 | [`R238Company/meu-emprego-novo`](https://github.com/R238Company/meu-emprego-novo) | ★ 267 | Python / CrewAI | MIT | 2026-11-03 | Prompts e estrutura de base mestre de candidato em **PT-BR** | **Referência de prompts e modelagem PT-BR** |
| 13 | [`sunnypatell/ats-screener`](https://github.com/sunnypatell/ats-screener) | ★ 208 | Svelte / TypeScript | MIT | 2026-12-02 | Simulador de **6 ATS enterprise**: Workday, Taleo, iCIMS, Greenhouse, Lever e SuccessFactors | **Adotar na Camada 4** para auditoria pré-candidatura em ATS enterprise |
| 14 | [`kalil0321/ats-scrapers`](https://github.com/kalil0321/ats-scrapers) | ★ 224 | Python | MIT | 2026-12-04 | **72 CSVs em `ats-companies/`** cobrindo gupy, pandape, oracle, workday, greenhouse, lever, ashby, smartrecruiters, workable, successfactors, bamboohr, icims, adp, recruitee e teamtailor | **Fonte prioritária de seeds ATS** para a Camada 1 (filtrados BR) |
| 15 | [`Riley-Dorrington/job-board-aggregator`](https://github.com/Riley-Dorrington/job-board-aggregator) | ★ 190 | Python | MIT | 2026-12-06 | Listas `workday_companies.json`, `lever_companies.json`, `ashby_companies.json`, `bamboohr_companies.json` e `icims_companies.json` (hoje o `todas-as-vagas` só usa Greenhouse) | **Fonte prioritária de expansão multi-ATS** na Camada 1 (filtrados BR) |
| 16 *(Menção)* | [`strelov1/freehire`](https://github.com/strelov1/freehire) | ★ 3.902 | Go | MIT | 2026-12-07 | Referência aberta de descoberta e agregação de vagas em Go | **Menção técnica / referência complementar** |

---

## 2. Detalhamento dos Padrões-Chave Adotados por Camada

### Camada 1 — Ingestão, Seeds & Watchlist
- **`kalil0321/ats-scrapers`** (MIT, Python): fornece 72 CSVs em `ats-companies/` abrangendo 15 plataformas ATS (`gupy`, `pandape`, `oracle`, `workday`, `greenhouse`, `lever`, `ashby`, `smartrecruiters`, `workable`, `successfactors`, `bamboohr`, `icims`, `adp`, `recruitee`, `teamtailor`), expandindo drasticamente o alcance além do subconjunto atual do `todas-as-vagas`.
- **`Riley-Dorrington/job-board-aggregator`** (MIT, Python): complementa diretamente a lacuna de listas corporativas multi-ATS (`workday_companies.json`, `lever_companies.json`, `ashby_companies.json`, `bamboohr_companies.json`, `icims_companies.json`), dado que hoje o `todas-as-vagas` consome apenas Greenhouse dessa família.
- **`DevOps-Brasil/Vagas`** (MIT, Issues/Markdown): board brasileiro ativo ausente no `github_boards.py`.
- **`mhenrique94/jobscouter`** (MIT, Python/Next.js): traz integração com **Remotar**, filtragem declarativa e exemplo enxuto com Gemini.
- **`lerrua/remote-jobs-brazil`** (arquivado em 2026-03-10) e **`remoteintech/remote-jobs`** (ISC): usados exclusivamente para **mineração controlada de domínios e empresas** (especialmente mineração *one-shot* de empresas BR no primeiro).

### Camada 2 — Enriquecimento, Liveness & Anti-Ghost
- **`career-ops-hq/career-ops`** (MIT, JS/Node): oferece o desenho operacional para `check-liveness` (validação real de vaga ativa), `detect-reposts` (detecção de republicações recorrentes) e `skip-blockers`.
- **`hkedia08/ghostless`** *(bônus técnico)*: padrão específico de persistência em SQLite com rastreamento de `first_published` para identificar *ghost jobs*.

### Camada 3 — Motor de Triagem em 3 Estágios
- **`sliday/resume-job-matcher`**: arquitetura de referência para o funil de triagem:
  1. Pré-filtro determinístico (R$ 0, dirigido por configuração);
  2. **Hard-Constraint Gate** bloqueante que **cita o trecho (`span`)** da descrição que viola a restrição, seguindo a regra *"Silence is never treated as failure"* para requisitos não obrigatórios/não mencionados;
  3. Score ancorado (escala `0–4`, adaptado no Radar v3 para aderência conservadora `>= 70%` frente às 3 trilhas de CV).
- **`career-ops-hq/career-ops`**: referência de avaliação em lote com Gemini (`batch-evaluate-gemini`).
- **`leo-holanda/vagometro`** e **`R238Company/meu-emprego-novo`**: referências em português para critérios de triagem, estruturação de perfil mestre e prompts PT-BR (respeitando a licença GPL-3.0 do `vagometro`, usando-o apenas como referência conceitual).

### Camada 4 — Última Milha, Auditoria ATS & CRM Local
- **`career-ops-hq/career-ops` (`verify-cv-facts`)**: padrão de checagem factual obrigatória para garantir zero alucinação de currículo contra o perfil mestre.
- **`srbhr/Resume-Matcher`** (Apache-2.0, Python, `README.pt-BR`, 100+ LLMs): referência técnica para atuar ao lado do utilitário local `curriculo-ats-optimizer`.
- **`sunnypatell/ats-screener`** (MIT, Svelte/TS): simulador de 6 ATS enterprise (`Workday`, `Taleo`, `iCIMS`, `Greenhouse`, `Lever`, `SuccessFactors`).
- **`gupy-io/gupy-skills-candidato`** (Python/Skills): referência específica para auditoria de aderência e apresentação na Gupy.
- **`Gsync/jobsync`** (MIT, Next.js/Prisma/SQLite/Docker): CRM *self-hosted* com **MCP server nativo**, candidato opcional de interface gráfica caso se deseje painel visual sobre o banco de candidaturas após validar o motor CLI/SQLite.

---

## 3. Bônus Técnicos (5 Repositórios Especializados)

| # | Repositório | Estrelas | Stack | Licença | Capacidade Relevante | Uso Previsto |
|---|---|---:|---|---|---|---|
| B1 | [`colophon-group/jobseek`](https://github.com/colophon-group/jobseek) | ★ 238 | Python | MIT | Watchlist orientada a **MCP** | Referência para desenho de conectores cirúrgicos de watchlist |
| B2 | [`rishilahoti/ashby-job-scraper`](https://github.com/rishilahoti/ashby-job-scraper) | ★ 76 | JavaScript | Não informada no levantamento | Descoberta de boards via **Common Crawl CDX** | Referência opcional para ampliar descoberta de tenants ATS |
| B3 | [`danielhagever/job-board-apis`](https://github.com/danielhagever/job-board-apis) | ★ 4 | Python stdlib | Não informada no levantamento | Mapeamento enxuto de **18 endpoints de ATS** usando biblioteca padrão | Referência leve para clientes diretos de API (sem Selenium) |
| B4 | [`hkedia08/ghostless`](https://github.com/hkedia08/ghostless) | ★ 4 | Python / FastAPI / SQLite | Não informada no levantamento | Rastreamento de `first_published` anti-*ghost job* | Padrão de schema/lógica para Camada 2 e SQLite local |
| B5 | [`Ramcharan747/careerscout`](https://github.com/Ramcharan747/careerscout) | ★ 9 | Go | Não informada no levantamento | Detector automático de **17 plataformas ATS** | Referência para identificar o ATS real a partir de domínios BR minerados |

---

## 4. Repositórios Descartados (6) com Justificativa

| # | Repositório | Motivo do Descarte |
|---|---|---|
| D1 | [`speedyapply/JobSpy`](https://github.com/speedyapply/JobSpy) | Já instalado e disponível localmente no utilitário irmão `<SCRATCH_DIR>/jobspy-suite`. |
| D2 | [`PaulMcInnis/JobFunnel`](https://github.com/PaulMcInnis/JobFunnel) | Repositório arquivado / sem manutenção. |
| D3 | [`feder-cr/Jobs_Applier_AI_Agent`](https://github.com/feder-cr/Jobs_Applier_AI_Agent) | Focado em **auto-apply em massa**, proibido pela constituição do projeto pelo alto risco de banimento de conta e perda de controle factual. |
| D4 | [`ai-job-search-dev/ai-job-search`](https://github.com/ai-job-search-dev/ai-job-search) | Escopo sobreposto ao `career-ops-hq/career-ops`, que possui maturidade e conjunto de verificações superior. |
| D5 | [`vonrondow/busca-vagas-gupy-inhire`](https://github.com/vonrondow/busca-vagas-gupy-inhire) | Cobertura já implementada no ecossistema existente em `todas-as-vagas/busca_vagas`. |
| D6 | [`dinhani/empresas-tecnologia-informacao`](https://github.com/dinhani/empresas-tecnologia-informacao) | Repositório arquivado e arquivo regional `paraiba.md` vazio. |
