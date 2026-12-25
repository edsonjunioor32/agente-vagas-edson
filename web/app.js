(() => {
  'use strict';

  const THEME_STORAGE_KEY = 'radar_v3_theme';
  const POLL_INTERVAL_MS = 1500;
  const TIMER_TICK_MS = 1000;
  const JOBS_SEARCH_DEBOUNCE_MS = 250;
  const MAX_POLL_ERRORS = 3;

  const CRM_STATUSES = ['nova', 'salva', 'aplicada', 'entrevista', 'descartada'];
  const CRM_STATUS_LABELS = {
    nova: 'Nova',
    salva: 'Salva',
    aplicada: 'Aplicada',
    entrevista: 'Entrevista',
    descartada: 'Descartada',
  };

  const GATE_RULES_ORDER = [
    'hc_dev_producao',
    'hc_erp_fiscal_contabil',
    'hc_tipo_vaga_inelegivel',
    'hc_idioma_obrigatorio',
    'hc_modalidade_inelegivel',
    'hc_dba_puro',
    'hc_vaga_inativa',
  ];

  const GATE_RULE_LABELS = {
    hc_dev_producao: 'Dev em Produção',
    hc_erp_fiscal_contabil: 'ERP / Fiscal / Contábil',
    hc_tipo_vaga_inelegivel: 'Tipo Inelegível (Estágio / Banco / PcD)',
    hc_idioma_obrigatorio: 'Idioma Obrigatório (> Básico)',
    hc_modalidade_inelegivel: 'Modalidade Inelegível / Falso Remoto',
    hc_dba_puro: 'DBA Puro',
    hc_vaga_inativa: 'Vaga Inativa / Expirada',
    hc_score_conservador_minimo: 'Score Conservador Mínimo',
  };

  const COMPETENCY_GROUP_LABELS = {
    suporte_sustentacao: 'Suporte & Sustentação',
    cartoes_pagamentos: 'Cartões & Pagamentos',
    dados_integracoes: 'Dados, SQL & Integrações',
    observabilidade_incidentes: 'Observabilidade & Incidentes',
    itsm_processos: 'ITSM & Processos',
    lideranca_operacoes: 'Liderança & Operações',
    infra_suporte_local: 'Infraestrutura & Redes',
    automacao_ia: 'Automação & IA (Projetos Próprios)',
  };

  const SOURCE_LABELS = {
    gupy: 'Gupy',
    gupy_mcp: 'Gupy MCP',
    inhire: 'InHire',
    greenhouse: 'Greenhouse',
    workday: 'Workday',
    oracle: 'Oracle Cloud',
    jobspy: 'Indeed BR',
    indeed: 'Indeed BR',
    remotar: 'Remotar',
    devops_brasil: 'DevOps Brasil',
    ats_watchlist: 'ATS Watchlist',
    todas_as_vagas: 'todas-as-vagas',
    nerdin: 'Nerdin',
    empregare: 'Empregare',
    geekhunter: 'GeekHunter',
    lever: 'Lever',
    ashby: 'Ashby',
    solides: 'Sólides',
    solids: 'Sólides',
  };

  const dateTimeFmt = new Intl.DateTimeFormat('pt-BR', {
    dateStyle: 'short',
    timeStyle: 'short',
    timeZone: 'America/Fortaleza',
  });

  const dateFmt = new Intl.DateTimeFormat('pt-BR', {
    dateStyle: 'medium',
    timeZone: 'America/Fortaleza',
  });

  const state = {
    theme: 'dark',
    csrfToken: '',
    auth: {
      authenticated: false,
      auth_enabled: true,
      username: '',
      gemini_configured: false,
    },
    activeTab: 'jobs',
    overview: null,
    latestUpdatedAt: null,
    jobs: [],
    jobsByKey: new Map(),
    jobsTotal: 0,
    overviewTotalJobs: null,
    jobsRequestSeq: 0,
    jobsAbortController: null,
    jobsSearchDebounce: null,
    crmApplications: [],
    crmByKey: new Map(),
    crmFilterStatus: '',
    ftsQuery: '',
    ftsResults: [],
    gateData: {
      by_rule: {},
      last_run_by_rule: {},
      rejections: [],
      sourceLabel: 'SQLite',
    },
    gateFilterRule: '',
    repostsData: [],
    repostsIncludeRecurring: false,
    profileData: null,
    runs: [],
    selectedRunId: null,
    activeRunId: null,
    activeRunStartedMs: null,
    pollTimer: null,
    pollErrorCount: 0,
    clockTimer: null,
    isRefreshing: false,
  };

  const els = {
    loginView: document.getElementById('loginView'),
    loginForm: document.getElementById('loginForm'),
    loginUsername: document.getElementById('loginUsername'),
    loginPassword: document.getElementById('loginPassword'),
    loginError: document.getElementById('loginError'),
    loginSubmitBtn: document.getElementById('loginSubmitBtn'),
    loginThemeToggleBtn: document.getElementById('loginThemeToggleBtn'),

    appShell: document.getElementById('appShell'),
    liveStatusPill: document.getElementById('liveStatusPill'),
    liveStatusText: document.getElementById('liveStatusText'),
    geminiStatusPill: document.getElementById('geminiStatusPill'),
    geminiStatusText: document.getElementById('geminiStatusText'),
    headerUserBadge: document.getElementById('headerUserBadge'),
    themeToggleBtn: document.getElementById('themeToggleBtn'),
    themeToggleIcon: document.getElementById('themeToggleIcon'),
    themeToggleLabel: document.getElementById('themeToggleLabel'),
    quickNewRunBtn: document.getElementById('quickNewRunBtn'),
    logoutBtn: document.getElementById('logoutBtn'),

    kpiSeenUrls: document.getElementById('kpiSeenUrls'),
    kpiJobHistory: document.getElementById('kpiJobHistory'),
    kpiApproved70: document.getElementById('kpiApproved70'),
    kpiTactical60: document.getElementById('kpiTactical60'),
    kpiBandSub: document.getElementById('kpiBandSub'),
    kpiApplications: document.getElementById('kpiApplications'),
    kpiCrmSub: document.getElementById('kpiCrmSub'),
    kpiCrmCard: document.getElementById('kpiCrmCard'),
    kpiAuditCard: document.getElementById('kpiAuditCard'),
    kpiGateBlocks: document.getElementById('kpiGateBlocks'),
    kpiReposts: document.getElementById('kpiReposts'),
    overviewUpdatedAt: document.getElementById('overviewUpdatedAt'),
    refreshAllBtn: document.getElementById('refreshAllBtn'),

    tabButtons: Array.from(document.querySelectorAll('[role="tab"]')),
    tabPanels: Array.from(document.querySelectorAll('[role="tabpanel"]')),
    tabCountJobs: document.getElementById('tabCountJobs'),
    tabRunDot: document.getElementById('tabRunDot'),
    tabCountCrm: document.getElementById('tabCountCrm'),
    tabCountAudit: document.getElementById('tabCountAudit'),

    // Tab 1: Jobs
    jobsQuery: document.getElementById('jobsQuery'),
    jobsSection: document.getElementById('jobsSection'),
    jobsBand: document.getElementById('jobsBand'),
    jobsTrack: document.getElementById('jobsTrack'),
    jobsCrmStatus: document.getElementById('jobsCrmStatus'),
    jobsSort: document.getElementById('jobsSort'),
    jobsClearFilters: document.getElementById('jobsClearFilters'),
    jobsResultSummary: document.getElementById('jobsResultSummary'),
    jobsList: document.getElementById('jobsList'),
    jobsEmpty: document.getElementById('jobsEmpty'),
    jobsEmptyTitle: document.getElementById('jobsEmptyTitle'),
    jobsEmptyDesc: document.getElementById('jobsEmptyDesc'),

    // Tab 2: Runs
    runConfigForm: document.getElementById('runConfigForm'),
    runWindowDays: document.getElementById('runWindowDays'),
    runMinScore: document.getElementById('runMinScore'),
    runEnableSemantic: document.getElementById('runEnableSemantic'),
    runGeminiHint: document.getElementById('runGeminiHint'),
    runWorkers: document.getElementById('runWorkers'),
    runSemanticLimit: document.getElementById('runSemanticLimit'),
    runPersistDb: document.getElementById('runPersistDb'),
    startRunBtn: document.getElementById('startRunBtn'),
    cancelRunBtn: document.getElementById('cancelRunBtn'),
    scheduleDescription: document.getElementById('scheduleDescription'),
    scheduleMeta: document.getElementById('scheduleMeta'),
    consoleRunId: document.getElementById('consoleRunId'),
    consoleTimer: document.getElementById('consoleTimer'),
    consoleStatusBadge: document.getElementById('consoleStatusBadge'),
    consoleAutoScroll: document.getElementById('consoleAutoScroll'),
    consoleSummary: document.getElementById('consoleSummary'),
    consoleOutput: document.getElementById('consoleOutput'),
    runsHistoryList: document.getElementById('runsHistoryList'),
    runsHistoryEmpty: document.getElementById('runsHistoryEmpty'),
    refreshRunsBtn: document.getElementById('refreshRunsBtn'),

    // Tab 3: CRM
    crmCounters: document.getElementById('crmCounters'),
    crmCountAll: document.getElementById('crmCountAll'),
    crmCountSalva: document.getElementById('crmCountSalva'),
    crmCountAplicada: document.getElementById('crmCountAplicada'),
    crmCountEntrevista: document.getElementById('crmCountEntrevista'),
    crmCountDescartada: document.getElementById('crmCountDescartada'),
    crmCountNova: document.getElementById('crmCountNova'),
    crmFtsForm: document.getElementById('crmFtsForm'),
    crmFtsInput: document.getElementById('crmFtsInput'),
    crmFtsSubmit: document.getElementById('crmFtsSubmit'),
    crmFtsClear: document.getElementById('crmFtsClear'),
    crmFtsSection: document.getElementById('crmFtsSection'),
    crmFtsSummary: document.getElementById('crmFtsSummary'),
    crmFtsResults: document.getElementById('crmFtsResults'),
    crmListSubtitle: document.getElementById('crmListSubtitle'),
    crmList: document.getElementById('crmList'),
    crmEmpty: document.getElementById('crmEmpty'),
    refreshCrmBtn: document.getElementById('refreshCrmBtn'),

    // Tab 4: Audit
    gateChartSourceBadge: document.getElementById('gateChartSourceBadge'),
    gateFilterReset: document.getElementById('gateFilterReset'),
    gateChart: document.getElementById('gateChart'),
    gateTableSubtitle: document.getElementById('gateTableSubtitle'),
    gateRejectionsBody: document.getElementById('gateRejectionsBody'),
    gateRejectionsEmpty: document.getElementById('gateRejectionsEmpty'),
    refreshAuditBtn: document.getElementById('refreshAuditBtn'),
    repostsSubtitle: document.getElementById('repostsSubtitle'),
    repostsIncludeRecurring: document.getElementById('repostsIncludeRecurring'),
    repostsBody: document.getElementById('repostsBody'),
    repostsEmpty: document.getElementById('repostsEmpty'),
    repostsEmptyText: document.getElementById('repostsEmptyText'),

    // Tab 5: Profile
    profileHeaderMeta: document.getElementById('profileHeaderMeta'),
    profileTracks: document.getElementById('profileTracks'),
    profileTargetRoles: document.getElementById('profileTargetRoles'),
    profileShieldSubtitle: document.getElementById('profileShieldSubtitle'),
    profileShieldCount: document.getElementById('profileShieldCount'),
    profileNonEvidenced: document.getElementById('profileNonEvidenced'),
    profileConstraintsCount: document.getElementById('profileConstraintsCount'),
    profileHardConstraints: document.getElementById('profileHardConstraints'),
    profileCompetencies: document.getElementById('profileCompetencies'),
    profileConnectors: document.getElementById('profileConnectors'),
    profileWatchlist: document.getElementById('profileWatchlist'),

    // Modal & Toasts
    crmModal: document.getElementById('crmModal'),
    crmModalCloseBtn: document.getElementById('crmModalCloseBtn'),
    crmModalCancelBtn: document.getElementById('crmModalCancelBtn'),
    crmModalForm: document.getElementById('crmModalForm'),
    crmModalJobKey: document.getElementById('crmModalJobKey'),
    crmModalJobTitle: document.getElementById('crmModalJobTitle'),
    crmModalJobCompany: document.getElementById('crmModalJobCompany'),
    crmModalJobScore: document.getElementById('crmModalJobScore'),
    crmModalJobUrl: document.getElementById('crmModalJobUrl'),
    crmModalStatus: document.getElementById('crmModalStatus'),
    crmModalTrack: document.getElementById('crmModalTrack'),
    crmModalNote: document.getElementById('crmModalNote'),
    crmModalSaveBtn: document.getElementById('crmModalSaveBtn'),
    toastContainer: document.getElementById('toastContainer'),
  };

  let modalJobContext = null;

  // ---------------------------------------------------------------------------
  // Utilities (Pure DOM, Strict Anti-XSS, Zero Raw HTML Injection)
  // ---------------------------------------------------------------------------

  function cleanText(value) {
    return String(value ?? '').trim();
  }

  function normalizeSearch(value) {
    return String(value ?? '')
      .normalize('NFD')
      .replace(/[\u0300-\u036f]/g, '')
      .toLowerCase()
      .trim();
  }

  function safeHttpUrl(rawUrl) {
    const value = cleanText(rawUrl);
    if (!value) return null;
    try {
      const parsed = new URL(value);
      if (parsed.protocol === 'https:' || parsed.protocol === 'http:') {
        return parsed.href;
      }
    } catch {
      return null;
    }
    return null;
  }

  function clampInt(value, min, max, fallback) {
    const parsed = Number.parseInt(String(value ?? ''), 10);
    if (Number.isNaN(parsed)) return fallback;
    return Math.min(max, Math.max(min, parsed));
  }

  function formatNumber(value) {
    const num = Number(value);
    if (!Number.isFinite(num)) return '0';
    return num.toLocaleString('pt-BR');
  }

  function formatSource(value) {
    const key = normalizeSearch(value);
    if (!key) return 'Fonte não informada';
    return SOURCE_LABELS[key] || cleanText(value);
  }

  function isValidDate(value) {
    return Boolean(value) && !Number.isNaN(Date.parse(String(value)));
  }

  function pickMostRecentTimestamp(...candidates) {
    let bestValue = null;
    let bestMs = -Infinity;
    for (const candidate of candidates) {
      if (!isValidDate(candidate)) continue;
      const ms = Date.parse(String(candidate));
      if (ms > bestMs) {
        bestMs = ms;
        bestValue = candidate;
      }
    }
    return bestValue;
  }

  function formatDateTime(value) {
    if (!isValidDate(value)) return '—';
    return dateTimeFmt.format(new Date(value));
  }

  function formatRelativeDate(value) {
    if (!isValidDate(value)) return 'Data não informada';
    const date = new Date(value);
    const diffMs = Date.now() - date.getTime();
    const diffDays = Math.floor(diffMs / 86400000);
    if (diffDays <= 0) return `Hoje · ${dateTimeFmt.format(date)}`;
    if (diffDays === 1) return `Ontem · ${dateTimeFmt.format(date)}`;
    if (diffDays < 7) return `Há ${diffDays} dias`;
    return dateFmt.format(date);
  }

  function formatElapsedMmSs(totalSeconds) {
    const secs = Math.max(0, Math.floor(Number(totalSeconds) || 0));
    const mm = String(Math.floor(secs / 60)).padStart(2, '0');
    const ss = String(secs % 60).padStart(2, '0');
    return `${mm}:${ss}`;
  }

  function formatDurationHuman(totalSeconds) {
    const num = Number(totalSeconds);
    if (!Number.isFinite(num) || num < 0) return '—';
    if (num < 60) return `${num.toFixed(num < 10 ? 1 : 0)}s`;
    const mins = Math.floor(num / 60);
    const rem = Math.round(num % 60);
    return `${mins}m ${String(rem).padStart(2, '0')}s`;
  }

  function el(tag, props = {}, children = []) {
    const node = document.createElement(tag);
    for (const [key, val] of Object.entries(props)) {
      if (val === undefined || val === null) continue;
      if (key === 'className') {
        node.className = String(val);
      } else if (key === 'textContent') {
        node.textContent = String(val);
      } else if (key === 'dataset' && typeof val === 'object') {
        for (const [dk, dv] of Object.entries(val)) {
          if (dv !== undefined && dv !== null) node.dataset[dk] = String(dv);
        }
      } else if (key === 'href') {
        const safe = safeHttpUrl(val);
        if (safe) node.setAttribute('href', safe);
      } else if (key === 'hidden' || key === 'disabled' || key === 'checked' || key === 'open' || key === 'selected') {
        node[key] = Boolean(val);
      } else if (key === 'value' || key === 'max' || key === 'type' || key === 'title' || key === 'target' || key === 'rel' || key === 'role' || key === 'id') {
        node.setAttribute(key, String(val));
      } else if (key.startsWith('aria-')) {
        node.setAttribute(key, String(val));
      }
    }
    const list = Array.isArray(children) ? children : [children];
    for (const child of list) {
      if (child === undefined || child === null || child === false) continue;
      if (child instanceof Node) {
        node.append(child);
      } else {
        node.append(document.createTextNode(String(child)));
      }
    }
    return node;
  }

  function showToast(message, variant = 'info', durationMs = 3800) {
    const toast = el('div', { className: `toast toast-${variant}`, role: 'status' }, [
      el('span', { textContent: message }),
      (() => {
        const closeBtn = el('button', {
          type: 'button',
          className: 'btn btn-ghost btn-xs',
          textContent: '✕',
          'aria-label': 'Fechar aviso',
        });
        closeBtn.addEventListener('click', () => toast.remove());
        return closeBtn;
      })(),
    ]);
    els.toastContainer.append(toast);
    window.setTimeout(() => {
      if (toast.isConnected) toast.remove();
    }, durationMs);
  }

  async function copyToClipboard(text) {
    const clean = cleanText(text);
    if (!clean) {
      showToast('URL indisponível para cópia.', 'warn');
      return;
    }
    try {
      if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        await navigator.clipboard.writeText(clean);
      } else {
        const helper = el('textarea', { className: 'sr-only', 'aria-hidden': 'true' });
        helper.value = clean;
        document.body.append(helper);
        helper.select();
        document.execCommand('copy');
        helper.remove();
      }
      showToast('URL copiada para a área de transferência.', 'success', 2400);
    } catch {
      showToast('Não foi possível copiar automaticamente. Selecione a URL manualmente.', 'warn');
    }
  }

  function splitStringList(value) {
    if (Array.isArray(value)) {
      return value.map(cleanText).filter(Boolean);
    }
    if (typeof value === 'string' && value.trim()) {
      return value
        .split(/\s*[;\n|]\s*/)
        .map(cleanText)
        .filter(Boolean);
    }
    return [];
  }

  function parseSectionCode(job) {
    const raw = normalizeSearch(job.section);
    if (raw === 'grande_joao_pessoa' || raw.includes('joao pessoa') || raw.includes('grande jp')) {
      return 'grande_joao_pessoa';
    }
    const live = normalizeSearch(job.liveness_status);
    if (live === 'cached' || job.modality_verified === false || raw === 'unknown' || raw === 'desconhecida') {
      return 'unknown';
    }
    if (raw === 'remoto_br' || raw.includes('remoto')) {
      return 'remoto_br';
    }
    const model = normalizeSearch(job.work_model);
    if (
      model.includes('remot') &&
      !model.includes('hibrid') &&
      !model.includes('presenc') &&
      !model.includes('onsite')
    ) {
      return 'remoto_br';
    }
    return 'unknown';
  }

  function formatSectionBadge(sectionCode) {
    if (sectionCode === 'grande_joao_pessoa') return 'Grande JP';
    if (sectionCode === 'remoto_br') return 'Remoto BR';
    return 'Desconhecida';
  }

  function formatLiveness(status) {
    const key = normalizeSearch(status);
    if (key === 'alive' || key === 'active' || key === 'ativa') {
      return { text: 'Ativa', cls: 'badge-emerald' };
    }
    if (key.includes('dead') || key.includes('404') || key.includes('410') || key.includes('closed') || key.includes('expired')) {
      return { text: 'Inativa', cls: 'badge-coral' };
    }
    return { text: 'Desconhecida', cls: 'badge-neutral' };
  }

  function crmBadgeClass(status) {
    switch (normalizeSearch(status)) {
      case 'salva': return 'badge-sky';
      case 'aplicada': return 'badge-indigo';
      case 'entrevista': return 'badge-emerald';
      case 'descartada': return 'badge-coral';
      default: return 'badge-neutral';
    }
  }

  function runStatusBadgeClass(status) {
    switch (normalizeSearch(status)) {
      case 'running':
      case 'queued':
      case 'starting':
        return 'badge-indigo';
      case 'completed':
      case 'success':
      case 'succeeded':
        return 'badge-emerald';
      case 'cancelled':
      case 'canceled':
        return 'badge-amber';
      case 'failed':
      case 'error':
        return 'badge-coral';
      default:
        return 'badge-neutral';
    }
  }

  function isRunActiveStatus(status) {
    const key = normalizeSearch(status);
    return key === 'running' || key === 'queued' || key === 'starting';
  }

  // ---------------------------------------------------------------------------
  // Theme Handling (Dark Command Center Default + Light Toggle)
  // ---------------------------------------------------------------------------

  function readSavedTheme() {
    try {
      const saved = window.localStorage.getItem(THEME_STORAGE_KEY);
      if (saved === 'light' || saved === 'dark') return saved;
    } catch {
      // ignore storage errors
    }
    return 'dark';
  }

  function applyTheme(theme, persist = true) {
    const resolved = theme === 'light' ? 'light' : 'dark';
    state.theme = resolved;
    document.documentElement.setAttribute('data-theme', resolved);

    if (els.themeToggleIcon) {
      els.themeToggleIcon.textContent = resolved === 'dark' ? '☀' : '☾';
    }
    if (els.themeToggleLabel) {
      els.themeToggleLabel.textContent = resolved === 'dark' ? 'Claro' : 'Escuro';
    }
    if (els.loginThemeToggleBtn) {
      els.loginThemeToggleBtn.textContent = resolved === 'dark' ? 'Tema Claro' : 'Tema Escuro';
    }

    if (persist) {
      try {
        window.localStorage.setItem(THEME_STORAGE_KEY, resolved);
      } catch {
        // ignore storage errors
      }
    }
  }

  function toggleTheme() {
    applyTheme(state.theme === 'dark' ? 'light' : 'dark', true);
  }

  // ---------------------------------------------------------------------------
  // API Layer with CSRF + Session Handling
  // ---------------------------------------------------------------------------

  async function apiFetch(path, options = {}) {
    const method = (options.method || 'GET').toUpperCase();
    const headers = {
      Accept: 'application/json',
    };

    if (options.body !== undefined) {
      headers['Content-Type'] = 'application/json';
    }

    if (method !== 'GET' && method !== 'HEAD' && state.csrfToken) {
      headers['X-CSRF-Token'] = state.csrfToken;
    }

    const response = await fetch(path, {
      method,
      headers,
      body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
      credentials: 'same-origin',
      cache: 'no-store',
      signal: options.signal,
    });

    const contentType = response.headers.get('content-type') || '';
    let data = null;
    if (contentType.includes('application/json')) {
      try {
        data = await response.json();
      } catch {
        data = null;
      }
    } else {
      const rawText = await response.text();
      if (rawText) {
        try {
          data = JSON.parse(rawText);
        } catch {
          data = { message: rawText };
        }
      }
    }

    if (!response.ok) {
      const message =
        (data && (data.error || data.detail || data.message)) ||
        `Erro HTTP ${response.status}`;
      const error = new Error(message);
      error.status = response.status;
      error.data = data;
      const retryHeader = response.headers.get('Retry-After');
      if (retryHeader) {
        error.retryAfter = retryHeader;
      }

      if (response.status === 401 && !options.skipAuthRedirect) {
        handleSessionExpired();
      }
      throw error;
    }

    return data;
  }

  function resetDashboardState() {
    stopRunPolling();
    if (state.jobsSearchDebounce) {
      window.clearTimeout(state.jobsSearchDebounce);
      state.jobsSearchDebounce = null;
    }
    if (state.jobsAbortController) {
      state.jobsAbortController.abort();
      state.jobsAbortController = null;
    }
    state.jobsRequestSeq += 1;

    state.overview = null;
    state.latestUpdatedAt = null;
    state.jobs = [];
    state.jobsByKey.clear();
    state.jobsTotal = 0;
    state.overviewTotalJobs = null;
    state.crmApplications = [];
    state.crmByKey.clear();
    state.crmFilterStatus = '';
    state.ftsQuery = '';
    state.ftsResults = [];
    state.gateData = {
      by_rule: {},
      last_run_by_rule: {},
      rejections: [],
      sourceLabel: 'SQLite',
    };
    state.gateFilterRule = '';
    state.repostsData = [];
    state.repostsIncludeRecurring = false;
    state.profileData = null;
    state.runs = [];
    state.selectedRunId = null;

    closeCrmModal();
    setRunControlsRunning(false);
    updateLiveRunPill(null);

    els.headerUserBadge.textContent = '';
    els.headerUserBadge.hidden = true;
    els.kpiSeenUrls.textContent = '0';
    els.kpiJobHistory.textContent = '0';
    els.kpiApproved70.textContent = '0';
    els.kpiTactical60.textContent = '0';
    els.kpiApplications.textContent = '0';
    els.kpiCrmSub.textContent = 'acompanhadas no SQLite';
    els.kpiGateBlocks.textContent = '0';
    els.kpiReposts.textContent = '0';
    els.overviewUpdatedAt.textContent = '—';
    els.tabCountJobs.textContent = '0';
    els.tabCountCrm.textContent = '0';
    els.tabCountAudit.textContent = '0';

    els.jobsList.replaceChildren();
    els.jobsEmpty.hidden = true;
    els.jobsResultSummary.textContent = 'Carregando vagas...';

    els.consoleRunId.textContent = 'Nenhuma execução selecionada';
    els.consoleTimer.textContent = '00:00';
    els.consoleStatusBadge.className = 'badge badge-neutral';
    els.consoleStatusBadge.textContent = 'idle';
    els.consoleSummary.replaceChildren();
    els.consoleSummary.hidden = true;
    els.consoleOutput.textContent = 'Pronto para iniciar uma execução do Radar v3 ou inspecionar uma execução recente abaixo.';
    els.runsHistoryList.replaceChildren();
    els.runsHistoryEmpty.hidden = true;

    els.crmList.replaceChildren();
    els.crmEmpty.hidden = true;
    els.crmCountAll.textContent = '0';
    els.crmCountSalva.textContent = '0';
    els.crmCountAplicada.textContent = '0';
    els.crmCountEntrevista.textContent = '0';
    els.crmCountDescartada.textContent = '0';
    els.crmCountNova.textContent = '0';
    for (const pill of els.crmCounters.querySelectorAll('.funnel-pill')) {
      pill.classList.toggle('is-active', (pill.dataset.crmFilter || '') === '');
    }
    clearFtsResults();

    els.gateChart.replaceChildren();
    els.gateChartSourceBadge.textContent = 'SQLite';
    els.gateFilterReset.hidden = true;
    els.gateRejectionsBody.replaceChildren();
    els.gateRejectionsEmpty.hidden = true;
    els.repostsIncludeRecurring.checked = false;
    els.repostsSubtitle.textContent = 'Exibindo repostagens confirmadas (alinhado ao KPI Reposts do topo).';
    els.repostsBody.replaceChildren();
    els.repostsEmpty.hidden = true;

    els.profileHeaderMeta.textContent = 'Fonte única da verdade para elegibilidade, scoring conservador e anti-alucinação.';
    els.profileTracks.replaceChildren();
    els.profileTargetRoles.replaceChildren();
    els.profileShieldCount.textContent = '0 itens';
    els.profileNonEvidenced.replaceChildren();
    els.profileConstraintsCount.textContent = '0 regras';
    els.profileHardConstraints.replaceChildren();
    els.profileCompetencies.replaceChildren();
    els.profileConnectors.replaceChildren();
    els.profileWatchlist.replaceChildren();
  }

  function handleSessionExpired() {
    state.auth.authenticated = false;
    state.csrfToken = '';
    resetDashboardState();
    showLoginScreen();
    showToast('Sessão expirada. Faça login novamente.', 'warn');
  }

  // ---------------------------------------------------------------------------
  // Auth & Header Status Indicators
  // ---------------------------------------------------------------------------

  function updateGeminiIndicator(configured) {
    const active = Boolean(configured);
    state.auth.gemini_configured = active;
    els.geminiStatusPill.className = `status-pill ${active ? 'status-ok' : 'status-warn'}`;
    els.geminiStatusText.textContent = active
      ? 'Gemini Stage 3 · Ativo'
      : 'Gemini Stage 3 · Sem API Key';
    if (els.runGeminiHint) {
      els.runGeminiHint.textContent = active
        ? 'Avaliação semântica dos finalistas com verificador de fatos do CV.'
        : 'GEMINI_API_KEY não configurada no servidor — execução seguirá com fallback determinístico.';
    }
  }

  function updateLiveRunPill(activeRun) {
    if (activeRun && isRunActiveStatus(activeRun.status)) {
      const elapsed = computeLiveElapsedSeconds(activeRun);
      els.liveStatusPill.className = 'status-pill status-running';
      els.liveStatusText.textContent = `Busca em andamento · ${formatElapsedMmSs(elapsed)}`;
      els.tabRunDot.hidden = false;
    } else {
      els.liveStatusPill.className = 'status-pill status-idle';
      els.liveStatusText.textContent = 'Pronto';
      els.tabRunDot.hidden = true;
    }
  }

  function showLoginScreen() {
    els.appShell.hidden = true;
    els.loginView.hidden = false;
    els.loginError.hidden = true;
    els.loginError.textContent = '';
    window.setTimeout(() => {
      if (els.loginUsername) els.loginUsername.focus();
    }, 40);
  }

  function showAppShell() {
    els.loginView.hidden = true;
    els.appShell.hidden = false;

    const authEnabled = Boolean(state.auth.auth_enabled);
    els.logoutBtn.hidden = !authEnabled;
    if (authEnabled && cleanText(state.auth.username)) {
      els.headerUserBadge.textContent = `@${cleanText(state.auth.username)}`;
      els.headerUserBadge.hidden = false;
    } else {
      els.headerUserBadge.hidden = true;
    }
  }

  async function initAuth() {
    try {
      const me = await apiFetch('/api/auth/me', { skipAuthRedirect: true });
      state.csrfToken = cleanText(me && me.csrf_token);
      state.auth = {
        authenticated: Boolean(me && me.authenticated),
        auth_enabled: me && typeof me.auth_enabled === 'boolean' ? me.auth_enabled : true,
        username: cleanText(me && me.username),
        gemini_configured: Boolean(me && me.gemini_configured),
      };
      updateGeminiIndicator(state.auth.gemini_configured);

      if (!state.auth.authenticated) {
        showLoginScreen();
        return;
      }

      showAppShell();
      await loadAllDashboardData();
    } catch (error) {
      showLoginScreen();
      els.loginError.textContent = `Falha ao conectar com a API do Radar v3: ${error.message}`;
      els.loginError.hidden = false;
    }
  }

  async function handleLoginSubmit(event) {
    event.preventDefault();
    const username = cleanText(els.loginUsername.value);
    const password = String(els.loginPassword.value || '');

    els.loginError.hidden = true;
    els.loginError.textContent = '';

    if (!username || !password) {
      els.loginError.textContent = 'Informe usuário e senha para continuar.';
      els.loginError.hidden = false;
      return;
    }

    els.loginSubmitBtn.disabled = true;
    els.loginSubmitBtn.textContent = 'Autenticando...';

    try {
      const result = await apiFetch('/api/auth/login', {
        method: 'POST',
        body: { username, password },
        skipAuthRedirect: true,
      });

      if (result && result.csrf_token) {
        state.csrfToken = cleanText(result.csrf_token);
      }
      els.loginPassword.value = '';

      // Re-fetch /api/auth/me to refresh CSRF token and flags
      const me = await apiFetch('/api/auth/me', { skipAuthRedirect: true });
      state.csrfToken = cleanText((me && me.csrf_token) || state.csrfToken);
      state.auth = {
        authenticated: Boolean(me ? me.authenticated : true),
        auth_enabled: me && typeof me.auth_enabled === 'boolean' ? me.auth_enabled : true,
        username: cleanText((me && me.username) || username),
        gemini_configured: Boolean(me && me.gemini_configured),
      };
      updateGeminiIndicator(state.auth.gemini_configured);
      showAppShell();
      showToast('Autenticação realizada com sucesso.', 'success');
      await loadAllDashboardData();
    } catch (error) {
      if (error.status === 429) {
        const retryAfter = error.retryAfter || (error.data && error.data.retry_after);
        els.loginError.textContent = retryAfter
          ? `Muitas tentativas de login. Aguarde ${retryAfter}s e tente novamente.`
          : 'Muitas tentativas de login (limite de taxa). Aguarde alguns instantes.';
      } else if (error.status === 401) {
        els.loginError.textContent = 'Usuário ou senha inválidos.';
      } else if (error.status === 503) {
        els.loginError.textContent =
          'Autenticação não configurada no servidor (crie auth.json com --set-credentials).';
      } else {
        els.loginError.textContent = `Não foi possível autenticar: ${error.message}`;
      }
      els.loginError.hidden = false;
      els.loginPassword.focus();
    } finally {
      els.loginSubmitBtn.disabled = false;
      els.loginSubmitBtn.textContent = 'Entrar no Command Center';
    }
  }

  async function handleLogout() {
    els.logoutBtn.disabled = true;
    try {
      await apiFetch('/api/auth/logout', { method: 'POST', body: {}, skipAuthRedirect: true });
    } catch {
      // proceed to local cleanup even if cookie was already gone
    } finally {
      els.logoutBtn.disabled = false;
      state.auth.authenticated = false;
      state.csrfToken = '';
      resetDashboardState();
      showLoginScreen();
      showToast('Sessão encerrada.', 'info');
    }
  }

  // ---------------------------------------------------------------------------
  // Tab Navigation (WAI-ARIA Tabs Pattern)
  // ---------------------------------------------------------------------------

  function switchTab(tabName, focusTab = false) {
    const valid = ['jobs', 'runs', 'crm', 'audit', 'profile'];
    const target = valid.includes(tabName) ? tabName : 'jobs';
    state.activeTab = target;

    for (const btn of els.tabButtons) {
      const isSelected = btn.dataset.tab === target;
      btn.setAttribute('aria-selected', isSelected ? 'true' : 'false');
      btn.setAttribute('tabindex', isSelected ? '0' : '-1');
      if (isSelected && focusTab) btn.focus();
    }

    for (const panel of els.tabPanels) {
      panel.hidden = panel.id !== `panel-${target}`;
    }

    if (target === 'profile' && !state.profileData) {
      loadProfile();
    }
  }

  function handleTabKeydown(event) {
    const idx = els.tabButtons.indexOf(event.currentTarget);
    if (idx === -1) return;
    let nextIdx = null;
    if (event.key === 'ArrowRight') nextIdx = (idx + 1) % els.tabButtons.length;
    else if (event.key === 'ArrowLeft') nextIdx = (idx - 1 + els.tabButtons.length) % els.tabButtons.length;
    else if (event.key === 'Home') nextIdx = 0;
    else if (event.key === 'End') nextIdx = els.tabButtons.length - 1;

    if (nextIdx !== null) {
      event.preventDefault();
      switchTab(els.tabButtons[nextIdx].dataset.tab, true);
    }
  }

  // ---------------------------------------------------------------------------
  // Data Loading Orchestration
  // ---------------------------------------------------------------------------

  async function loadAllDashboardData(manual = false) {
    if (state.isRefreshing) return;
    state.isRefreshing = true;
    els.refreshAllBtn.disabled = true;

    try {
      await Promise.allSettled([
        loadOverview(),
        loadCrmApplications(),
        loadJobs(),
        loadRunsHistory(),
        loadAuditData(),
        loadProfile(),
      ]);
      // Ensure jobs reflect freshly loaded CRM map and CRM cards can fallback to job track_winner
      mergeCrmIntoJobs();
      renderJobsList();
      renderCrmList();
      if (manual) {
        showToast('Painel atualizado com sucesso.', 'success', 2200);
      }
    } finally {
      state.isRefreshing = false;
      els.refreshAllBtn.disabled = false;
    }
  }

  // ---------------------------------------------------------------------------
  // Overview & Global KPIs
  // ---------------------------------------------------------------------------

  async function loadOverview() {
    try {
      const data = await apiFetch('/api/overview');
      state.overview = data || {};
      renderOverview(state.overview);
    } catch (error) {
      if (error.status !== 401) {
        showToast(`Erro ao carregar indicadores: ${error.message}`, 'error');
      }
    }
  }

  function renderOverview(data) {
    const stats = data.stats || data.db_stats || {};
    const counts = data.counts || data.job_counts || {};

    const seenUrls = stats.seen_urls ?? stats.seen_keys ?? 0;
    const jobHistory = stats.job_history ?? 0;
    const approved70 = counts.approved_70 ?? counts.approved ?? 0;
    const tactical60 = counts.tactical_60_69 ?? counts.tactical ?? 0;
    const applications = stats.applications ?? 0;
    const gateBlocks = stats.gate_audit_log ?? 0;
    const reposts = stats.reposts ?? 0;

    state.overviewTotalJobs = Number.isFinite(Number(counts.total_jobs))
      ? Number(counts.total_jobs)
      : null;

    els.kpiSeenUrls.textContent = formatNumber(seenUrls);
    els.kpiJobHistory.textContent = formatNumber(jobHistory);
    els.kpiApproved70.textContent = formatNumber(approved70);
    els.kpiTactical60.textContent = formatNumber(tactical60);
    els.kpiApplications.textContent = formatNumber(applications);
    els.kpiGateBlocks.textContent = formatNumber(gateBlocks);
    els.kpiReposts.textContent = formatNumber(reposts);

    els.tabCountCrm.textContent = formatNumber(applications);
    els.tabCountAudit.textContent = formatNumber(gateBlocks);

    if (typeof data.gemini_configured === 'boolean') {
      updateGeminiIndicator(data.gemini_configured);
    }

    const latestRun = data.latest_run || data.last_run || null;
    const updated = pickMostRecentTimestamp(
      data.generated_at,
      data.updated_at,
      latestRun && latestRun.finished_at,
      latestRun && latestRun.summary && latestRun.summary.generated_at,
      latestRun && latestRun.started_at
    );
    if (updated) {
      state.latestUpdatedAt = updated;
      els.overviewUpdatedAt.textContent = formatDateTime(updated);
    } else if (!state.latestUpdatedAt) {
      els.overviewUpdatedAt.textContent = 'Sem registro';
    }

    if (data.schedule && typeof data.schedule === 'object') {
      const schedDesc = cleanText(data.schedule.description);
      if (schedDesc) {
        els.scheduleDescription.textContent = schedDesc;
      }
      const metaChips = [];
      const schedTime = cleanText(data.schedule.daily_brt || data.schedule.time_brt || data.schedule.cron);
      if (schedTime) {
        metaChips.push(`Horário diário: ${schedTime} BRT`);
      }
      if (data.schedule.timezone) {
        metaChips.push(`Fuso: ${cleanText(data.schedule.timezone)}`);
      }
      metaChips.push('Deduplicação: SQLite WAL');
      metaChips.push('Baseline: todas-as-vagas (somente leitura)');
      els.scheduleMeta.replaceChildren(...metaChips.map(text => el('span', { className: 'chip', textContent: text })));
    }

    const activeRun = data.active_run || null;
    if (activeRun && isRunActiveStatus(activeRun.status)) {
      const runId = cleanText(activeRun.run_id || activeRun.id);
      if (runId && state.activeRunId !== runId) {
        attachToActiveRun(activeRun);
      }
    } else if (!state.activeRunId) {
      updateLiveRunPill(null);
    }
  }

  // ---------------------------------------------------------------------------
  // TAB 1: Jobs & Ranking
  // ---------------------------------------------------------------------------

  function normalizeJob(raw) {
    const url = cleanText(raw.url || raw.raw_url || raw.url_norm);
    const jobKey = cleanText(raw.job_key || raw.dedup_key || raw.url_norm || url);
    const rawTrack = cleanText(raw.track_winner || raw.recommended_track || raw.track).toUpperCase();
    const trackWinner = ['A', 'B', 'C'].includes(rawTrack) ? rawTrack : '';
    const crmObj = (raw.crm && typeof raw.crm === 'object')
      ? raw.crm
      : ((raw.application && typeof raw.application === 'object') ? raw.application : {});

    const crmStatusRaw = normalizeSearch(raw.crm_status || raw.application_status || raw.status || crmObj.status || 'nova');
    const crmStatus = CRM_STATUSES.includes(crmStatusRaw) ? crmStatusRaw : 'nova';
    const crmTrackRaw = cleanText(raw.crm_track_used || raw.track_used || crmObj.track_used).toUpperCase();
    const crmTrack = ['A', 'B', 'C'].includes(crmTrackRaw) ? crmTrackRaw : '';
    const crmNote = cleanText(raw.crm_note || raw.note || crmObj.note);

    const evidence = splitStringList(raw.matched_evidence || raw.evidence_spans || raw.evidence);
    const gaps = splitStringList(raw.gaps || raw.missing_skills);
    const reasons = splitStringList(raw.reasons);

    return {
      job_key: jobKey,
      title: cleanText(raw.title) || 'Vaga sem título',
      company: cleanText(raw.company) || 'Empresa não informada',
      source: cleanText(raw.source),
      url,
      section: parseSectionCode(raw),
      work_model: cleanText(raw.work_model),
      city: cleanText(raw.city),
      score: Number.isFinite(Number(raw.score ?? raw.last_score)) ? Math.round(Number(raw.score ?? raw.last_score)) : 0,
      coverage: raw.coverage !== undefined && raw.coverage !== null ? Math.round(Number(raw.coverage)) : null,
      observed_fit: raw.observed_fit !== undefined && raw.observed_fit !== null ? Math.round(Number(raw.observed_fit)) : null,
      score_method: cleanText(raw.score_method),
      track_winner: trackWinner,
      track_scores: raw.track_scores && typeof raw.track_scores === 'object' ? raw.track_scores : null,
      rationale_ptbr: cleanText(raw.rationale_ptbr),
      liveness_status: cleanText(raw.liveness_status) || 'unknown',
      cv_facts_verified: raw.cv_facts_verified !== false,
      is_repost: Boolean(raw.is_repost),
      published_at_br: cleanText(raw.published_at_br || raw.published_at || raw.last_published_at || raw.published_date || raw.last_seen_at),
      description: cleanText(raw.description),
      matched_evidence: evidence,
      gaps,
      reasons,
      enrichment_status: cleanText(raw.enrichment_status),
      crm_status: crmStatus,
      crm_track_used: crmTrack,
      crm_note: crmNote,
    };
  }

  function mergeCrmIntoJobs() {
    for (const job of state.jobs) {
      const crm = state.crmByKey.get(job.job_key);
      if (crm) {
        job.crm_status = CRM_STATUSES.includes(crm.status) ? crm.status : 'nova';
        job.crm_track_used = cleanText(crm.track_used).toUpperCase();
        job.crm_note = cleanText(crm.note);
      }
    }
  }

  function getJobsFilterState() {
    return {
      q: cleanText(els.jobsQuery.value),
      section: cleanText(els.jobsSection.value),
      band: cleanText(els.jobsBand.value),
      track: cleanText(els.jobsTrack.value),
      status: cleanText(els.jobsCrmStatus.value),
      sort: cleanText(els.jobsSort.value) || 'score',
    };
  }

  function hasActiveJobFilters(filters) {
    return Boolean(
      filters.q ||
      filters.section ||
      filters.band ||
      filters.track ||
      filters.status
    );
  }

  function buildJobsApiUrl(filters) {
    const params = new URLSearchParams();
    if (filters.q) params.set('q', filters.q);
    if (filters.section) params.set('section', filters.section);
    if (filters.band) params.set('band', filters.band);
    if (filters.track) params.set('track', filters.track);
    if (filters.status) params.set('status', filters.status);
    if (filters.sort) params.set('sort', filters.sort);
    params.set('limit', '500');
    return `/api/jobs?${params.toString()}`;
  }

  async function loadJobs() {
    if (state.jobsAbortController) {
      state.jobsAbortController.abort();
      state.jobsAbortController = null;
    }
    const controller = typeof AbortController === 'function' ? new AbortController() : null;
    state.jobsAbortController = controller;
    const reqSeq = ++state.jobsRequestSeq;
    const filters = getJobsFilterState();

    try {
      const data = await apiFetch(buildJobsApiUrl(filters), {
        signal: controller ? controller.signal : undefined,
      });
      if (reqSeq !== state.jobsRequestSeq) return;

      const list = Array.isArray(data)
        ? data
        : (Array.isArray(data && data.jobs) ? data.jobs : (Array.isArray(data && data.items) ? data.items : []));
      state.jobs = list.map(normalizeJob);
      state.jobsByKey.clear();
      for (const job of state.jobs) {
        if (job.job_key) state.jobsByKey.set(job.job_key, job);
      }

      const rawTotal = data && !Array.isArray(data) ? Number(data.total) : NaN;
      state.jobsTotal = Number.isFinite(rawTotal) ? rawTotal : state.jobs.length;
      if (!hasActiveJobFilters(filters)) {
        state.overviewTotalJobs = state.jobsTotal;
      }

      mergeCrmIntoJobs();
      els.tabCountJobs.textContent = formatNumber(state.jobsTotal);

      if (!state.latestUpdatedAt && state.jobs.length > 0 && data && isValidDate(data.generated_at)) {
        state.latestUpdatedAt = data.generated_at;
        els.overviewUpdatedAt.textContent = formatDateTime(data.generated_at);
      }
      renderJobsList();
    } catch (error) {
      if (error && error.name === 'AbortError') return;
      if (reqSeq !== state.jobsRequestSeq) return;
      if (error.status !== 401) {
        els.jobsResultSummary.textContent = `Falha ao carregar vagas: ${error.message}`;
        showToast(`Erro ao carregar vagas: ${error.message}`, 'error');
      }
    } finally {
      if (state.jobsAbortController === controller) {
        state.jobsAbortController = null;
      }
    }
  }

  function buildJobCard(job) {
    const scoreBandClass = job.score >= 70 ? 'score-high' : (job.score >= 60 ? 'score-tactical' : 'score-low');
    const scoreBandLabel = job.score >= 70 ? 'Aprovada' : (job.score >= 60 ? 'Tática' : 'Radar');

    const scoreCol = el('div', { className: `job-score-col ${scoreBandClass}` }, [
      el('div', { className: 'job-score-num', textContent: `${job.score}%` }),
      el('div', { className: 'job-score-label', textContent: scoreBandLabel }),
      job.coverage !== null
        ? el('div', { className: 'job-score-sub', textContent: `Cob. ${job.coverage}%` })
        : null,
    ]);

    const header = el('div', { className: 'job-header' }, [
      el('div', {}, [
        el('h3', { className: 'job-title', textContent: job.title }),
        el('div', { className: 'job-meta-row' }, [
          el('span', { className: 'job-company', textContent: job.company }),
          el('span', { className: 'mono-muted', textContent: formatSource(job.source) }),
          el('span', { className: 'muted-sm', textContent: formatRelativeDate(job.published_at_br) }),
          job.city ? el('span', { className: 'muted-sm', textContent: job.city }) : null,
        ]),
      ]),
      el('div', { className: 'job-badges' }, buildJobBadges(job)),
    ]);

    const signals = [];
    if (job.matched_evidence.length) {
      signals.push(
        el('div', { className: 'signal-group' }, [
          el('span', { className: 'signal-label', textContent: 'Evidências comprovadas' }),
          el(
            'div',
            { className: 'chip-cloud' },
            job.matched_evidence.slice(0, 12).map(item => el('span', { className: 'chip chip-evidence', textContent: item }))
          ),
        ])
      );
    }

    if (job.gaps.length) {
      signals.push(
        el('div', { className: 'signal-group' }, [
          el('span', { className: 'signal-label', textContent: 'Lacunas reais (não afirmar)' }),
          el(
            'div',
            { className: 'chip-cloud' },
            job.gaps.slice(0, 10).map(item => el('span', { className: 'chip chip-gap', textContent: item }))
          ),
        ])
      );
    }

    const detailsChildren = [];
    if (job.reasons.length) {
      detailsChildren.push(
        el(
          'ul',
          { className: 'job-reasons-list' },
          job.reasons.map(reason => el('li', { textContent: reason }))
        )
      );
    }
    if (job.description) {
      const preview = job.description.length > 2600
        ? `${job.description.slice(0, 2600)}...`
        : job.description;
      detailsChildren.push(el('p', { className: 'job-desc-text', textContent: preview }));
    }

    const detailsNode = detailsChildren.length
      ? el('details', { className: 'job-details' }, [
          el('summary', {
            textContent: job.description
              ? `Descrição & Motivos (${job.description.length.toLocaleString('pt-BR')} chars)`
              : `Motivos da pontuação (${job.reasons.length})`,
          }),
          el('div', { className: 'job-details-content' }, detailsChildren),
        ])
      : null;

    // Full visible URL bar + Copy + Safe External Open
    const safeUrl = safeHttpUrl(job.url);
    const copyBtn = el('button', {
      type: 'button',
      className: 'btn btn-ghost btn-xs',
      textContent: 'Copiar URL',
    });
    copyBtn.addEventListener('click', () => copyToClipboard(job.url));

    let openLinkNode = null;
    if (safeUrl) {
      openLinkNode = el('a', {
        className: 'btn btn-primary btn-xs',
        href: safeUrl,
        target: '_blank',
        rel: 'noopener noreferrer',
        textContent: 'Abrir Vaga ↗',
      });
    } else {
      openLinkNode = el('button', {
        type: 'button',
        className: 'btn btn-ghost btn-xs',
        disabled: true,
        textContent: 'URL Inválida',
      });
    }

    const urlBar = el('div', { className: 'job-url-bar' }, [
      el('code', { className: 'job-url-text', textContent: job.url || 'URL não informada' }),
      el('div', { className: 'job-url-actions' }, [copyBtn, openLinkNode]),
    ]);

    // Quick CRM controls right in card
    const quickSelect = el('select', {
      className: 'select crm-quick-select',
      'aria-label': `Status CRM para ${job.title}`,
    });
    for (const st of CRM_STATUSES) {
      const opt = el('option', { value: st, textContent: CRM_STATUS_LABELS[st] });
      if (st === job.crm_status) opt.selected = true;
      quickSelect.append(opt);
    }
    quickSelect.addEventListener('change', async () => {
      const previous = job.crm_status;
      const nextStatus = quickSelect.value;
      quickSelect.disabled = true;
      const ok = await saveCrmStatus({
        job_key: job.job_key,
        status: nextStatus,
        track_used: job.crm_track_used || job.track_winner || '',
        note: job.crm_note || '',
        title: job.title,
        company: job.company,
        url: job.url,
        score: job.score,
        section: job.section,
        track_winner: job.track_winner || '',
      });
      quickSelect.disabled = false;
      if (!ok) {
        quickSelect.value = previous;
      }
    });

    const noteModalBtn = el('button', {
      type: 'button',
      className: 'btn btn-ghost btn-xs',
      textContent: job.crm_note ? 'Editar Nota / Trilha' : 'Nota / Trilha',
    });
    noteModalBtn.addEventListener('click', () => openCrmModal(job));

    const crmMetaParts = [];
    if (job.crm_track_used) {
      crmMetaParts.push(`Trilha usada: ${job.crm_track_used}`);
    } else if (job.crm_status !== 'nova' && job.track_winner) {
      crmMetaParts.push(`Trilha recomendada: ${job.track_winner}`);
    }
    if (job.crm_note) crmMetaParts.push(job.crm_note);

    const crmBar = el('div', { className: 'job-crm-bar' }, [
      el('div', { className: 'job-crm-controls' }, [
        el('span', { className: 'field-label', textContent: 'CRM:' }),
        quickSelect,
        noteModalBtn,
      ]),
      crmMetaParts.length
        ? el('span', { className: 'job-note-preview', textContent: crmMetaParts.join(' · '), title: crmMetaParts.join(' · ') })
        : null,
    ]);

    const mainBody = el('div', { className: 'job-main' }, [
      header,
      job.rationale_ptbr ? el('p', { className: 'job-rationale', textContent: job.rationale_ptbr }) : null,
      signals.length ? el('div', { className: 'job-signals' }, signals) : null,
      detailsNode,
      urlBar,
      crmBar,
    ]);

    return el('article', { className: 'job-card' }, [scoreCol, mainBody]);
  }

  function buildJobBadges(job) {
    const badges = [];

    if (job.track_winner) {
      let trackTip = `Trilha recomendada: ${job.track_winner}`;
      if (job.track_scores) {
        const parts = ['A', 'B', 'C']
          .filter(k => job.track_scores[k] !== undefined)
          .map(k => `${k}: ${job.track_scores[k]}%`);
        if (parts.length) trackTip = `Scores por trilha (${parts.join(' · ')})`;
      }
      badges.push(el('span', {
        className: 'badge badge-indigo',
        textContent: `Trilha ${job.track_winner}`,
        title: trackTip,
      }));
    }

    badges.push(el('span', {
      className: job.section === 'grande_joao_pessoa' ? 'badge badge-sky' : 'badge badge-neutral',
      textContent: formatSectionBadge(job.section),
    }));

    const live = formatLiveness(job.liveness_status);
    badges.push(el('span', {
      className: `badge ${live.cls}`,
      textContent: live.text,
      title: `Liveness: ${job.liveness_status}`,
    }));

    badges.push(el('span', {
      className: `badge ${job.cv_facts_verified ? 'badge-emerald' : 'badge-amber'}`,
      textContent: job.cv_facts_verified ? 'Fatos CV OK' : 'Revisar CV',
    }));

    if (job.is_repost) {
      badges.push(el('span', {
        className: 'badge badge-amber',
        textContent: 'Repost',
      }));
    }

    if (job.crm_status && job.crm_status !== 'nova') {
      badges.push(el('span', {
        className: `badge ${crmBadgeClass(job.crm_status)}`,
        textContent: `CRM: ${CRM_STATUS_LABELS[job.crm_status] || job.crm_status}`,
      }));
    }

    if (job.score_method) {
      const method = normalizeSearch(job.score_method);
      const isGemini =
        method === 'radar_v3_hybrid' ||
        method.includes('hybrid') ||
        method.includes('gemini') ||
        method.includes('semantic');
      badges.push(el('span', {
        className: `badge ${isGemini ? 'badge-emerald' : 'badge-neutral'}`,
        textContent: isGemini ? 'Gemini S3' : 'Determinístico',
        title: `Método: ${job.score_method}`,
      }));
    }

    return badges;
  }

  function renderJobsList() {
    els.jobsList.replaceChildren();
    const filters = getJobsFilterState();
    const filteredMode = hasActiveJobFilters(filters);
    const shown = state.jobs.length;
    const matchedTotal = Number.isFinite(state.jobsTotal) ? state.jobsTotal : shown;
    const baseTotal = state.overviewTotalJobs;
    const approvedCount = state.jobs.filter(j => j.score >= 70).length;
    const tacticalCount = state.jobs.filter(j => j.score >= 60 && j.score < 70).length;

    const truncationNote = matchedTotal > shown ? ` (limite de ${formatNumber(shown)} exibidas)` : '';
    const basePart = filteredMode && Number.isFinite(baseTotal) && baseTotal >= matchedTotal
      ? ` · base total: ${formatNumber(baseTotal)}`
      : '';

    els.jobsResultSummary.textContent =
      `Exibindo ${formatNumber(shown)} de ${formatNumber(matchedTotal)} vagas${truncationNote}${basePart} · ${formatNumber(approvedCount)} aprovadas (>=70%) · ${formatNumber(tacticalCount)} radar tático (60–69%)`;

    if (shown === 0) {
      els.jobsEmpty.hidden = false;
      const hasAnyInBase = filteredMode || (Number.isFinite(baseTotal) && baseTotal > 0);
      els.jobsEmptyTitle.textContent = !hasAnyInBase
        ? 'Nenhuma vaga carregada ainda'
        : 'Nenhuma vaga encontrada com os filtros atuais';
      els.jobsEmptyDesc.textContent = !hasAnyInBase
        ? 'Execute uma busca na aba "Executar Busca" para alimentar o Radar v3.'
        : 'Tente limpar ou relaxar os filtros de busca, faixa, trilha ou status CRM.';
      return;
    }

    els.jobsEmpty.hidden = true;
    const frag = document.createDocumentFragment();
    for (const job of state.jobs) {
      frag.append(buildJobCard(job));
    }
    els.jobsList.append(frag);
  }

  // ---------------------------------------------------------------------------
  // TAB 2: Run Launcher, Live Polling & Logs Console
  // ---------------------------------------------------------------------------

  function computeLiveElapsedSeconds(run) {
    const reported = run ? (run.duration_seconds ?? run.elapsed_seconds) : null;
    if (run && !isRunActiveStatus(run.status) && reported !== undefined && reported !== null) {
      return Number(reported) || 0;
    }
    if (state.activeRunStartedMs) {
      return Math.max(0, (Date.now() - state.activeRunStartedMs) / 1000);
    }
    if (run && isValidDate(run.started_at)) {
      return Math.max(0, (Date.now() - Date.parse(run.started_at)) / 1000);
    }
    return Number(reported) || 0;
  }

  function stopRunPolling() {
    if (state.pollTimer) {
      window.clearTimeout(state.pollTimer);
      state.pollTimer = null;
    }
    if (state.clockTimer) {
      window.clearInterval(state.clockTimer);
      state.clockTimer = null;
    }
    state.activeRunId = null;
    state.activeRunStartedMs = null;
    state.pollErrorCount = 0;
  }

  function startClockTick(run) {
    if (state.clockTimer) window.clearInterval(state.clockTimer);
    if (run && isValidDate(run.started_at)) {
      state.activeRunStartedMs = Date.parse(run.started_at);
    } else if (!state.activeRunStartedMs) {
      state.activeRunStartedMs = Date.now();
    }

    const updateTick = () => {
      const elapsed = computeLiveElapsedSeconds(run);
      const formatted = formatElapsedMmSs(elapsed);
      els.consoleTimer.textContent = formatted;
      els.liveStatusText.textContent = `Busca em andamento · ${formatted}`;
    };
    updateTick();
    state.clockTimer = window.setInterval(updateTick, TIMER_TICK_MS);
  }

  function setRunControlsRunning(isRunning) {
    els.startRunBtn.disabled = isRunning;
    els.startRunBtn.textContent = isRunning ? 'Busca em Execução...' : 'Rodar Radar v3 Agora';
    els.cancelRunBtn.hidden = !isRunning;
    els.cancelRunBtn.disabled = !isRunning;
  }

  function attachToActiveRun(run) {
    const runId = cleanText(run.run_id || run.id);
    if (!runId) return;
    state.activeRunId = runId;
    state.selectedRunId = runId;
    state.pollErrorCount = 0;
    setRunControlsRunning(true);
    updateLiveRunPill(run);
    startClockTick(run);
    renderRunConsole(run);
    scheduleNextRunPoll(runId);
  }

  function scheduleNextRunPoll(runId) {
    if (state.pollTimer) window.clearTimeout(state.pollTimer);
    state.pollTimer = window.setTimeout(async () => {
      if (state.activeRunId !== runId) return;
      await pollActiveRun(runId);
    }, POLL_INTERVAL_MS);
  }

  async function pollActiveRun(runId) {
    try {
      const data = await apiFetch(`/api/runs/${encodeURIComponent(runId)}`);
      const run = (data && data.run) ? data.run : data;
      if (!run) {
        throw new Error('Resposta de execução ausente');
      }

      state.pollErrorCount = 0;

      if (state.selectedRunId === runId) {
        renderRunConsole(run);
      }

      if (isRunActiveStatus(run.status)) {
        updateLiveRunPill(run);
        scheduleNextRunPoll(runId);
      } else {
        stopRunPolling();
        setRunControlsRunning(false);
        updateLiveRunPill(null);
        renderRunConsole(run);

        const st = normalizeSearch(run.status);
        if (st === 'completed' || st === 'success' || st === 'succeeded') {
          showToast('Execução do Radar v3 concluída! Atualizando vagas e auditoria...', 'success', 4500);
        } else if (st === 'cancelled' || st === 'canceled') {
          showToast('Execução cancelada pelo usuário.', 'warn', 4000);
        } else {
          showToast(`Execução finalizada com status: ${run.status || 'failed'}.`, 'error', 5000);
        }

        await Promise.allSettled([
          loadOverview(),
          loadJobs(),
          loadCrmApplications(),
          loadAuditData(),
          loadRunsHistory(),
        ]);
        mergeCrmIntoJobs();
        renderJobsList();
        renderCrmList();
      }
    } catch (error) {
      if (error.status === 401 || state.activeRunId !== runId) {
        return;
      }
      state.pollErrorCount += 1;
      if (state.pollErrorCount >= MAX_POLL_ERRORS) {
        stopRunPolling();
        setRunControlsRunning(false);
        updateLiveRunPill(null);
        const detail = error.status ? `HTTP ${error.status}` : (error.message || 'falha de rede');
        showToast(
          `Acompanhamento da execução interrompido após ${MAX_POLL_ERRORS} erros consecutivos (${detail}). Use "Recarregar" para consultar o histórico.`,
          'error',
          6500
        );
        return;
      }
      scheduleNextRunPoll(runId);
    }
  }

  function extractRunLogsText(run) {
    if (!run) return '';
    if (typeof run.logs === 'string') return run.logs;
    if (Array.isArray(run.logs)) return run.logs.join('\n');
    if (Array.isArray(run.log_lines)) return run.log_lines.join('\n');
    if (typeof run.output === 'string') return run.output;
    if (typeof run.stdout === 'string') return run.stdout;
    return '';
  }

  function renderRunConsole(run) {
    if (!run) return;
    const runId = cleanText(run.run_id || run.id) || 'run';
    const status = cleanText(run.status) || 'idle';

    els.consoleRunId.textContent = runId;
    els.consoleStatusBadge.className = `badge ${runStatusBadgeClass(status)}`;
    els.consoleStatusBadge.textContent = status;

    const reportedDuration = run.duration_seconds ?? run.elapsed_seconds;
    if (!isRunActiveStatus(status)) {
      els.consoleTimer.textContent = formatElapsedMmSs(reportedDuration || 0);
    }

    const summaryChips = [];
    const cfg = run.params || run.config || {};
    const days = cfg.max_age_days ?? cfg.window_days;
    if (days !== undefined) summaryChips.push(`Janela: ${days}d`);
    if (cfg.min_score !== undefined) summaryChips.push(`Piso: ${cfg.min_score}%`);
    if (Array.isArray(cfg.connectors)) summaryChips.push(`Conectores: ${cfg.connectors.length}`);
    if (typeof cfg.enable_semantic === 'boolean') summaryChips.push(`Gemini S3: ${cfg.enable_semantic ? 'ON' : 'OFF'}`);
    if (run.summary && typeof run.summary === 'object' && run.summary.count !== undefined) {
      summaryChips.push(`Ranqueadas: ${formatNumber(run.summary.count)}`);
    }
    if (reportedDuration !== undefined && reportedDuration !== null) {
      summaryChips.push(`Duração: ${formatDurationHuman(reportedDuration)}`);
    }
    const exitCode = run.exit_code ?? run.return_code;
    if (exitCode !== undefined && exitCode !== null) {
      summaryChips.push(`Exit: ${exitCode}`);
    }
    if (run.error) {
      summaryChips.push(`Erro: ${cleanText(run.error)}`);
    }

    if (summaryChips.length) {
      els.consoleSummary.replaceChildren(
        ...summaryChips.map(text => el('span', { className: 'chip', textContent: text }))
      );
      els.consoleSummary.hidden = false;
    } else {
      els.consoleSummary.hidden = true;
    }

    const logText = extractRunLogsText(run);
    els.consoleOutput.textContent = logText || (isRunActiveStatus(status)
      ? 'Aguardando primeiras linhas de log do pipeline...'
      : 'Sem saída registrada para esta execução.');

    if (els.consoleAutoScroll.checked) {
      els.consoleOutput.scrollTop = els.consoleOutput.scrollHeight;
    }
  }

  async function loadRunsHistory() {
    try {
      const data = await apiFetch('/api/runs');
      const list = Array.isArray(data)
        ? data
        : (Array.isArray(data && data.runs) ? data.runs : (Array.isArray(data && data.items) ? data.items : []));
      state.runs = list;
      renderRunsHistory();

      const runningItem = list.find(item => isRunActiveStatus(item.status));
      if (runningItem) {
        const rid = cleanText(runningItem.run_id || runningItem.id);
        if (rid && state.activeRunId !== rid) {
          attachToActiveRun(runningItem);
        }
      } else if (!state.selectedRunId && list.length > 0) {
        const latestId = cleanText(list[0].run_id || list[0].id);
        if (latestId) {
          inspectRun(latestId);
        }
      }
    } catch (error) {
      if (error.status !== 401) {
        showToast(`Erro ao carregar histórico de execuções: ${error.message}`, 'error');
      }
    }
  }

  function renderRunsHistory() {
    els.runsHistoryList.replaceChildren();
    if (!state.runs.length) {
      els.runsHistoryEmpty.hidden = false;
      return;
    }
    els.runsHistoryEmpty.hidden = true;

    const frag = document.createDocumentFragment();
    for (const run of state.runs) {
      const runId = cleanText(run.run_id || run.id) || 'sem-id';
      const status = cleanText(run.status) || 'unknown';
      const isSelected = state.selectedRunId === runId;
      const cfg = run.params || run.config || {};
      const runDuration = run.duration_seconds ?? run.elapsed_seconds;
      const runDays = cfg.max_age_days ?? cfg.window_days;

      const metaParts = [
        run.started_at ? `Início: ${formatDateTime(run.started_at)}` : '',
        runDuration !== undefined && runDuration !== null
          ? `Tempo: ${formatDurationHuman(runDuration)}`
          : '',
        runDays ? `Janela ${runDays}d` : '',
        cfg.min_score !== undefined ? `Piso ${cfg.min_score}%` : '',
        run.summary && typeof run.summary === 'object' && run.summary.count !== undefined
          ? `${formatNumber(run.summary.count)} ranqueadas`
          : '',
      ].filter(Boolean);

      const btn = el('button', {
        type: 'button',
        className: `run-history-btn${isSelected ? ' is-selected' : ''}`,
      }, [
        el('div', { className: 'run-history-top' }, [
          el('strong', { className: 'mono-num', textContent: runId }),
          el('span', { className: `badge ${runStatusBadgeClass(status)}`, textContent: status }),
        ]),
        el(
          'div',
          { className: 'run-history-meta' },
          metaParts.map(text => el('span', { textContent: text }))
        ),
      ]);

      btn.addEventListener('click', () => inspectRun(runId));
      frag.append(btn);
    }
    els.runsHistoryList.append(frag);
  }

  async function inspectRun(runId) {
    state.selectedRunId = runId;
    renderRunsHistory();
    try {
      const data = await apiFetch(`/api/runs/${encodeURIComponent(runId)}`);
      const run = (data && data.run) ? data.run : data;
      renderRunConsole(run);
    } catch (error) {
      if (error.status !== 401) {
        showToast(`Erro ao inspecionar execução ${runId}: ${error.message}`, 'error');
      }
    }
  }

  async function handleStartRun(event) {
    event.preventDefault();
    if (state.activeRunId) {
      showToast('Já existe uma execução ativa em andamento.', 'warn');
      return;
    }

    const connectors = Array.from(
      els.runConfigForm.querySelectorAll('input[name="connectors"]:checked')
    ).map(input => input.value);

    const workers = clampInt(els.runWorkers.value, 1, 6, 4);
    const semanticLimit = clampInt(els.runSemanticLimit.value, 0, 30, 12);
    const maxAgeDays = clampInt(els.runWindowDays.value, 1, 30, 7);
    const minScore = clampInt(els.runMinScore.value, 0, 100, 70);

    const payload = {
      max_age_days: maxAgeDays,
      min_score: minScore,
      connectors,
      enable_semantic: Boolean(els.runEnableSemantic.checked),
      semantic_workers: workers,
      semantic_limit: semanticLimit,
      persist_observations: Boolean(els.runPersistDb.checked),
    };

    els.startRunBtn.disabled = true;
    els.startRunBtn.textContent = 'Iniciando...';

    try {
      const data = await apiFetch('/api/runs/start', {
        method: 'POST',
        body: payload,
      });
      const run = (data && data.run) ? data.run : data;
      showToast('Execução do Radar v3 iniciada!', 'success');
      attachToActiveRun(run);
      await loadRunsHistory();
    } catch (error) {
      setRunControlsRunning(false);
      if (error.status === 409) {
        showToast('Já há uma busca rodando no servidor. Conectando ao console ao vivo...', 'warn');
        await loadRunsHistory();
      } else if (error.status !== 401) {
        showToast(`Não foi possível iniciar a busca: ${error.message}`, 'error');
      }
    }
  }

  async function handleCancelRun() {
    if (!state.activeRunId) return;
    const runId = state.activeRunId;
    els.cancelRunBtn.disabled = true;
    try {
      await apiFetch(`/api/runs/${encodeURIComponent(runId)}/cancel`, {
        method: 'POST',
        body: {},
      });
      showToast('Solicitação de cancelamento enviada.', 'warn');
      await pollActiveRun(runId);
    } catch (error) {
      els.cancelRunBtn.disabled = false;
      if (error.status !== 401) {
        showToast(`Falha ao cancelar execução: ${error.message}`, 'error');
      }
    }
  }

  // ---------------------------------------------------------------------------
  // TAB 3: CRM & Funil + FTS5 Search
  // ---------------------------------------------------------------------------

  async function loadCrmApplications() {
    try {
      const data = await apiFetch('/api/crm/applications?limit=500');
      const list = Array.isArray(data)
        ? data
        : (Array.isArray(data && data.applications)
            ? data.applications
            : (Array.isArray(data && data.items) ? data.items : []));

      state.crmApplications = list.map(item => ({
        job_key: cleanText(item.job_key),
        status: CRM_STATUSES.includes(normalizeSearch(item.status)) ? normalizeSearch(item.status) : 'nova',
        track_used: cleanText(item.track_used).toUpperCase(),
        track_winner: cleanText(item.track_winner).toUpperCase(),
        note: cleanText(item.note),
        updated_at: cleanText(item.updated_at),
        title: cleanText(item.title) || 'Vaga sem título',
        company: cleanText(item.company) || 'Empresa não informada',
        url: cleanText(item.raw_url || item.url || item.url_norm),
        section: parseSectionCode(item),
        score: Number.isFinite(Number(item.last_score ?? item.score))
          ? Math.round(Number(item.last_score ?? item.score))
          : 0,
      }));

      state.crmByKey.clear();
      for (const app of state.crmApplications) {
        if (app.job_key) state.crmByKey.set(app.job_key, app);
      }

      renderCrmCounters(data && (data.counts_by_status || data.counts));
      renderCrmList();
    } catch (error) {
      if (error.status !== 401) {
        showToast(`Erro ao carregar CRM: ${error.message}`, 'error');
      }
    }
  }

  function renderCrmCounters(apiCounts) {
    const computed = { nova: 0, salva: 0, aplicada: 0, entrevista: 0, descartada: 0 };
    for (const app of state.crmApplications) {
      if (computed[app.status] !== undefined) computed[app.status] += 1;
    }

    const counts = (apiCounts && typeof apiCounts === 'object')
      ? {
          nova: apiCounts.nova ?? computed.nova,
          salva: apiCounts.salva ?? computed.salva,
          aplicada: apiCounts.aplicada ?? computed.aplicada,
          entrevista: apiCounts.entrevista ?? computed.entrevista,
          descartada: apiCounts.descartada ?? computed.descartada,
        }
      : computed;

    const total = state.crmApplications.length;
    els.crmCountAll.textContent = formatNumber(total);
    els.crmCountSalva.textContent = formatNumber(counts.salva);
    els.crmCountAplicada.textContent = formatNumber(counts.aplicada);
    els.crmCountEntrevista.textContent = formatNumber(counts.entrevista);
    els.crmCountDescartada.textContent = formatNumber(counts.descartada);
    els.crmCountNova.textContent = formatNumber(counts.nova);

    els.tabCountCrm.textContent = formatNumber(total);
    els.kpiApplications.textContent = formatNumber(total);
    els.kpiCrmSub.textContent = `${formatNumber(counts.aplicada)} aplicadas · ${formatNumber(counts.entrevista)} entrevistas`;
  }

  function buildCrmCard(item, isFtsItem = false) {
    const existing = state.crmByKey.get(item.job_key);
    const matchedJob = state.jobsByKey.get(item.job_key);
    const status = existing ? existing.status : (item.status || 'nova');
    const trackUsedRaw = cleanText(existing ? existing.track_used : (item.track_used || '')).toUpperCase();
    const trackUsed = ['A', 'B', 'C'].includes(trackUsedRaw) ? trackUsedRaw : '';
    const trackWinnerRaw = cleanText(
      item.track_winner || (existing && existing.track_winner) || (matchedJob && matchedJob.track_winner)
    ).toUpperCase();
    const trackWinner = ['A', 'B', 'C'].includes(trackWinnerRaw) ? trackWinnerRaw : '';
    const note = existing ? existing.note : (item.note || '');
    const score = Number(item.score ?? item.last_score ?? 0);
    const url = cleanText(item.url || item.raw_url || item.url_norm);
    const safeUrl = safeHttpUrl(url);

    const trackBadge = trackUsed
      ? el('span', {
          className: 'badge badge-indigo',
          textContent: `Trilha ${trackUsed}`,
          title: 'Trilha de CV utilizada na candidatura',
        })
      : (trackWinner
          ? el('span', {
              className: 'badge badge-indigo',
              textContent: `Trilha ${trackWinner} (rec.)`,
              title: 'Trilha recomendada pelo Radar v3 (fallback visual)',
            })
          : null);

    const badges = [
      el('span', {
        className: `badge ${score >= 70 ? 'badge-emerald' : (score >= 60 ? 'badge-amber' : 'badge-neutral')} mono-num`,
        textContent: `${score}%`,
      }),
      el('span', {
        className: `badge ${crmBadgeClass(status)}`,
        textContent: CRM_STATUS_LABELS[status] || status,
      }),
      trackBadge,
      el('span', {
        className: 'badge badge-neutral',
        textContent: formatSectionBadge(parseSectionCode(item)),
      }),
    ];

    const editBtn = el('button', {
      type: 'button',
      className: 'btn btn-ghost btn-xs',
      textContent: isFtsItem ? 'Gerenciar no CRM' : 'Editar Status / Nota',
    });
    editBtn.addEventListener('click', () => {
      openCrmModal({
        job_key: item.job_key,
        title: item.title,
        company: item.company,
        url,
        score,
        section: parseSectionCode(item),
        crm_status: status,
        crm_track_used: trackUsed,
        crm_note: note,
        track_winner: trackWinner,
      });
    });

    const copyBtn = el('button', {
      type: 'button',
      className: 'btn btn-ghost btn-xs',
      textContent: 'Copiar URL',
    });
    copyBtn.addEventListener('click', () => copyToClipboard(url));

    const openNode = safeUrl
      ? el('a', {
          className: 'btn btn-primary btn-xs',
          href: safeUrl,
          target: '_blank',
          rel: 'noopener noreferrer',
          textContent: 'Abrir ↗',
        })
      : null;

    return el('article', { className: 'crm-card' }, [
      el('div', { className: 'crm-card-top' }, [
        el('div', {}, [
          el('h3', { className: 'crm-card-title', textContent: cleanText(item.title) || 'Vaga sem título' }),
          el('div', { className: 'job-meta-row' }, [
            el('span', { className: 'job-company', textContent: cleanText(item.company) || 'Empresa não informada' }),
            item.updated_at
              ? el('span', { className: 'muted-sm', textContent: `Atualizado em ${formatDateTime(item.updated_at)}` })
              : (item.last_seen_at
                  ? el('span', { className: 'muted-sm', textContent: `Visto em ${formatDateTime(item.last_seen_at)}` })
                  : null),
          ]),
        ]),
        el('div', { className: 'job-badges' }, badges),
      ]),
      note ? el('div', { className: 'crm-note-box', textContent: note }) : null,
      el('div', { className: 'job-url-bar' }, [
        el('code', { className: 'job-url-text', textContent: url || 'URL não informada' }),
        el('div', { className: 'job-url-actions' }, [editBtn, copyBtn, openNode]),
      ]),
    ]);
  }

  function renderCrmList() {
    els.crmList.replaceChildren();
    const filtered = state.crmFilterStatus
      ? state.crmApplications.filter(item => item.status === state.crmFilterStatus)
      : state.crmApplications;

    els.crmListSubtitle.textContent = state.crmFilterStatus
      ? `Filtrando por status "${CRM_STATUS_LABELS[state.crmFilterStatus] || state.crmFilterStatus}" (${formatNumber(filtered.length)} registros).`
      : `Exibindo ${formatNumber(filtered.length)} candidaturas acompanhadas no SQLite.`;

    if (!filtered.length) {
      els.crmEmpty.hidden = false;
      return;
    }
    els.crmEmpty.hidden = true;

    const frag = document.createDocumentFragment();
    for (const app of filtered) {
      frag.append(buildCrmCard(app, false));
    }
    els.crmList.append(frag);
  }

  async function handleFtsSearch(event) {
    event.preventDefault();
    const query = cleanText(els.crmFtsInput.value);
    if (!query) {
      clearFtsResults();
      return;
    }

    els.crmFtsSubmit.disabled = true;
    els.crmFtsSubmit.textContent = 'Buscando...';
    try {
      const data = await apiFetch(`/api/crm/search?q=${encodeURIComponent(query)}`);
      const results = Array.isArray(data)
        ? data
        : (Array.isArray(data && data.results)
            ? data.results
            : (Array.isArray(data && data.jobs)
                ? data.jobs
                : (Array.isArray(data && data.items) ? data.items : [])));

      state.ftsQuery = query;
      state.ftsResults = results;
      els.crmFtsClear.hidden = false;
      els.crmFtsSection.hidden = false;
      els.crmFtsSummary.textContent = `FTS5 retornou ${formatNumber(results.length)} resultado(s) para "${query}".`;
      els.crmFtsResults.replaceChildren();

      if (!results.length) {
        els.crmFtsResults.append(
          el('div', { className: 'empty-state empty-state-compact' }, [
            el('p', { textContent: 'Nenhum registro encontrado no histórico SQLite FTS5 para esta consulta.' }),
          ])
        );
      } else {
        const frag = document.createDocumentFragment();
        for (const row of results) {
          frag.append(buildCrmCard(row, true));
        }
        els.crmFtsResults.append(frag);
      }
    } catch (error) {
      if (error.status !== 401) {
        showToast(`Erro na busca FTS5: ${error.message}`, 'error');
      }
    } finally {
      els.crmFtsSubmit.disabled = false;
      els.crmFtsSubmit.textContent = 'Buscar no FTS5';
    }
  }

  function clearFtsResults() {
    state.ftsQuery = '';
    state.ftsResults = [];
    els.crmFtsInput.value = '';
    els.crmFtsClear.hidden = true;
    els.crmFtsSection.hidden = true;
    els.crmFtsResults.replaceChildren();
  }

  async function saveCrmStatus(payload) {
    try {
      const body = {
        job_key: payload.job_key,
        status: payload.status,
        track_used: payload.track_used || '',
        note: payload.note || '',
        job: {
          title: payload.title || '',
          company: payload.company || '',
          url: payload.url || '',
          score: payload.score || 0,
          section: payload.section || 'remoto_br',
          track_winner: payload.track_winner || '',
        },
      };
      await apiFetch('/api/crm/status', {
        method: 'POST',
        body,
      });
      await Promise.allSettled([
        loadCrmApplications(),
        loadJobs(),
      ]);
      mergeCrmIntoJobs();
      renderJobsList();
      renderCrmList();
      if (state.ftsQuery && state.ftsResults.length) {
        // Re-render FTS cards with fresh CRM badge state
        els.crmFtsResults.replaceChildren(
          ...state.ftsResults.map(row => buildCrmCard(row, true))
        );
      }
      showToast(
        `Status atualizado para "${CRM_STATUS_LABELS[payload.status] || payload.status}".`,
        'success',
        2600
      );
      return true;
    } catch (error) {
      if (error.status !== 401) {
        showToast(`Erro ao salvar no CRM: ${error.message}`, 'error');
      }
      return false;
    }
  }

  // ---------------------------------------------------------------------------
  // Reusable CRM Modal
  // ---------------------------------------------------------------------------

  function openCrmModal(job) {
    modalJobContext = job;
    const score = Number(job.score ?? 0);
    els.crmModalJobKey.value = cleanText(job.job_key);
    els.crmModalJobTitle.textContent = cleanText(job.title) || 'Vaga sem título';
    els.crmModalJobCompany.textContent = cleanText(job.company) || 'Empresa não informada';
    els.crmModalJobScore.textContent = `${score}%`;
    els.crmModalJobScore.className = `badge ${score >= 70 ? 'badge-emerald' : (score >= 60 ? 'badge-amber' : 'badge-neutral')} mono-num`;
    els.crmModalJobUrl.textContent = cleanText(job.url) || 'URL não informada';

    const existing = state.crmByKey.get(job.job_key);
    const matchedJob = state.jobsByKey.get(job.job_key);
    const fallbackTrackRaw = cleanText(
      job.track_winner || (existing && existing.track_winner) || (matchedJob && matchedJob.track_winner)
    ).toUpperCase();
    const fallbackTrack = ['A', 'B', 'C'].includes(fallbackTrackRaw) ? fallbackTrackRaw : '';

    els.crmModalStatus.value = (existing && existing.status) || job.crm_status || 'salva';
    els.crmModalTrack.value = (existing && existing.track_used) || job.crm_track_used || fallbackTrack || '';
    els.crmModalNote.value = (existing && existing.note) || job.crm_note || '';

    if (typeof els.crmModal.showModal === 'function') {
      if (!els.crmModal.open) {
        els.crmModal.showModal();
      }
    } else {
      els.crmModal.setAttribute('open', 'open');
    }
    els.crmModalStatus.focus();
  }

  function closeCrmModal() {
    if (typeof els.crmModal.close === 'function') {
      if (els.crmModal.open) els.crmModal.close();
    } else {
      els.crmModal.removeAttribute('open');
    }
    modalJobContext = null;
  }

  async function handleCrmModalSubmit(event) {
    event.preventDefault();
    const jobKey = cleanText(els.crmModalJobKey.value);
    if (!jobKey) {
      showToast('Chave da vaga ausente para salvar no CRM.', 'error');
      return;
    }

    els.crmModalSaveBtn.disabled = true;
    els.crmModalSaveBtn.textContent = 'Salvando...';

    const ok = await saveCrmStatus({
      job_key: jobKey,
      status: els.crmModalStatus.value,
      track_used: els.crmModalTrack.value,
      note: els.crmModalNote.value.trim(),
      title: modalJobContext ? modalJobContext.title : '',
      company: modalJobContext ? modalJobContext.company : '',
      url: modalJobContext ? modalJobContext.url : '',
      score: modalJobContext ? modalJobContext.score : 0,
      section: modalJobContext ? modalJobContext.section : 'remoto_br',
      track_winner: modalJobContext ? (modalJobContext.track_winner || '') : '',
    });

    els.crmModalSaveBtn.disabled = false;
    els.crmModalSaveBtn.textContent = 'Salvar no CRM';
    if (ok) {
      closeCrmModal();
    }
  }

  // ---------------------------------------------------------------------------
  // TAB 4: Hard-Constraint Gate Audit & Reposts
  // ---------------------------------------------------------------------------

  async function loadAuditData() {
    await Promise.allSettled([
      loadGateAudit(state.gateFilterRule),
      loadReposts(),
    ]);
  }

  async function loadGateAudit(ruleFilter = '') {
    try {
      const qs = ruleFilter ? `?rule_id=${encodeURIComponent(ruleFilter)}` : '';
      const data = await apiFetch(`/api/audit/gate${qs}`);
      const byRule = (data && data.by_rule && typeof data.by_rule === 'object') ? data.by_rule : {};
      const lastRunByRule = (data && data.last_run_by_rule && typeof data.last_run_by_rule === 'object')
        ? data.last_run_by_rule
        : {};
      const rejections = Array.isArray(data)
        ? data
        : (Array.isArray(data && data.rejections)
            ? data.rejections
            : (Array.isArray(data && data.items)
                ? data.items
                : (Array.isArray(data && data.entries) ? data.entries : [])));

      const sumMap = obj => Object.values(obj).reduce((acc, v) => acc + (Number(v) || 0), 0);
      const useSqlite = sumMap(byRule) > 0;
      const useLastRun = !useSqlite && sumMap(lastRunByRule) > 0;

      state.gateData = {
        by_rule: byRule,
        last_run_by_rule: lastRunByRule,
        rejections,
        sourceLabel: useSqlite
          ? 'SQLite · gate_audit_log'
          : (useLastRun ? 'Última Execução (last_run_by_rule)' : 'SQLite · 0 bloqueios'),
      };

      renderGateChart(useSqlite ? byRule : (useLastRun ? lastRunByRule : byRule));
      renderGateRejectionsTable();
    } catch (error) {
      if (error.status !== 401) {
        showToast(`Erro ao carregar auditoria Hard Gate: ${error.message}`, 'error');
      }
    }
  }

  function renderGateChart(countsMap) {
    els.gateChart.replaceChildren();
    els.gateChartSourceBadge.textContent = state.gateData.sourceLabel;
    els.gateFilterReset.hidden = !state.gateFilterRule;

    const allRuleIds = [...GATE_RULES_ORDER];
    for (const key of Object.keys(countsMap || {})) {
      if (!allRuleIds.includes(key)) allRuleIds.push(key);
    }

    const rows = allRuleIds.map(ruleId => ({
      ruleId,
      label: GATE_RULE_LABELS[ruleId] || ruleId,
      count: Number((countsMap && countsMap[ruleId]) || 0),
    }));

    const maxCount = Math.max(1, ...rows.map(r => r.count));
    const frag = document.createDocumentFragment();

    for (const row of rows) {
      const isActive = state.gateFilterRule === row.ruleId;
      const progress = el('progress', {
        className: 'gate-bar-progress',
        value: String(row.count),
        max: String(maxCount),
        'aria-label': `${row.label}: ${row.count} bloqueios`,
      });

      const btn = el('button', {
        type: 'button',
        className: `gate-row-btn${isActive ? ' is-active' : ''}`,
      }, [
        el('span', { className: 'gate-row-label' }, [
          el('strong', { textContent: row.label }),
          el('span', { className: 'mono-muted', textContent: row.ruleId }),
        ]),
        progress,
        el('span', { className: 'gate-row-count mono-num', textContent: formatNumber(row.count) }),
      ]);

      btn.addEventListener('click', () => {
        const nextRule = state.gateFilterRule === row.ruleId ? '' : row.ruleId;
        state.gateFilterRule = nextRule;
        loadGateAudit(nextRule);
      });

      frag.append(btn);
    }

    els.gateChart.append(frag);
  }

  function renderGateRejectionsTable() {
    els.gateRejectionsBody.replaceChildren();
    const list = state.gateFilterRule
      ? state.gateData.rejections.filter(r => cleanText(r.rule_id) === state.gateFilterRule)
      : state.gateData.rejections;

    els.gateTableSubtitle.textContent = state.gateFilterRule
      ? `Filtro ativo: ${state.gateFilterRule} (${formatNumber(list.length)} rejeições).`
      : `Exibindo ${formatNumber(list.length)} rejeições auditadas com span literal.`;

    if (!list.length) {
      els.gateRejectionsEmpty.hidden = false;
      return;
    }
    els.gateRejectionsEmpty.hidden = true;

    const frag = document.createDocumentFragment();
    for (const row of list) {
      const safeUrl = safeHttpUrl(row.raw_url) || safeHttpUrl(row.url) || safeHttpUrl(row.url_norm);
      const titleCell = safeUrl
        ? el('a', {
            className: 'text-link',
            href: safeUrl,
            target: '_blank',
            rel: 'noopener noreferrer',
            textContent: cleanText(row.title) || 'Vaga sem título',
          })
        : el('span', { textContent: cleanText(row.title) || 'Vaga sem título' });

      const ruleId = cleanText(row.rule_id) || 'regra';
      const spanText = cleanText(row.span) || '—';
      const reasonText = cleanText(row.reason);

      const tr = el('tr', {}, [
        el('td', { textContent: cleanText(row.company) || '—' }),
        el('td', {}, [titleCell]),
        el('td', {}, [
          el('span', {
            className: 'badge badge-coral mono-num',
            textContent: ruleId,
            title: GATE_RULE_LABELS[ruleId] || ruleId,
          }),
        ]),
        el('td', {}, [
          el('span', { className: 'span-quote', textContent: `"${spanText}"` }),
          reasonText ? el('div', { className: 'reason-sub', textContent: reasonText }) : null,
        ]),
        el('td', { className: 'mono-muted', textContent: formatDateTime(row.rejected_at) }),
      ]);
      frag.append(tr);
    }
    els.gateRejectionsBody.append(frag);
  }

  async function loadReposts() {
    try {
      const qs = state.repostsIncludeRecurring
        ? '?only_flagged=false&min_seen=2'
        : '?only_flagged=true';
      const data = await apiFetch(`/api/audit/reposts${qs}`);
      const list = Array.isArray(data)
        ? data
        : (Array.isArray(data && data.reposts)
            ? data.reposts
            : (Array.isArray(data && data.items) ? data.items : []));
      state.repostsData = list;
      renderRepostsTable();
    } catch (error) {
      if (error.status !== 401) {
        showToast(`Erro ao carregar repostagens: ${error.message}`, 'error');
      }
    }
  }

  function extractDistinctUrls(row) {
    if (Array.isArray(row.seen_urls)) return row.seen_urls.map(cleanText).filter(Boolean);
    if (typeof row.seen_urls_json === 'string' && row.seen_urls_json.trim()) {
      try {
        const parsed = JSON.parse(row.seen_urls_json);
        if (Array.isArray(parsed)) return parsed.map(cleanText).filter(Boolean);
      } catch {
        // ignore invalid JSON
      }
    }
    const fallback = cleanText(row.raw_url || row.url || row.url_norm);
    return fallback ? [fallback] : [];
  }

  function renderRepostsTable() {
    els.repostsBody.replaceChildren();
    const list = state.repostsData;
    const confirmedCount = list.filter(row => Boolean(row.is_repost)).length;
    const recurringCount = list.length - confirmedCount;

    if (state.repostsIncludeRecurring) {
      els.repostsSubtitle.textContent =
        `Exibindo ${formatNumber(list.length)} registro(s): ${formatNumber(confirmedCount)} repost(s) confirmado(s) + ${formatNumber(recurringCount)} recorrente(s) (>= 2x).`;
    } else {
      els.repostsSubtitle.textContent =
        `Exibindo ${formatNumber(confirmedCount)} repostagem(ns) confirmada(s) (alinhado ao KPI Reposts do topo).`;
    }

    if (!list.length) {
      els.repostsEmptyText.textContent = state.repostsIncludeRecurring
        ? 'Nenhuma repostagem ou recorrência registrada no banco SQLite até o momento.'
        : 'Nenhuma repostagem confirmada no banco SQLite até o momento. Marque "Incluir recorrentes (>= 2x)" para ver vagas vistas mais de uma vez.';
      els.repostsEmpty.hidden = false;
      return;
    }
    els.repostsEmpty.hidden = true;

    const frag = document.createDocumentFragment();
    for (const row of list) {
      const isConfirmed = Boolean(row.is_repost);
      const urls = extractDistinctUrls(row);
      const distinctCount = Number(row.distinct_url_count ?? urls.length) || urls.length;

      const urlItems = urls.slice(0, 5).map(rawUrl => {
        const safe = safeHttpUrl(rawUrl);
        if (safe) {
          return el('li', {}, [
            el('a', {
              className: 'text-link',
              href: safe,
              target: '_blank',
              rel: 'noopener noreferrer',
              textContent: rawUrl,
            }),
          ]);
        }
        return el('li', { textContent: rawUrl });
      });

      const urlsCellChildren = [
        el('span', { className: 'badge badge-amber mono-num', textContent: `${formatNumber(distinctCount)} URL(s)` }),
      ];
      if (urlItems.length) {
        urlsCellChildren.push(el('ul', { className: 'repost-urls-list' }, urlItems));
      }

      const statusBadge = isConfirmed
        ? el('span', { className: 'badge badge-amber', textContent: 'Repost confirmado' })
        : el('span', { className: 'badge badge-neutral', textContent: 'Recorrente (>= 2x)' });

      const tr = el('tr', {}, [
        el('td', { textContent: cleanText(row.company) || '—' }),
        el('td', { textContent: cleanText(row.title) || '—' }),
        el('td', {}, [statusBadge]),
        el('td', { className: 'mono-num', textContent: formatNumber(row.seen_count ?? 1) }),
        el('td', { className: 'mono-num', textContent: formatNumber(row.repost_count ?? 1) }),
        el('td', {}, urlsCellChildren),
      ]);
      frag.append(tr);
    }
    els.repostsBody.append(frag);
  }

  // ---------------------------------------------------------------------------
  // TAB 5: Profile & Sources
  // ---------------------------------------------------------------------------

  async function loadProfile() {
    try {
      const data = await apiFetch('/api/profile');
      state.profileData = data || {};
      renderProfile(state.profileData);
    } catch (error) {
      if (error.status !== 401) {
        showToast(`Erro ao carregar perfil e fontes: ${error.message}`, 'error');
      }
    }
  }

  function renderProfile(data) {
    const profile = (data && data.profile && typeof data.profile === 'object') ? data.profile : (data || {});
    const loc = (profile.modalidade_e_localizacao && typeof profile.modalidade_e_localizacao === 'object')
      ? profile.modalidade_e_localizacao
      : (profile.candidato || {});
    const metaParts = [
      cleanText(loc.modalidade_prioritaria),
      loc.cidade && loc.estado ? `Base: ${loc.cidade}/${loc.estado}` : '',
      Array.isArray(loc.elegibilidade_local_opcional) && loc.elegibilidade_local_opcional.length
        ? `Local opcional: ${loc.elegibilidade_local_opcional.join(', ')}`
        : '',
      profile.min_score !== undefined ? `Piso padrão: ${profile.min_score}%` : '',
      loc.idioma && cleanText(loc.idioma.resumo),
    ].filter(Boolean);

    if (metaParts.length) {
      els.profileHeaderMeta.textContent = metaParts.join(' · ');
    }

    // 1. 3 CV Tracks (supports backend array `trilhas` and fallback dict `trilhas_cv`)
    els.profileTracks.replaceChildren();
    let normalizedTracks = [];
    if (Array.isArray(profile.trilhas) && profile.trilhas.length) {
      normalizedTracks = profile.trilhas.map(item => ({
        code: `Trilha ${cleanText(item.codigo || item.code).toUpperCase()}`,
        titulo: cleanText(item.titulo || item.title),
        foco: cleanText(item.foco || item.focus),
        paginas: item.paginas || null,
        palavras_chave: Array.isArray(item.palavras_chave) ? item.palavras_chave : [],
      }));
    } else if (profile.trilhas_cv && typeof profile.trilhas_cv === 'object') {
      normalizedTracks = Object.entries(profile.trilhas_cv).map(([key, info]) => {
        const normKey = normalizeSearch(key);
        let code = cleanText(key).toUpperCase();
        if (normKey.includes('trilha_a') || normKey === 'a') code = 'Trilha A';
        else if (normKey.includes('trilha_b') || normKey === 'b') code = 'Trilha B';
        else if (normKey.includes('trilha_c') || normKey === 'c') code = 'Trilha C';
        const obj = (info && typeof info === 'object') ? info : { titulo: String(info || '') };
        return {
          code,
          titulo: cleanText(obj.titulo || obj.title) || code,
          foco: cleanText(obj.foco || obj.focus),
          paginas: obj.paginas || null,
          palavras_chave: Array.isArray(obj.palavras_chave) ? obj.palavras_chave : [],
        };
      });
    }

    if (normalizedTracks.length) {
      for (const trk of normalizedTracks) {
        els.profileTracks.append(
          el('article', { className: 'track-card' }, [
            el('div', { className: 'track-card-head' }, [
              el('span', { className: 'badge badge-indigo', textContent: trk.code }),
              trk.paginas
                ? el('span', { className: 'mono-muted', textContent: `${trk.paginas} págs` })
                : null,
            ]),
            el('h3', { textContent: trk.titulo || trk.code }),
            el('p', { textContent: trk.foco || '—' }),
            trk.palavras_chave.length
              ? el(
                  'div',
                  { className: 'chip-cloud' },
                  trk.palavras_chave.slice(0, 10).map(kw => el('span', { className: 'chip', textContent: cleanText(kw) }))
                )
              : null,
          ])
        );
      }
    } else {
      els.profileTracks.append(el('p', { className: 'muted-sm', textContent: 'Trilhas de CV não informadas.' }));
    }

    // 2. Target Roles
    els.profileTargetRoles.replaceChildren();
    const targetRoles = Array.isArray(profile.cargos_alvo_prioritarios) ? profile.cargos_alvo_prioritarios : [];
    for (const role of targetRoles) {
      els.profileTargetRoles.append(el('li', { className: 'role-item', textContent: cleanText(role) }));
    }
    if (!targetRoles.length) {
      els.profileTargetRoles.append(el('li', { className: 'muted-sm', textContent: 'Nenhum cargo-alvo listado.' }));
    }

    // 3. Non-Evidenced Shield (verify_cv_facts)
    els.profileNonEvidenced.replaceChildren();
    const nonEvidenced = Array.isArray(profile.nao_evidenciado_nao_afirmar)
      ? profile.nao_evidenciado_nao_afirmar
      : [];
    els.profileShieldCount.textContent = `${formatNumber(nonEvidenced.length)} itens`;
    els.profileShieldSubtitle.textContent =
      `Bloqueados contra afirmação indevida pelo verificador automático verify_cv_facts.`;
    for (const item of nonEvidenced) {
      els.profileNonEvidenced.append(el('span', { className: 'chip chip-shield', textContent: cleanText(item) }));
    }

    // 3b. Hard Constraints (restricoes_duras)
    els.profileHardConstraints.replaceChildren();
    const hardConstraints = Array.isArray(profile.restricoes_duras)
      ? profile.restricoes_duras
      : (Array.isArray(profile.hard_constraints_rejeicao) ? profile.hard_constraints_rejeicao : []);
    els.profileConstraintsCount.textContent = `${formatNumber(hardConstraints.length)} regras`;

    if (hardConstraints.length) {
      const frag = document.createDocumentFragment();
      for (const item of hardConstraints) {
        if (!item || typeof item !== 'object') continue;
        const ruleId = cleanText(item.id) || 'regra';
        const ruleDesc = cleanText(item.regra || item.rule) || '—';
        const hasFloor = typeof item.piso_percentual === 'number' && Number.isFinite(item.piso_percentual);
        const headChildren = [
          el('code', {
            className: 'badge badge-coral mono-num',
            textContent: ruleId,
            title: GATE_RULE_LABELS[ruleId] || ruleId,
          }),
        ];
        if (hasFloor) {
          headChildren.push(
            el('span', {
              className: 'badge badge-amber mono-num',
              textContent: `Piso >= ${item.piso_percentual}%`,
            })
          );
        }
        frag.append(
          el('li', { className: 'constraint-item' }, [
            el('div', { className: 'constraint-item-head' }, headChildren),
            el('p', { className: 'constraint-item-rule', textContent: ruleDesc }),
          ])
        );
      }
      els.profileHardConstraints.append(frag);
    } else {
      els.profileHardConstraints.append(
        el('li', { className: 'muted-sm', textContent: 'Nenhuma restrição dura configurada no perfil.' })
      );
    }

    // 4. Evidenced Competencies
    els.profileCompetencies.replaceChildren();
    const compMap = profile.competencias_evidenciadas || {};
    for (const [groupKey, items] of Object.entries(compMap)) {
      if (!Array.isArray(items) || !items.length) continue;
      const groupTitle = COMPETENCY_GROUP_LABELS[groupKey] || groupKey.replace(/_/g, ' ');
      els.profileCompetencies.append(
        el('article', { className: 'comp-group' }, [
          el('h3', { className: 'comp-group-title', textContent: groupTitle }),
          el(
            'div',
            { className: 'chip-cloud' },
            items.map(skill => el('span', { className: 'chip chip-evidence', textContent: cleanText(skill) }))
          ),
        ])
      );
    }

    // 5. Connectors Status Bar
    els.profileConnectors.replaceChildren();
    els.profileConnectors.append(
      el('span', { className: 'badge badge-indigo', textContent: 'todas-as-vagas · somente leitura' })
    );
    const connectorsList = Array.isArray(data && data.connectors)
      ? data.connectors
      : ['gupy_mcp', 'ats_watchlist', 'jobspy', 'remotar', 'devops_brasil'];

    for (const conn of connectorsList) {
      if (typeof conn === 'string') {
        if (normalizeSearch(conn) === 'todas-as-vagas' || normalizeSearch(conn) === 'todas_as_vagas') continue;
        els.profileConnectors.append(el('span', { className: 'badge badge-emerald', textContent: formatSource(conn) }));
      } else if (conn && typeof conn === 'object') {
        const label = cleanText(conn.label || conn.name || conn.id);
        if (normalizeSearch(label).includes('todas-as-vagas')) continue;
        const st = normalizeSearch(conn.status || (conn.available === false ? 'unavailable' : 'active'));
        const badgeCls = (st === 'unavailable' || st === 'error' || st === 'disabled') ? 'badge-amber' : 'badge-emerald';
        els.profileConnectors.append(
          el('span', {
            className: `badge ${badgeCls}`,
            textContent: conn.status ? `${label} · ${conn.status}` : label,
          })
        );
      }
    }

    // 6. Watchlist by ATS
    els.profileWatchlist.replaceChildren();
    const watchlist = (data && data.watchlist && typeof data.watchlist === 'object')
      ? data.watchlist
      : (profile.watchlist || {});
    const atsOrder = [
      { key: 'inhire', title: 'InHire' },
      { key: 'greenhouse', title: 'Greenhouse' },
      { key: 'workday', title: 'Workday' },
      { key: 'oracle', title: 'Oracle Cloud' },
    ];

    for (const ats of atsOrder) {
      const entries = Array.isArray(watchlist[ats.key]) ? watchlist[ats.key] : [];
      const chips = entries.map(entry => {
        if (typeof entry === 'string') {
          return el('span', { className: 'chip', textContent: entry });
        }
        const label = cleanText(entry && (entry.company || entry.name || entry.slug || entry.tenant));
        return el('span', {
          className: 'chip',
          textContent: label || 'Empresa',
          title: cleanText(entry && entry.host) || undefined,
        });
      });

      els.profileWatchlist.append(
        el('article', { className: 'ats-card' }, [
          el('div', { className: 'ats-card-head' }, [
            el('h3', { textContent: ats.title }),
            el('span', { className: 'badge badge-sky mono-num', textContent: formatNumber(entries.length) }),
          ]),
          chips.length
            ? el('div', { className: 'chip-cloud' }, chips)
            : el('p', { className: 'muted-sm', textContent: 'Sem empresas configuradas.' }),
        ])
      );
    }
  }

  // ---------------------------------------------------------------------------
  // Event Binding
  // ---------------------------------------------------------------------------

  function bindEvents() {
    // Theme toggle buttons
    els.themeToggleBtn.addEventListener('click', toggleTheme);
    els.loginThemeToggleBtn.addEventListener('click', toggleTheme);

    // Auth
    els.loginForm.addEventListener('submit', handleLoginSubmit);
    els.logoutBtn.addEventListener('click', handleLogout);

    // Header shortcuts & KPI deep links
    els.quickNewRunBtn.addEventListener('click', () => {
      switchTab('runs');
      els.runWindowDays.focus();
    });
    els.kpiCrmCard.addEventListener('click', () => switchTab('crm'));
    els.kpiAuditCard.addEventListener('click', () => switchTab('audit'));
    els.refreshAllBtn.addEventListener('click', () => loadAllDashboardData(true));

    // Tabs
    for (const btn of els.tabButtons) {
      btn.addEventListener('click', () => switchTab(btn.dataset.tab));
      btn.addEventListener('keydown', handleTabKeydown);
    }

    // Tab 1 filters (server-side /api/jobs query with 250ms debounce on q)
    els.jobsQuery.addEventListener('input', () => {
      window.clearTimeout(state.jobsSearchDebounce);
      state.jobsSearchDebounce = window.setTimeout(() => {
        state.jobsSearchDebounce = null;
        loadJobs();
      }, JOBS_SEARCH_DEBOUNCE_MS);
    });
    for (const control of [els.jobsSection, els.jobsBand, els.jobsTrack, els.jobsCrmStatus, els.jobsSort]) {
      control.addEventListener('change', () => {
        window.clearTimeout(state.jobsSearchDebounce);
        state.jobsSearchDebounce = null;
        loadJobs();
      });
    }
    els.jobsClearFilters.addEventListener('click', () => {
      window.clearTimeout(state.jobsSearchDebounce);
      state.jobsSearchDebounce = null;
      els.jobsQuery.value = '';
      els.jobsSection.value = '';
      els.jobsBand.value = '';
      els.jobsTrack.value = '';
      els.jobsCrmStatus.value = '';
      els.jobsSort.value = 'score';
      loadJobs();
      els.jobsQuery.focus();
    });

    // Tab 2 runs
    els.runConfigForm.addEventListener('submit', handleStartRun);
    els.cancelRunBtn.addEventListener('click', handleCancelRun);
    els.refreshRunsBtn.addEventListener('click', loadRunsHistory);

    // Tab 3 CRM & FTS5
    els.crmCounters.addEventListener('click', event => {
      const btn = event.target.closest('[data-crm-filter]');
      if (!btn) return;
      state.crmFilterStatus = btn.dataset.crmFilter || '';
      for (const pill of els.crmCounters.querySelectorAll('.funnel-pill')) {
        pill.classList.toggle('is-active', pill === btn);
      }
      renderCrmList();
    });
    els.crmFtsForm.addEventListener('submit', handleFtsSearch);
    els.crmFtsClear.addEventListener('click', clearFtsResults);
    els.refreshCrmBtn.addEventListener('click', loadCrmApplications);

    // Tab 4 Audit
    els.gateFilterReset.addEventListener('click', () => {
      state.gateFilterRule = '';
      loadGateAudit('');
    });
    els.refreshAuditBtn.addEventListener('click', loadAuditData);
    els.repostsIncludeRecurring.addEventListener('change', () => {
      state.repostsIncludeRecurring = Boolean(els.repostsIncludeRecurring.checked);
      loadReposts();
    });

    // Modal
    els.crmModalForm.addEventListener('submit', handleCrmModalSubmit);
    els.crmModalCloseBtn.addEventListener('click', closeCrmModal);
    els.crmModalCancelBtn.addEventListener('click', closeCrmModal);
    els.crmModal.addEventListener('click', event => {
      if (event.target === els.crmModal) {
        closeCrmModal();
      }
    });
  }

  // ---------------------------------------------------------------------------
  // Bootstrap
  // ---------------------------------------------------------------------------

  applyTheme(readSavedTheme(), false);
  bindEvents();
  initAuth();
})();
