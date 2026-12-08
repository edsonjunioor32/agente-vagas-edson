# Proposal — Radar v3 Web Command Center & VPS Deploy

## Contexto e Motivação
O motor **Radar v3** (`src/pipeline_v2.py`, `src/hard_gate.py`, `src/scoring_v3.py`, `src/semantic_evaluator.py`, `src/dedup_store.py`, `src/crm_cli.py`, `src/connectors/*`) já opera via CLI com funil híbrido de 3 estágios, CRM local em SQLite WAL+FTS5 e conectores cirúrgicos em paralelo.

Para operacionalizar todo o ciclo em uma única interface (ranking de vagas, execução sob demanda do pipeline com logs ao vivo, gestão de candidaturas no CRM/FTS5, auditoria do Hard-Constraint Gate/repostagens e visualização segura do perfil/watchlist), cria-se o **Radar v3 Web Command Center** (`web/` + `src/web_server.py`), publicado em VPS Linux ARM64 via `systemd` + Python 3.12 `venv` + proxy reverso Nginx com HTTPS e autenticação obrigatória, preservando integralmente o site público `docs/` (GitHub Pages) sem exposição de dados privados.

## Escopo (ADDED / MODIFIED)
- **ADDED:** Servidor HTTP em Python stdlib (`src/web_server.py`) com autenticação obrigatória (`scrypt` + cookie `HttpOnly` assinado HMAC-SHA256), CSRF (`X-CSRF-Token`), rate-limit anti-brute-force (`429`), CSP estrito (`script-src 'self'`), API REST para overview/vagas/CRM/FTS5/auditoria/perfil sanitizado e executor assíncrono isolado do `pipeline_v2.py`.
- **ADDED:** Front-end Dark Command Center responsivo com toggle Claro/Escuro em `web/index.html`, `web/styles.css` e `web/app.js` (5 abas completas, zero `<script>` inline, zero `innerHTML` inseguro).
- **ADDED:** Templates portáveis de deploy em `deploy/` (`radar-v3-web.service`, `radar-v3-daily.service`, `radar-v3-daily.timer` para 08:00 BRT / 11:00 UTC, `nginx-radar-v3.conf.template`).
- **ADDED:** Suíte TDD de integração e segurança em `tests/test_web_server.py`.
- **UNCHANGED:** Pasta pública `docs/` (GitHub Pages) permanece intacta; `todas-as-vagas` permanece estritamente read-only; dados privados permanecem gitignored em `config/local/` e `data/`.

## Critérios de Aceite
1. Todos os testes do repositório (`tests/test_web_server.py`, `tests/test_repo_privacy.py` e suíte completa) passam com `exit code 0`.
2. Revisão independente em 2 eixos (Segurança/Standards vs Fidedignidade de Contrato/Deploy) sem pendências críticas ou altas.
3. QA visual real no navegador confirmando renderização Dark/Light, navegação entre as 5 abas, persistência no CRM e zero erros de console.
4. Deploy funcional na VPS via `systemd` + `Python 3.12 venv` em `127.0.0.1:8096` + timer diário `08:00 BRT` + proxy reverso Nginx HTTPS com autenticação ativa.
