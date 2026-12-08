# Inventário Factual de Suporte — Ecossistema `todas-as-vagas` e Utilitários Locais

Documento factual consolidado em **07/12/2026** descrevendo todos os ativos locais e públicos disponíveis em modo **estritamente read-only** para sustentar a evolução **Radar v3** em `agente-vagas-edson`, as **8 lacunas exatas** do `todas-as-vagas` para o caso pessoal do candidato e os **gotchas técnicos** já comprovados em campo.

> **Nota de privacidade:** caminhos absolutos locais foram sanitizados com `<LOCAL_WORKSPACE>` e `<SCRATCH_DIR>` para versionamento seguro em repositório público.

---

## 1. Repositório Principal `todas-as-vagas` (Fonte Canônica Read-Only)

- **Caminho local canônico:** `<LOCAL_WORKSPACE>/todas-as-vagas-make-webhook-secret-20261115`
- **Branch e commit observados:** `fix/linkedin-webhook-secret-20261115` @ `47d781b`
- **Cobertura ativa:** **306–317 fontes ativas** (snapshot observado em 07/12/2026 com `schema_version: 4`, `count: 73.749` vagas e 31 arrays em `jobs`), com coleta executada **4x/dia**.
- **Regra de isolamento:** acesso **estritamente read-only**. O `agente-vagas-edson` nunca altera branches, workflows, scripts ou checkpoints deste repositório durante este ciclo (decisão Q4=A).
- **Artefatos de dados disponíveis:**
  - Snapshot público principal: `https://raw.githubusercontent.com/edsonjunioor32/todas-as-vagas/public-data/data/vagas.json` (`public-data/data/vagas.json`, **schema v4**).
  - Arquivo de aderência/fit: `fit.json`.
  - Base histórica compactada: `history-data/data/jobs.db.gz`.
  - Base na VPS com descrições indexadas: `descriptions.sqlite3` (**FTS5**).

---

## 2. Alerta de Clone Divergente em `<SCRATCH_DIR>`

- **Caminho:** `<SCRATCH_DIR>/todas-as-vagas`
- **Situação factual:** clone divergente **UI-only**, com código de backend desatualizado (de **12/11**).
- **Diretriz:** **NÃO** utilizar como referência de coletores, schemas ou pipelines de backend; consultar sempre o snapshot público ou o repositório principal em `<LOCAL_WORKSPACE>/todas-as-vagas-make-webhook-secret-20261115`.

---

## 3. Utilitários Irmãos em `<SCRATCH_DIR>` (Read-Only / Integração Sob Demanda)

| Utilitário | Caminho Local | Papel no Ecossistema |
|---|---|---|
| **`jobspy-suite`** | `<SCRATCH_DIR>/jobspy-suite` | Consultas sob demanda via JobSpy/MCP, cobrindo buscas de **Suporte/Sustentação no LinkedIn**. |
| **`gupy-candidate-suite`** | `<SCRATCH_DIR>/gupy-candidate-suite` | Consultas cirúrgicas e apoio ao ecossistema de candidatura da **Gupy** (incluindo via MCP Gupy). |
| **`curriculo-ats-optimizer`** | `<SCRATCH_DIR>/curriculo-ats-optimizer` | Geração e otimização factual de currículos para ATS na etapa de última milha. |

---

## 4. Bases de Histórico e Deduplicação Existentes (Execução Local)

| Base | Caminho / Localização | Volume / Formato Factual | Uso no `agente-vagas-edson` (local gitignored) |
|---|---|---|---|
| **Blacklist Master** | `<SCRATCH_DIR>/master_blacklist_urls.json` | **4.376 URLs** (`list[str]`, *lowercase*) | Importação inicial obrigatória para a tabela `seen_urls` no SQLite local (`data/radar.sqlite3`). |
| **Histórico de URLs Vistas** | `<SCRATCH_DIR>/all_seen_urls.json` | **2.783 URLs** (`list[str]`, preservando *casing* original) | Importação inicial para controle de ineditismo e extração de IDs *case-sensitive* no SQLite local. |
| **Histórico Legado (Desktop)** | Diretório Desktop local | Registros históricos legados | Referência histórica opcional somente leitura. |

> **ALERTA DE ISOLAMENTO (`<SCRATCH_DIR>`):** o arquivo `<SCRATCH_DIR>/historico_interacoes.json` é um **log do Instagram** — **NÃO** é histórico de vagas e jamais deve ser lido, importado ou referenciado.

---

## 5. As 8 Lacunas Exatas do `todas-as-vagas` para o Caso Pessoal

1. **Cobertura insuficiente de Suporte/Sustentação no LinkedIn (`collect_linkedin.py`):** `DEFAULT_PRIORITY_TERMS` não inclui termos de Suporte/Sustentação, deixando de fora vagas aderentes no LinkedIn.
2. **Expansão pendente de ATS corporativos e boards adicionais:** hoje o `todas-as-vagas` consome apenas Greenhouse na família de listas corporativas (sem seeds de Workday, Lever, Ashby, BambooHR, iCIMS, Oracle, Pandapé, SmartRecruiters, Workable, SuccessFactors, ADP, Recruitee e Teamtailor), não inclui `DevOps-Brasil/Vagas` no `github_boards.py` e não cobre **Remotar**.
3. **Ausência de enriquecimento sob demanda limpo de descrição integral:** vários boards retornam apenas metadados parciais ou SPAs vazias (ex.: InHire/Sólides SPA vazio, Greenhouse sem `?content=true`, LinkedIn com JSON-LD vazio), exigindo coleta integral seletiva sem ruído de cabeçalho/rodapé apenas para pré-candidatas.
4. **Ausência de verificação real de *liveness* (anti-HTTP-404 e anti-soft-404):** o status HTTP `200` não garante vaga aberta devido ao *soft-404* da Gupy e a vagas encerradas no LinkedIn, e erros HTTP `404` não estavam descartando a vaga no `agente-vagas-edson` v2.
5. **Ausência de detecção de repostagens e *ghost jobs* (`first_published` / `first_seen`):** não há rastreamento histórico por vaga voltado a sinalizar republicações crônicas.
6. **Ausência de deduplicação multi-chave *cross-board* com preservação de nível:** necessidade de unificar URL normalizada (*lowercase* sem query/barra final), decodificação Base64 *case-sensitive* da Gupy, ID numérico do LinkedIn, UUID da InHire e par `(empresa_norm, titulo_norm_com_nivel)` sem colidir N1/N2/N3.
7. **Ausência de Hard-Constraint Gate bloqueante e score conservador multi-CV (3 trilhas):** o agregador público não aplica bloqueio prévio citando trecho (`span`) contra falsos remotos, idiomas obrigatórios acima de básico, stacks incompatíveis (`nao_evidenciado_nao_afirmar`) ou banco de talentos/PcD exclusivo, nem compara contra as **3 trilhas de CV** (`>= 70%`).
8. **Ausência de CRM local pessoal e auditoria ATS de última milha:** necessidade de consolidar os 4.376 registros da blacklist e 2.783 URLs vistas em SQLite local com rastreamento de candidaturas, checagem factual (`verify_cv_facts`) e auditoria ATS (`ats-screener` + `gupy-skills-candidato`).

---

## 6. Matriz de Reaproveitamento Read-Only

| Camada | Artefato / Origem | Acesso | Papel no Radar v3 |
|---|---|---|---|
| **Camada 1 — Dados** | `public-data/data/vagas.json` (schema v4, 31 campos) | Read-Only (HTTP) | Ingestão base das 300+ fontes coletadas 4x/dia, decodificando inclusive `pcd`, `exp`, `status`, `type`, `publication_type`, `smin`, `smax`, `cur`. |
| **Camada 1 — Dados** | `fit.json` | Read-Only | Sinal auxiliar opcional quando presente no upstream. |
| **Camada 1 — Dados** | `history-data/data/jobs.db.gz` | Read-Only | Referência histórica para rastrear `first_published` e repostagens. |
| **Camada 1 — Dados** | VPS `descriptions.sqlite3` (FTS5) | Read-Only | Consulta opcional de descrições já capturadas para evitar requisições repetidas. |
| **Camada 1 — Dados** | `master_blacklist_urls.json` (4.376) e `all_seen_urls.json` (2.783) | Read-Only (carga inicial) | Carga inicial (bootstrap) do SQLite local de deduplicação e triagem (`data/radar.sqlite3`). |
| **Camada 2 — Módulos** | `jobspy-suite` (MCP / CLI) | Integração Read-Only | Buscas cirúrgicas sob demanda de Suporte/Sustentação no LinkedIn (execução local). |
| **Camada 2 — Módulos** | `gupy-candidate-suite` (MCP / CLI) | Integração Read-Only | Consultas cirúrgicas e apoio de candidatura na Gupy (execução local). |
| **Camada 2 — Módulos** | `curriculo-ats-optimizer` | Integração Read-Only | Otimização factual de currículo na última milha (sempre validada contra `perfil_mestre_edson.json`). |
| **Camada 2 — Módulos** | Padrões de coletores do repo principal `todas-as-vagas` | Referência Read-Only | Reuso de lições aprendidas e contornos de ATS sem reescrever nem alterar o upstream. |

---

## 7. Gotchas Técnicos Documentados

| Plataforma / Fonte | Gotcha Comprovado | Contorno Obrigatório no Radar v3 |
|---|---|---|
| **Gupy** | ID em Base64 é ***case-sensitive***; aplicar `.lower()` antes de decodificar corrompe o ID. | Extrair e decodificar o ID Base64 **antes** da normalização para *lowercase* da URL. |
| **Gupy** | **Soft-404** (HTTP `200` mesmo quando a vaga está encerrada/removida) e **bug Gaia**. | Inspecionar corpo HTML/API contra indicadores de encerramento/ausência de vaga antes de aprovar. |
| **LinkedIn** | **JSON-LD vazio** em parte das páginas; `DEFAULT_PRIORITY_TERMS` do `collect_linkedin.py` não contempla Suporte/Sustentação. | Usar consultas sob demanda via MCP JobSpy para Suporte/Sustentação e validar encerramento no corpo da página/API. |
| **Jobbol** | Bloqueio **Cloudflare HTTP 403**. | Não depender de scraping direto sem tratamento adequado; priorizar fontes com API/snapshot limpo. |
| **InHire / Sólides** | Páginas **SPA vazias** no HTML inicial (sem conteúdo de descrição renderizado). | Consultar endpoints de API diretos (e usar UUID da InHire na deduplicação) em vez de apenas fazer GET no HTML estático. |
| **Greenhouse** | Localização genérica **`"Brasil"`** frequentemente mascara vagas híbridas ou presenciais (*falso remoto*); listagem padrão pode omitir descrição completa. | Consultar endpoint JSON com **`?content=true`** e submeter a descrição integral ao **Hard-Constraint Gate** para detectar falso remoto. |
| **Compleo / NTConsult** | Metadado `work_model="remote"` e `city="Brasil"`, porém descrição diz `"oportunidade híbrida em São Paulo"`; HTML vem cercado de menus e rodapé de privacidade. | Limpar ruído HTML (nav/header/footer/boilerplate) e executar o **Hard-Constraint Gate** sobre a descrição integral citando `span`. |
| **BairesDev / Jobgether** | Recorrência de listagens agregadas/genéricas com armadilhas de idioma obrigatório ou modalidade divergente. | Submeter obrigatoriamente à inspeção da descrição integral e ao **Hard-Constraint Gate** citando `span` (bloqueio estrito para inglês acima de básico ou modalidade inelegível). |
