#!/usr/bin/env python3
"""Base compartilhada e guardrails HTTP/normalizacao dos conectores locais do Radar v3."""

from __future__ import annotations

import html
import json
import math
import re
import sys
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Protocol, runtime_checkable
from urllib.error import HTTPError
from urllib.parse import parse_qsl, urlencode, urlparse, urlsplit
from urllib.request import Request

_SRC_DIR = str(Path(__file__).resolve().parents[1])
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

import enrichment
import pipeline

DEFAULT_SURGICAL_QUERIES: tuple[str, ...] = (
    "Analista de Suporte N2",
    "Sustentação de Sistemas",
    "Application Support",
    "Production Support",
    "Service Desk",
    "Suporte Técnico Cartões Pagamentos",
    "TechOps",
    "Incident Manager",
    "Analista Funcional",
    "Monitoramento NOC",
    "Technical Support Engineer",
)

_HTML_TAG_RE = re.compile(r"</?[a-zA-Z][a-zA-Z0-9]*(?:\s[^<>]*)?/?>")
_LIST_SPLIT_RE = re.compile(r"\s*(?:,|;|\||·)\s*")
_ERROR_URL_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^\s'\"<>)\],;]+)")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]+")
_NEGATED_REMOTE_RE = re.compile(r"\b(?:nao|not|no|non)[\s-]+(?:remoto|remote)\b")
_SECRET_TOKEN_RE = re.compile(
    r"(?:(?:bearer|token)\s+[A-Za-z0-9._\-~+/=]{6,}|"
    r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{10,}\b|"
    r"\bgithub_pat_[A-Za-z0-9_]{10,}\b)",
    re.I,
)
_MAX_DESCRIPTION_CHARS = 30_000


@dataclass(frozen=True)
class ConnectorResult:
    """Resultado isolado de um conector cirurgico local."""

    connector: str
    jobs: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    fetched_count: int = 0
    skipped_count: int = 0
    warnings: list[str] = field(default_factory=list)


@runtime_checkable
class JobConnector(Protocol):
    """Protocolo estrutural para conectores cirurgicos locais (design.md)."""

    name: str

    def fetch(self, limit: int = 50) -> list[dict[str, Any]] | ConnectorResult: ...


def is_missing_value(value: Any) -> bool:
    """Identifica valores ausentes, incluindo NaN/Inf/NaT/pandas.NA de DataFrames."""
    if value is None:
        return True
    if isinstance(value, bool):
        return False
    if isinstance(value, float):
        return not math.isfinite(value)
    type_name = type(value).__name__
    if type_name in {"NAType", "NaTType"}:
        return True
    if isinstance(value, str):
        return value.strip().lower() in {"", "nan", "none", "nat", "null", "<na>"}
    if not isinstance(value, (int, bytes, bytearray, list, tuple, dict, set, frozenset)):
        if hasattr(value, "__float__") and not isinstance(value, (date, datetime)):
            try:
                if not math.isfinite(float(value)):
                    return True
            except (TypeError, ValueError):
                pass
        try:
            str_val = str(value).strip()
        except Exception:
            str_val = ""
        if str_val in {"<NA>", "NaT"}:
            return True
    return False


def parse_bool_flag(value: Any) -> bool | None:
    """Converte flags booleanas (incluindo strings e numpy.bool_) sem falsos positivos."""
    if is_missing_value(value):
        return None
    if isinstance(value, bool) or type(value).__name__ == "bool_":
        return bool(value)
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        low = value.strip().lower()
        if low in {"1", "true", "sim", "yes", "y"}:
            return True
        if low in {"0", "false", "nao", "não", "no", "n"}:
            return False
    return None


def safe_close(obj: Any) -> None:
    """Fecha streams/respostas/HTTPError sem levantar erro secundario."""
    close_fn = getattr(obj, "close", None)
    if callable(close_fn):
        try:
            close_fn()
        except Exception:
            pass


def _strip_url_sensitive(match: re.Match[str]) -> str:
    full = match.group(0)
    try:
        parts = urlsplit(full)
    except ValueError:
        return match.group(1) + "<redacted>"
    host = parts.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    try:
        port = parts.port
    except ValueError:
        port = None
    netloc = f"{host}:{port}" if (host and port is not None) else host
    path = parts.path or ""
    return f"{parts.scheme}://{netloc}{path}"


def sanitize_error(
    exc_or_msg: Any,
    *,
    max_len: int = 220,
    secrets: Iterable[str] = (),
) -> str:
    """Sanitiza mensagens de erro redigindo segredos antes de truncar e removendo controles."""
    if isinstance(exc_or_msg, BaseException):
        raw = f"{type(exc_or_msg).__name__}: {exc_or_msg}"
    else:
        raw = str(exc_or_msg or "")

    secret_values: list[str] = []
    if isinstance(secrets, str):
        if secrets:
            secret_values.append(secrets)
    else:
        for item in secrets or ():
            if isinstance(item, str) and item:
                secret_values.append(item)
                stripped = item.strip()
                if stripped and stripped != item:
                    secret_values.append(stripped)

    redacted = raw
    for secret in sorted(set(secret_values), key=len, reverse=True):
        redacted = redacted.replace(secret, "<redacted>")

    redacted = _SECRET_TOKEN_RE.sub("<redacted>", redacted)
    redacted = _ERROR_URL_RE.sub(_strip_url_sensitive, redacted)
    redacted = _CONTROL_CHARS_RE.sub(" ", redacted).strip()
    limit = max(0, int(max_len))
    return redacted[:limit]


_TRACKING_QUERY_KEYS = frozenset({
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "utm_id",
    "fbclid", "gclid", "mc_cid", "mc_eid", "ref", "refid", "referrer", "trk",
    "trackingid", "source", "src", "share", "ebp",
})


def url_dedup_key(url: str) -> str:
    """Chave leve de deduplicacao preservando case do path e query params identificadores (ex.: jk)."""
    cleaned = str(url or "").strip()
    parsed = urlparse(cleaned)
    if not parsed.scheme or not parsed.netloc:
        return cleaned.rstrip("/")
    kept_params = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in _TRACKING_QUERY_KEYS and not k.lower().startswith("utm_")
    ]
    kept_params.sort()
    query_str = f"?{urlencode(kept_params)}" if kept_params else ""
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}{parsed.path.rstrip('/')}{query_str}"


def _clean_text_field(value: Any) -> str:
    if is_missing_value(value):
        return ""
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if hasattr(value, "isoformat") and callable(value.isoformat):
        try:
            iso = value.isoformat()
            if isinstance(iso, str) and iso.strip().lower() not in {"", "nat", "nan", "none", "null"}:
                return iso.strip()
        except Exception:
            return ""
    cleaned = str(value).strip()
    if cleaned.lower() in {"nan", "none", "nat", "null", "<na>"}:
        return ""
    return cleaned


def _clean_description(value: Any) -> str:
    if is_missing_value(value):
        return ""
    raw = str(value).strip()
    if not raw:
        return ""
    if _HTML_TAG_RE.search(raw):
        cleaned = enrichment.clean_html_text(raw)
    else:
        unescaped = html.unescape(raw)
        if _HTML_TAG_RE.search(unescaped):
            cleaned = enrichment.clean_html_text(unescaped)
        else:
            normalized = unescaped.replace("\xa0", " ").replace("\r\n", "\n").replace("\r", "\n")
            lines = [re.sub(r"[ \t]+", " ", line).strip() for line in normalized.split("\n")]
            cleaned = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return cleaned[:_MAX_DESCRIPTION_CHARS]


def _classify_work_model_text(norm_val: str) -> str:
    if not norm_val:
        return ""
    if any(tok in norm_val for tok in ("hybrid", "hibrid", "semi-presencial", "semi presencial")):
        return "hybrid"
    if any(
        tok in norm_val
        for tok in ("on-site", "onsite", "on_site", "presencial", "presential", "in-office", "in office", "in-person", "in person")
    ):
        return "onsite"
    if _NEGATED_REMOTE_RE.search(norm_val):
        return "onsite"
    if any(
        tok in norm_val
        for tok in ("remote", "remoto", "home office", "home-office", "teletrabalho", "telecommute", "anywhere")
    ):
        return "remote"
    return ""


def _normalize_work_model(raw: dict[str, Any]) -> str:
    for key in ("work_model", "workModel", "workplaceType", "workplace_type"):
        val = raw.get(key)
        if not is_missing_value(val) and not isinstance(val, bool) and type(val).__name__ != "bool_":
            norm_val = pipeline.norm(str(val))
            classified = _classify_work_model_text(norm_val)
            if classified:
                return classified
            return str(val).strip()

    for bool_key in ("is_remote", "isRemoteWork", "remote"):
        val = raw.get(bool_key)
        if is_missing_value(val):
            continue
        if isinstance(val, bool) or type(val).__name__ == "bool_":
            if bool(val):
                return "remote"
        elif isinstance(val, str) and val.strip():
            norm_val = pipeline.norm(val)
            classified = _classify_work_model_text(norm_val)
            if classified:
                return classified
            flag = parse_bool_flag(val)
            if flag is True:
                return "remote"
    return ""


def _normalize_string_list(value: Any) -> list[str]:
    if is_missing_value(value):
        return []
    raw_items: list[str] = []
    if isinstance(value, str):
        raw_items.extend(part.strip() for part in _LIST_SPLIT_RE.split(value) if part.strip())
    elif isinstance(value, (list, tuple, set)):
        for entry in value:
            if isinstance(entry, dict):
                candidate = entry.get("name") or entry.get("label") or entry.get("title") or ""
                text_val = _clean_text_field(candidate)
            else:
                text_val = _clean_text_field(entry)
            if text_val:
                raw_items.append(text_val)
    else:
        text_val = _clean_text_field(value)
        if text_val:
            raw_items.append(text_val)

    deduped: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        key = pipeline.norm(item)
        if key and key not in seen:
            seen.add(key)
            deduped.append(item)
    return deduped


def _extract_company_name(raw: dict[str, Any]) -> str:
    for key in ("company", "company_name", "companyName", "careerPageName"):
        val = raw.get(key)
        if isinstance(val, dict):
            nested = val.get("name") or val.get("title") or ""
            cleaned = _clean_text_field(nested)
            if cleaned:
                return cleaned
        else:
            cleaned = _clean_text_field(val)
            if cleaned:
                return cleaned
    return ""


def normalize_connector_job(raw: dict[str, Any], *, source: str) -> dict[str, Any] | None:
    """Valida titulo/URL segura e normaliza uma vaga de conector para o schema pipeline.canonical()."""
    if not isinstance(raw, dict):
        return None

    title = ""
    for key in ("title", "name", "job_title"):
        candidate = _clean_text_field(raw.get(key))
        if candidate:
            title = candidate
            break
    if not title:
        return None

    url = ""
    for key in ("url", "job_url", "jobUrl", "apply_url", "html_url"):
        candidate = _clean_text_field(raw.get(key))
        if candidate:
            url = candidate
            break
    if not pipeline.is_safe_http_url(url):
        return None

    resolved_source = str(source or "").strip() or _clean_text_field(raw.get("source") or raw.get("portal"))
    description = _clean_description(raw.get("description") if "description" in raw else raw.get("summary"))
    work_model = _normalize_work_model(raw)
    published_date = ""
    for date_key in ("published_date", "publishedDate", "publishedAt", "created_at", "date_posted", "date", "last_seen_at"):
        candidate_date = _clean_text_field(raw.get(date_key))
        if candidate_date:
            published_date = candidate_date
            break

    expires_at = ""
    for exp_key in ("expires_at", "applicationDeadline", "exp", "expiresAt"):
        candidate_exp = _clean_text_field(raw.get(exp_key))
        if candidate_exp:
            expires_at = candidate_exp
            break

    pcd_raw = raw.get("pcd")
    if pcd_raw is None and "is_pcd" in raw:
        pcd_raw = raw.get("is_pcd")
    if pcd_raw is None and "disabilities" in raw:
        pcd_raw = raw.get("disabilities")

    country = _clean_text_field(raw.get("country")) or "BR"
    market = _clean_text_field(raw.get("market"))
    if not market:
        country_norm = pipeline.norm(country)
        market = "BR" if country_norm in {"br", "brasil", "brazil"} else country

    prepared: dict[str, Any] = {
        "id": _clean_text_field(raw.get("id") or raw.get("job_id")),
        "title": title,
        "company": _extract_company_name(raw),
        "url": url,
        "source": resolved_source,
        "work_model": work_model,
        "city": _clean_text_field(raw.get("city") if not is_missing_value(raw.get("city")) else raw.get("location")),
        "state": _clean_text_field(raw.get("state")),
        "country": country,
        "market": market,
        "published_date": published_date,
        "description": description,
        "skills": _normalize_string_list(raw.get("skills")),
        "categories": _normalize_string_list(raw.get("categories") if "categories" in raw else raw.get("category")),
        "contract_types": _normalize_string_list(
            raw.get("contract_types") if "contract_types" in raw else raw.get("contractTypes")
        ),
        "seniority": _clean_text_field(raw.get("seniority")),
        "pcd": False if is_missing_value(pcd_raw) else pcd_raw,
        "expires_at": expires_at,
        "job_status": _clean_text_field(raw.get("job_status") or raw.get("status")),
        "vacancy_type": _clean_text_field(raw.get("vacancy_type") or raw.get("type") or raw.get("vacancyType")),
        "publication_type": _clean_text_field(raw.get("publication_type") or raw.get("publicationType")),
        "salary_min": None if is_missing_value(raw.get("salary_min")) else raw.get("salary_min"),
        "salary_max": None if is_missing_value(raw.get("salary_max")) else raw.get("salary_max"),
        "salary_currency": _clean_text_field(raw.get("salary_currency") or raw.get("currency")),
    }

    job = pipeline.canonical(prepared)
    job["title"] = title
    job["url"] = url
    job["source"] = resolved_source
    job["description"] = description
    job["work_model"] = work_model
    job["skills"] = prepared["skills"]
    job["categories"] = prepared["categories"]
    job["contract_types"] = prepared["contract_types"]
    return job


def _extract_response_headers(response: Any) -> dict[str, str]:
    headers_obj = getattr(response, "headers", None)
    if headers_obj is None:
        return {}
    if isinstance(headers_obj, dict):
        return {str(k).lower(): str(v) for k, v in headers_obj.items()}
    if hasattr(headers_obj, "items") and callable(headers_obj.items):
        return {str(k).lower(): str(v) for k, v in headers_obj.items()}
    if hasattr(headers_obj, "get") and callable(headers_obj.get):
        extracted: dict[str, str] = {}
        for key in ("content-type", "retry-after", "location", "content-length"):
            val = headers_obj.get(key)
            if val is None or val == "":
                val = headers_obj.get(key.title())
            if val is not None and str(val) != "":
                extracted[key] = str(val)
        return extracted
    return {}


def _extract_response_status(response: Any) -> int:
    status = getattr(response, "status", None)
    if status is None and hasattr(response, "getcode"):
        status = response.getcode()
    try:
        return int(status) if status is not None else 200
    except (TypeError, ValueError):
        return 200


def safe_fetch_raw(
    url_or_req: str | Request,
    *,
    timeout: int | float = 12,
    max_bytes: int = 5_000_000,
    opener: Any = None,
    strict_max_bytes: bool = True,
) -> tuple[bytes, dict[str, str], int]:
    """Executa requisicao HTTP segura via enrichment.safe_urlopen com limite max_bytes e fechamento garantido."""
    if isinstance(url_or_req, Request):
        url = url_or_req.full_url
        req = url_or_req
    else:
        url = str(url_or_req or "").strip()
        req = Request(url, headers={"User-Agent": "AgenteVagasEdson/3.0", "Accept": "application/json"})

    if not pipeline.is_safe_http_url(url):
        raise ValueError("Unsafe URL blocked: scheme must be http or https with valid host")
    if timeout is None or isinstance(timeout, bool):
        raise ValueError(f"timeout invalido: {timeout!r}")
    try:
        timeout_float = float(timeout)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"timeout invalido: {timeout!r}") from exc
    if not math.isfinite(timeout_float) or timeout_float <= 0:
        raise ValueError(f"timeout invalido: {timeout!r}")
    if max_bytes is None or isinstance(max_bytes, bool):
        raise ValueError(f"max_bytes invalido: {max_bytes!r}")
    try:
        limit = int(max_bytes)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"max_bytes invalido: {max_bytes!r}") from exc
    if limit <= 0:
        raise ValueError(f"max_bytes invalido: {max_bytes!r}")

    effective_timeout: int | float = timeout if isinstance(timeout, int) else timeout_float
    response = None
    try:
        if opener is not None:
            if hasattr(opener, "open") and callable(opener.open):
                response = opener.open(req, timeout=effective_timeout)
            else:
                response = opener(req, timeout=effective_timeout)
        else:
            response = enrichment.safe_urlopen(req, timeout=effective_timeout)

        status = _extract_response_status(response)
        headers = _extract_response_headers(response)
        payload = response.read(limit + 1)
    except HTTPError as exc:
        safe_close(exc)
        raise
    finally:
        if response is not None:
            safe_close(response)

    if len(payload) > limit:
        if strict_max_bytes:
            raise ValueError(f"Resposta HTTP excedeu o limite de {limit} bytes")
        payload = payload[:limit]
    return payload, headers, status


def safe_fetch_json(
    url_or_req: str | Request,
    *,
    timeout: int | float = 12,
    max_bytes: int = 5_000_000,
    opener: Any = None,
) -> Any:
    """Wrapper seguro sobre enrichment.safe_urlopen retornando JSON decodificado."""
    payload, headers, _status = safe_fetch_raw(
        url_or_req,
        timeout=timeout,
        max_bytes=max_bytes,
        opener=opener,
        strict_max_bytes=True,
    )
    if not payload or not payload.strip():
        raise ValueError("Resposta JSON vazia")
    try:
        return json.loads(payload.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        content_type = headers.get("content-type", "")
        raise ValueError(f"JSON invalido na resposta (Content-Type: {content_type})") from exc


def _unique_connector_key(base_name: str, by_connector: dict[str, Any], index: int) -> str:
    key = str(base_name or f"connector_{index}")
    if key not in by_connector:
        return key
    suffix = index
    candidate = f"{key}#{suffix}"
    while candidate in by_connector:
        suffix += 1
        candidate = f"{key}#{suffix}"
    return candidate


def _execute_single_connector(
    index: int,
    connector_fn: Callable[[], ConnectorResult] | JobConnector,
) -> tuple[int, str, ConnectorResult | None, Exception | None]:
    fallback_name = str(
        getattr(connector_fn, "connector_name", None)
        or getattr(connector_fn, "name", None)
        or getattr(connector_fn, "__name__", None)
        or f"connector_{index}"
    )
    try:
        if not callable(connector_fn) and hasattr(connector_fn, "fetch") and callable(connector_fn.fetch):
            fetched_raw = connector_fn.fetch()
            if isinstance(fetched_raw, ConnectorResult):
                result = fetched_raw
            elif isinstance(fetched_raw, list):
                result = ConnectorResult(
                    connector=fallback_name,
                    jobs=list(fetched_raw),
                    errors=[],
                    fetched_count=len(fetched_raw),
                    skipped_count=0,
                )
            else:
                raise TypeError(
                    f"Conector '{fallback_name}' retornou tipo invalido: {type(fetched_raw).__name__}"
                )
        else:
            result = connector_fn()
        if not isinstance(result, ConnectorResult):
            raise TypeError(f"Conector '{fallback_name}' retornou tipo invalido: {type(result).__name__}")
        return index, fallback_name, result, None
    except Exception as exc:
        return index, fallback_name, None, exc


def run_connectors_safely(
    connectors: Iterable[Callable[[], ConnectorResult] | JobConnector],
    *,
    parallel: bool = True,
    max_workers: int = 5,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Executa coletores locais com isolamento total de excecoes, paralelismo opcional e ordem deterministica."""
    runner_list = list(connectors)
    resolved_workers = max(1, int(max_workers))

    if parallel and len(runner_list) > 1 and resolved_workers > 1:
        worker_count = min(resolved_workers, len(runner_list))
        executions: list[tuple[int, str, ConnectorResult | None, Exception | None]] = []
        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            futures = [
                executor.submit(_execute_single_connector, index, connector_fn)
                for index, connector_fn in enumerate(runner_list, start=1)
            ]
            for future in futures:
                executions.append(future.result())
    else:
        executions = [
            _execute_single_connector(index, connector_fn)
            for index, connector_fn in enumerate(runner_list, start=1)
        ]

    combined_jobs: list[dict[str, Any]] = []
    by_connector: dict[str, dict[str, Any]] = {}
    all_errors: list[str] = []
    connectors_total = len(executions)
    connectors_ok = 0
    connectors_failed = 0
    total_fetched = 0
    total_skipped = 0

    for index, fallback_name, result, exc in executions:
        if exc is not None or result is None:
            connectors_failed += 1
            name = _unique_connector_key(fallback_name, by_connector, index)
            err_msg = sanitize_error(exc if exc is not None else RuntimeError("Resultado ausente"))
            all_errors.append(f"{name}: {err_msg}")
            by_connector[name] = {
                "ok": False,
                "jobs": 0,
                "fetched_count": 0,
                "skipped_count": 0,
                "errors": [err_msg],
            }
            continue

        name = _unique_connector_key(result.connector or fallback_name, by_connector, index)
        sanitized_errors = [sanitize_error(err) for err in (result.errors or []) if str(err).strip()]
        sanitized_warnings = [
            sanitize_error(warn) for warn in (getattr(result, "warnings", None) or []) if str(warn).strip()
        ]
        jobs = list(result.jobs or [])
        combined_jobs.extend(jobs)
        fetched = int(result.fetched_count or 0)
        skipped = int(result.skipped_count or 0)
        total_fetched += fetched
        total_skipped += skipped
        is_ok = len(sanitized_errors) == 0
        if is_ok:
            connectors_ok += 1
        else:
            connectors_failed += 1
            all_errors.extend(f"{name}: {err}" for err in sanitized_errors)
        entry_stats: dict[str, Any] = {
            "ok": is_ok,
            "jobs": len(jobs),
            "fetched_count": fetched,
            "skipped_count": skipped,
            "errors": sanitized_errors,
        }
        if sanitized_warnings:
            entry_stats["warnings"] = sanitized_warnings
        by_connector[name] = entry_stats

    summary: dict[str, Any] = {
        "connectors_total": connectors_total,
        "connectors_ok": connectors_ok,
        "connectors_failed": connectors_failed,
        "total_jobs": len(combined_jobs),
        "fetched_count": total_fetched,
        "skipped_count": total_skipped,
        "errors": all_errors,
        "by_connector": by_connector,
    }
    return combined_jobs, summary


run_connectors = run_connectors_safely
