#!/usr/bin/env python3
"""Deduplicação multi-chave e persistência SQLite WAL+FTS5 do Radar v3."""

from __future__ import annotations

import base64
import json
import re
import sqlite3
import time
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import parse_qs, unquote, urlsplit

import enrichment

MIN_DESCRIPTION_CHARS = enrichment.MIN_DESCRIPTION_CHARS
CURRENT_SCORING_VERSION = "2026-12-25-r3-linkedin-modality"
LEGACY_SCORING_VERSION = "legacy_pre_20261223"
MAX_AWAITING_AI_ATTEMPTS = 3
MAX_AWAITING_AI_AGE_DAYS = 14
_TERMINAL_REENTRY_DECISIONS = ("recommended", "dead_url")
_DEAD_LIVENESS_SQL_VALUES = ("dead_http_404", "dead_soft_404")
_TERMINAL_APPLICATION_STATUSES = ("aplicada", "entrevista", "descartada")


_DIGITS_RE = re.compile(r"^\d{1,20}$")
_MULTI_SLASH_RE = re.compile(r"/{2,}")
_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_LINKEDIN_VIEW_RE = re.compile(r"/(?:comm/)?jobs/view/(?:[^/]*-)?(\d{5,20})(?:/|$)", re.IGNORECASE)
_INDEED_HOST_RE = re.compile(r"(?:^|\.)indeed\.[a-z]{2,}(?:\.[a-z]{2})?$")
_GLASSDOOR_HOST_RE = re.compile(r"(?:^|\.)glassdoor\.[a-z]{2,}(?:\.[a-z]{2})?$")
_INDEED_JK_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")
_GREENHOUSE_HOSTS = frozenset(
    {
        "boards.greenhouse.io",
        "job-boards.greenhouse.io",
        "boards-api.greenhouse.io",
        "boards.eu.greenhouse.io",
        "job-boards.eu.greenhouse.io",
    }
)
_GREENHOUSE_BOARD_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
_GENERIC_QUERY_CONTAINER_PATHS = (
    "/viewjob",
    "/rc/clk",
    "/jobs",
    "/jobs/search",
    "/jobs/collections",
    "/embed/job_app",
    "/partner/joblisting.htm",
    "/job/joblisting.htm",
    "/job/jobs.htm",
)


@dataclass(frozen=True)
class DedupKeys:
    url_norm: str
    gupy_id: str | None = None
    linkedin_id: str | None = None
    inhire_uuid: str | None = None
    cross_board_key: str = ""
    greenhouse_id: str | None = None
    indeed_jk: str | None = None
    glassdoor_jl: str | None = None
    url_is_generic_container: bool = False

    def as_typed_pairs(self) -> tuple[tuple[str, str], ...]:
        pairs: list[tuple[str, str]] = []
        has_native_id = any(
            (
                self.gupy_id,
                self.linkedin_id,
                self.inhire_uuid,
                self.greenhouse_id,
                self.indeed_jk,
                self.glassdoor_jl,
            )
        )
        if self.url_norm and not (self.url_is_generic_container and has_native_id):
            pairs.append(("url_norm", self.url_norm))
        if self.gupy_id:
            pairs.append(("gupy_id", self.gupy_id))
        if self.linkedin_id:
            pairs.append(("linkedin_id", self.linkedin_id))
        if self.inhire_uuid:
            pairs.append(("inhire_uuid", self.inhire_uuid))
        if self.greenhouse_id:
            pairs.append(("greenhouse_id", self.greenhouse_id))
        if self.indeed_jk:
            pairs.append(("indeed_jk", self.indeed_jk))
        if self.glassdoor_jl:
            pairs.append(("glassdoor_jl", self.glassdoor_jl))
        if self.cross_board_key:
            pairs.append(("cross_board_key", self.cross_board_key))
        return tuple(pairs)

    def as_prefixed_keys(self) -> tuple[str, ...]:
        return tuple(f"{ktype}:{kval}" for ktype, kval in self.as_typed_pairs())

    @property
    def all_keys(self) -> tuple[str, ...]:
        return self.as_prefixed_keys()

    @property
    def primary_key(self) -> str:
        if self.cross_board_key:
            return self.cross_board_key
        if self.gupy_id:
            return f"gupy_id:{self.gupy_id}"
        if self.linkedin_id:
            return f"linkedin_id:{self.linkedin_id}"
        if self.inhire_uuid:
            return f"inhire_uuid:{self.inhire_uuid}"
        if self.greenhouse_id:
            return f"greenhouse_id:{self.greenhouse_id}"
        if self.indeed_jk:
            return f"indeed_jk:{self.indeed_jk}"
        if self.glassdoor_jl:
            return f"glassdoor_jl:{self.glassdoor_jl}"
        return self.url_norm


def normalize_url(raw_url: str) -> str:
    """Normaliza URL: scheme+host+path em lowercase, sem query, fragmento ou barra final."""
    cleaned = str(raw_url or "").strip()
    if not cleaned:
        return ""
    parsed = urlsplit(cleaned)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if not scheme or not host:
        return cleaned.lower().rstrip("/")
    port = parsed.port
    default_port = (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
    netloc = host if (port is None or default_port) else f"{host}:{port}"
    path = _MULTI_SLASH_RE.sub("/", parsed.path or "").lower().rstrip("/")
    return f"{scheme}://{netloc}{path}"


def _decode_gupy_base64_job_id(token: str) -> str | None:
    """Decodifica payload Base64 da Gupy preservando case-sensitivity original."""
    raw = unquote(token).strip()
    if not raw or len(raw) < 4:
        return None
    normalized_b64 = raw.replace("-", "+").replace("_", "/")
    pad_len = (-len(normalized_b64)) % 4
    padded = normalized_b64 + ("=" * pad_len)
    try:
        decoded_bytes = base64.b64decode(padded, validate=True)
    except Exception:
        return None
    try:
        decoded_text = decoded_bytes.decode("utf-8").strip()
    except UnicodeDecodeError:
        return None
    if not decoded_text:
        return None
    if _DIGITS_RE.fullmatch(decoded_text):
        return decoded_text
    if decoded_text.startswith("{"):
        try:
            payload = json.loads(decoded_text)
        except json.JSONDecodeError:
            return None
        if isinstance(payload, dict):
            for field in ("jobId", "job_id", "id"):
                val = payload.get(field)
                if val is not None and not isinstance(val, bool):
                    val_str = str(val).strip()
                    if _DIGITS_RE.fullmatch(val_str):
                        return val_str
    return None


def _extract_gupy_id(parsed_raw) -> str | None:
    host = (parsed_raw.hostname or "").lower()
    if host != "gupy.io" and not host.endswith(".gupy.io"):
        return None

    # Preserva case original dos segmentos do path antes de qualquer .lower()
    segments = [seg for seg in (parsed_raw.path or "").split("/") if seg]
    for idx, seg in enumerate(segments):
        seg_lower = seg.lower()
        if seg_lower in {"job", "jobs", "job-application"} and idx + 1 < len(segments):
            candidate = unquote(segments[idx + 1]).strip()
            if _DIGITS_RE.fullmatch(candidate):
                return candidate
            decoded = _decode_gupy_base64_job_id(candidate)
            if decoded:
                return decoded

    for seg in segments:
        candidate = unquote(seg).strip()
        if candidate.startswith("eyJ"):
            decoded = _decode_gupy_base64_job_id(candidate)
            if decoded:
                return decoded

    qs = parse_qs(parsed_raw.query, keep_blank_values=False)
    for key, values in qs.items():
        if key.lower() in {"jobid", "job_id"}:
            for val in values:
                val_str = val.strip()
                if _DIGITS_RE.fullmatch(val_str):
                    return val_str
    return None


def _extract_linkedin_id(parsed_raw) -> str | None:
    host = (parsed_raw.hostname or "").lower()
    if host != "linkedin.com" and not host.endswith(".linkedin.com"):
        return None

    match = _LINKEDIN_VIEW_RE.search(parsed_raw.path or "")
    if match:
        return match.group(1)

    qs = parse_qs(parsed_raw.query, keep_blank_values=False)
    for key, values in qs.items():
        if key.lower() in {"currentjobid", "jobid"}:
            for val in values:
                val_str = val.strip()
                if _DIGITS_RE.fullmatch(val_str):
                    return val_str
    return None


def _extract_inhire_uuid(parsed_raw) -> str | None:
    host = (parsed_raw.hostname or "").lower()
    if host != "inhire.app" and not host.endswith(".inhire.app"):
        return None

    segments = [unquote(seg).strip() for seg in (parsed_raw.path or "").split("/") if seg]
    for idx, seg in enumerate(segments):
        seg_lower = seg.lower()
        if seg_lower in {"vagas", "pages", "jobs"} and idx + 1 < len(segments):
            candidate = segments[idx + 1]
            if _UUID_RE.fullmatch(candidate):
                return candidate.lower()

    for seg in segments:
        if _UUID_RE.fullmatch(seg):
            return seg.lower()
    return None


def _extract_greenhouse_id(parsed_raw) -> str | None:
    host = (parsed_raw.hostname or "").lower()
    if host not in _GREENHOUSE_HOSTS:
        return None

    segments = [unquote(seg).strip() for seg in (parsed_raw.path or "").split("/") if seg]
    board = ""
    job_id = ""
    if len(segments) >= 5 and segments[0].lower() == "v1" and segments[1].lower() == "boards" and segments[3].lower() == "jobs":
        board, job_id = segments[2], segments[4]
    elif len(segments) >= 3 and segments[1].lower() == "jobs":
        board, job_id = segments[0], segments[2]
    elif len(segments) >= 2 and segments[0].lower() == "embed" and segments[1].lower() == "job_app":
        qs = parse_qs(parsed_raw.query, keep_blank_values=False)
        for key, values in qs.items():
            kl = key.lower()
            if kl == "for" and values:
                board = values[0].strip()
            elif kl == "token" and values:
                job_id = values[0].strip()

    if (
        board
        and job_id
        and board not in {".", ".."}
        and ".." not in board
        and _GREENHOUSE_BOARD_RE.fullmatch(board)
        and _DIGITS_RE.fullmatch(job_id)
    ):
        return f"{board.lower()}:{job_id}"
    return None


def _extract_indeed_jk(parsed_raw) -> str | None:
    host = (parsed_raw.hostname or "").lower()
    if not _INDEED_HOST_RE.search(host):
        return None
    qs = parse_qs(parsed_raw.query, keep_blank_values=False)
    for target in ("jk", "vjk"):
        for key, values in qs.items():
            if key.lower() == target:
                for val in values:
                    val_str = val.strip()
                    if _INDEED_JK_RE.fullmatch(val_str):
                        return val_str.lower()
    return None


def _extract_glassdoor_jl(parsed_raw) -> str | None:
    host = (parsed_raw.hostname or "").lower()
    if not _GLASSDOOR_HOST_RE.search(host):
        return None
    qs = parse_qs(parsed_raw.query, keep_blank_values=False)
    for key, values in qs.items():
        if key.lower() in {"jl", "joblistingid"}:
            for val in values:
                val_str = val.strip()
                if _DIGITS_RE.fullmatch(val_str):
                    return val_str
    return None


def _is_generic_query_container(parsed_raw) -> bool:
    path_lower = _MULTI_SLASH_RE.sub("/", (parsed_raw.path or "").lower()).rstrip("/")
    if not path_lower:
        return True
    for prefix in _GENERIC_QUERY_CONTAINER_PATHS:
        if path_lower == prefix or (
            prefix == "/jobs/collections" and path_lower.startswith("/jobs/collections/")
        ):
            return True
    return False


_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_COMPANY_SUFFIX_RE = re.compile(r"(?:\s+(?:ltda|s\s+a|sa|inc|llc|eireli|me|epp))+$")
_PERCENT_100_RE = re.compile(r"\b100\s*%")
_MODALITY_PHRASES_RE = re.compile(
    r"\b(?:home[\s\-]+office|on[\s\-]+site|full[\s\-]+remote|work\s+from\s+home|"
    r"totalmente\s+remot[oa]|trabalho\s+remot[oa]|modelo\s+(?:remot[oa]|hibrid[oa]|presencial))\b"
)
_NIVEL_PHRASE_RE = re.compile(r"\b(?:nivel|tier|level)\s*([123])\b")
_TITLE_NOISE_TOKENS = frozenset(
    {
        "remoto",
        "remota",
        "remote",
        "hibrido",
        "hibrida",
        "hybrid",
        "presencial",
        "onsite",
        "clt",
        "pj",
        "vaga",
        "vagas",
    }
)
_LEVEL_TOKEN_ALIASES = {
    "jr": "junior",
    "pl": "pleno",
    "sr": "senior",
}
_PRESERVED_LEVEL_TOKENS = frozenset(
    {
        "n1",
        "n2",
        "n3",
        "l1",
        "l2",
        "l3",
        "junior",
        "pleno",
        "senior",
        "especialista",
        "supervisor",
        "supervisora",
        "coordenador",
        "coordenadora",
        "lider",
        "i",
        "ii",
        "iii",
    }
)


def _strip_accents_lower(value: str) -> str:
    text = str(value or "").strip().lower()
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def normalize_company(company: str) -> str:
    base = _strip_accents_lower(company)
    if not base:
        return ""
    cleaned = _NON_ALNUM_RE.sub(" ", base).strip()
    if not cleaned:
        return ""
    without_suffix = _COMPANY_SUFFIX_RE.sub("", cleaned).strip()
    return without_suffix or cleaned


def normalize_title_with_level(title: str) -> str:
    """Normaliza título removendo ruído de modalidade/contrato, preservando nível/senioridade."""
    base = _strip_accents_lower(title)
    if not base:
        return ""
    base = _PERCENT_100_RE.sub(" ", base)
    base = _MODALITY_PHRASES_RE.sub(" ", base)
    base = _NIVEL_PHRASE_RE.sub(r" n\1 ", base)
    raw_tokens = [tok for tok in _NON_ALNUM_RE.sub(" ", base).split() if tok]
    if not raw_tokens:
        return ""

    canonical_tokens: list[str] = []
    for tok in raw_tokens:
        mapped = _LEVEL_TOKEN_ALIASES.get(tok, tok)
        if mapped in _PRESERVED_LEVEL_TOKENS or mapped not in _TITLE_NOISE_TOKENS:
            canonical_tokens.append(mapped)

    if not canonical_tokens:
        return " ".join(raw_tokens)
    return " ".join(canonical_tokens)


def build_cross_board_key(company: str, title: str) -> str:
    company_norm = normalize_company(company)
    title_norm = normalize_title_with_level(title)
    if not company_norm or not title_norm:
        return ""
    return f"{company_norm}|{title_norm}"


def extract_dedup_keys(
    url: dict[str, Any] | str | None = None,
    company: str = "",
    title: str = "",
    *,
    job_or_url: dict[str, Any] | str | None = None,
) -> DedupKeys:
    """Extrai todas as chaves de deduplicação de uma vaga (dict) ou URL."""
    if url is not None and job_or_url is not None:
        raise TypeError("Passe apenas 'url' ou 'job_or_url', não ambos.")
    target = job_or_url if job_or_url is not None else url

    if isinstance(target, dict):
        raw_url = str(
            target.get("url")
            or target.get("job_url")
            or target.get("apply_url")
            or ""
        ).strip()
        company = company or str(
            target.get("company") or target.get("company_name") or ""
        )
        title = title or str(
            target.get("title")
            or target.get("name")
            or target.get("job_title")
            or ""
        )
    else:
        raw_url = str(target or "").strip()

    parsed_raw = urlsplit(raw_url) if raw_url else urlsplit("")
    gupy_id = _extract_gupy_id(parsed_raw) if raw_url else None
    linkedin_id = _extract_linkedin_id(parsed_raw) if raw_url else None
    inhire_uuid = _extract_inhire_uuid(parsed_raw) if raw_url else None
    greenhouse_id = _extract_greenhouse_id(parsed_raw) if raw_url else None
    indeed_jk = _extract_indeed_jk(parsed_raw) if raw_url else None
    glassdoor_jl = _extract_glassdoor_jl(parsed_raw) if raw_url else None
    url_norm = normalize_url(raw_url) if raw_url else ""
    url_is_generic = _is_generic_query_container(parsed_raw) if raw_url else False
    cross_board_key = build_cross_board_key(company, title)

    return DedupKeys(
        url_norm=url_norm,
        gupy_id=gupy_id,
        linkedin_id=linkedin_id,
        inhire_uuid=inhire_uuid,
        cross_board_key=cross_board_key,
        greenhouse_id=greenhouse_id,
        indeed_jk=indeed_jk,
        glassdoor_jl=glassdoor_jl,
        url_is_generic_container=url_is_generic,
    )


BR_TZ = timezone(timedelta(hours=-3))
VALID_APPLICATION_STATUSES = ("nova", "salva", "aplicada", "entrevista", "descartada")
VALID_TRACKS = ("", "A", "B", "C")
MAX_QUERY_LIMIT = 1000
MAX_BLACKLIST_BYTES = 50 * 1024 * 1024
_HTTP_URL_RE = re.compile(r"^https?://[^\s/$.?#].[^\s]*$", re.IGNORECASE)
_SUSPICIOUS_BLACKLIST_NAME_RE = re.compile(
    r"(?:historico_interacoes|instagram|cookies|credentials|secrets?|\.env|messages)",
    re.IGNORECASE,
)


def _clamp_query_limit(limit: int) -> int:
    return max(1, min(int(limit), MAX_QUERY_LIMIT))


def _now_iso() -> str:
    return datetime.now(BR_TZ).isoformat(timespec="seconds")


def _parse_iso_datetime(value: Any) -> datetime | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        try:
            return datetime.strptime(raw, "%Y-%m-%d").replace(hour=12, tzinfo=BR_TZ)
        except ValueError:
            return None
    normalized = raw.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=BR_TZ)
    return dt.astimezone(BR_TZ)


def _extract_published_at(job: dict[str, Any]) -> str:
    for field in ("published_at", "published_date", "published_at_br", "publishedAt", "created_at"):
        val = job.get(field)
        if val is not None and str(val).strip():
            return str(val).strip()
    return ""


def _flatten_reasons(reasons: Any) -> str:
    if isinstance(reasons, (list, tuple)):
        return " | ".join(str(x).strip() for x in reasons if str(x).strip())
    return str(reasons or "").strip()


def _extract_violation_tuples(gate_violations: Any) -> list[tuple[str, str, str]]:
    if gate_violations is None:
        return []
    if hasattr(gate_violations, "violations"):
        items = getattr(gate_violations, "violations") or []
    elif isinstance(gate_violations, dict) and "violations" in gate_violations:
        items = gate_violations.get("violations") or []
    elif isinstance(gate_violations, (list, tuple)):
        items = gate_violations
    else:
        items = [gate_violations]

    extracted: list[tuple[str, str, str]] = []
    for item in items:
        if isinstance(item, dict):
            rule_id = str(item.get("rule_id") or "").strip()
            reason = str(item.get("reason") or "").strip()
            span = str(item.get("span") or "").strip()
        else:
            rule_id = str(getattr(item, "rule_id", "") or "").strip()
            reason = str(getattr(item, "reason", "") or "").strip()
            span = str(getattr(item, "span", "") or "").strip()
        if rule_id or reason or span:
            extracted.append((rule_id or "unknown_rule", reason, span))
    return extracted


def _row_to_job_dict(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    data["is_repost"] = bool(data.get("is_repost", 0))
    return data


def _sanitize_fts_fallback_query(query: str) -> str:
    tokens = re.findall(r"[0-9A-Za-zÀ-ÖØ-öø-ÿ_]+", query)
    if not tokens:
        return ""
    return " ".join(f'"{tok}"' for tok in tokens)


_JOB_HISTORY_COLUMNS = (
    "job_key",
    "url_norm",
    "raw_url",
    "gupy_id",
    "linkedin_id",
    "inhire_uuid",
    "greenhouse_id",
    "indeed_jk",
    "glassdoor_jl",
    "cross_board_key",
    "title",
    "company",
    "source",
    "section",
    "work_model",
    "city",
    "description",
    "reasons",
    "decision",
    "first_published_at",
    "last_published_at",
    "first_seen_at",
    "last_seen_at",
    "seen_count",
    "repost_count",
    "distinct_url_count",
    "seen_urls_json",
    "is_repost",
    "last_score",
    "score_method",
    "track_winner",
    "liveness_status",
    "enrichment_method",
    "modality_confirmed",
    "scoring_version",
    "reentry_attempts",
)
_UPSERT_JOB_HISTORY_SQL = (
    f"INSERT INTO job_history ({', '.join(_JOB_HISTORY_COLUMNS)}) "
    f"VALUES ({', '.join('?' for _ in _JOB_HISTORY_COLUMNS)}) "
    "ON CONFLICT(job_key) DO UPDATE SET "
    + ", ".join(f"{col} = excluded.{col}" for col in _JOB_HISTORY_COLUMNS[1:])
)


def _url_identity_for_tracking(keys: DedupKeys) -> str:
    if not keys.url_is_generic_container:
        return keys.url_norm
    prefixed = keys.as_prefixed_keys()
    return prefixed[0] if prefixed else keys.url_norm


def _extract_observation_payload(
    job: dict[str, Any],
    *,
    decision: str,
    score: int | None,
    track_winner: str,
) -> dict[str, Any]:
    if score is not None:
        resolved_score = int(score)
        score_explicit = True
    elif job.get("score") is not None and str(job.get("score")).strip() != "":
        resolved_score = int(job["score"])
        score_explicit = False
    else:
        resolved_score = 0
        score_explicit = False

    return {
        "published_at": _extract_published_at(job),
        "raw_url": str(job.get("url") or job.get("job_url") or job.get("apply_url") or "").strip(),
        "title": str(job.get("title") or job.get("name") or "").strip(),
        "company": str(job.get("company") or job.get("company_name") or "").strip(),
        "source": str(job.get("source") or job.get("portal") or "").strip(),
        "section": str(job.get("section") or "").strip(),
        "work_model": str(job.get("work_model") or "").strip(),
        "city": str(job.get("city") or "").strip(),
        "description": str(job.get("description") or "").strip(),
        "reasons": _flatten_reasons(job.get("reasons")),
        "decision": decision,
        "liveness_status": str(job.get("liveness_status") or "unknown").strip() or "unknown",
        "enrichment_method": str(job.get("enrichment_method") or "").strip(),
        "modality_confirmed": 1 if bool(job.get("modality_confirmed_by_source") or job.get("modality_confirmed")) else 0,
        "modality_confirmed_explicit": ("modality_confirmed_by_source" in job) or ("modality_confirmed" in job),
        "score_method": str(job.get("score_method") or "").strip(),
        "track_winner": str(track_winner or job.get("track_winner") or "").strip(),
        "score": resolved_score,
        "score_explicit": score_explicit,
        "scoring_version": str(job.get("_scoring_version") or "").strip(),
    }


def _merge_history_record(
    job_key: str,
    payload: dict[str, Any],
    keys: DedupKeys,
    existing_row: sqlite3.Row | None,
    now_str: str,
    *,
    is_backfill: bool = False,
    ai_evaluated: bool = False,
) -> dict[str, Any]:
    url_identity = _url_identity_for_tracking(keys)
    published_at = payload["published_at"]

    if existing_row is None:
        seen_urls = [url_identity] if url_identity else []
        return {
            "job_key": job_key,
            "url_norm": keys.url_norm,
            "raw_url": payload["raw_url"],
            "gupy_id": keys.gupy_id,
            "linkedin_id": keys.linkedin_id,
            "inhire_uuid": keys.inhire_uuid,
            "greenhouse_id": keys.greenhouse_id,
            "indeed_jk": keys.indeed_jk,
            "glassdoor_jl": keys.glassdoor_jl,
            "cross_board_key": keys.cross_board_key,
            "title": payload["title"],
            "company": payload["company"],
            "source": payload["source"],
            "section": payload["section"],
            "work_model": payload["work_model"],
            "city": payload["city"],
            "description": payload["description"],
            "reasons": payload["reasons"],
            "decision": payload["decision"],
            "first_published_at": published_at,
            "last_published_at": published_at,
            "first_seen_at": now_str,
            "last_seen_at": now_str,
            "seen_count": 1,
            "repost_count": 1,
            "distinct_url_count": len(seen_urls),
            "seen_urls_json": json.dumps(seen_urls, ensure_ascii=False),
            "is_repost": 0,
            "last_score": payload["score"],
            "score_method": payload["score_method"],
            "track_winner": payload["track_winner"],
            "liveness_status": payload["liveness_status"],
            "enrichment_method": payload["enrichment_method"],
            "modality_confirmed": payload["modality_confirmed"],
            "scoring_version": payload["scoring_version"] or CURRENT_SCORING_VERSION,
            "reentry_attempts": (
                MAX_AWAITING_AI_ATTEMPTS
                if (
                    ai_evaluated
                    and payload["decision"] == "liveness_unverified"
                    and str(payload["source"] or "").strip().lower() == "jobspy_indeed"
                    and str(payload["score_method"] or "").strip().lower() != "radar_v3_hybrid"
                )
                else 0
            ),
        }

    prev = dict(existing_row)
    try:
        seen_urls = list(json.loads(prev.get("seen_urls_json") or "[]"))
    except json.JSONDecodeError:
        seen_urls = []
    if prev.get("url_norm") and not seen_urls:
        seen_urls.append(prev["url_norm"])

    is_new_url = False
    if url_identity and url_identity not in seen_urls:
        seen_urls.append(url_identity)
        is_new_url = True

    first_seen_at = prev["first_seen_at"] or now_str
    prev_first_seen_dt = _parse_iso_datetime(first_seen_at)
    now_dt = _parse_iso_datetime(now_str)
    if prev_first_seen_dt and now_dt and now_dt < prev_first_seen_dt:
        first_seen_at = now_str
        prev_first_seen_dt = now_dt

    first_published_at = prev.get("first_published_at") or ""
    last_published_at = prev.get("last_published_at") or first_published_at
    prev_first_pub_dt = _parse_iso_datetime(first_published_at)
    prev_last_pub_dt = _parse_iso_datetime(last_published_at)
    new_pub_dt = _parse_iso_datetime(published_at)
    is_newer_pub = False

    if published_at:
        if not first_published_at or (prev_first_pub_dt and new_pub_dt and new_pub_dt < prev_first_pub_dt):
            first_published_at = published_at
            prev_first_pub_dt = new_pub_dt

        if not last_published_at:
            last_published_at = published_at
            prev_last_pub_dt = new_pub_dt
        elif prev_last_pub_dt and new_pub_dt and new_pub_dt > prev_last_pub_dt:
            last_published_at = published_at
            prev_last_pub_dt = new_pub_dt
            is_newer_pub = True
        elif not prev_last_pub_dt and published_at > last_published_at:
            last_published_at = published_at
            is_newer_pub = True

    prev_desc = str(prev.get("description") or "")
    new_desc = payload["description"]
    prev_decision = str(prev.get("decision") or "")
    min_chars = MIN_DESCRIPTION_CHARS
    effective_backfill = bool(is_backfill) or (
        prev_decision in {"below_min_score", "semantic_api_fallback", "liveness_unverified", "gate_rejected", "awaiting_ai"}
        and len(prev_desc.strip()) < min_chars
        and len(new_desc.strip()) >= min_chars
    )

    if effective_backfill:
        seen_count = int(prev.get("seen_count") or 1)
        distinct_url_count = max(len(seen_urls), int(prev.get("distinct_url_count") or 1))
        repost_count = int(prev.get("repost_count") or 1)
        is_repost = 1 if bool(prev.get("is_repost", 0)) else 0
    else:
        seen_count = int(prev.get("seen_count") or 1) + 1
        distinct_url_count = max(len(seen_urls), int(prev.get("distinct_url_count") or 1))
        repost_count = int(prev.get("repost_count") or 1) + (1 if (is_newer_pub or is_new_url) else 0)

        pub_span_days = (prev_last_pub_dt - prev_first_pub_dt).days if (prev_first_pub_dt and prev_last_pub_dt) else 0
        seen_span_days = (now_dt - prev_first_seen_dt).days if (prev_first_seen_dt and now_dt) else 0
        is_repost = 1 if (
            bool(prev.get("is_repost", 0))
            or pub_span_days > 21
            or (seen_span_days > 21 and (is_newer_pub or is_new_url))
            or (seen_count >= 3 and distinct_url_count >= 2)
            or repost_count >= 3
        ) else 0

    prev_score_method = str(prev.get("score_method") or "")
    new_score_method = str(payload.get("score_method") or "")
    desc_grew_materially = bool(new_desc) and (
        not prev_desc
        or len(new_desc) > len(prev_desc) + 200
        or (len(prev_desc.strip()) < min_chars and len(new_desc.strip()) >= min_chars)
    )
    prev_scoring_version = str(prev.get("scoring_version") or LEGACY_SCORING_VERSION)
    preserve_prev_hybrid = (
        prev_score_method == "radar_v3_hybrid"
        and new_score_method != "radar_v3_hybrid"
        and not desc_grew_materially
        and prev_scoring_version == CURRENT_SCORING_VERSION
    )

    if preserve_prev_hybrid:
        final_score = int(prev.get("last_score") or 0)
        final_score_method = prev_score_method
        final_track_winner = str(prev.get("track_winner") or "")
        final_reasons = str(prev.get("reasons") or "")
        final_decision = (
            payload["decision"]
            if payload["decision"] == "gate_rejected"
            else str(prev.get("decision") or "")
        )
    else:
        final_score = (
            payload["score"]
            if (payload["score_explicit"] or payload["score"] > 0)
            else int(prev.get("last_score") or 0)
        )
        final_score_method = payload["score_method"] or prev_score_method
        final_track_winner = payload["track_winner"] or str(prev.get("track_winner") or "")
        final_reasons = payload["reasons"] or str(prev.get("reasons") or "")
        final_decision = payload["decision"] or str(prev.get("decision") or "")

    final_liveness = (
        payload["liveness_status"]
        if payload["liveness_status"] != "unknown"
        else str(prev.get("liveness_status") or "unknown")
    )
    if payload["scoring_version"]:
        final_scoring_version = payload["scoring_version"]
    elif payload["decision"]:
        final_scoring_version = CURRENT_SCORING_VERSION
    else:
        final_scoring_version = prev_scoring_version

    # Só avaliação real da IA (ou retry de checagem ao vivo indeterminada) consome tentativa
    prev_reentry_attempts = int(prev.get("reentry_attempts") or 0)
    liveness_retry_consumed = (
        effective_backfill
        and prev_decision == "liveness_unverified"
        and payload["decision"] == "liveness_unverified"
    )
    indeed_sanitized_ai_done = (
        ai_evaluated
        and payload["decision"] == "liveness_unverified"
        and str(payload["source"] or "").strip().lower() == "jobspy_indeed"
        and str(payload["score_method"] or "").strip().lower() != "radar_v3_hybrid"
    )
    final_reentry_attempts = (
        max(prev_reentry_attempts, MAX_AWAITING_AI_ATTEMPTS)
        if indeed_sanitized_ai_done
        else (
            prev_reentry_attempts + 1
            if (effective_backfill and (ai_evaluated or liveness_retry_consumed))
            else prev_reentry_attempts
        )
    )

    final_last_seen_at = (
        str(prev.get("last_seen_at") or now_str)
        if (effective_backfill and not is_new_url and not is_newer_pub)
        else now_str
    )

    return {
        "job_key": job_key,
        "url_norm": keys.url_norm or str(prev.get("url_norm") or ""),
        "raw_url": payload["raw_url"] or str(prev.get("raw_url") or ""),
        "gupy_id": keys.gupy_id or prev.get("gupy_id"),
        "linkedin_id": keys.linkedin_id or prev.get("linkedin_id"),
        "inhire_uuid": keys.inhire_uuid or prev.get("inhire_uuid"),
        "greenhouse_id": keys.greenhouse_id or prev.get("greenhouse_id"),
        "indeed_jk": keys.indeed_jk or prev.get("indeed_jk"),
        "glassdoor_jl": keys.glassdoor_jl or prev.get("glassdoor_jl"),
        "cross_board_key": keys.cross_board_key or str(prev.get("cross_board_key") or ""),
        "title": payload["title"] or str(prev.get("title") or ""),
        "company": payload["company"] or str(prev.get("company") or ""),
        "source": payload["source"] or str(prev.get("source") or ""),
        "section": payload["section"] or str(prev.get("section") or ""),
        "work_model": payload["work_model"] or str(prev.get("work_model") or ""),
        "city": payload["city"] or str(prev.get("city") or ""),
        "description": new_desc if len(new_desc) >= len(prev_desc) else prev_desc,
        "reasons": final_reasons,
        "decision": final_decision,
        "first_published_at": first_published_at,
        "last_published_at": last_published_at,
        "first_seen_at": first_seen_at,
        "last_seen_at": final_last_seen_at,
        "seen_count": seen_count,
        "repost_count": repost_count,
        "distinct_url_count": distinct_url_count,
        "seen_urls_json": json.dumps(seen_urls, ensure_ascii=False),
        "is_repost": is_repost,
        "last_score": final_score,
        "score_method": final_score_method,
        "track_winner": final_track_winner,
        "liveness_status": final_liveness,
        "enrichment_method": payload["enrichment_method"] or str(prev.get("enrichment_method") or ""),
        "modality_confirmed": (
            0
            if str(payload["work_model"] or "").strip().lower() in {"hybrid", "hibrido", "híbrido", "onsite", "on-site", "presencial"}
            else (payload["modality_confirmed"] if payload["modality_confirmed_explicit"] else int(prev.get("modality_confirmed") or 0))
        ),
        "scoring_version": final_scoring_version,
        "reentry_attempts": final_reentry_attempts,
    }


_DEAD_LIVENESS = frozenset({"dead_http_404", "dead_soft_404"})


def _job_quality_rank(job: dict[str, Any], index: int) -> tuple[int, int, int, int, int, int]:
    liveness = str(job.get("liveness_status") or "").strip().lower()
    if liveness == "alive":
        liveness_rank = 3
    elif liveness in _DEAD_LIVENESS:
        liveness_rank = 0
    else:
        liveness_rank = 2

    desc_len = len(str(job.get("description") or "").strip())
    enrichment_rank = 1 if str(job.get("enrichment_status") or "").strip().lower() == "enriched" else 0
    try:
        score = int(job.get("score") or 0)
    except (TypeError, ValueError):
        score = 0

    skills = job.get("skills")
    if isinstance(skills, list):
        skills_len = len(skills)
    else:
        skills_len = len(str(skills or "").strip())

    return (liveness_rank, desc_len, enrichment_rank, score, skills_len, -index)


def _is_repost_candidate_update(
    existing_row: sqlite3.Row,
    keys: DedupKeys,
    published_at: str,
) -> bool:
    """Retorna True se a observação traz URL distinta ou data de publicação mais recente."""
    prev = dict(existing_row)
    try:
        seen_urls = list(json.loads(prev.get("seen_urls_json") or "[]"))
    except json.JSONDecodeError:
        seen_urls = []
    if prev.get("url_norm") and not seen_urls:
        seen_urls.append(prev["url_norm"])

    url_identity = _url_identity_for_tracking(keys)
    if url_identity and url_identity not in seen_urls:
        return True

    if published_at:
        last_published_at = prev.get("last_published_at") or prev.get("first_published_at") or ""
        if not last_published_at:
            return True
        prev_last_pub_dt = _parse_iso_datetime(last_published_at)
        new_pub_dt = _parse_iso_datetime(published_at)
        if prev_last_pub_dt and new_pub_dt and new_pub_dt > prev_last_pub_dt:
            return True
        if not prev_last_pub_dt and published_at > last_published_at:
            return True

    return False


def deduplicate_jobs(
    jobs: Iterable[dict[str, Any]],
    *,
    store: RadarStore | None = None,
    check_store: bool = True,
    track_reposts: bool = True,
    backfill_out: list[dict[str, Any]] | None = None,
    backfill_min_desc_chars: int = MIN_DESCRIPTION_CHARS,
    reference_now: datetime | str | None = None,
) -> list[dict[str, Any]]:
    """Elimina duplicatas intra-lote (mantendo a melhor versão) e contra o banco (se check_store=True)."""
    job_list = [job for job in jobs if isinstance(job, dict)]
    if not job_list:
        return []

    n = len(job_list)
    keys_per_job = [extract_dedup_keys(job) for job in job_list]
    prefixed_per_job = [keys.as_prefixed_keys() for keys in keys_per_job]

    # Union-Find para agrupar equivalência transitiva por qualquer chave compartilhada
    parent = list(range(n))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    first_owner: dict[str, int] = {}
    all_prefixed: set[str] = set()
    for idx, pkeys in enumerate(prefixed_per_job):
        for pkey in pkeys:
            all_prefixed.add(pkey)
            owner = first_owner.get(pkey)
            if owner is None:
                first_owner[pkey] = idx
            else:
                union(owner, idx)

    seen_in_store: set[str] = set()
    backfill_eligible_keys: set[str] = set()
    terminal_keys: set[str] = set()
    if check_store and store is not None and store.enabled and all_prefixed:
        seen_in_store = store._find_seen_prefixed_keys(all_prefixed)
        if backfill_out is not None and seen_in_store and hasattr(store, "find_backfill_eligible_keys"):
            backfill_eligible_keys = store.find_backfill_eligible_keys(
                seen_in_store,
                min_description_chars=backfill_min_desc_chars,
                reference_now=reference_now,
            )
            if hasattr(store, "find_terminal_keys"):
                terminal_keys = store.find_terminal_keys(seen_in_store)

    def _is_backfill_eligible(idx: int) -> bool:
        # URL/ID já conhecidos decidem sozinhos; empresa+título só vale para anúncio com URL/ID inéditos
        seen_ids = [
            pkey
            for pkey in prefixed_per_job[idx]
            if pkey in seen_in_store and not pkey.startswith("cross_board_key:")
        ]
        if seen_ids:
            return all(pkey in backfill_eligible_keys for pkey in seen_ids)
        return any(pkey in backfill_eligible_keys for pkey in prefixed_per_job[idx])

    clusters: dict[int, list[int]] = {}
    for idx in range(n):
        root = find(idx)
        clusters.setdefault(root, []).append(idx)

    winners: list[tuple[int, dict[str, Any]]] = []
    for member_indices in clusters.values():
        best_idx = max(member_indices, key=lambda idx: _job_quality_rank(job_list[idx], idx))
        if seen_in_store:
            cluster_seen = any(
                pkey in seen_in_store
                for idx in member_indices
                for pkey in prefixed_per_job[idx]
            )
            if cluster_seen:
                cluster_terminal = any(
                    pkey in terminal_keys
                    for idx in member_indices
                    for pkey in prefixed_per_job[idx]
                )
                eligible_members = (
                    [idx for idx in member_indices if _is_backfill_eligible(idx)]
                    if backfill_eligible_keys and not cluster_terminal
                    else []
                )
                cluster_backfill = bool(eligible_members)
                if cluster_backfill and backfill_out is not None:
                    best_eligible_idx = max(
                        eligible_members, key=lambda idx: _job_quality_rank(job_list[idx], idx)
                    )
                    cand = dict(job_list[best_eligible_idx])
                    cand["_backfill_candidate"] = True
                    backfill_out.append(cand)
                if not cluster_backfill and track_reposts and store is not None and store.enabled:
                    ordered_members = [best_idx] + [idx for idx in member_indices if idx != best_idx]
                    recorded_identities: set[str] = set()
                    for idx in ordered_members:
                        url_id = _url_identity_for_tracking(keys_per_job[idx])
                        if url_id and url_id in recorded_identities:
                            continue
                        if url_id:
                            recorded_identities.add(url_id)
                        store.record_repost_observation(job_list[idx], keys=keys_per_job[idx])
                continue

        first_pos = min(member_indices)
        winners.append((first_pos, job_list[best_idx]))

    winners.sort(key=lambda pair: pair[0])
    return [job for _, job in winners]


def _infer_blacklist_origin(path: Path, explicit_origin: str | None = None) -> str:
    if explicit_origin:
        return explicit_origin
    name = path.name.lower()
    if "blacklist" in name:
        return "master_blacklist"
    if "seen" in name:
        return "all_seen"
    return "blacklist_import"


def _load_validated_url_list(path: Path) -> tuple[list[str], int]:
    """Valida que o arquivo JSON é list[str] de URLs HTTP(S), tolerando raros fragmentos históricos truncados."""
    resolved = path.resolve(strict=False)
    for part in (*path.parts, *resolved.parts):
        if _SUSPICIOUS_BLACKLIST_NAME_RE.search(part):
            raise ValueError(
                f"Arquivo rejeitado por caminho/alvo suspeito não relacionado a vagas: {path.name}"
            )
    if not resolved.exists():
        raise FileNotFoundError(f"Arquivo de blacklist não encontrado: {path}")
    if not resolved.is_file():
        raise ValueError(f"Caminho de blacklist não é arquivo: {path}")

    file_size = resolved.stat().st_size
    if file_size > MAX_BLACKLIST_BYTES:
        raise ValueError(
            f"Arquivo de blacklist excede o limite de {MAX_BLACKLIST_BYTES} bytes: {path.name} ({file_size} bytes)"
        )

    try:
        raw_text = resolved.read_text(encoding="utf-8-sig")
        data = json.loads(raw_text)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Arquivo JSON inválido em {path.name}: {exc}") from exc

    if not isinstance(data, list):
        raise ValueError(
            f"Formato inválido em {path.name}: esperado list[str] de URLs, recebido {type(data).__name__}"
        )

    urls: list[str] = []
    skipped_invalid = 0
    first_bad: tuple[int, str] | None = None
    non_empty_total = 0

    for idx, item in enumerate(data):
        if not isinstance(item, str):
            raise ValueError(
                f"Formato inválido em {path.name} (índice {idx}): esperado str URL, recebido {type(item).__name__}"
            )
        cleaned = item.strip()
        if not cleaned:
            continue
        non_empty_total += 1
        while cleaned.lower().startswith(("https://https://", "http://http://", "https://http://", "http://https://")):
            cleaned = cleaned.split("://", 1)[1]
        parsed = urlsplit(cleaned)
        host = (parsed.hostname or "").strip()
        if parsed.scheme.lower() in {"http", "https"} and "." in host and _HTTP_URL_RE.match(cleaned):
            urls.append(cleaned)
        else:
            skipped_invalid += 1
            if first_bad is None:
                first_bad = (idx, cleaned[:80])

    if non_empty_total > 0 and (len(urls) == 0 or (len(urls) / non_empty_total) < 0.80):
        bad_idx, bad_sample = first_bad or (0, "")
        raise ValueError(
            f"Entrada não é URL HTTP(S) válida em {path.name} (índice {bad_idx}, válidas {len(urls)}/{non_empty_total}): {bad_sample!r}"
        )
    return urls, skipped_invalid


def _coerce_keys(job_or_keys: dict[str, Any] | DedupKeys | str) -> DedupKeys:
    if isinstance(job_or_keys, DedupKeys):
        return job_or_keys
    return extract_dedup_keys(job_or_keys)


_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS seen_urls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key_type TEXT NOT NULL,
    key_value TEXT NOT NULL,
    prefixed_key TEXT NOT NULL,
    job_key TEXT DEFAULT '',
    origin TEXT NOT NULL,
    raw_url TEXT DEFAULT '',
    first_seen_at TEXT NOT NULL,
    UNIQUE(key_type, key_value)
);

CREATE INDEX IF NOT EXISTS idx_seen_urls_prefixed ON seen_urls(prefixed_key);
CREATE INDEX IF NOT EXISTS idx_seen_urls_job_key ON seen_urls(job_key);

CREATE TABLE IF NOT EXISTS job_history (
    job_key TEXT PRIMARY KEY,
    url_norm TEXT NOT NULL,
    raw_url TEXT DEFAULT '',
    gupy_id TEXT,
    linkedin_id TEXT,
    inhire_uuid TEXT,
    greenhouse_id TEXT,
    indeed_jk TEXT,
    glassdoor_jl TEXT,
    cross_board_key TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    company TEXT NOT NULL DEFAULT '',
    source TEXT DEFAULT '',
    section TEXT DEFAULT '',
    work_model TEXT DEFAULT '',
    city TEXT DEFAULT '',
    description TEXT DEFAULT '',
    reasons TEXT DEFAULT '',
    decision TEXT DEFAULT '',
    first_published_at TEXT DEFAULT '',
    last_published_at TEXT DEFAULT '',
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    seen_count INTEGER NOT NULL DEFAULT 1,
    repost_count INTEGER NOT NULL DEFAULT 1,
    distinct_url_count INTEGER NOT NULL DEFAULT 1,
    seen_urls_json TEXT NOT NULL DEFAULT '[]',
    is_repost INTEGER NOT NULL DEFAULT 0,
    last_score INTEGER DEFAULT 0,
    score_method TEXT DEFAULT '',
    track_winner TEXT DEFAULT '',
    liveness_status TEXT DEFAULT 'unknown',
    enrichment_method TEXT NOT NULL DEFAULT '',
    modality_confirmed INTEGER NOT NULL DEFAULT 0,
    scoring_version TEXT NOT NULL DEFAULT 'legacy_pre_20261223',
    reentry_attempts INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_job_history_cross_board ON job_history(cross_board_key);
CREATE INDEX IF NOT EXISTS idx_job_history_gupy_id ON job_history(gupy_id);
CREATE INDEX IF NOT EXISTS idx_job_history_linkedin_id ON job_history(linkedin_id);
CREATE INDEX IF NOT EXISTS idx_job_history_inhire_uuid ON job_history(inhire_uuid);
CREATE INDEX IF NOT EXISTS idx_job_history_greenhouse_id ON job_history(greenhouse_id);

CREATE TABLE IF NOT EXISTS gate_audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_key TEXT NOT NULL,
    url_norm TEXT NOT NULL,
    title TEXT NOT NULL,
    company TEXT NOT NULL,
    rule_id TEXT NOT NULL,
    reason TEXT NOT NULL,
    span TEXT NOT NULL,
    rejected_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_gate_audit_rule_id ON gate_audit_log(rule_id);
CREATE INDEX IF NOT EXISTS idx_gate_audit_job_key ON gate_audit_log(job_key);

CREATE TABLE IF NOT EXISTS applications (
    job_key TEXT PRIMARY KEY,
    status TEXT NOT NULL CHECK(status IN ('nova','salva','aplicada','entrevista','descartada')),
    track_used TEXT DEFAULT '',
    note TEXT DEFAULT '',
    updated_at TEXT NOT NULL,
    FOREIGN KEY(job_key) REFERENCES job_history(job_key)
);

CREATE VIRTUAL TABLE IF NOT EXISTS jobs_fts USING fts5(
    job_key UNINDEXED,
    title,
    company,
    description,
    section,
    reasons,
    tokenize='unicode61 remove_diacritics 2'
);
"""


class RadarStore:
    """Armazenamento local SQLite WAL+FTS5 para deduplicação, histórico e CRM."""

    def __init__(self, db_path: str | Path | None = None, *, enabled: bool = True):
        self.db_path: str | Path | None = db_path
        self.enabled: bool = bool(enabled and db_path is not None and str(db_path).strip() != "")
        self.conn: sqlite3.Connection | None = None

        if not self.enabled:
            return

        path_str = str(db_path).strip()
        if path_str != ":memory:":
            path_obj = Path(path_str)
            path_obj.parent.mkdir(parents=True, exist_ok=True)
            target = str(path_obj)
        else:
            target = ":memory:"

        self.conn = sqlite3.connect(target)
        try:
            self.conn.row_factory = sqlite3.Row
            self._configure_and_init_schema()
        except Exception:
            self.close()
            raise

    def _configure_and_init_schema(self) -> None:
        assert self.conn is not None
        self.conn.execute("PRAGMA busy_timeout = 5000;")
        last_exc: sqlite3.OperationalError | None = None
        for attempt in range(5):
            try:
                self.conn.execute("PRAGMA journal_mode = WAL;")
                self.conn.execute("PRAGMA foreign_keys = ON;")
                self.conn.execute("PRAGMA synchronous = NORMAL;")
                self.conn.executescript(_SCHEMA_SQL)
                cols = {
                    str(row[1])
                    for row in self.conn.execute("PRAGMA table_info(job_history)").fetchall()
                }
                if "scoring_version" not in cols:
                    self.conn.execute(
                        f"ALTER TABLE job_history ADD COLUMN scoring_version TEXT NOT NULL DEFAULT '{LEGACY_SCORING_VERSION}'"
                    )
                if "reentry_attempts" not in cols:
                    self.conn.execute(
                        "ALTER TABLE job_history ADD COLUMN reentry_attempts INTEGER NOT NULL DEFAULT 0"
                    )
                if "enrichment_method" not in cols:
                    self.conn.execute(
                        "ALTER TABLE job_history ADD COLUMN enrichment_method TEXT NOT NULL DEFAULT ''"
                    )
                if "modality_confirmed" not in cols:
                    self.conn.execute(
                        "ALTER TABLE job_history ADD COLUMN modality_confirmed INTEGER NOT NULL DEFAULT 0"
                    )
                # Cria VIEW de compatibilidade seen_keys somente se não existir tabela legada com mesmo nome
                existing_seen_keys = self.conn.execute(
                    "SELECT type FROM sqlite_master WHERE name = 'seen_keys'"
                ).fetchone()
                if existing_seen_keys is None:
                    self.conn.execute(
                        """
                        CREATE VIEW IF NOT EXISTS seen_keys AS
                        SELECT id, key_type, key_value, prefixed_key, job_key, origin, raw_url, first_seen_at
                        FROM seen_urls
                        """
                    )
                self.conn.commit()
                return
            except sqlite3.OperationalError as exc:
                msg = str(exc).lower()
                if ("locked" in msg or "busy" in msg) and attempt < 4:
                    last_exc = exc
                    time.sleep(0.05 * (attempt + 1))
                    continue
                raise
        if last_exc is not None:
            raise last_exc

    def close(self) -> None:
        if self.conn is not None:
            self.conn.close()
            self.conn = None

    def __enter__(self) -> RadarStore:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def is_seen_or_blacklisted(
        self, job_or_keys: dict[str, Any] | DedupKeys | str
    ) -> tuple[bool, str]:
        if not self.enabled or self.conn is None:
            return False, ""
        keys = _coerce_keys(job_or_keys)
        pairs = keys.as_typed_pairs()
        if not pairs:
            return False, ""

        placeholders = " OR ".join("(key_type = ? AND key_value = ?)" for _ in pairs)
        params: list[str] = []
        for ktype, kval in pairs:
            params.extend((ktype, kval))

        row = self.conn.execute(
            f"""
            SELECT origin, key_type, key_value
            FROM seen_urls
            WHERE {placeholders}
            ORDER BY CASE key_type
                WHEN 'url_norm' THEN 1
                WHEN 'gupy_id' THEN 2
                WHEN 'linkedin_id' THEN 3
                WHEN 'inhire_uuid' THEN 4
                WHEN 'greenhouse_id' THEN 5
                WHEN 'indeed_jk' THEN 6
                WHEN 'glassdoor_jl' THEN 7
                ELSE 8
            END
            LIMIT 1
            """,
            params,
        ).fetchone()
        if row is None:
            return False, ""
        return True, f"{row['origin']}:{row['key_type']}:{row['key_value']}"

    def is_seen(self, job_or_keys: dict[str, Any] | DedupKeys | str) -> bool:
        found, _ = self.is_seen_or_blacklisted(job_or_keys)
        return found

    def _find_seen_prefixed_keys(self, prefixed_keys: Iterable[str]) -> set[str]:
        if not self.enabled or self.conn is None:
            return set()
        key_list = list(prefixed_keys)
        if not key_list:
            return set()
        found: set[str] = set()
        chunk_size = 450
        for start in range(0, len(key_list), chunk_size):
            chunk = key_list[start : start + chunk_size]
            placeholders = ",".join("?" for _ in chunk)
            rows = self.conn.execute(
                f"SELECT prefixed_key FROM seen_urls WHERE prefixed_key IN ({placeholders})",
                chunk,
            ).fetchall()
            for row in rows:
                found.add(row[0])
        return found

    @staticmethod
    def _terminal_history_sql_and_params(table_alias: str = "j") -> tuple[str, list[Any]]:
        alias = str(table_alias or "").strip()
        if not alias:
            raise ValueError("table_alias obrigatorio para evitar colisao de colunas na subquery SQL")
        term_ph = ",".join("?" for _ in _TERMINAL_REENTRY_DECISIONS)
        dead_ph = ",".join("?" for _ in _DEAD_LIVENESS_SQL_VALUES)
        sql = (
            f"coalesce({alias}.decision, '') IN ({term_ph}) "
            f"OR coalesce({alias}.decision, '') LIKE 'presented_%' "
            f"OR coalesce({alias}.liveness_status, 'unknown') IN ({dead_ph})"
        )
        return sql, [*_TERMINAL_REENTRY_DECISIONS, *_DEAD_LIVENESS_SQL_VALUES]

    @staticmethod
    def _awaiting_ai_window_bounds(reference_now: datetime | str | None) -> tuple[datetime, str]:
        ref_dt = _parse_iso_datetime(reference_now) if reference_now else None
        if ref_dt is None:
            ref_dt = datetime.now(BR_TZ)
        awaiting_min_dt = ref_dt - timedelta(days=MAX_AWAITING_AI_AGE_DAYS)
        return awaiting_min_dt, awaiting_min_dt.strftime("%Y-%m-%d")

    @classmethod
    def _reentry_where_sql_and_params(
        cls,
        table_alias: str = "j",
        *,
        min_description_chars: int = MIN_DESCRIPTION_CHARS,
        current_scoring_version: str = CURRENT_SCORING_VERSION,
        awaiting_ai_min_date_str: str = "",
        max_awaiting_ai_attempts: int = MAX_AWAITING_AI_ATTEMPTS,
    ) -> tuple[str, list[Any]]:
        alias = str(table_alias or "").strip()
        if not alias or not alias.isidentifier():
            raise ValueError("table_alias invalido para subquery SQL")
        term_sql, term_params = cls._terminal_history_sql_and_params(alias)
        app_ph = ",".join("?" for _ in _TERMINAL_APPLICATION_STATUSES)
        min_chars = int(min_description_chars)
        cur_ver = str(current_scoring_version or CURRENT_SCORING_VERSION).strip()
        sql = f"""
            NOT ({term_sql})
            AND NOT EXISTS (
                SELECT 1 FROM applications a
                WHERE a.job_key = {alias}.job_key
                  AND lower(a.status) IN ({app_ph})
            )
            AND (
                {alias}.decision = 'semantic_api_fallback'
                OR (
                    {alias}.decision IN ('awaiting_ai', 'liveness_unverified')
                    AND NOT (
                        {alias}.decision = 'liveness_unverified'
                        AND lower(coalesce({alias}.source, '')) = 'jobspy_indeed'
                        AND lower(coalesce({alias}.score_method, '')) = 'radar_v3_hybrid'
                        AND coalesce({alias}.scoring_version, '') = ?
                    )
                    AND coalesce({alias}.reentry_attempts, 0) < ?
                    AND coalesce(nullif({alias}.last_published_at, ''), nullif({alias}.first_published_at, ''), {alias}.first_seen_at) >= ?
                )
                OR (
                    {alias}.decision = 'below_min_score'
                    AND (
                        length(trim(coalesce({alias}.description, ''))) < ?
                        OR coalesce({alias}.scoring_version, '') != ?
                    )
                )
                OR (
                    {alias}.decision = 'gate_rejected'
                    AND (
                        length(trim(coalesce({alias}.description, ''))) < ?
                        OR coalesce({alias}.scoring_version, '') != ?
                    )
                )
            )
        """
        params: list[Any] = [
            *term_params,
            *_TERMINAL_APPLICATION_STATUSES,
            cur_ver,
            int(max_awaiting_ai_attempts),
            str(awaiting_ai_min_date_str or ""),
            min_chars,
            cur_ver,
            min_chars,
            cur_ver,
        ]
        return sql, params

    def find_terminal_keys(self, prefixed_keys: Iterable[str]) -> set[str]:
        """Retorna prefixed_keys ligadas a vagas recomendadas, apresentadas, mortas, blacklistadas ou com status terminal em applications."""
        if not self.enabled or self.conn is None:
            return set()
        key_list = list(dict.fromkeys(str(k) for k in prefixed_keys if k))
        if not key_list:
            return set()
        found: set[str] = set()
        chunk_size = 450
        term_sql, term_params = self._terminal_history_sql_and_params("j")
        app_ph = ",".join("?" for _ in _TERMINAL_APPLICATION_STATUSES)
        base_params: list[Any] = [*term_params, *_TERMINAL_APPLICATION_STATUSES]
        for start in range(0, len(key_list), chunk_size):
            chunk = key_list[start : start + chunk_size]
            placeholders = ",".join("?" for _ in chunk)
            rows = self.conn.execute(
                f"""
                SELECT s.prefixed_key
                FROM seen_urls s
                LEFT JOIN job_history j ON j.job_key = s.job_key
                WHERE s.prefixed_key IN ({placeholders})
                  AND (
                      (j.job_key IS NOT NULL AND ({term_sql}))
                      OR EXISTS (
                          SELECT 1 FROM applications a
                          WHERE a.job_key = s.job_key
                            AND lower(a.status) IN ({app_ph})
                      )
                      OR (coalesce(s.job_key, '') = '' AND coalesce(s.origin, '') != 'pipeline_run')
                  )
                """,
                [*chunk, *base_params],
            ).fetchall()
            for row in rows:
                found.add(row[0])
        return found

    def find_backfill_eligible_keys(
        self,
        prefixed_keys: Iterable[str],
        *,
        min_description_chars: int = MIN_DESCRIPTION_CHARS,
        current_scoring_version: str = CURRENT_SCORING_VERSION,
        reference_now: datetime | str | None = None,
    ) -> set[str]:
        """Retorna prefixed_keys elegíveis à reentrada (descrição pendente, versão antiga, fallback Gemini ou awaiting_ai dentro dos limites)."""
        if not self.enabled or self.conn is None:
            return set()
        key_list = list(dict.fromkeys(str(k) for k in prefixed_keys if k))
        if not key_list:
            return set()
        awaiting_min_dt, min_date_str = self._awaiting_ai_window_bounds(reference_now)
        where_sql, where_params = self._reentry_where_sql_and_params(
            "j",
            min_description_chars=min_description_chars,
            current_scoring_version=current_scoring_version,
            awaiting_ai_min_date_str=min_date_str,
        )
        found: set[str] = set()
        chunk_size = 450
        for start in range(0, len(key_list), chunk_size):
            chunk = key_list[start : start + chunk_size]
            placeholders = ",".join("?" for _ in chunk)
            rows = self.conn.execute(
                f"""
                SELECT s.prefixed_key, j.decision, j.last_published_at, j.first_published_at, j.first_seen_at
                FROM seen_urls s
                JOIN job_history j ON j.job_key = s.job_key
                WHERE s.prefixed_key IN ({placeholders})
                  AND ({where_sql})
                """,
                [*chunk, *where_params],
            ).fetchall()
            for row in rows:
                if str(row["decision"] or "").strip() in {"awaiting_ai", "liveness_unverified"}:
                    pub_or_seen = str(
                        row["last_published_at"] or row["first_published_at"] or row["first_seen_at"] or ""
                    ).strip()
                    ref_pub_dt = _parse_iso_datetime(pub_or_seen)
                    if ref_pub_dt is not None and ref_pub_dt < awaiting_min_dt:
                        continue
                found.add(row[0])
        return found

    def list_backfill_candidates(
        self,
        *,
        min_description_chars: int = MIN_DESCRIPTION_CHARS,
        cutoff_iso: str = "",
        current_scoring_version: str = CURRENT_SCORING_VERSION,
        reference_now: datetime | str | None = None,
    ) -> list[dict[str, Any]]:
        """Lista vagas elegíveis à reentrada (descrição pendente, regra desatualizada, fallback Gemini ou awaiting_ai)."""
        if not self.enabled or self.conn is None:
            return []
        clean_cutoff = str(cutoff_iso or "").strip()
        min_chars = int(min_description_chars)
        cur_ver = str(current_scoring_version or CURRENT_SCORING_VERSION).strip()
        awaiting_min_dt, min_date_str = self._awaiting_ai_window_bounds(reference_now)

        where_sql, where_params = self._reentry_where_sql_and_params(
            "j",
            min_description_chars=min_chars,
            current_scoring_version=cur_ver,
            awaiting_ai_min_date_str=min_date_str,
        )
        sql = f"SELECT j.* FROM job_history j WHERE ({where_sql})"
        params: list[Any] = list(where_params)
        if clean_cutoff:
            sql += " AND j.last_seen_at >= ?"
            params.append(clean_cutoff)
        sql += " ORDER BY j.last_seen_at DESC"
        rows = self.conn.execute(sql, params).fetchall()
        candidates: list[dict[str, Any]] = []
        for row in rows:
            pub = str(row["last_published_at"] or row["first_published_at"] or "").strip()
            desc = str(row["description"] or "")
            url = str(row["raw_url"] or row["url_norm"] or "").strip()
            prev_decision = str(row["decision"] or "").strip()
            prev_ver = str(row["scoring_version"] or LEGACY_SCORING_VERSION).strip()
            if prev_decision in {"awaiting_ai", "liveness_unverified"}:
                ref_pub_dt = _parse_iso_datetime(pub or str(row["first_seen_at"] or ""))
                if ref_pub_dt is not None and ref_pub_dt < awaiting_min_dt:
                    continue
                reentry_reason = prev_decision
            elif prev_decision == "semantic_api_fallback":
                reentry_reason = prev_decision
            elif len(desc.strip()) < min_chars:
                reentry_reason = "short_description"
            elif prev_ver != cur_ver:
                reentry_reason = "rule_upgrade"
            else:
                reentry_reason = "backfill"
            candidates.append(
                {
                    "job_key": str(row["job_key"] or ""),
                    "title": str(row["title"] or ""),
                    "company": str(row["company"] or ""),
                    "url": url,
                    "source": str(row["source"] or ""),
                    "section": str(row["section"] or ""),
                    "work_model": str(row["work_model"] or ""),
                    "city": str(row["city"] or ""),
                    "published_at": pub,
                    "published_at_br": pub,
                    "published_date": pub,
                    "description": desc,
                    "description_length": len(desc),
                    "liveness_status": str(row["liveness_status"] or "unknown").strip() or "unknown",
                    "enrichment_attempts": 0,
                    "enrichment_status": "not_attempted",
                    "enrichment_method": str(row["enrichment_method"] or "").strip(),
                    "modality_confirmed_by_source": bool(row["modality_confirmed"]),
                    "enrichment_error": "",
                    "liveness_span": "",
                    "is_repost": bool(row["is_repost"]),
                    "_backfill_candidate": True,
                    "_reentry_reason": reentry_reason,
                    "_prev_decision": prev_decision,
                }
            )
        return candidates

    def deduplicate_jobs(
        self,
        jobs: Iterable[dict[str, Any]],
        *,
        check_store: bool = True,
        track_reposts: bool = True,
        backfill_out: list[dict[str, Any]] | None = None,
        backfill_min_desc_chars: int = MIN_DESCRIPTION_CHARS,
        reference_now: datetime | str | None = None,
    ) -> list[dict[str, Any]]:
        return deduplicate_jobs(
            jobs,
            store=self,
            check_store=check_store,
            track_reposts=track_reposts,
            backfill_out=backfill_out,
            backfill_min_desc_chars=backfill_min_desc_chars,
            reference_now=reference_now,
        )

    def _resolve_existing_job_key(self, keys: DedupKeys) -> str | None:
        assert self.conn is not None
        pairs = keys.as_typed_pairs()
        if pairs:
            placeholders = " OR ".join("(key_type = ? AND key_value = ?)" for _ in pairs)
            params: list[str] = []
            for ktype, kval in pairs:
                params.extend((ktype, kval))
            row = self.conn.execute(
                f"SELECT job_key FROM seen_urls WHERE ({placeholders}) AND job_key != '' LIMIT 1",
                params,
            ).fetchone()
            if row is not None and row[0]:
                return str(row[0])

        checks: list[tuple[str, str]] = []
        if keys.primary_key:
            checks.append(("job_key = ?", keys.primary_key))
        if keys.cross_board_key:
            checks.append(("cross_board_key = ?", keys.cross_board_key))
        if keys.gupy_id:
            checks.append(("gupy_id = ?", keys.gupy_id))
        if keys.linkedin_id:
            checks.append(("linkedin_id = ?", keys.linkedin_id))
        if keys.inhire_uuid:
            checks.append(("inhire_uuid = ?", keys.inhire_uuid))
        if keys.greenhouse_id:
            checks.append(("greenhouse_id = ?", keys.greenhouse_id))
        if keys.indeed_jk:
            checks.append(("indeed_jk = ?", keys.indeed_jk))
        if keys.glassdoor_jl:
            checks.append(("glassdoor_jl = ?", keys.glassdoor_jl))
        if keys.url_norm and not keys.url_is_generic_container:
            checks.append(("url_norm = ?", keys.url_norm))

        if checks:
            where_sql = " OR ".join(clause for clause, _ in checks)
            values = [val for _, val in checks]
            row = self.conn.execute(
                f"SELECT job_key FROM job_history WHERE {where_sql} LIMIT 1",
                values,
            ).fetchone()
            if row is not None and row[0]:
                return str(row[0])
        return None

    def _persist_observation(
        self,
        merged: dict[str, Any],
        keys: DedupKeys,
        *,
        origin: str,
        raw_url: str,
        now_str: str,
        violation_rows: list[tuple[str, str, str]],
    ) -> None:
        assert self.conn is not None
        job_key = merged["job_key"]
        key_rows = [
            (ktype, kval, f"{ktype}:{kval}", job_key, origin, raw_url, now_str)
            for ktype, kval in keys.as_typed_pairs()
        ]
        with self.conn:
            self.conn.execute(
                _UPSERT_JOB_HISTORY_SQL,
                tuple(merged[col] for col in _JOB_HISTORY_COLUMNS),
            )
            if key_rows:
                self.conn.executemany(
                    """
                    INSERT INTO seen_urls
                        (key_type, key_value, prefixed_key, job_key, origin, raw_url, first_seen_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(key_type, key_value) DO UPDATE SET
                        job_key = CASE WHEN seen_urls.job_key = '' THEN excluded.job_key ELSE seen_urls.job_key END
                    """,
                    key_rows,
                )
            self.conn.execute("DELETE FROM jobs_fts WHERE job_key = ?", (job_key,))
            self.conn.execute(
                """
                INSERT INTO jobs_fts (job_key, title, company, description, section, reasons)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    job_key,
                    merged["title"],
                    merged["company"],
                    merged["description"],
                    merged["section"],
                    merged["reasons"],
                ),
            )
            if violation_rows:
                self.conn.executemany(
                    """
                    INSERT INTO gate_audit_log
                        (job_key, url_norm, title, company, rule_id, reason, span, rejected_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (job_key, merged["url_norm"], merged["title"], merged["company"], rid, rsn, spn, now_str)
                        for rid, rsn, spn in violation_rows
                    ],
                )

    def record_repost_observation(
        self,
        job: dict[str, Any],
        *,
        keys: DedupKeys | None = None,
        seen_at: str | None = None,
        origin: str = "pipeline_run",
    ) -> dict[str, Any] | None:
        """Atualiza job_history para repostagens detectadas no dedup (nova URL ou published_at mais recente)."""
        if not self.enabled or self.conn is None:
            return None
        resolved_keys = keys if keys is not None else extract_dedup_keys(job)
        existing_key = self._resolve_existing_job_key(resolved_keys)
        if not existing_key:
            return None

        existing_row = self.conn.execute(
            "SELECT * FROM job_history WHERE job_key = ?",
            (existing_key,),
        ).fetchone()
        if existing_row is None:
            return None

        published_at = _extract_published_at(job)
        if not _is_repost_candidate_update(existing_row, resolved_keys, published_at):
            return None

        now_str = str(seen_at).strip() if seen_at else _now_iso()
        payload = _extract_observation_payload(
            job,
            decision="",
            score=None,
            track_winner="",
        )
        # Preserva avaliação consolidada anterior se a vaga foi interceptada no pré-score
        if int(existing_row["last_score"] or 0) > 0:
            payload["score"] = 0
            payload["score_explicit"] = False
            payload["score_method"] = ""
            payload["track_winner"] = ""
            payload["reasons"] = ""

        merged = _merge_history_record(existing_key, payload, resolved_keys, existing_row, now_str)
        self._persist_observation(
            merged,
            resolved_keys,
            origin=origin,
            raw_url=payload["raw_url"],
            now_str=now_str,
            violation_rows=[],
        )

        saved_row = self.conn.execute(
            "SELECT * FROM job_history WHERE job_key = ?",
            (existing_key,),
        ).fetchone()
        assert saved_row is not None
        return _row_to_job_dict(saved_row)

    def record_job_observation(
        self,
        job: dict[str, Any],
        *,
        decision: str = "",
        score: int | None = None,
        track_winner: str = "",
        gate_violations: Any = None,
        seen_at: str | None = None,
        origin: str = "pipeline_run",
        keys: DedupKeys | None = None,
        is_backfill: bool = False,
        ai_evaluated: bool = False,
    ) -> dict[str, Any]:
        """Persiste/atualiza histórico, chaves vistas, FTS5, reposts e auditoria do gate."""
        resolved_keys = keys if keys is not None else extract_dedup_keys(job)
        now_str = str(seen_at).strip() if seen_at else _now_iso()
        resolved_backfill = bool(is_backfill or job.get("_backfill_candidate"))
        payload = _extract_observation_payload(
            job,
            decision=decision,
            score=score,
            track_winner=track_winner,
        )

        if not self.enabled or self.conn is None:
            merged = _merge_history_record(
                resolved_keys.primary_key,
                payload,
                resolved_keys,
                None,
                now_str,
                is_backfill=resolved_backfill,
            )
            merged["is_repost"] = False
            return merged

        existing_key = self._resolve_existing_job_key(resolved_keys)
        job_key = existing_key or resolved_keys.primary_key or resolved_keys.url_norm or f"job:{now_str}"
        existing_row = self.conn.execute(
            "SELECT * FROM job_history WHERE job_key = ?",
            (job_key,),
        ).fetchone()

        merged = _merge_history_record(
            job_key,
            payload,
            resolved_keys,
            existing_row,
            now_str,
            is_backfill=resolved_backfill,
            ai_evaluated=ai_evaluated,
        )
        violation_rows = _extract_violation_tuples(gate_violations)
        self._persist_observation(
            merged,
            resolved_keys,
            origin=origin,
            raw_url=payload["raw_url"],
            now_str=now_str,
            violation_rows=violation_rows,
        )

        saved_row = self.conn.execute(
            "SELECT * FROM job_history WHERE job_key = ?",
            (job_key,),
        ).fetchone()
        assert saved_row is not None
        return _row_to_job_dict(saved_row)

    def upsert_job(
        self,
        job: dict[str, Any],
        keys: DedupKeys | None = None,
        seen_at: str | None = None,
    ) -> dict[str, Any]:
        """Alias compatível com design.md para record_job_observation."""
        return self.record_job_observation(job, keys=keys, seen_at=seen_at)

    def record_gate_rejection(
        self,
        job: dict[str, Any],
        keys: DedupKeys | None = None,
        gate_result: Any = None,
        rejected_at: str | None = None,
    ) -> None:
        """Persiste rejeição do Estágio 2 (Hard-Constraint Gate) citando rule_id, reason e span."""
        self.record_job_observation(
            job,
            decision="gate_rejected",
            gate_violations=gate_result,
            seen_at=rejected_at,
            keys=keys,
        )

    def get_job(self, job_key: str) -> dict[str, Any] | None:
        if not self.enabled or self.conn is None:
            return None
        row = self.conn.execute(
            "SELECT * FROM job_history WHERE job_key = ?",
            (job_key,),
        ).fetchone()
        return _row_to_job_dict(row) if row is not None else None

    def set_application_status(
        self,
        job_key: str,
        status: str,
        track_used: str = "",
        note: str = "",
        updated_at: str | None = None,
    ) -> dict[str, Any]:
        clean_status = str(status or "").strip().lower()
        if clean_status not in VALID_APPLICATION_STATUSES:
            raise ValueError(
                f"Status inválido {status!r}; permitidos: {', '.join(VALID_APPLICATION_STATUSES)}"
            )
        clean_track = str(track_used or "").strip().upper()
        if clean_track not in VALID_TRACKS:
            raise ValueError(f"Trilha inválida {track_used!r}; permitidas: A, B, C ou vazio")
        ts = str(updated_at).strip() if updated_at else _now_iso()

        if not self.enabled or self.conn is None:
            return {
                "job_key": job_key,
                "status": clean_status,
                "track_used": clean_track,
                "note": str(note or ""),
                "updated_at": ts,
            }

        with self.conn:
            self.conn.execute(
                """
                INSERT INTO applications (job_key, status, track_used, note, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(job_key) DO UPDATE SET
                    status = excluded.status,
                    track_used = excluded.track_used,
                    note = excluded.note,
                    updated_at = excluded.updated_at
                """,
                (job_key, clean_status, clean_track, str(note or ""), ts),
            )
        row = self.conn.execute(
            "SELECT * FROM applications WHERE job_key = ?",
            (job_key,),
        ).fetchone()
        assert row is not None
        return dict(row)

    def list_applications(
        self, status: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        if not self.enabled or self.conn is None:
            return []
        safe_limit = _clamp_query_limit(limit)
        if status is not None:
            clean_status = str(status).strip().lower()
            if clean_status not in VALID_APPLICATION_STATUSES:
                raise ValueError(
                    f"Status inválido {status!r}; permitidos: {', '.join(VALID_APPLICATION_STATUSES)}"
                )
            rows = self.conn.execute(
                """
                SELECT a.job_key, a.status, a.track_used, a.note, a.updated_at,
                       j.title, j.company, j.url_norm, j.raw_url, j.section, j.last_score, j.track_winner,
                       j.work_model, j.city, j.source, j.description, j.liveness_status, j.enrichment_method, j.modality_confirmed
                FROM applications a
                JOIN job_history j ON j.job_key = a.job_key
                WHERE a.status = ?
                ORDER BY a.updated_at DESC
                LIMIT ?
                """,
                (clean_status, safe_limit),
            ).fetchall()
        else:
            rows = self.conn.execute(
                """
                SELECT a.job_key, a.status, a.track_used, a.note, a.updated_at,
                       j.title, j.company, j.url_norm, j.raw_url, j.section, j.last_score, j.track_winner,
                       j.work_model, j.city, j.source, j.description, j.liveness_status, j.enrichment_method, j.modality_confirmed
                FROM applications a
                JOIN job_history j ON j.job_key = a.job_key
                ORDER BY a.updated_at DESC
                LIMIT ?
                """,
                (safe_limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def search_fts(
        self,
        query: str,
        limit: int = 20,
        *,
        raw_fts: bool = False,
    ) -> list[dict[str, Any]]:
        if not self.enabled or self.conn is None:
            return []
        cleaned = str(query or "").strip()
        if not cleaned:
            return []
        safe_limit = _clamp_query_limit(limit)

        sql = """
            SELECT j.*, bm25(jobs_fts) AS fts_rank
            FROM jobs_fts
            JOIN job_history j ON j.job_key = jobs_fts.job_key
            WHERE jobs_fts MATCH ?
            ORDER BY fts_rank ASC, j.last_seen_at DESC
            LIMIT ?
        """
        if not raw_fts:
            safe_query = _sanitize_fts_fallback_query(cleaned)
            if not safe_query:
                return []
            rows = self.conn.execute(sql, (safe_query, safe_limit)).fetchall()
            return [_row_to_job_dict(row) for row in rows]

        try:
            rows = self.conn.execute(sql, (cleaned, safe_limit)).fetchall()
        except sqlite3.OperationalError:
            safe_query = _sanitize_fts_fallback_query(cleaned)
            if not safe_query:
                return []
            rows = self.conn.execute(sql, (safe_query, safe_limit)).fetchall()
        return [_row_to_job_dict(row) for row in rows]

    def list_reposts(
        self,
        min_seen_count: int = 2,
        *,
        only_flagged: bool = False,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        if not self.enabled or self.conn is None:
            return []
        safe_limit = _clamp_query_limit(limit)
        if only_flagged:
            rows = self.conn.execute(
                """
                SELECT * FROM job_history
                WHERE is_repost = 1
                ORDER BY repost_count DESC, seen_count DESC, last_seen_at DESC
                LIMIT ?
                """,
                (safe_limit,),
            ).fetchall()
        else:
            rows = self.conn.execute(
                """
                SELECT * FROM job_history
                WHERE is_repost = 1 OR seen_count >= ?
                ORDER BY is_repost DESC, repost_count DESC, seen_count DESC, last_seen_at DESC
                LIMIT ?
                """,
                (int(min_seen_count), safe_limit),
            ).fetchall()
        return [_row_to_job_dict(row) for row in rows]

    def list_gate_rejections(
        self, rule_id: str | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        if not self.enabled or self.conn is None:
            return []
        safe_limit = _clamp_query_limit(limit)
        if rule_id:
            rows = self.conn.execute(
                """
                SELECT g.*, COALESCE(j.raw_url, '') AS raw_url
                FROM gate_audit_log g
                LEFT JOIN job_history j ON j.job_key = g.job_key
                WHERE g.rule_id = ?
                ORDER BY g.rejected_at DESC, g.id DESC
                LIMIT ?
                """,
                (str(rule_id).strip(), safe_limit),
            ).fetchall()
        else:
            rows = self.conn.execute(
                """
                SELECT g.*, COALESCE(j.raw_url, '') AS raw_url
                FROM gate_audit_log g
                LEFT JOIN job_history j ON j.job_key = g.job_key
                ORDER BY g.rejected_at DESC, g.id DESC
                LIMIT ?
                """,
                (safe_limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def bootstrap_blacklists(
        self,
        paths: str | Path | Iterable[str | Path | tuple[str | Path, str]],
        *,
        origin: str | None = None,
        strict: bool = True,
        missing_ok: bool = False,
    ) -> dict[str, Any]:
        """Importa listas JSON list[str] de URLs para seen_urls em transação idempotente."""
        summary: dict[str, Any] = {
            "files_processed": 0,
            "urls_read": 0,
            "skipped_invalid_entries": 0,
            "keys_extracted": 0,
            "keys_inserted": 0,
            "keys_skipped": 0,
            "rejected_files": [],
        }
        if not self.enabled or self.conn is None:
            return summary

        if isinstance(paths, (str, Path)):
            entries: list[tuple[Path, str | None]] = [(Path(paths), origin)]
        else:
            entries = []
            for entry in paths:
                if entry is None:
                    continue
                if isinstance(entry, tuple) and len(entry) == 2:
                    entries.append((Path(entry[0]), str(entry[1]) if entry[1] else origin))
                else:
                    entries.append((Path(entry), origin))

        now_iso = _now_iso()
        batch_rows: list[tuple[str, str, str, str, str, str, str]] = []
        seen_in_batch: set[tuple[str, str]] = set()

        for path_obj, entry_origin in entries:
            if not path_obj.exists() and missing_ok:
                continue
            try:
                urls, skipped_invalid = _load_validated_url_list(path_obj)
            except (ValueError, FileNotFoundError) as exc:
                if strict:
                    raise
                summary["rejected_files"].append({"file": path_obj.name, "reason": str(exc)})
                continue

            resolved_origin = _infer_blacklist_origin(path_obj, entry_origin)
            summary["files_processed"] += 1
            summary["urls_read"] += len(urls)
            summary["skipped_invalid_entries"] += skipped_invalid

            for raw_url in urls:
                keys = extract_dedup_keys(raw_url)
                for ktype, kval in keys.as_typed_pairs():
                    summary["keys_extracted"] += 1
                    pair = (ktype, kval)
                    if pair in seen_in_batch:
                        continue
                    seen_in_batch.add(pair)
                    batch_rows.append(
                        (
                            ktype,
                            kval,
                            f"{ktype}:{kval}",
                            "",
                            resolved_origin,
                            raw_url,
                            now_iso,
                        )
                    )

        if batch_rows:
            before_changes = self.conn.total_changes
            with self.conn:
                self.conn.executemany(
                    """
                    INSERT OR IGNORE INTO seen_urls
                        (key_type, key_value, prefixed_key, job_key, origin, raw_url, first_seen_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    batch_rows,
                )
            inserted = self.conn.total_changes - before_changes
            summary["keys_inserted"] = inserted
            summary["keys_skipped"] = summary["keys_extracted"] - inserted

        return summary

    def bootstrap_historical_lists(
        self,
        blacklist_path: str | Path | None = None,
        seen_path: str | Path | None = None,
        *,
        strict: bool = True,
        missing_ok: bool = False,
    ) -> dict[str, Any]:
        """Atalho compativel com design.md para importar master_blacklist e all_seen."""
        items: list[tuple[str | Path, str]] = []
        if blacklist_path is not None:
            items.append((blacklist_path, "master_blacklist"))
        if seen_path is not None:
            items.append((seen_path, "all_seen"))
        return self.bootstrap_blacklists(items, strict=strict, missing_ok=missing_ok)

    def stats(self) -> dict[str, int]:
        if not self.enabled or self.conn is None:
            return {
                "seen_urls": 0,
                "seen_keys": 0,
                "job_history": 0,
                "reposts": 0,
                "gate_audit_log": 0,
                "applications": 0,
            }
        seen_count = int(self.conn.execute("SELECT COUNT(*) FROM seen_urls").fetchone()[0])
        return {
            "seen_urls": seen_count,
            "seen_keys": seen_count,
            "job_history": int(self.conn.execute("SELECT COUNT(*) FROM job_history").fetchone()[0]),
            "reposts": int(
                self.conn.execute("SELECT COUNT(*) FROM job_history WHERE is_repost = 1").fetchone()[0]
            ),
            "gate_audit_log": int(self.conn.execute("SELECT COUNT(*) FROM gate_audit_log").fetchone()[0]),
            "applications": int(self.conn.execute("SELECT COUNT(*) FROM applications").fetchone()[0]),
        }
