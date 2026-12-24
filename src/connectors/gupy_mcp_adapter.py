#!/usr/bin/env python3
"""Conector cirurgico Gupy MCP (Streamable HTTP JSON-RPC 2.0 + parser de payloads locais)."""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request

_SRC_DIR = str(Path(__file__).resolve().parents[1])
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

try:
    from .base import (
        ConnectorResult,
        is_missing_value,
        normalize_connector_job,
        parse_bool_flag,
        safe_fetch_raw,
        sanitize_error,
        url_dedup_key,
    )
except ImportError:
    from connectors.base import (
        ConnectorResult,
        is_missing_value,
        normalize_connector_job,
        parse_bool_flag,
        safe_fetch_raw,
        sanitize_error,
        url_dedup_key,
    )

GUPY_MCP_ENDPOINT = "https://candidates.mcp.api.gupy.io/mcp"
CONNECTOR_NAME = "gupy_mcp"
DEFAULT_GUPY_JOB_TYPES = "vacancy_type_effective,vacancy_legal_entity"
DEFAULT_GUPY_QUERIES: tuple[str, ...] = (
    "Suporte",
    "Service Desk",
    "Sustentação",
    "Analista de Serviços",
    "Sistemas",
    "Operações",
    "Incidentes",
    "Monitoramento NOC",
    "Application Support",
    "Analista Funcional",
)
DEFAULT_GUPY_LOCAL_CITIES = "João Pessoa,Cabedelo,Bayeux,Santa Rita"
DEFAULT_GUPY_LOCAL_QUERIES: tuple[str, ...] = ("Suporte", "TI", "Analista")
_PARSE_MAX_DEPTH = 8
_parse_bool_flag = parse_bool_flag

_VACANCY_TYPE_TO_CONTRACT: dict[str, list[str]] = {
    "vacancy_type_effective": ["CLT"],
    "vacancy_legal_entity": ["PJ"],
    "vacancy_type_temporary": ["Temporário"],
    "vacancy_type_freelancer": ["Freelancer"],
    "vacancy_type_outsource": ["Terceirizado"],
    "vacancy_type_intermittent": ["Intermitente"],
}


def _parse_sse_json_events(text: str) -> list[Any]:
    """Extrai objetos JSON de um payload text/event-stream (SSE) seguindo eventos separados por linha em branco."""
    events: list[Any] = []
    data_lines: list[str] = []

    def _flush() -> None:
        if not data_lines:
            return
        joined = "\n".join(data_lines).strip()
        data_lines.clear()
        if not joined or joined == "[DONE]":
            return
        try:
            events.append(json.loads(joined))
        except json.JSONDecodeError:
            pass

    for raw_line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if not raw_line.strip():
            _flush()
            continue
        if raw_line.startswith(":"):
            continue
        if raw_line.startswith("data:"):
            data_lines.append(raw_line[5:].lstrip(" "))
    _flush()
    return events


def _decode_mcp_response_body(payload: bytes, content_type: str) -> Any:
    text = payload.decode("utf-8-sig", errors="replace").strip()
    if not text:
        raise ValueError("Resposta vazia do endpoint Gupy MCP")

    ct_lower = (content_type or "").lower()
    if "text/event-stream" in ct_lower or text.startswith(("event:", "data:", ":")):
        events = _parse_sse_json_events(text)
        if not events:
            raise ValueError("Stream SSE do Gupy MCP sem eventos JSON validos")
        for event in reversed(events):
            if isinstance(event, dict) and ("result" in event or "error" in event):
                return event
        return events[-1]

    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"JSON invalido na resposta Gupy MCP (Content-Type: {content_type})") from exc


def _extract_raw_records(payload: Any, *, _depth: int = 0, max_depth: int = _PARSE_MAX_DEPTH) -> list[dict[str, Any]]:
    """Desembrulha envelopes JSON-RPC 2.0, SSE, data.data, data, jobs ou lista direta com limite de profundidade."""
    if payload is None or _depth > max_depth:
        return []

    if isinstance(payload, bytes):
        payload = _decode_mcp_response_body(payload, "")

    if isinstance(payload, str):
        stripped = payload.strip()
        if not stripped:
            return []
        if stripped.startswith(("event:", "data:", ":")):
            events = _parse_sse_json_events(stripped)
            for event in reversed(events):
                extracted = _extract_raw_records(event, _depth=_depth + 1, max_depth=max_depth)
                if extracted:
                    return extracted
            return []
        try:
            return _extract_raw_records(json.loads(stripped), _depth=_depth + 1, max_depth=max_depth)
        except json.JSONDecodeError:
            return []

    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]

    if not isinstance(payload, dict):
        return []

    # Envelope JSON-RPC 2.0 MCP
    if "result" in payload and isinstance(payload.get("result"), dict):
        result = payload["result"]
        if result.get("isError") is True:
            return []
        structured = result.get("structuredContent")
        if structured is not None:
            extracted = _extract_raw_records(structured, _depth=_depth + 1, max_depth=max_depth)
            if extracted:
                return extracted
        content = result.get("content")
        if isinstance(content, list):
            collected: list[dict[str, Any]] = []
            for block in content:
                if isinstance(block, dict):
                    if isinstance(block.get("json"), (dict, list)):
                        collected.extend(_extract_raw_records(block["json"], _depth=_depth + 1, max_depth=max_depth))
                    elif isinstance(block.get("text"), str):
                        collected.extend(_extract_raw_records(block["text"], _depth=_depth + 1, max_depth=max_depth))
            return collected

    # Envelopes REST/snapshot locais: data.data, data, jobs, items
    if "data" in payload:
        inner = payload["data"]
        if isinstance(inner, list):
            return [item for item in inner if isinstance(item, dict)]
        if isinstance(inner, dict):
            for key in ("data", "jobs", "items"):
                nested = inner.get(key)
                if isinstance(nested, list):
                    return [item for item in nested if isinstance(item, dict)]

    for key in ("jobs", "items"):
        value = payload.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]

    # Registro unitario de vaga Gupy
    if any(k in payload for k in ("jobUrl", "url", "name", "title")):
        return [payload]

    return []


def _extract_mcp_error_message(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    if "error" in payload and payload["error"]:
        err = payload["error"]
        if isinstance(err, dict):
            code = err.get("code", "")
            message = err.get("message", "")
            return sanitize_error(f"MCP error {code}: {message}".strip(": "))
        return sanitize_error(err)
    result = payload.get("result")
    if isinstance(result, dict) and result.get("isError") is True:
        content = result.get("content")
        if isinstance(content, list):
            texts = [str(b.get("text") or "").strip() for b in content if isinstance(b, dict) and b.get("text")]
            if texts:
                return sanitize_error("; ".join(texts))
        return "MCP tool returned isError=true"
    return ""


def _map_gupy_record(item: dict[str, Any]) -> dict[str, Any]:
    workplace = item.get("workplaceType") or item.get("workplace_type") or item.get("work_model") or ""
    remote_flag = _parse_bool_flag(item.get("isRemoteWork")) if "isRemoteWork" in item else None
    if is_missing_value(workplace) and remote_flag is True:
        workplace = "remote"

    vacancy_type = str(item.get("type") or item.get("vacancy_type") or "").strip()
    contract_types = item.get("contractTypes") or item.get("contract_types")
    if not contract_types and vacancy_type in _VACANCY_TYPE_TO_CONTRACT:
        contract_types = list(_VACANCY_TYPE_TO_CONTRACT[vacancy_type])

    salary_obj = item.get("salary")
    salary_min = item.get("salary_min")
    salary_max = item.get("salary_max")
    salary_currency = item.get("salary_currency") or ""
    if isinstance(salary_obj, dict):
        if is_missing_value(salary_min) and not is_missing_value(salary_obj.get("min")):
            salary_min = salary_obj.get("min")
        if is_missing_value(salary_max) and not is_missing_value(salary_obj.get("max")):
            salary_max = salary_obj.get("max")
        if not salary_currency and not is_missing_value(salary_obj.get("currency")):
            salary_currency = str(salary_obj.get("currency") or "").strip()

    disabilities_raw = item.get("disabilities")
    if disabilities_raw is None:
        disabilities_raw = item.get("pcd", False)

    company = item.get("careerPageName") or item.get("companyName") or item.get("company") or ""
    if isinstance(company, dict):
        company = company.get("name") or ""

    return {
        "id": item.get("id") or item.get("jobId") or "",
        "title": item.get("name") or item.get("title") or "",
        "company": company,
        "url": item.get("jobUrl") or item.get("url") or "",
        "work_model": workplace,
        "is_remote": bool(remote_flag) if remote_flag is not None else False,
        "vacancy_type": vacancy_type,
        "pcd": disabilities_raw,
        "published_date": item.get("publishedDate") or item.get("published_date") or "",
        "expires_at": item.get("applicationDeadline") or item.get("expires_at") or "",
        "city": item.get("city") or "",
        "state": item.get("state") or "",
        "country": item.get("country") or "BR",
        "market": item.get("market") or "",
        "description": item.get("description") or "",
        "job_status": item.get("status") or item.get("job_status") or "",
        "publication_type": item.get("publicationType") or item.get("publication_type") or "",
        "skills": item.get("skills") or [],
        "contract_types": contract_types or [],
        "salary_min": salary_min,
        "salary_max": salary_max,
        "salary_currency": salary_currency,
    }


def parse_gupy_mcp_payload(payload: Any) -> list[dict[str, Any]]:
    """Normaliza payload local/snapshot ou resposta JSON-RPC/SSE do MCP Gupy para pipeline.canonical()."""
    raw_records = _extract_raw_records(payload)
    jobs: list[dict[str, Any]] = []
    for item in raw_records:
        mapped = _map_gupy_record(item)
        normalized = normalize_connector_job(mapped, source=CONNECTOR_NAME)
        if normalized is not None:
            jobs.append(normalized)
    return jobs


def _parse_retry_after(exc: HTTPError, default_delay: float) -> float:
    headers = getattr(exc, "headers", None)
    if headers is not None:
        raw_val = headers.get("Retry-After") if hasattr(headers, "get") else None
        if raw_val is not None:
            try:
                parsed = float(str(raw_val).strip())
                if parsed >= 0:
                    return min(parsed, 10.0)
            except ValueError:
                pass
    return min(max(0.0, default_delay), 10.0)


def _call_gupy_mcp_query(
    query: str,
    *,
    request_id: int,
    limit_per_query: int,
    remote_only: bool,
    job_types: str | None = DEFAULT_GUPY_JOB_TYPES,
    city: str | None = None,
    timeout: int,
    max_bytes: int,
    max_retries: int,
    backoff_base: float,
    sleep_fn: Callable[[float], None],
    opener: Any,
) -> Any:
    """Chama tools/call search_jobs no servidor MCP Streamable HTTP da Gupy com retry leve em 429.

    Nota de schema: o endpoint oficial candidates.mcp.api.gupy.io/mcp define
    `additionalProperties: false` com `isRemote`, `workplaceTypes`, `city` e `jobTypes`
    (enquanto `isRemoteWork` aparece nos payloads de resposta normalizados em
    `parse_gupy_mcp_payload`). Quando `city` e informado (consulta local), `isRemote`
    e `workplaceTypes` sao omitidos para incluir vagas presenciais/hibridas da regiao.
    """
    arguments: dict[str, Any] = {
        "term": query,
        "limit": max(1, min(int(limit_per_query), 100)),
        "sortBy": "publishedDate",
        "sortOrder": "desc",
    }
    clean_city = str(city).strip() if city is not None else ""
    if clean_city:
        arguments["city"] = clean_city
    elif remote_only:
        arguments["isRemote"] = True
        arguments["workplaceTypes"] = "remote"
    if job_types is not None and str(job_types).strip():
        arguments["jobTypes"] = str(job_types).strip()

    body = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": "tools/call",
            "params": {
                "name": "search_jobs",
                "arguments": arguments,
            },
        },
        ensure_ascii=False,
    ).encode("utf-8")

    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "User-Agent": "AgenteVagasEdson/3.0",
    }

    attempts = max(1, int(max_retries) + 1)
    for attempt in range(attempts):
        req = Request(GUPY_MCP_ENDPOINT, data=body, headers=headers, method="POST")
        try:
            raw_bytes, resp_headers, _status = safe_fetch_raw(
                req,
                timeout=timeout,
                max_bytes=max_bytes,
                opener=opener,
            )
            return _decode_mcp_response_body(raw_bytes, resp_headers.get("content-type", ""))
        except HTTPError as exc:
            if getattr(exc, "code", None) == 429 and attempt < attempts - 1:
                delay = _parse_retry_after(exc, backoff_base * (2**attempt))
                sleep_fn(delay)
                continue
            raise
    raise RuntimeError("Falha ao consultar Gupy MCP")


def fetch_gupy_mcp_jobs(
    queries: Iterable[str] | None = None,
    *,
    limit_per_query: int = 40,
    remote_only: bool = True,
    job_types: str | None = DEFAULT_GUPY_JOB_TYPES,
    include_local_cities: bool | None = None,
    local_cities: str = DEFAULT_GUPY_LOCAL_CITIES,
    local_queries: Iterable[str] | None = None,
    workers: int = 3,
    timeout: int = 12,
    max_bytes: int = 5_000_000,
    max_retries: int = 2,
    backoff_base: float = 0.5,
    sleep_fn: Callable[[float], None] | None = None,
    opener: Any = None,
) -> ConnectorResult:
    """Consulta o MCP oficial da Gupy para queries remotas e locais com isolamento total de falhas."""
    used_default_queries = queries is None
    primary_queries = [
        str(q).strip()
        for q in (DEFAULT_GUPY_QUERIES if used_default_queries else queries)
        if str(q).strip()
    ]
    effective_include_local = (
        used_default_queries if include_local_cities is None else bool(include_local_cities)
    )
    clean_local_cities = str(local_cities or "").strip()

    call_specs: list[tuple[str, str, bool, str | None]] = [
        (query, query, remote_only, None)
        for query in primary_queries
    ]
    if effective_include_local and clean_local_cities:
        resolved_local_queries = [
            str(q).strip()
            for q in (DEFAULT_GUPY_LOCAL_QUERIES if local_queries is None else local_queries)
            if str(q).strip()
        ]
        for local_q in resolved_local_queries:
            call_specs.append((f"{local_q} [local:{clean_local_cities}]", local_q, False, clean_local_cities))

    resolved_sleep = sleep_fn if sleep_fn is not None else time.sleep
    resolved_workers = max(1, int(workers))

    def _run_query(
        idx: int,
        label: str,
        query: str,
        call_remote_only: bool,
        call_city: str | None,
    ) -> tuple[str, Any, Exception | None]:
        try:
            decoded = _call_gupy_mcp_query(
                query,
                request_id=idx,
                limit_per_query=limit_per_query,
                remote_only=call_remote_only,
                job_types=job_types,
                city=call_city,
                timeout=timeout,
                max_bytes=max_bytes,
                max_retries=max_retries,
                backoff_base=backoff_base,
                sleep_fn=resolved_sleep,
                opener=opener,
            )
            return label, decoded, None
        except Exception as exc:
            return label, None, exc

    if len(call_specs) > 1 and resolved_workers > 1 and opener is None:
        worker_count = min(resolved_workers, len(call_specs))
        query_outcomes: list[tuple[str, Any, Exception | None]] = []
        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            futures = [
                executor.submit(_run_query, idx, label, query, call_remote_only, call_city)
                for idx, (label, query, call_remote_only, call_city) in enumerate(call_specs, start=1)
            ]
            for future in futures:
                query_outcomes.append(future.result())
    else:
        query_outcomes = [
            _run_query(idx, label, query, call_remote_only, call_city)
            for idx, (label, query, call_remote_only, call_city) in enumerate(call_specs, start=1)
        ]

    jobs: list[dict[str, Any]] = []
    errors: list[str] = []
    seen_urls: set[str] = set()
    fetched_count = 0
    skipped_count = 0

    for query, decoded, exc in query_outcomes:
        if exc is not None:
            errors.append(f"query={query!r}: {sanitize_error(exc)}")
            continue
        try:
            mcp_err = _extract_mcp_error_message(decoded)
            if mcp_err:
                errors.append(f"query={query!r}: {mcp_err}")
                continue

            raw_records = _extract_raw_records(decoded)
            fetched_count += len(raw_records)
            for item in raw_records:
                normalized = normalize_connector_job(_map_gupy_record(item), source=CONNECTOR_NAME)
                if normalized is None:
                    skipped_count += 1
                    continue
                dedup_key = url_dedup_key(normalized["url"])
                if dedup_key in seen_urls:
                    skipped_count += 1
                    continue
                seen_urls.add(dedup_key)
                jobs.append(normalized)
        except Exception as parse_exc:
            errors.append(f"query={query!r}: {sanitize_error(parse_exc)}")

    return ConnectorResult(
        connector=CONNECTOR_NAME,
        jobs=jobs,
        errors=errors,
        fetched_count=fetched_count,
        skipped_count=skipped_count,
    )
