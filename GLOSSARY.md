# GLOSSARY.md — Glossário Ubíquo (`agente-vagas-edson` / Radar v3)

Definições oficiais de domínio utilizadas em toda a documentação, especificações OpenSpec, regras do motor de triagem e código do repositório `agente-vagas-edson`.

---

### Vaga Inédita
Vaga que **não consta** no banco SQLite local (`data/radar.sqlite3`), **não aparece** nos registros importados de `master_blacklist_urls.json` (4.376 URLs) nem de `all_seen_urls.json` (2.783 URLs) e **não colide** com nenhuma outra vaga já registrada em qualquer uma das chaves do deduplicador multi-chave.

### Blacklist Master
Lista consolidada de URLs previamente avaliadas, descartadas, encerradas ou já processadas, originada inicialmente em `<SCRATCH_DIR>/master_blacklist_urls.json` (4.376 URLs) e persistida no SQLite local (`data/radar.sqlite3`, gitignored) para impedir retrabalho e reexibição de vagas já decididas.

### Duplicata Cross-Board
Mesma oportunidade publicada em múltiplos portais ou ATS (por exemplo, simultaneamente no LinkedIn, na Gupy e no Greenhouse). É identificada pelo deduplicador multi-chave combinando URL normalizada, IDs nativos (Base64 da Gupy respeitando *case-sensitivity*, ID numérico do LinkedIn, UUID da InHire) e o par normalizado `(empresa_norm, titulo_norm_com_nivel)`, preservando explicitamente o nível (N1, N2, N3, Júnior, Pleno, Sênior, Especialista) para evitar falsos positivos entre vagas distintas da mesma empresa.

### Hard-Constraint Gate
Estágio 2 (bloqueante) do motor de triagem executado **antes** de qualquer pontuação numérica final. Verifica violações explícitas de restrições eliminatórias (modalidade híbrida/presencial fora da política, falso remoto, idioma obrigatório acima de básico, escopo de desenvolvimento em produção, DBA puro, ERP fiscal/contábil/SAP/TOTVS/Salesforce core, banco de talentos/estágio/aprendiz/PcD exclusivo ou vaga encerrada/404/soft-404) e **exige citação literal do trecho (`span`)** da vaga que fundamenta o bloqueio. Nunca pode ser compensado por score alto.

### Soft-404
Página ou resposta de API que retorna status HTTP `200 OK`, mas cujo corpo HTML ou JSON indica que a vaga foi encerrada, removida, expirada ou deixou de receber candidaturas (padrão frequente em páginas da Gupy e em vagas encerradas do LinkedIn). Exige inspeção real do corpo da resposta para confirmação de *liveness*.

### Falso Remoto
Vaga anunciada com etiqueta ou metadado de trabalho remoto (ou localização genérica como `"Brasil"` no Greenhouse ou Compleo), mas cuja descrição integral exige comparecimento presencial, modelo híbrido periódico ou residência obrigatória fora da política elegível do candidato (ex.: vaga classificada como `"remote"` exigindo `"oportunidade híbrida em São Paulo"`).

### Ghost Job / Repostagem
Vaga mantida aberta indefinidamente ou republicada repetidamente ao longo do tempo sem contratação efetiva. É monitorada por meio do rastreamento das datas `first_seen` e `first_published` e do histórico de reaparições no SQLite local (`data/radar.sqlite3`).

### Aderência Conservadora (`>= 70%`)
Critério de pontuação ancorado em evidências documentais do perfil do candidato, com piso mínimo de **70%** para recomendação. Elimina o prior inflacionário de 75% para vagas sem descrição, rejeita inflação por correspondência superficial de título e aplica a regra *"Silence is never treated as failure"* exclusivamente a requisitos opcionais ou não mencionados.

### Seção Primária vs Seção Secundária
Particionamento explícito da saída do Radar v3 conforme a política geográfica fechada (Q1=A):
- **Seção Primária (`remoto_br`):** vagas estritamente **100% Remoto Brasil** publicadas dentro da janela padrão de **7 dias corridos** (ou 14 dias via parâmetro/flag opcional).
- **Seção Secundária (`grande_joao_pessoa`):** vagas presenciais ou híbridas explicitamente localizadas na **Grande João Pessoa/PB** (`João Pessoa`, `Cabedelo`, `Bayeux`, `Santa Rita`), apresentadas separadamente sem misturar com o feed 100% remoto.

### Trilhas de CV (A/B/C)
Os três recortes oficiais de currículo consolidados no schema de perfil (`config/perfil.example.json` / `config/local/perfil_mestre_edson.json`), contra os quais toda vaga finalista aprovada no gate é comparada para seleção do CV vencedor (`track_winner`):
- **Trilha A (`trilha_a_operacoes_cartoes`):** *Suporte Técnico e Sustentação | Operações de Cartões | Integrações* (3 páginas — foco amplo operacional, cartões/pagamentos, integrações, liderança e projetos IA).
- **Trilha B (`trilha_b_especialista_n2_n3`):** *Especialista em Sustentação de Sistemas & Operações Críticas N2/N3 | Fintechs, APIs & SQL* (2 páginas — foco Sênior/Especialista, RCA, SQL analítico avançado, microsserviços, liderança/mentoria).
- **Trilha C (`trilha_c_suporte_n2_incidentes`):** *Analista de Suporte N2 | Sustentação de Aplicações | Gestão de Incidentes* (2 páginas — foco direto N2/Application Support/ITSM/SLA/backlog/testes/homologação).

### Não Evidenciado Documentalmente (`nao_evidenciado_nao_afirmar`)
Lista fechada de ferramentas, linguagens, stacks, domínios de negócio ou níveis de idioma que **não possuem evidência nos currículos oficiais** do candidato. Qualquer afirmação de domínio desses itens em justificativas ou recomendações é tratada como alucinação e bloqueada pelo verificador `verify_cv_facts`.

### Camada Read-Only (`todas-as-vagas`)
Conjunto de artefatos e dados do ecossistema `todas-as-vagas` consumidos pelo `agente-vagas-edson` estritamente em modo **somente leitura** — incluindo o snapshot `public-data/data/vagas.json` (schema v4, 31 campos em `jobs`, 300+ fontes, 4x/dia), `fit.json`, `history-data/data/jobs.db.gz`, `descriptions.sqlite3` (FTS5) e o clone local `<LOCAL_WORKSPACE>/todas-as-vagas` — sem nunca alterar branches, workflows ou checkpoints do projeto original.
