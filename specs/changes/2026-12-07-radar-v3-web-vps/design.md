# Design — Radar v3 Web Command Center & VPS Deploy

## Arquitetura Geral
- **Processo Web (`src/web_server.py`):** `http.server.ThreadingHTTPServer` (stdlib puro, zero dependências externas de framework), ouvindo exclusivamente em `127.0.0.1:8096` atrás do Nginx.
- **Persistência (`data/radar.sqlite3`):** conexões por requisição em modo WAL+FTS5 via `RadarStore`; saídas de execuções disparadas pela interface gravadas exclusivamente em `data/web_runs/<run_id>/` com promoção atômica de `data/web_runs/latest/vagas_ranqueadas.json` (nunca alterando `docs/` nem `output/`).
- **Segurança em Profundidade:**
  - Credenciais em `data/auth.json` (`0600`, gitignored) com `hashlib.scrypt` + salt aleatório de 16 bytes + `session_secret` de 32 bytes.
  - Sessões stateless assinadas com HMAC-SHA256 em cookie `radar_session` (`HttpOnly`, `SameSite=Lax`, `Secure` sob HTTPS) + `X-CSRF-Token` em toda mutação.
  - Rate-limit de login por IP (`5` falhas / 15 min -> `HTTP 429`), limite de payload JSON (`64 KB` -> `413`), CSP `script-src 'self'`, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`.
  - Sanitização por whitelist em `/api/profile` (remove qualquer e-mail, telefone, CPF ou caminho local de filesystem).
  - Isolamento de subprocesso em `/api/runs/start`: `shell=False`, allowlist estrita de conectores e modelo Gemini, lock anti-execução concorrente (`409`) e cancelamento seguro.
- **Front-end (`web/`):** HTML5 semântico + CSS custom properties (`data-theme="dark" | "light"`) + ES6 vanilla sem build step, usando exclusivamente construção segura de DOM (`createElement` + `textContent` + `safeHttpUrl`).
- **Operação na VPS (`/opt/radar-v3`):**
  - `radar-v3-web.service`: serviço `systemd` persistente com `EnvironmentFile=-/opt/radar-v3/.env` (`0600`), `NoNewPrivileges=true` e `PrivateTmp=true`.
  - `radar-v3-daily.timer` + `radar-v3-daily.service`: execução automática diária às `11:00 UTC` (`08:00 BRT`), atualizando `data/radar.sqlite3` e `data/web_runs/latest/vagas_ranqueadas.json`.
  - Nginx HTTPS (Certbot): proxy reverso para `<RADAR_DOMAIN>` -> `http://127.0.0.1:8096` preservando `X-Real-IP` e `X-Forwarded-Proto`.
