#!/usr/bin/env python3
"""Hidratacao local read-only e resgate FTS5 a partir do banco SQLite de descricoes."""

from __future__ import annotations

import html
import os
import re
import sqlite3
import sys
import time
import unicodedata
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable

_SRC_DIR = str(Path(__file__).resolve().parent)
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

import dedup_store
import enrichment
import pipeline
import profile_loader


ENV_DESCRIPTIONS_DB = "RADAR_DESCRIPTIONS_DB"
MIN_DESCRIPTION_CHARS = enrichment.MIN_DESCRIPTION_CHARS
TERMINAL_DEAD_STATUSES: frozenset[str] = frozenset(
    {"gone", "removed", "not_found", "http_404", "http_410"}
)
_DEAD_HTTP_404_STATUSES: frozenset[str] = frozenset({"http_404", "http_410"})
_DEAD_HTTP_CODES: frozenset[int] = frozenset({404, 410})

_FETCH_CHUNK_SIZE = 450
_COLLECTOR_PK_CHUNK_SIZE = 150
_MAX_FTS_DOMAIN_TERMS = 18
_MIN_FTS_LIMIT = 1
_MAX_FTS_LIMIT = 500
_RECENCY_BUFFER_DAYS = 2

_CONTENT_KIND_SANITIZE_RE = re.compile(r"[^a-z0-9_-]+")
_HTML_TAG_RE = re.compile(
    r"</?(?:!doctype|html|head|body|p|div|br|li|ul|ol|span|strong|em|b|i|"
    r"h[1-6]|section|article|main|table|tr|td|th|a|header|footer|nav|script|style)\b[^<>]*>",
    re.IGNORECASE,
)
_HORIZONTAL_WS_RE = re.compile(r"[ \t\f\v\u00a0]+")
_EXCESS_NEWLINES_RE = re.compile(r"\n{3,}")

# Scrub patterns built without literal user paths to satisfy repo privacy scans.
_WIN_FILE_URI_SCRUB_RE = re.compile(
    r"file:///[A-Za-z]:[^'\"<>;,:\r\n)]+",
    re.IGNORECASE,
)
_URI_SCRUB_RE = re.compile(r"file://[^\s'\"<>]+", re.IGNORECASE)
_WIN_DRIVE_PATH_SCRUB_RE = re.compile(
    r"(?:\\\\\?\\)?(?<![A-Za-z0-9_])[A-Za-z]:(?:\\{1,2}|/)[^'\"<>;,:\r\n)]+"
)
_UNC_PATH_SCRUB_RE = re.compile(r"\\\\[^'\"<>;,:\r\n)]+")
_WSL_PATH_SCRUB_RE = re.compile(
    r"(?<![A-Za-z0-9_])/mnt/[A-Za-z]/[^'\"<>;,\r\n)]+",
    re.IGNORECASE,
)
_POSIX_PATH_SCRUB_RE = re.compile(
    r"(?<![A-Za-z0-9_.-])/(?:home|Users|opt|var|etc|tmp|srv|mnt|root|private)/[^\s'\"<>]+"
)

_FTS_RESERVED_TOKENS: frozenset[str] = frozenset({"and", "or", "not", "near"})
_FTS_NEAR_OP_RE = re.compile(r"\bnear\s*/\s*\d+\b", re.IGNORECASE)
_FTS_STOPWORDS: frozenset[str] = frozenset(
    {
        "a",
        "ao",
        "aos",
        "as",
        "at",
        "com",
        "da",
        "das",
        "de",
        "do",
        "dos",
        "e",
        "em",
        "for",
        "in",
        "na",
        "nas",
        "no",
        "nos",
        "o",
        "of",
        "on",
        "os",
        "ou",
        "para",
        "por",
        "que",
        "se",
        "sem",
        "the",
        "to",
        "um",
        "uma",
        "with",
    }
)
_FTS_GENERIC_SINGLE_TOKENS: frozenset[str] = frozenset(
    {
        "amplo",
        "analista",
        "aplicacao",
        "aplicacoes",
        "area",
        "atendimento",
        "brasil",
        "cliente",
        "clientes",
        "coordenador",
        "coordenadora",
        "criticas",
        "criticos",
        "dados",
        "direto",
        "especialista",
        "exemplo",
        "foco",
        "gerente",
        "gestao",
        "it",
        "jr",
        "junior",
        "l1",
        "l2",
        "l3",
        "lider",
        "lideranca",
        "mentoria",
        "n1",
        "n2",
        "n3",
        "nacional",
        "operacao",
        "operacional",
        "operacoes",
        "pl",
        "pleno",
        "problemas",
        "processos",
        "projetos",
        "proprios",
        "remote",
        "remota",
        "remoto",
        "senior",
        "servico",
        "servicos",
        "sistema",
        "sistemas",
        "sr",
        "supervisor",
        "supervisora",
        "suporte",
        "tecnica",
        "tecnico",
        "ti",
        "vaga",
        "vagas",
    }
)
_FTS_TRAILING_LEVEL_TOKENS: frozenset[str] = frozenset({"n1", "n2", "n3", "l1", "l2", "l3"})
_ROLE_PREFIX_RE = re.compile(
    r"^(?:analista|especialista|coordenador(?:a)?|supervisor(?:a)?|lider|gerente|tecnico)\s+(?:de|em|para)\s+"
)
_FOCO_PREFIX_RE = re.compile(
    r"^foco\s+(?:(?:amplo|direto|senior|pleno|especialista|operacional)\s+|em\s+)*"
)
_NOISE_PAREN_RE = re.compile(
    r"\b(?:incluindo|projetos\s+proprios|exemplo|pratica\s+direta)\b"
)

_FALLBACK_DOMAIN_TERMS: tuple[str, ...] = (
    "suporte tecnico",
    "suporte n2",
    "sustentacao",
    "application support",
    "technical support",
    "gestao de incidentes",
    "operacoes de cartoes",
    "meios de pagamento",
    "iso 8583",
    "sql",
    "apis rest",
    "itil",
)

# unicode61 strips '%' inside quoted phrases, so "100 remoto" matches "100% remoto".
_REMOTE_FTS_PHRASES: tuple[str, ...] = (
    "100 remoto",
    "100 remota",
    "totalmente remoto",
    "totalmente remota",
    "trabalho remoto",
    "modelo remoto",
    "regime remoto",
    "atuacao remota",
    "vaga remota",
    "home office",
)

_UNSPECIFIED_WORK_MODELS: frozenset[str] = frozenset(
    {
        "",
        "-",
        "indefinido",
        "n/a",
        "na",
        "nao informado",
        "not specified",
        "unknown",
        "unspecified",
    }
)

_EXPLICIT_NON_REMOTE_MARKERS: tuple[str, ...] = (
    "on-site",
    "onsite",
    "presencial",
    "hibrido",
    "hibrida",
    "hybrid",
)

_FULL_REMOTE_DESC_SIGNAL_RE = re.compile(
    r"\b(?:"
    r"100\s*%\s*remot[oa]|"
    r"totalmente\s+remot[oa]|"
    r"trabalho\s+remot[oa]|"
    r"modelo\s+remot[oa]|"
    r"regime\s+remot[oa]|"
    r"atuacao\s+remota|"
    r"vaga\s+remota"
    r")\b"
)
_HOME_OFFICE_DESC_SIGNAL_RE = re.compile(r"\bhome[\s-]+office\b")

_HYBRID_TECH_TERM_RE = re.compile(
    r"\b(?:nuvem|cloud|arquitetura|infraestrutura|ambiente|rede|sistema|banco|dados|solucao|modelo\s+de\s+dados)\s+hibrid[oa]\b"
)
_DESC_HYBRID_ONSITE_RE = re.compile(
    r"\b(?:"
    r"hibrid[oa]|"
    r"presencial\w*|"
    r"on[\s-]?site|"
    r"in[\s-]?office|"
    r"\d+\s*(?:x|dias?)\b[^.\n]{0,25}\b(?:escritorio|presencial\w*)"
    r")\b"
)
_NEGATION_BEFORE_RE = re.compile(
    r"\b(?:"
    r"nao\s+(?:(?:e|eh|sera|exige|exigimos|ha|precisa|requer|trabalhamos|atuamos)\s+)?"
    r"(?:(?:de\s+)?(?:forma|modelo|regime|trabalho|atuacao|atendimento|comparecimento|deslocamento)\s+)?|"
    r"sem\s+(?:necessidade\s+de\s+)?"
    r"(?:(?:ida|idas|comparecimento|deslocamento|trabalho|atuacao|atendimento)\s+)?"
    r")$"
)

# Non-BR US states/DC, Canadian provinces, and foreign ISO codes strictly disjoint from BR UFs.
_FOREIGN_REGION_CODES: tuple[str, ...] = (
    "ab", "ae", "ak", "ar", "at", "az", "bc", "be", "ca", "ch", "co", "cr",
    "ct", "dc", "de", "dk", "ec", "fi", "fl", "ga", "gb", "hi", "ia", "id",
    "il", "in", "it", "jp", "kr", "ks", "ky", "la", "mb", "md", "me", "mi",
    "mn", "mo", "nb", "nc", "nd", "ne", "nh", "nj", "nl", "nm", "no", "ns",
    "nt", "nu", "nv", "ny", "oh", "ok", "on", "or", "ph", "pl", "py", "qc",
    "ri", "sd", "sg", "sk", "tn", "tx", "ut", "va", "ve", "vt", "wa", "wi",
    "wv", "wy", "yt", "za",
)
_FOREIGN_REGION_SUFFIX_RE = re.compile(
    r"(?:[-,/]\s*|\(\s*)(?:"
    + "|".join(_FOREIGN_REGION_CODES)
    + r")(?:\s*\)|\s*$|\s*[-,/])"
)

_GENERIC_BR_CITIES: frozenset[str] = frozenset(
    {
        "",
        "-",
        "br",
        "brasil",
        "brazil",
        "indefinido",
        "n/a",
        "na",
        "nacional",
        "nao informado",
        "not specified",
        "remota",
        "remoto",
        "todo o brasil",
        "unknown",
        "unspecified",
    }
)

_LOCAL_RESCUE_ALLOWED_PB_CITIES: frozenset[str] = frozenset(
    {
        "estado da paraiba",
        "grande joao pessoa",
        "paraiba",
        "paraiba br",
        "paraiba brasil",
        "paraiba brazil",
        "paraiba pb",
        "pb",
        "pb br",
        "pb brasil",
        "pb brazil",
    }
)

_LOCAL_RESCUE_ALLOWED_COMBO_TOKENS: frozenset[str] = frozenset(
    {
        "br",
        "brasil",
        "brazil",
        "da",
        "de",
        "do",
        "estado",
        "nacional",
        "o",
        "paraiba",
        "pb",
        "remota",
        "remoto",
        "todo",
    }
)


def resolve_descriptions_db_path(override: str | Path | None = None) -> str:
    """Resolve o caminho do banco local de descricoes (override explicito vence env)."""
    if override is not None:
        return str(override).strip()
    return os.getenv(ENV_DESCRIPTIONS_DB, "").strip()


def _ascii_lower(value: Any) -> str:
    raw = str(value or "").strip().lower()
    if not raw:
        return ""
    decomposed = unicodedata.normalize("NFKD", raw)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def _safe_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _safe_normalize_url(raw_url: str) -> str:
    """Normaliza URL de forma segura, retornando string vazia para URLs malformadas."""
    try:
        return dedup_store.normalize_url(raw_url)
    except ValueError:
        return ""


def _extract_host_fast(url: str) -> str:
    """Extrai hostname em lowercase sem urlsplit/regex para pre-filtro barato em scans."""
    sep = url.find("://")
    if sep == -1:
        return ""
    start = sep + 3
    end = len(url)
    for delim in ("/", "?", "#"):
        pos = url.find(delim, start)
        if pos != -1 and pos < end:
            end = pos
    authority = url[start:end]
    at_pos = authority.rfind("@")
    if at_pos != -1:
        authority = authority[at_pos + 1 :]
    if authority.startswith("["):
        close_pos = authority.find("]")
        return authority[: close_pos + 1].lower() if close_pos != -1 else ""
    colon_pos = authority.find(":")
    if colon_pos != -1:
        authority = authority[:colon_pos]
    return authority.strip().lower()


def _strip_win_extended_prefix(path: Path) -> Path:
    raw = str(path)
    if raw.startswith("\\\\?\\UNC\\"):
        return Path("\\\\" + raw[8:])
    if raw.startswith("\\\\?\\"):
        return Path(raw[4:])
    return path


def sanitize_error_message(exc_or_msg: Any, db_path: str | Path | None = None) -> str:
    """Sanitiza mensagens de erro removendo caminhos de host, URIs file://, UNC e -wal/-shm."""
    if isinstance(exc_or_msg, BaseException):
        detail = str(exc_or_msg).strip()
        text = f"{type(exc_or_msg).__name__}: {detail}" if detail else type(exc_or_msg).__name__
    else:
        text = str(exc_or_msg or "").strip()

    if db_path is not None:
        raw_path = str(db_path).strip()
        base_candidates: list[str] = []
        if raw_path:
            base_candidates.append(raw_path)
            try:
                p = Path(raw_path)
                base_candidates.append(str(p))
                resolved_raw = p.resolve(strict=False)
                resolved = _strip_win_extended_prefix(resolved_raw)
                for path_obj in (resolved_raw, resolved, resolved.parent):
                    base_candidates.append(str(path_obj))
                    base_candidates.append(path_obj.as_posix())
                    try:
                        base_candidates.append(path_obj.as_uri())
                    except ValueError:
                        pass
            except (OSError, ValueError):
                pass

        scrub_targets: set[str] = set()
        for cand in base_candidates:
            cleaned_cand = cand.strip()
            if not cleaned_cand:
                continue
            scrub_targets.add(cleaned_cand)
            scrub_targets.add(f"{cleaned_cand}-wal")
            scrub_targets.add(f"{cleaned_cand}-shm")

        for cand in sorted(scrub_targets, key=len, reverse=True):
            text = re.sub(re.escape(cand), "<db>", text, flags=re.IGNORECASE)

    text = _WIN_FILE_URI_SCRUB_RE.sub("<uri>", text)
    text = _URI_SCRUB_RE.sub("<uri>", text)
    text = _WIN_DRIVE_PATH_SCRUB_RE.sub("<path>", text)
    text = _UNC_PATH_SCRUB_RE.sub("<path>", text)
    text = _WSL_PATH_SCRUB_RE.sub("<path>", text)
    text = _POSIX_PATH_SCRUB_RE.sub("<path>", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:180]


_sanitize_error_message = sanitize_error_message


def _close_quietly(conn: sqlite3.Connection | None) -> None:
    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass


def _wal_is_absent_or_empty(resolved: Path) -> bool:
    """Retorna True somente se o arquivo -wal nao existir ou estiver vazio (0 bytes)."""
    wal_path = Path(f"{resolved}-wal")
    try:
        return (not wal_path.exists()) or wal_path.stat().st_size == 0
    except OSError:
        return False


def _open_readonly_db(db_path: str | Path) -> tuple[sqlite3.Connection | None, str]:
    """Abre o SQLite estritamente em modo read-only, sem nunca criar o arquivo.

    Em montagens somente leitura (ex.: ProtectHome=read-only) de um banco WAL ja com
    checkpoint limpo (sem -shm/-wal), '?mode=ro' falha com OperationalError ao tentar
    criar -shm. Nesse caso exato — e somente se -wal estiver ausente ou com 0 bytes —
    faz fallback seguro para '?mode=ro&immutable=1'.
    """
    raw_str = str(db_path or "").strip()
    if not raw_str:
        return None, ""
    try:
        path = Path(raw_str)
        if not path.is_file():
            return None, "database_not_found"
        resolved = _strip_win_extended_prefix(path.resolve())
        base_uri = resolved.as_uri()
    except (OSError, ValueError) as exc:
        return None, sanitize_error_message(exc, db_path=raw_str)

    def _connect_and_probe(uri: str) -> sqlite3.Connection:
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
        try:
            conn.execute("PRAGMA query_only = ON")
            conn.execute("PRAGMA busy_timeout = 5000")
            conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
            return conn
        except Exception:
            _close_quietly(conn)
            raise

    try:
        return _connect_and_probe(f"{base_uri}?mode=ro"), ""
    except sqlite3.OperationalError as primary_exc:
        if _wal_is_absent_or_empty(resolved):
            try:
                return _connect_and_probe(f"{base_uri}?mode=ro&immutable=1"), ""
            except (sqlite3.Error, OSError):
                pass
        return None, sanitize_error_message(primary_exc, db_path=raw_str)
    except (sqlite3.Error, OSError) as exc:
        return None, sanitize_error_message(exc, db_path=raw_str)


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type IN ('table', 'view') AND name = ? LIMIT 1",
        (table_name,),
    ).fetchone()
    return row is not None


def _clean_description_text(raw: Any, *, max_description_len: int = 30000) -> str:
    text = str(raw or "")
    if not text.strip():
        return ""

    if _HTML_TAG_RE.search(text):
        cleaned = enrichment.clean_html_text(text)
    else:
        unescaped = html.unescape(text)
        if _HTML_TAG_RE.search(unescaped):
            cleaned = enrichment.clean_html_text(unescaped)
        else:
            normalized = unescaped.replace("\r\n", "\n").replace("\r", "\n")
            lines = [
                _HORIZONTAL_WS_RE.sub(" ", line).strip()
                for line in normalized.split("\n")
            ]
            cleaned = _EXCESS_NEWLINES_RE.sub("\n\n", "\n".join(lines)).strip()

    if max_description_len > 0 and len(cleaned) > max_description_len:
        return cleaned[:max_description_len]
    return cleaned


def _format_local_db_method(content_kind: Any) -> str:
    raw = _ascii_lower(content_kind)
    if not raw:
        return "local-db"
    sanitized = _CONTENT_KIND_SANITIZE_RE.sub("-", raw).strip("-_")
    sanitized = sanitized[:24].rstrip("-_")
    if not sanitized:
        return "local-db"
    return f"local-db:{sanitized}"


def _candidate_job_uids(job: dict[str, Any]) -> list[str]:
    uids: list[str] = []
    seen: set[str] = set()

    def _add(val: str) -> None:
        cleaned = val.strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            uids.append(cleaned)

    explicit_uid = str(job.get("job_uid") or "").strip()
    if explicit_uid:
        _add(explicit_uid)

    source = str(job.get("source") or job.get("portal") or "").strip()
    native_id = str(job.get("native_id") or job.get("id") or job.get("job_id") or "").strip()
    url = str(job.get("url") or "").strip()

    if source:
        sources = [source]
        lower_source = source.lower()
        if lower_source != source:
            sources.append(lower_source)
        for src in sources:
            if native_id:
                _add(f"{src}:{native_id}")
            if url:
                _add(f"{src}:{url}")

    return uids


def _is_terminal_dead(status_lower: str, http_status: int | None) -> bool:
    return (status_lower in TERMINAL_DEAD_STATUSES) or (http_status in _DEAD_HTTP_CODES)


def _meta_rank(meta: tuple[str, str, int | None, str, str]) -> tuple[int, str, str]:
    job_uid, status_lower, http_status, fetched_at, _content_kind = meta
    if status_lower == "fetched":
        status_rank = 2
    elif _is_terminal_dead(status_lower, http_status):
        status_rank = 1
    else:
        status_rank = 0
    return (status_rank, fetched_at, job_uid)


def _update_best_meta(
    mapping: dict[str, tuple[str, str, int | None, str, str]],
    key: str,
    candidate: tuple[str, str, int | None, str, str],
) -> None:
    existing = mapping.get(key)
    if existing is None or _meta_rank(candidate) > _meta_rank(existing):
        mapping[key] = candidate


def _apply_score_fn(
    job: dict[str, Any],
    score_fn: Callable[[dict[str, Any], dict[str, Any] | None], Any] | None,
    profile: dict[str, Any] | None,
) -> None:
    if score_fn is None:
        return
    result = score_fn(job, profile)
    if (
        isinstance(result, tuple)
        and len(result) == 2
        and isinstance(result[0], (int, float))
        and not isinstance(result[0], bool)
        and isinstance(result[1], list)
    ):
        job["score"], job["reasons"] = result[0], result[1]


def hydrate_jobs_from_description_db(
    jobs: list[dict[str, Any]],
    db_path: str | Path | None,
    *,
    score_fn: Callable[[dict[str, Any], dict[str, Any] | None], Any] | None = None,
    profile: dict[str, Any] | None = None,
    min_description_len: int = MIN_DESCRIPTION_CHARS,
    max_description_len: int = 30000,
) -> dict[str, Any]:
    """Hidrata descricoes e marca vagas mortas a partir do SQLite local em modo read-only."""
    raw_db_path = str(db_path).strip() if db_path is not None else ""
    if not raw_db_path:
        return {
            "enabled": False,
            "available": False,
            "scanned_targets": 0,
            "matched": 0,
            "hydrated": 0,
            "marked_dead": 0,
            "collector_cache_hits": 0,
            "elapsed_seconds": 0.0,
            "error": "",
        }

    started = time.monotonic()

    def _stats(
        *,
        available: bool,
        scanned_targets: int = 0,
        matched: int = 0,
        hydrated: int = 0,
        marked_dead: int = 0,
        collector_cache_hits: int = 0,
        error: str = "",
    ) -> dict[str, Any]:
        return {
            "enabled": True,
            "available": available,
            "scanned_targets": scanned_targets,
            "matched": matched,
            "hydrated": hydrated,
            "marked_dead": marked_dead,
            "collector_cache_hits": collector_cache_hits,
            "elapsed_seconds": round(max(0.0, time.monotonic() - started), 4),
            "error": error,
        }

    conn, open_error = _open_readonly_db(raw_db_path)
    if conn is None:
        return _stats(available=False, error=open_error)

    try:
        if not _table_exists(conn, "job_descriptions"):
            return _stats(available=False, error="missing_table:job_descriptions")

        targets: list[dict[str, Any]] = []
        target_keys: list[tuple[list[str], str, str]] = []
        target_uids: set[str] = set()
        target_exact_urls: set[str] = set()
        target_norm_urls: set[str] = set()
        target_hosts: set[str] = set()
        allow_unhosted_norm = False

        for job in jobs:
            if not isinstance(job, dict):
                continue
            raw_url = str(job.get("url") or "").strip()
            if not raw_url:
                continue
            if job.get("liveness_status") in enrichment.DEAD_LIVENESS_STATUSES:
                continue
            if len(str(job.get("description") or "")) >= min_description_len:
                continue

            uids = _candidate_job_uids(job)
            url_norm = _safe_normalize_url(raw_url)
            host = _extract_host_fast(raw_url)
            targets.append(job)
            target_keys.append((uids, raw_url, url_norm))
            target_uids.update(uids)
            target_exact_urls.add(raw_url)
            if url_norm:
                target_norm_urls.add(url_norm)
                if host:
                    target_hosts.add(host)
                else:
                    allow_unhosted_norm = True

        if not targets:
            return _stats(available=True, scanned_targets=0)

        # Pass 1: pre-description columns ONLY (job_uid, url) to avoid overflow-page reads.
        matched_uids: set[str] = set()
        cursor = conn.execute("SELECT job_uid, url FROM job_descriptions")
        for row_uid, row_url in cursor:
            uid_str = str(row_uid or "").strip()
            if not uid_str:
                continue
            if uid_str in target_uids:
                matched_uids.add(uid_str)
                continue
            url_str = str(row_url or "").strip()
            if not url_str:
                continue
            if url_str in target_exact_urls:
                matched_uids.add(uid_str)
                continue
            if target_norm_urls:
                row_host = _extract_host_fast(url_str)
                if (row_host and row_host in target_hosts) or (not row_host and allow_unhosted_norm):
                    url_norm = _safe_normalize_url(url_str)
                    if url_norm and url_norm in target_norm_urls:
                        matched_uids.add(uid_str)

        # Pass 2: PK batch fetch in chunks of 450 ONLY for matched UIDs.
        best_by_uid: dict[str, tuple[str, str, int | None, str, str]] = {}
        best_by_exact_url: dict[str, tuple[str, str, int | None, str, str]] = {}
        best_by_norm_url: dict[str, tuple[str, str, int | None, str, str]] = {}
        descriptions_by_uid: dict[str, str] = {}

        if matched_uids:
            sorted_uids = sorted(matched_uids)
            for start in range(0, len(sorted_uids), _FETCH_CHUNK_SIZE):
                chunk = sorted_uids[start : start + _FETCH_CHUNK_SIZE]
                placeholders = ", ".join("?" for _ in chunk)
                rows = conn.execute(
                    f"SELECT job_uid, url, status, http_status, fetched_at, content_kind, description "
                    f"FROM job_descriptions WHERE job_uid IN ({placeholders})",
                    chunk,
                )
                for (
                    row_uid,
                    row_url,
                    row_status,
                    row_http_status,
                    row_fetched_at,
                    row_content_kind,
                    row_desc,
                ) in rows:
                    uid_str = str(row_uid or "").strip()
                    url_str = str(row_url or "").strip()
                    status_lower = str(row_status or "").strip().lower()
                    meta = (
                        uid_str,
                        status_lower,
                        _safe_int(row_http_status),
                        str(row_fetched_at or "").strip(),
                        str(row_content_kind or "").strip(),
                    )
                    if uid_str and uid_str in target_uids:
                        _update_best_meta(best_by_uid, uid_str, meta)
                    if url_str and url_str in target_exact_urls:
                        _update_best_meta(best_by_exact_url, url_str, meta)
                    if url_str and target_norm_urls:
                        url_norm = _safe_normalize_url(url_str)
                        if url_norm and url_norm in target_norm_urls:
                            _update_best_meta(best_by_norm_url, url_norm, meta)
                    if status_lower == "fetched" and uid_str and row_desc:
                        descriptions_by_uid[uid_str] = str(row_desc)

        # Resolve best metadata match per target job
        target_matches: list[tuple[str, str, int | None, str, str] | None] = []
        for uids, raw_url, url_norm in target_keys:
            best_meta: tuple[str, str, int | None, str, str] | None = None
            best_key: tuple[int, str, int, str] | None = None

            def _consider(
                cand: tuple[str, str, int | None, str, str] | None,
                specificity: int,
            ) -> None:
                nonlocal best_meta, best_key
                if cand is None:
                    return
                status_rank, fetched_at_val, uid_val = _meta_rank(cand)
                cand_key = (status_rank, fetched_at_val, specificity, uid_val)
                if best_key is None or cand_key > best_key:
                    best_meta = cand
                    best_key = cand_key

            for uid in uids:
                _consider(best_by_uid.get(uid), 3)
            _consider(best_by_exact_url.get(raw_url), 2)
            if url_norm:
                _consider(best_by_norm_url.get(url_norm), 1)

            target_matches.append(best_meta)

        matched_target_indices: set[int] = set()
        resolved_target_indices: set[int] = set()
        hydrated = 0
        marked_dead = 0
        collector_cache_hits = 0

        for idx, (job, meta) in enumerate(zip(targets, target_matches)):
            if meta is None:
                continue
            uid_str, status_lower, http_status, fetched_at, content_kind = meta
            matched_target_indices.add(idx)

            if status_lower == "fetched":
                cleaned = _clean_description_text(
                    descriptions_by_uid.get(uid_str, ""),
                    max_description_len=max_description_len,
                )
                if len(cleaned) >= min_description_len:
                    job["description"] = cleaned
                    job["description_length"] = len(cleaned)
                    job["enrichment_status"] = "enriched"
                    job["enrichment_method"] = _format_local_db_method(content_kind)
                    job["enrichment_attempts"] = max(1, int(job.get("enrichment_attempts") or 0))
                    job["liveness_status"] = "cached"
                    job["description_cached_at"] = fetched_at
                    _apply_score_fn(job, score_fn, profile)
                    hydrated += 1
                    resolved_target_indices.add(idx)
                continue

            if _is_terminal_dead(status_lower, http_status):
                is_http_404 = (
                    status_lower in _DEAD_HTTP_404_STATUSES
                    or http_status in _DEAD_HTTP_CODES
                )
                status_label = status_lower or (
                    f"http_{http_status}" if http_status is not None else "dead"
                )
                job["liveness_status"] = "dead_http_404" if is_http_404 else "dead_soft_404"
                job["enrichment_status"] = (
                    "closed_http_404" if is_http_404 else "closed_soft_404"
                )
                job["enrichment_method"] = "local-db"
                job["enrichment_attempts"] = max(1, int(job.get("enrichment_attempts") or 0))
                job["liveness_span"] = f"local-db:{status_label}"
                job["liveness_reason"] = f"local_db_status:{status_label}"
                job["is_active"] = False
                if http_status is not None:
                    job["http_status"] = int(http_status)
                marked_dead += 1
                resolved_target_indices.add(idx)

        # Pass 3: optional collector_description_cache fallback (covering PK scan + PK batch fetch)
        remaining_indices = [
            idx for idx in range(len(targets)) if idx not in resolved_target_indices
        ]
        if remaining_indices and _table_exists(conn, "collector_description_cache"):
            rem_exact_urls: set[str] = set()
            rem_norm_urls: set[str] = set()
            rem_hosts: set[str] = set()
            rem_allow_unhosted = False
            for idx in remaining_indices:
                _uids, raw_url, url_norm = target_keys[idx]
                rem_exact_urls.add(raw_url)
                if url_norm:
                    rem_norm_urls.add(url_norm)
                    host = _extract_host_fast(raw_url)
                    if host:
                        rem_hosts.add(host)
                    else:
                        rem_allow_unhosted = True

            try:
                matched_pk_keys: list[tuple[str, str, str]] = []
                pk_cursor = conn.execute(
                    "SELECT source, native_id, url FROM collector_description_cache"
                )
                for row_source, row_native_id, row_url in pk_cursor:
                    raw_row_url = str(row_url or "")
                    url_str = raw_row_url.strip()
                    if not url_str:
                        continue
                    if url_str in rem_exact_urls:
                        matched_pk_keys.append(
                            (str(row_source or ""), str(row_native_id or ""), raw_row_url)
                        )
                        continue
                    if rem_norm_urls:
                        row_host = _extract_host_fast(url_str)
                        if (row_host and row_host in rem_hosts) or (
                            not row_host and rem_allow_unhosted
                        ):
                            url_norm = _safe_normalize_url(url_str)
                            if url_norm and url_norm in rem_norm_urls:
                                matched_pk_keys.append(
                                    (
                                        str(row_source or ""),
                                        str(row_native_id or ""),
                                        raw_row_url,
                                    )
                                )

                cache_by_exact: dict[str, tuple[str, str]] = {}
                cache_by_norm: dict[str, tuple[str, str]] = {}

                for start in range(0, len(matched_pk_keys), _COLLECTOR_PK_CHUNK_SIZE):
                    chunk = matched_pk_keys[start : start + _COLLECTOR_PK_CHUNK_SIZE]
                    values_sql = ", ".join("(?, ?, ?)" for _ in chunk)
                    params: list[str] = []
                    for src_val, nid_val, url_val in chunk:
                        params.extend((src_val, nid_val, url_val))
                    rows = conn.execute(
                        "SELECT url, description, seen_at FROM collector_description_cache "
                        f"WHERE (source, native_id, url) IN (VALUES {values_sql})",
                        params,
                    )
                    for row_url, row_desc, row_seen_at in rows:
                        url_str = str(row_url or "").strip()
                        if not url_str or not row_desc:
                            continue
                        cleaned = _clean_description_text(
                            row_desc,
                            max_description_len=max_description_len,
                        )
                        if len(cleaned) < min_description_len:
                            continue
                        seen_str = str(row_seen_at or "").strip()
                        cand = (seen_str, cleaned)

                        if url_str in rem_exact_urls:
                            prev = cache_by_exact.get(url_str)
                            if prev is None or (cand[0], len(cand[1])) > (prev[0], len(prev[1])):
                                cache_by_exact[url_str] = cand
                        if rem_norm_urls:
                            url_norm = _safe_normalize_url(url_str)
                            if url_norm and url_norm in rem_norm_urls:
                                prev = cache_by_norm.get(url_norm)
                                if prev is None or (cand[0], len(cand[1])) > (
                                    prev[0],
                                    len(prev[1]),
                                ):
                                    cache_by_norm[url_norm] = cand

                for idx in remaining_indices:
                    _uids, raw_url, url_norm = target_keys[idx]
                    hit = cache_by_exact.get(raw_url)
                    if hit is None and url_norm:
                        hit = cache_by_norm.get(url_norm)
                    if hit is None:
                        continue

                    seen_str, cleaned = hit
                    job = targets[idx]
                    job["description"] = cleaned
                    job["description_length"] = len(cleaned)
                    job["enrichment_status"] = "enriched"
                    job["enrichment_method"] = "local-db:collector-cache"
                    job["enrichment_attempts"] = max(1, int(job.get("enrichment_attempts") or 0))
                    job["liveness_status"] = "cached"
                    job["description_cached_at"] = seen_str
                    _apply_score_fn(job, score_fn, profile)
                    hydrated += 1
                    collector_cache_hits += 1
                    matched_target_indices.add(idx)
            except sqlite3.Error:
                pass

        return _stats(
            available=True,
            scanned_targets=len(targets),
            matched=len(matched_target_indices),
            hydrated=hydrated,
            marked_dead=marked_dead,
            collector_cache_hits=collector_cache_hits,
            error="",
        )
    except (sqlite3.Error, OSError) as exc:
        return _stats(
            available=False,
            error=sanitize_error_message(exc, db_path=raw_db_path),
        )
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _sanitize_fts_term(raw: Any, *, allow_generic: bool = False) -> str:
    """Normaliza termo para FTS5 seguro (apenas alfanumericos ASCII e espacos)."""
    normed = _ascii_lower(raw)
    if not normed:
        return ""
    normed = _FTS_NEAR_OP_RE.sub(" ", normed)
    cleaned = re.sub(r"[^a-z0-9]+", " ", normed).strip()
    if not cleaned:
        return ""

    tokens = [tok for tok in cleaned.split() if tok and tok not in _FTS_RESERVED_TOKENS]
    if not tokens:
        return ""

    # Trim trailing standalone level markers (n2/n3) when phrase already has >= 2 domain words.
    while len(tokens) >= 3 and tokens[-1] in _FTS_TRAILING_LEVEL_TOKENS:
        tokens.pop()

    if len(tokens) > 3:
        tokens = tokens[:3]

    phrase = " ".join(tokens).strip()
    if len(phrase) < 2 or phrase.isdigit():
        return ""

    if len(tokens) == 1:
        tok = tokens[0]
        if tok in _FTS_STOPWORDS:
            return ""
        if not allow_generic:
            if len(tok) < 3 or tok in _FTS_GENERIC_SINGLE_TOKENS:
                return ""
        return tok

    if all(tok in _FTS_STOPWORDS for tok in tokens):
        return ""
    return phrase


def _extract_terms_from_text(entry: Any, *, is_role: bool = False) -> list[str]:
    normed = _ascii_lower(entry)
    if not normed:
        return []
    normed = _FTS_NEAR_OP_RE.sub(" ", normed)

    outside = re.sub(r"\([^)]*\)", " ", normed)
    chunks: list[str] = [outside]
    for paren in re.findall(r"\(([^)]*)\)", normed):
        if _NOISE_PAREN_RE.search(paren):
            continue
        cleaned_paren = _FOCO_PREFIX_RE.sub("", paren.strip()).strip()
        if cleaned_paren:
            chunks.append(cleaned_paren)

    extracted: list[str] = []
    for chunk in chunks:
        for seg in re.split(r"[|/,;&]+|\s+[-–—]\s+", chunk):
            cleaned_seg = re.sub(r"[^a-z0-9]+", " ", seg).strip()
            if not cleaned_seg:
                continue
            cleaned_seg = _FOCO_PREFIX_RE.sub("", cleaned_seg).strip()
            if is_role:
                cleaned_seg = _ROLE_PREFIX_RE.sub("", cleaned_seg).strip()
            if not cleaned_seg:
                continue

            words = cleaned_seg.split()
            if len(words) > 3 and " e " in f" {cleaned_seg} ":
                subparts = [p.strip() for p in re.split(r"\be\b", cleaned_seg) if p.strip()]
            else:
                subparts = [cleaned_seg]

            for part in subparts:
                term = _sanitize_fts_term(part)
                if term:
                    extracted.append(term)
    return extracted


def _extract_profile_domain_terms(profile: dict[str, Any] | None) -> list[str]:
    if not isinstance(profile, dict) or not profile:
        return list(_FALLBACK_DOMAIN_TERMS[:_MAX_FTS_DOMAIN_TERMS])

    terms: list[str] = []

    def _add_term(term: str, limit: int = _MAX_FTS_DOMAIN_TERMS) -> bool:
        if not term:
            return False
        padded = f" {term} "
        for existing in terms:
            if existing == term or f" {existing} " in padded:
                return False
        # Replace strictly narrower terms subsumed by this broader term.
        subsumed = [existing for existing in terms if padded in f" {existing} "]
        if subsumed:
            terms[:] = [existing for existing in terms if existing not in subsumed]
        if len(terms) >= limit:
            return False
        terms.append(term)
        return True

    # Tier 1: cargos_alvo_prioritarios (or legacy titulos_prioritarios)
    cargos = profile.get("cargos_alvo_prioritarios")
    if not isinstance(cargos, list) or not cargos:
        cargos = profile.get("titulos_prioritarios")
    if isinstance(cargos, list):
        for cargo in cargos:
            for term in _extract_terms_from_text(cargo, is_role=True):
                _add_term(term, limit=10)
                if len(terms) >= 10:
                    break
            if len(terms) >= 10:
                break

    # Tier 2: trilhas_cv (titulo / foco)
    tracks = profile_loader.get_cv_tracks(profile)
    if tracks:
        tier2_limit = min(_MAX_FTS_DOMAIN_TERMS, len(terms) + 3)
        for code in ("A", "B", "C"):
            track = tracks.get(code)
            if not isinstance(track, dict):
                continue
            for field_name in ("titulo", "foco"):
                for term in _extract_terms_from_text(track.get(field_name), is_role=True):
                    _add_term(term, limit=tier2_limit)
                    if len(terms) >= tier2_limit:
                        break
                if len(terms) >= tier2_limit:
                    break
            if len(terms) >= tier2_limit:
                break

    # Tier 3: competencias_evidenciadas (round-robin across groups) or legacy competencias_prioritarias
    comp = profile.get("competencias_evidenciadas")
    if isinstance(comp, dict) and comp:
        groups = [items for items in comp.values() if isinstance(items, list) and items]
        max_len = max((len(g) for g in groups), default=0)
        for idx in range(max_len):
            for group in groups:
                if idx >= len(group):
                    continue
                for term in _extract_terms_from_text(group[idx], is_role=False):
                    _add_term(term, limit=_MAX_FTS_DOMAIN_TERMS)
                    if len(terms) >= _MAX_FTS_DOMAIN_TERMS:
                        break
                if len(terms) >= _MAX_FTS_DOMAIN_TERMS:
                    break
            if len(terms) >= _MAX_FTS_DOMAIN_TERMS:
                break
    elif isinstance(profile.get("competencias_prioritarias"), list):
        for item in profile["competencias_prioritarias"]:
            for term in _extract_terms_from_text(item, is_role=False):
                _add_term(term, limit=_MAX_FTS_DOMAIN_TERMS)
                if len(terms) >= _MAX_FTS_DOMAIN_TERMS:
                    break
            if len(terms) >= _MAX_FTS_DOMAIN_TERMS:
                break

    if not terms:
        return list(_FALLBACK_DOMAIN_TERMS[:_MAX_FTS_DOMAIN_TERMS])
    return terms[:_MAX_FTS_DOMAIN_TERMS]


def build_fts_rescue_queries(
    profile: dict[str, Any] | None,
    local_cities: tuple[str, ...] = ("joao pessoa", "cabedelo", "bayeux", "santa rita"),
) -> dict[str, str]:
    """Monta queries FTS5 sanitizadas e limitadas para resgate remoto_br e grande_joao_pessoa."""
    domain_terms = _extract_profile_domain_terms(profile)

    clean_cities: list[str] = []
    seen_cities: set[str] = set()
    for city in local_cities or ():
        sanitized = _sanitize_fts_term(city, allow_generic=True)
        if sanitized and sanitized not in seen_cities:
            seen_cities.add(sanitized)
            clean_cities.append(sanitized)

    if not clean_cities:
        clean_cities = list(profile_loader.DEFAULT_LOCAL_CITIES)

    domain_clause = "(" + " OR ".join(f'"{term}"' for term in domain_terms) + ")"
    remote_clause = "(" + " OR ".join(f'"{term}"' for term in _REMOTE_FTS_PHRASES) + ")"
    local_clause = "(" + " OR ".join(f'"{city}"' for city in clean_cities) + ")"

    return {
        "remoto_br": f"{domain_clause} AND {remote_clause}",
        "grande_joao_pessoa": f"{domain_clause} AND {local_clause}",
    }


def _clamp_fts_limit(limit: int, default: int = 100) -> int:
    try:
        value = int(limit)
    except (TypeError, ValueError):
        value = default
    return max(_MIN_FTS_LIMIT, min(_MAX_FTS_LIMIT, value))


def _query_descriptions_fts_on_conn(
    conn: sqlite3.Connection,
    fts_query: str,
    *,
    limit: int = 100,
    only_fetched: bool = True,
    min_last_seen_at: str | None = None,
) -> list[dict[str, Any]]:
    query_str = str(fts_query or "").strip()
    if not query_str:
        return []

    clamped_limit = _clamp_fts_limit(limit)
    where_clauses = ["job_descriptions_fts MATCH ?"]
    params: list[Any] = [query_str]

    if only_fetched:
        where_clauses.append("d.status = 'fetched'")
    if min_last_seen_at:
        where_clauses.append("(d.last_seen_at = '' OR d.last_seen_at >= ?)")
        params.append(min_last_seen_at)
    params.append(clamped_limit)

    # Rank only job_uid + bm25 inside CTE (without loading d.description into temp sort B-tree),
    # then fetch d.description in the outer PK join only for the <= limit winners.
    sql = (
        "WITH ranked AS ("
        " SELECT job_descriptions_fts.job_uid AS job_uid,"
        " bm25(job_descriptions_fts) AS rank_score"
        " FROM job_descriptions_fts"
        " JOIN job_descriptions d ON d.job_uid = job_descriptions_fts.job_uid"
        " WHERE " + " AND ".join(where_clauses) +
        " ORDER BY rank_score"
        " LIMIT ?"
        ") "
        "SELECT d.job_uid, d.source, d.title, d.company, d.url,"
        " d.description, d.content_kind, d.status, d.fetched_at, ranked.rank_score "
        "FROM ranked "
        "JOIN job_descriptions d ON d.job_uid = ranked.job_uid"
    )

    rows = conn.execute(sql, params).fetchall()
    rows.sort(key=lambda r: float(r[9]) if r[9] is not None else 0.0)

    results: list[dict[str, Any]] = []
    for (
        job_uid,
        source,
        title,
        company,
        url,
        description,
        content_kind,
        status,
        fetched_at,
        _rank_score,
    ) in rows:
        results.append(
            {
                "job_uid": str(job_uid or ""),
                "source": str(source or ""),
                "title": str(title or ""),
                "company": str(company or ""),
                "url": str(url or ""),
                "description": str(description or ""),
                "content_kind": str(content_kind or ""),
                "status": str(status or ""),
                "fetched_at": str(fetched_at or ""),
            }
        )
    return results


def search_descriptions_fts(
    db_path: str | Path | None,
    fts_query: str,
    *,
    limit: int = 100,
    only_fetched: bool = True,
) -> list[dict[str, Any]]:
    """Consulta job_descriptions_fts em modo read-only com BM25 e falha limpa."""
    raw_db_path = str(db_path).strip() if db_path is not None else ""
    query_str = str(fts_query or "").strip()
    if not raw_db_path or not query_str:
        return []

    conn, _open_error = _open_readonly_db(raw_db_path)
    if conn is None:
        return []

    try:
        if not (
            _table_exists(conn, "job_descriptions_fts")
            and _table_exists(conn, "job_descriptions")
        ):
            return []
        return _query_descriptions_fts_on_conn(
            conn,
            query_str,
            limit=limit,
            only_fetched=only_fetched,
        )
    except (sqlite3.Error, OSError):
        return []
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _has_foreign_location_marker(text_norm: str) -> bool:
    if not text_norm:
        return False
    if pipeline._FOREIGN_ISO_SUFFIX_RE.search(text_norm):
        return True
    if _FOREIGN_REGION_SUFFIX_RE.search(text_norm):
        return True
    for marker in pipeline._FOREIGN_LOCATION_MARKERS:
        if re.search(rf"\b{re.escape(marker)}\b", text_norm):
            return True
    return False


def _has_non_negated_hybrid_or_onsite(desc_norm: str) -> bool:
    if not desc_norm:
        return False
    scrubbed = _HYBRID_TECH_TERM_RE.sub(" ", desc_norm)
    for match in _DESC_HYBRID_ONSITE_RE.finditer(scrubbed):
        start = match.start()
        prefix = scrubbed[max(0, start - 60) : start]
        clause_prefix = re.split(r"[.!?;:\n]", prefix)[-1]
        if _NEGATION_BEFORE_RE.search(clause_prefix):
            continue
        return True
    return False


def _is_eligible_for_remote_rescue(job: dict[str, Any], cleaned_desc: str) -> bool:
    if not pipeline._is_brazil_eligible(job):
        return False

    work_model_norm = pipeline.norm(job.get("work_model", ""))
    if work_model_norm not in _UNSPECIFIED_WORK_MODELS:
        return False

    city_norm = pipeline.norm(job.get("city", ""))
    combined_meta = pipeline.norm(
        f"{job.get('work_model', '')} {job.get('city', '')} {job.get('title', '')}"
    )
    if pipeline._HYBRID_ONSITE_RE.search(combined_meta):
        return False
    for marker in _EXPLICIT_NON_REMOTE_MARKERS:
        if marker in combined_meta:
            return False

    if _has_foreign_location_marker(city_norm):
        return False

    desc_norm = pipeline.norm(cleaned_desc)
    if _has_non_negated_hybrid_or_onsite(desc_norm):
        return False

    if _FULL_REMOTE_DESC_SIGNAL_RE.search(desc_norm):
        return True

    city_clean = re.sub(r"[^a-z0-9]+", " ", city_norm).strip()
    if city_clean in _GENERIC_BR_CITIES:
        return bool(_HOME_OFFICE_DESC_SIGNAL_RE.search(desc_norm))
    return False


def _city_allowed_for_local_rescue(city_norm: str, local_cities: tuple[str, ...]) -> bool:
    if not city_norm:
        return True

    if pipeline._NON_PB_UF_SUFFIX_RE.search(city_norm):
        return False
    for state_name in pipeline._NON_PB_STATE_NAMES:
        if re.search(rf"\b{re.escape(state_name)}\b", city_norm):
            return False
    if _has_foreign_location_marker(city_norm):
        return False
    if pipeline._SANTA_RITA_OTHER_RE.search(city_norm):
        return False

    city_clean = re.sub(r"[^a-z0-9]+", " ", city_norm).strip()
    if city_clean in _GENERIC_BR_CITIES or city_clean in _LOCAL_RESCUE_ALLOWED_PB_CITIES:
        return True

    tokens = set(city_clean.split())
    if tokens and tokens.issubset(_LOCAL_RESCUE_ALLOWED_COMBO_TOKENS):
        return True

    sanitized_city = pipeline._SANTA_RITA_OTHER_RE.sub(" ", city_norm)
    for city in local_cities:
        city_key = pipeline.norm(city)
        if not city_key:
            continue
        target = sanitized_city if city_key == "santa rita" else city_norm
        if re.search(rf"\b{re.escape(city_key)}\b", target):
            return True

    return False


def _is_eligible_for_local_rescue(
    job: dict[str, Any],
    cleaned_desc: str,
    local_cities: tuple[str, ...],
) -> bool:
    if not pipeline._is_brazil_eligible(job):
        return False

    state_norm = pipeline.norm(job.get("state", ""))
    if state_norm and state_norm not in {"pb", "paraiba"}:
        return False

    city_norm = pipeline.norm(job.get("city", ""))
    if not _city_allowed_for_local_rescue(city_norm, local_cities):
        return False

    candidate_text = pipeline.norm(f"{job.get('title', '')} {cleaned_desc}")
    if not candidate_text:
        return False

    # Exclude non-PB "Santa Rita do/da/de/d ..." (e.g. Santa Rita do Sapucai - MG)
    sanitized_text = pipeline._SANTA_RITA_OTHER_RE.sub(" ", candidate_text)

    for city in local_cities:
        city_key = pipeline.norm(city)
        if not city_key:
            continue
        target = sanitized_text if city_key == "santa rita" else candidate_text
        if re.search(rf"\b{re.escape(city_key)}\b", target):
            return True
    return False


def _derive_recency_cutoff(
    jobs: list[dict[str, Any]],
    *,
    buffer_days: int = _RECENCY_BUFFER_DAYS,
) -> str | None:
    earliest_date: date | None = None
    for job in jobs:
        if not isinstance(job, dict):
            continue
        for field_name in ("published_at_br", "published_at", "published_date"):
            raw = job.get(field_name)
            if not raw:
                continue
            parsed = pipeline.parse_date(raw)
            if parsed is not None:
                cand_date = parsed.date()
                if earliest_date is None or cand_date < earliest_date:
                    earliest_date = cand_date
                break
    if earliest_date is None:
        return None
    return (earliest_date - timedelta(days=max(0, int(buffer_days)))).isoformat()


def rescue_unclassified_jobs_via_fts(
    unclassified_jobs: list[dict[str, Any]],
    db_path: str | Path | None,
    *,
    profile: dict[str, Any] | None = None,
    local_cities: tuple[str, ...] = ("joao pessoa", "cabedelo", "bayeux", "santa rita"),
    limit_per_section: int = 250,
    min_description_len: int = MIN_DESCRIPTION_CHARS,
    max_description_len: int = 30000,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Resgata vagas BR sem classificacao via FTS5 no banco local com filtros estritos."""
    raw_db_path = str(db_path).strip() if db_path is not None else ""
    if not raw_db_path:
        return [], {
            "enabled": False,
            "available": False,
            "fts_hits": 0,
            "rescued_remoto_br": 0,
            "rescued_grande_joao_pessoa": 0,
            "rescued_total": 0,
            "elapsed_seconds": 0.0,
            "error": "",
        }

    started = time.monotonic()

    def _stats(
        *,
        available: bool,
        fts_hits: int = 0,
        rescued_remoto_br: int = 0,
        rescued_grande_joao_pessoa: int = 0,
        error: str = "",
    ) -> dict[str, Any]:
        return {
            "enabled": True,
            "available": available,
            "fts_hits": fts_hits,
            "rescued_remoto_br": rescued_remoto_br,
            "rescued_grande_joao_pessoa": rescued_grande_joao_pessoa,
            "rescued_total": rescued_remoto_br + rescued_grande_joao_pessoa,
            "elapsed_seconds": round(max(0.0, time.monotonic() - started), 4),
            "error": error,
        }

    conn, open_error = _open_readonly_db(raw_db_path)
    if conn is None:
        return [], _stats(available=False, error=open_error)

    try:
        if not _table_exists(conn, "job_descriptions"):
            return [], _stats(available=False, error="missing_table:job_descriptions")
        if not _table_exists(conn, "job_descriptions_fts"):
            return [], _stats(available=False, error="missing_table:job_descriptions_fts")

        by_uid: dict[str, dict[str, Any]] = {}
        by_exact_url: dict[str, dict[str, Any]] = {}
        by_norm_url: dict[str, dict[str, Any]] = {}
        eligible_pool: list[dict[str, Any]] = []

        for job in unclassified_jobs:
            if not isinstance(job, dict):
                continue
            raw_url = str(job.get("url") or "").strip()
            if not raw_url:
                continue
            if job.get("liveness_status") in enrichment.DEAD_LIVENESS_STATUSES:
                continue
            if not pipeline._is_brazil_eligible(job):
                continue

            eligible_pool.append(job)
            for uid in _candidate_job_uids(job):
                by_uid.setdefault(uid, job)
            by_exact_url.setdefault(raw_url, job)
            url_norm = _safe_normalize_url(raw_url)
            if url_norm:
                by_norm_url.setdefault(url_norm, job)

        if not by_exact_url:
            return [], _stats(available=True)

        resolved_cities = tuple(local_cities) if local_cities else profile_loader.DEFAULT_LOCAL_CITIES
        queries = build_fts_rescue_queries(profile, local_cities=resolved_cities)
        clamped_limit = _clamp_fts_limit(limit_per_section, default=250)
        min_last_seen_at = _derive_recency_cutoff(eligible_pool)

        rescued_jobs: list[dict[str, Any]] = []
        rescued_url_norms: set[str] = set()
        fts_hits = 0
        rescued_remoto_br = 0
        rescued_grande_joao_pessoa = 0

        for section in ("remoto_br", "grande_joao_pessoa"):
            fts_query = queries.get(section, "")
            if not fts_query:
                continue
            hits = _query_descriptions_fts_on_conn(
                conn,
                fts_query,
                limit=clamped_limit,
                only_fetched=True,
                min_last_seen_at=min_last_seen_at,
            )
            fts_hits += len(hits)

            for hit in hits:
                hit_uid = str(hit.get("job_uid") or "").strip()
                hit_url = str(hit.get("url") or "").strip()
                hit_url_norm = _safe_normalize_url(hit_url) if hit_url else ""

                matched_job = by_uid.get(hit_uid) if hit_uid else None
                if matched_job is None and hit_url:
                    matched_job = by_exact_url.get(hit_url)
                if matched_job is None and hit_url_norm:
                    matched_job = by_norm_url.get(hit_url_norm)
                if matched_job is None:
                    continue

                job_url = str(matched_job.get("url") or "").strip()
                dedup_url_key = _safe_normalize_url(job_url) or job_url.lower()
                if not dedup_url_key or dedup_url_key in rescued_url_norms:
                    continue

                cleaned = _clean_description_text(
                    hit.get("description"),
                    max_description_len=max_description_len,
                )
                if len(cleaned) < min_description_len:
                    continue

                if section == "remoto_br":
                    if not _is_eligible_for_remote_rescue(matched_job, cleaned):
                        continue
                else:
                    if not _is_eligible_for_local_rescue(
                        matched_job,
                        cleaned,
                        resolved_cities,
                    ):
                        continue

                rescued_copy = dict(matched_job)
                rescued_copy["description"] = cleaned
                rescued_copy["description_length"] = len(cleaned)
                rescued_copy["section"] = section
                rescued_copy["enrichment_status"] = "enriched"
                rescued_copy["enrichment_method"] = "local-db:fts5-rescue"
                rescued_copy["enrichment_attempts"] = 1
                rescued_copy["liveness_status"] = "cached"
                rescued_copy["fts_rescued"] = True
                rescued_copy["description_cached_at"] = str(hit.get("fetched_at") or "").strip()

                rescued_jobs.append(rescued_copy)
                rescued_url_norms.add(dedup_url_key)
                if section == "remoto_br":
                    rescued_remoto_br += 1
                else:
                    rescued_grande_joao_pessoa += 1

        return rescued_jobs, _stats(
            available=True,
            fts_hits=fts_hits,
            rescued_remoto_br=rescued_remoto_br,
            rescued_grande_joao_pessoa=rescued_grande_joao_pessoa,
            error="",
        )
    except (sqlite3.Error, OSError) as exc:
        return [], _stats(
            available=False,
            error=sanitize_error_message(exc, db_path=raw_db_path),
        )
    finally:
        try:
            conn.close()
        except Exception:
            pass
