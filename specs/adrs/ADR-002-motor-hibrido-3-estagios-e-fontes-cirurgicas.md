# ADR-002 — Motor Híbrido de 3 Estágios, Hard-Constraint Gate com `span` e Fontes Cirúrgicas

- **Status:** Aceito (Decisões Q1=A e Q3=A fechadas pelo usuário em 2026-12-07)
- **Data:** 2026-12-07
- **Decisores:** Edson Paiva Jr. (Product Owner) · Arquiteto Brownfield (`Apex Spec`)
- **Referências Técnicas:** [`docs-dev/pesquisa-repositorios-github.md`](../../docs-dev/pesquisa-repositorios-github.md), [`docs-dev/inventario-suporte-todas-as-vagas.md`](../../docs-dev/inventario-suporte-todas-as-vagas.md)

---

## 1. Contexto (Evidências Reais da Auditoria de 06/12/2026)

A inspeção direta do código (`src/pipeline.py`, `src/pipeline_v2.py`, `src/scoring_v2.py`, `src/enrichment.py`) e da execução real `output/vagas_ranqueadas.json` (`2026-12-06T16:04:45-03:00`, 100 vagas) comprovou **8 falhas críticas**:

1. **Estalejamento temporal (59% > 7 dias; 46% > 14 dias):** `MAX_AGE_DAYS=60` no workflow permite vagas com mais de 1 mês no topo (a vaga #1 foi publicada em `2026-11-09`, 27 dias antes da execução).
2. **Falsos remotos e modalidades inelegíveis no topo:** a própria vaga #1 (score **98%**, NTConsult via Compleo) possui `work_model="remote"` e `city="Brasil"`, mas sua descrição afirma literalmente *"oportunidade híbrida em São Paulo"*.
3. **Vagas mortas (HTTP 404) no Top 18:** 3 vagas no Top 18 (#12, #13 e #18) retornaram `HTTPError: HTTP Error 404: Not Found` no enriquecimento e ainda assim permaneceram no topo do ranking; páginas com **soft-404** (HTTP 200 encerradas na Gupy/LinkedIn) também não são detectadas.
4. **Prior inflacionário de 75% para vagas sem descrição:** `scoring_v2.py` calcula `score = round(observed_fit * confidence + 75 * (1 - confidence))`. Com isso, **37 das 100 vagas** com `description == ""` receberam notas infladas (inclusive `>= 80%`) apenas pelo título.
5. **Vazamento de idioma obrigatório > básico, dev em produção, ERP/PcD:** 18/100 vagas exigem idioma acima de básico (ex.: vaga #18 traz `"(inglês avançado)"` no próprio título), vaga #2 é `"Desenvolvedor de Sustentação e Suporte N2"` e `decode_snapshot` descarta 17 campos do schema v4 (`pcd`, `exp`, `status`, `type`, `publication_type`, `smin`, `smax`, `cur`).
6. **Ruído de extração HTML e ausência de Greenhouse API:** `html-text` captura cabeçalhos, botões `"Candidatar-me agora"` e rodapés de privacidade; Greenhouse não consulta `?content=true`.
7. **Duplicatas cross-board sem persistência:** `norm(url) or title|company` em memória deixou 5 pares duplicados passar e não possui estado entre execuções (nem integra os 4.376 registros de `master_blacklist_urls.json` e 2.783 de `all_seen_urls.json`).
8. **`perfil.json` morto:** `pipeline_v2.py` lê `perfil.json` e passa para `score_job(job, profile)`, mas `scoring_v2.py` ignora o parâmetro `profile` completamente (tudo hardcoded).

---

## 2. Opções Avaliadas

| Opção | Descrição | Prós | Contras |
|---|---|---|---|
| **Opção A — 100% Determinístico (Regex/Lexical)** | Apenas regras determinísticas e pontuação ponderada sem LLM. | Custo R$ 0; latência mínima; 100% reproduzível. | Baixa precisão semântica para diferenciar requisitos sutis entre as 3 trilhas de CV, nuance de contexto em descrições longas e justificativas estruturadas de lacunas. |
| **Opção B — LLM-First em Todo o Snapshot** | Enviar todas as vagas filtradas (centenas/milhares) para LLM. | Boa leitura semântica. | Custo alto, latência excessiva, rate limit, risco de LLM "perdoar" restrição eliminatória e quebrar o CI sem API key. |
| **Opção C — Motor Híbrido de 3 Estágios com Degradação Segura (Escolhida)** | Estágio 1 determinístico (R$ 0) → Estágio 2 Hard-Constraint Gate bloqueante com `span` → Estágio 3 Gemini (`google-genai`) apenas nas 10–30 finalistas contra 3 trilhas de CV + `verify_cv_facts`, com fallback determinístico no CI. | Une custo ~R$ 0, bloqueio implacável e auditável antes do score, precisão semântica multi-CV nas finalistas e resiliência total no CI sem segredos. | Exige manutenção de contratos claros entre os 3 estágios e suíte de testes cobrindo ambos os modos (`hybrid` e `deterministic`). |

---

## 3. Decisão

Adotar o **Motor Híbrido de 3 Estágios** (inspirado em `sliday/resume-job-matcher`, `leo-holanda/vagometro` e `career-ops-hq/career-ops`) com política geográfica/temporal Q1=A e conectores cirúrgicos locais opcionais:

1. **Política Geográfica e Temporal (Q1=A):**
   - **Seção Primária (`remoto_br`):** estritamente **100% Remoto Brasil**, janela padrão **`<= 7` dias corridos**.
   - **Seção Secundária (`grande_joao_pessoa`):** vagas presenciais ou híbridas explicitamente em `João Pessoa`, `Cabedelo`, `Bayeux` ou `Santa Rita` (PB), apresentadas em seção separada sem contaminar o feed remoto.
   - **Fallback Temporal:** parâmetro/flag opcional `--max-age-days 14` (ou env `MAX_AGE_DAYS=14`) quando o usuário quiser ampliar a janela.
2. **Estágio 1 — Pré-Filtro Determinístico (R$ 0, Dirigido por Config):**
   - Consome snapshot v4 completo (`pcd`, `exp`, `status`, `type`, `publication_type`, `smin`, `smax`, `cur`) + opcionalmente conectores cirúrgicos locais (Gupy MCP, JobSpy Suporte/Sustentação/Pagamentos, Watchlist Fintech/ATS direto, `DevOps-Brasil/Vagas`, Remotar).
   - Aplica deduplicação multi-chave (SQLite WAL+FTS5 local com bootstrap de blacklist/seen) e elimina o prior inflacionário de 75%.
   - Enriquecimento seletivo nas pré-candidatas com HTML limpo, extrator Greenhouse `?content=true`, descarte imediato de HTTP `404`/`410` e detecção de **soft-404** (Gupy/LinkedIn).
3. **Estágio 2 — Hard-Constraint Gate Bloqueante Pré-Score (Determinístico, Citando `span`):**
   - Bloqueia **antes** do score final qualquer violação explícita obrigatória, registrando `{rule_id, reason, span}`:
     1. Modalidade inelegível / falso remoto (salvo elegibilidade na seção `grande_joao_pessoa`);
     2. Idioma obrigatório acima de básico (diferenciando seção obrigatória vs desejável/diferencial);
     3. Desenvolvimento de software em produção obrigatório;
     4. DBA puro;
     5. ERP fiscal/contábil/SAP/TOTVS/Salesforce core;
     6. Estágio, jovem aprendiz, banco de talentos ou vaga exclusiva PcD;
     7. Vaga encerrada, expirada (`exp < hoje`), HTTP 404/410 ou soft-404.
   - **Regra *"Silence is never treated as failure"*:** ausência de menção a requisito **opcional** nunca dispara bloqueio.
4. **Estágio 3 — Avaliação Semântica Multi-CV (`google-genai`) + `verify_cv_facts` + Degradação Segura:**
   - Executa apenas sobre as **10–30 finalistas** aprovadas no Estágio 2, usando o SDK oficial **`google-genai`** (`client.interactions.create`, `store=False`, structured JSON output; modelo configurável via `GEMINI_MODEL`, padrão `gemini-3.5-flash-lite` ou `gemini-4-hydrogen`).
   - Compara cada finalista contra as **3 trilhas de CV (A/B/C)** do perfil ativo, retorna `track_winner` (`"A"` | `"B"` | `"C"`), score conservador `>= 70%`, justificativa de aderência (`evidence_spans`) e lacunas reais (`gaps`).
   - **Checagem anti-alucinação (`verify_cv_facts`):** valida que nenhuma justificativa de aderência afirma competências listadas em `nao_evidenciado_nao_afirmar` (apontar ausência em `gaps` é permitido e esperado).
   - **Degradação Segura:** quando `GEMINI_API_KEY` não estiver presente (ex.: CI público), ou `--no-llm` estiver ativo, ou ocorrer erro transitório de API, degrada automaticamente para `score_method="radar_v3_deterministic"` sem falhar o workflow.

---

## 4. Consequências e Riscos Mitigados

- **Precisão vs Ruído:** elimina imediatamente vagas 404, falsos remotos como NTConsult #1, vagas > 7 dias, prior 75% sobre `desc=""` e exigências ocultas de idioma/dev/DBA/ERP/PcD.
- **Custo Controlado:** 99%+ do volume (73k vagas → 10–30 finalistas) é filtrado a custo R$ 0 antes de qualquer chamada Gemini.
- **Auditabilidade:** cada descarte do gate salva o trecho literal (`span`) que o justificou; cada recomendação explicita evidências comprovadas, lacunas, trilha vencedora e URL completa por extenso.
- **Risco residual monitorado:** expressões novas de falso remoto ou soft-404 em ATS específicos podem exigir adição de padrões — mitigado pelo log auditável em `gate_audit_log` no SQLite local e suíte TDD extensível em `tests/test_hard_gate.py`.
