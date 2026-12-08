#!/usr/bin/env python3
"""Conector cirurgico local via python-jobspy (import lazy/opcional + normalizador de registros)."""

from __future__ import annotations

import re
import sys
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

_SRC_DIR = str(Path(__file__).resolve().parents[1])
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

import pipeline

try:
    from .base import (
        DEFAULT_SURGICAL_QUERIES,
        ConnectorResult,
        is_missing_value,
        normalize_connector_job,
        parse_bool_flag,
        sanitize_error,
        url_dedup_key,
    )
except ImportError:
    from connectors.base import (
        DEFAULT_SURGICAL_QUERIES,
        ConnectorResult,
        is_missing_value,
        normalize_connector_job,
        parse_bool_flag,
        sanitize_error,
        url_dedup_key,
    )

CONNECTOR_NAME = "jobspy"
# Evita gargalo sistematico de HTTP 429 do LinkedIn por padrao; "linkedin" segue aceito via sites=...
DEFAULT_JOBSPY_SITES: tuple[str, ...] = ("indeed",)

_BR_COUNTRY_TOKENS = frozenset({"br", "brasil", "brazil"})
_BR_UF_CODES = frozenset({
    "ac", "al", "ap", "am", "ba", "ce", "df", "es", "go", "ma", "mt", "ms", "mg",
    "pa", "pb", "pr", "pe", "pi", "rj", "rn", "rs", "ro", "rr", "sc", "sp", "se", "to",
})
_BR_STATE_NAMES = frozenset({
    "acre", "alagoas", "amapa", "amazonas", "bahia", "ceara", "distrito federal",
    "espirito santo", "goias", "maranhao", "mato grosso", "mato grosso do sul",
    "minas gerais", "para", "paraiba", "parana", "pernambuco", "piaui",
    "rio de janeiro", "rio grande do norte", "rio grande do sul", "rondonia",
    "roraima", "santa catarina", "sao paulo", "sergipe", "tocantins",
})
_FOREIGN_COUNTRIES = frozenset({
    "us", "usa", "united states", "estados unidos", "eua", "uk", "united kingdom",
    "great britain", "england", "portugal", "spain", "espanha", "canada",
    "germany", "alemanha", "france", "franca", "ireland", "netherlands",
    "argentina", "chile", "colombia", "mexico", "uruguay", "peru", "australia",
    "sweden", "suecia", "romania", "romenia", "switzerland", "italy", "belgium",
    "austria", "denmark", "norway", "finland", "poland", "india", "singapore", "japan",
})
_FOREIGN_CITY_TO_COUNTRY: dict[str, str] = {
    "boston": "US",
    "cambridge": "US",
    "worcester": "US",
    "philadelphia": "US",
    "pittsburgh": "US",
    "charleston": "US",
    "birmingham": "US",
    "san juan": "US",
    "new york": "US",
    "san francisco": "US",
    "los angeles": "US",
    "austin": "US",
    "seattle": "US",
    "chicago": "US",
    "miami": "US",
    "dallas": "US",
    "houston": "US",
    "atlanta": "US",
    "denver": "US",
    "phoenix": "US",
    "san diego": "US",
    "portland": "US",
    "madrid": "ES",
    "barcelona": "ES",
    "valencia": "ES",
    "seville": "ES",
    "sevilla": "ES",
    "stockholm": "SE",
    "gothenburg": "SE",
    "lima": "PE",
    "mexico city": "MX",
    "ciudad de mexico": "MX",
    "monterrey": "MX",
    "guadalajara": "MX",
    "bucharest": "RO",
    "bucarest": "RO",
    "lisbon": "PT",
    "lisboa": "PT",
    "london": "UK",
    "londres": "UK",
    "dublin": "IE",
    "paris": "FR",
    "berlin": "DE",
    "munich": "DE",
    "amsterdam": "NL",
    "toronto": "CA",
    "vancouver": "CA",
    "montreal": "CA",
    "buenos aires": "AR",
    "santiago": "CL",
    "bogota": "CO",
    "medellin": "CO",
    "montevideo": "UY",
    "sydney": "AU",
    "melbourne": "AU",
    "tokyo": "JP",
    "singapore": "SG",
    "warsaw": "PL",
    "bengaluru": "IN",
    "bangalore": "IN",
}
_NON_BR_US_STATE_CODES = frozenset({
    "ny", "tx", "ca", "wa", "fl", "il", "nj", "oh", "va", "nc", "ga", "az", "ut",
    "mn", "mi", "wi", "tn", "md", "ct", "co", "or", "nv", "in", "mo", "ky", "la",
    "ok", "ia", "ks", "ne", "nm", "id", "hi", "me", "nh", "ri", "de", "vt", "wy",
    "nd", "sd", "wv", "ak", "dc",
})
_NON_BR_FOREIGN_ISO_CODES = frozenset({
    "us", "uk", "gb", "pt", "de", "fr", "nl", "ie", "au", "nz", "mx", "cl", "ar",
    "uy", "pl", "sg", "jp", "ch", "at", "be", "it", "no", "dk", "fi", "cz",
})
_HYBRID_LOCATION_RE = re.compile(r"\b(?:hybrid|hibrid\w*|semi[\s-]?presencial)\b", re.I)
_ONSITE_LOCATION_RE = re.compile(r"\b(?:presencial|on[\s-]?site|onsite|in[\s-]?person|in[\s-]?office)\b", re.I)
_REMOTE_LOCATION_RE = re.compile(r"\b(?:remote|remoto|home[\s-]?office|anywhere)\b", re.I)


def _coerce_records_list(records: Any) -> list[dict[str, Any]]:
    if records is None:
        return []
    to_dict_fn = getattr(records, "to_dict", None)
    if callable(to_dict_fn):
        try:
            converted = to_dict_fn(orient="records")
        except TypeError:
            converted = to_dict_fn("records")
        if isinstance(converted, list):
            return [row for row in converted if isinstance(row, dict)]
        return []
    if isinstance(records, dict):
        return [records]
    if isinstance(records, Iterable) and not isinstance(records, (str, bytes)):
        return [row for row in records if isinstance(row, dict)]
    return []


def _parse_location(raw_location: Any, raw_country: Any = None) -> tuple[str, str, str, str]:
    """Extrai (city, state, country, inferred_work_model) de uma string de localidade JobSpy."""
    country_override = "" if is_missing_value(raw_country) else str(raw_country).strip()
    if is_missing_value(raw_location):
        country = "BR" if (not country_override or pipeline.norm(country_override) in _BR_COUNTRY_TOKENS) else country_override
        return "", "", country, ""

    loc_str = str(raw_location).strip()
    loc_norm = pipeline.norm(loc_str)
    if _HYBRID_LOCATION_RE.search(loc_norm):
        inferred_wm = "hybrid"
    elif _ONSITE_LOCATION_RE.search(loc_norm):
        inferred_wm = "onsite"
    elif _REMOTE_LOCATION_RE.search(loc_norm):
        inferred_wm = "remote"
    else:
        inferred_wm = ""
    parts = [part.strip() for part in loc_str.split(",") if part.strip()]
    if not parts:
        return "", "", country_override or "BR", inferred_wm

    city = ""
    state = ""
    country = country_override

    if len(parts) >= 3:
        city = parts[0]
        state = parts[1]
        country = country or parts[-1]
    elif len(parts) == 2:
        first, second = parts[0], parts[1]
        first_norm = pipeline.norm(first)
        second_norm = pipeline.norm(second)
        if second_norm in _BR_COUNTRY_TOKENS:
            city = first
            country = country or "BR"
        elif second_norm in _FOREIGN_COUNTRIES:
            city = first
            country = country or second
        elif first_norm in _FOREIGN_CITY_TO_COUNTRY and pipeline.norm(country) not in _BR_COUNTRY_TOKENS:
            city = first
            state = second.upper() if len(second) == 2 else second
            country = country or _FOREIGN_CITY_TO_COUNTRY[first_norm]
        elif second_norm in _NON_BR_US_STATE_CODES:
            city = first
            state = second.upper()
            country = country or "US"
        elif second_norm in _NON_BR_FOREIGN_ISO_CODES:
            city = first
            country = country or second.upper()
        elif second_norm in _BR_UF_CODES or second_norm in _BR_STATE_NAMES:
            city = first
            state = second.upper() if len(second) == 2 else second
            country = country or "BR"
        else:
            city = first
            state = second
    else:
        only = parts[0]
        only_norm = pipeline.norm(only)
        if only_norm in _BR_COUNTRY_TOKENS:
            city = only
            country = country or "BR"
        elif only_norm in _FOREIGN_COUNTRIES:
            country = country or only
        elif only_norm in _FOREIGN_CITY_TO_COUNTRY and pipeline.norm(country) not in _BR_COUNTRY_TOKENS:
            city = only
            country = country or _FOREIGN_CITY_TO_COUNTRY[only_norm]
        elif _REMOTE_LOCATION_RE.fullmatch(only):
            inferred_wm = "remote"
            country = country or "BR"
        else:
            city = only

    if _REMOTE_LOCATION_RE.fullmatch(city):
        city = ""

    country_norm = pipeline.norm(country)
    if not country or country_norm in _BR_COUNTRY_TOKENS:
        country = "BR"

    return city, state, country, inferred_wm


_parse_bool_flag = parse_bool_flag


def _resolve_record_source(row: dict[str, Any], default_source: str) -> str:
    raw_site = row.get("site") or row.get("source")
    if not is_missing_value(raw_site):
        cleaned = re.sub(r"[^a-z0-9_]+", "_", str(raw_site).strip().lower()).strip("_")
        if cleaned:
            return cleaned if cleaned.startswith("jobspy_") else f"jobspy_{cleaned}"
    return str(default_source or "jobspy_linkedin").strip() or "jobspy_linkedin"


def _resolve_record_url(row: dict[str, Any]) -> str:
    for key in ("job_url", "url", "job_url_direct", "apply_url"):
        val = row.get(key)
        if not is_missing_value(val):
            candidate = str(val).strip()
            if pipeline.is_safe_http_url(candidate):
                return candidate
    return ""


def _resolve_direct_url(row: dict[str, Any]) -> str:
    val = row.get("job_url_direct")
    if not is_missing_value(val):
        candidate = str(val).strip()
        if pipeline.is_safe_http_url(candidate):
            return candidate
    return ""


def _map_jobspy_record(row: dict[str, Any], *, default_source: str) -> tuple[dict[str, Any], str]:
    city, state, country, inferred_wm = _parse_location(row.get("location"), row.get("country"))
    if not is_missing_value(row.get("city")) and not city:
        city = str(row.get("city")).strip()
    if not is_missing_value(row.get("state")) and not state:
        state = str(row.get("state")).strip()

    remote_flag = _parse_bool_flag(row.get("is_remote"))
    work_model = ""
    if not is_missing_value(row.get("work_model")):
        work_model = str(row.get("work_model")).strip()
    elif remote_flag is True:
        work_model = "remote"
    elif inferred_wm:
        work_model = inferred_wm

    contract_types: list[str] = []
    raw_job_type = row.get("job_type")
    if not is_missing_value(raw_job_type):
        contract_types = [str(raw_job_type).strip()]

    mapped: dict[str, Any] = {
        "id": "" if is_missing_value(row.get("id")) else str(row.get("id")).strip(),
        "title": "" if is_missing_value(row.get("title")) else str(row.get("title")).strip(),
        "company": "" if is_missing_value(row.get("company")) else str(row.get("company")).strip(),
        "url": _resolve_record_url(row),
        "work_model": work_model,
        "is_remote": bool(remote_flag) if remote_flag is not None else False,
        "city": city,
        "state": state,
        "country": country,
        "market": "BR" if country == "BR" else country,
        "published_date": row.get("date_posted") if not is_missing_value(row.get("date_posted")) else row.get("published_date"),
        "description": "" if is_missing_value(row.get("description")) else row.get("description"),
        "contract_types": contract_types,
        "skills": row.get("skills") if not is_missing_value(row.get("skills")) else [],
        "seniority": "" if is_missing_value(row.get("job_level")) else str(row.get("job_level")).strip(),
        "salary_min": None if is_missing_value(row.get("min_amount")) else row.get("min_amount"),
        "salary_max": None if is_missing_value(row.get("max_amount")) else row.get("max_amount"),
        "salary_currency": "" if is_missing_value(row.get("currency")) else str(row.get("currency")).strip(),
    }
    return mapped, _resolve_record_source(row, default_source)


def parse_jobspy_records(
    records: Any,
    *,
    default_source: str = "jobspy_linkedin",
) -> list[dict[str, Any]]:
    """Normaliza registros dict ou DataFrame do python-jobspy para pipeline.canonical()."""
    raw_rows = _coerce_records_list(records)
    jobs: list[dict[str, Any]] = []
    for row in raw_rows:
        mapped, record_source = _map_jobspy_record(row, default_source=default_source)
        normalized = normalize_connector_job(mapped, source=record_source)
        if normalized is not None:
            direct_url = _resolve_direct_url(row)
            if direct_url:
                normalized["direct_url"] = direct_url
            jobs.append(normalized)
    return jobs


def _load_jobspy_scrape_fn() -> Callable[..., Any] | None:
    try:
        from jobspy import scrape_jobs  # type: ignore[import-not-found]
    except ImportError:
        return None
    return scrape_jobs if callable(scrape_jobs) else None


def fetch_jobspy_jobs(
    queries: Iterable[str] | None = None,
    *,
    location: str = "Brazil",
    hours_old: int = 168,
    results_wanted: int = 20,
    is_remote: bool = True,
    sites: Iterable[str] = DEFAULT_JOBSPY_SITES,
    linkedin_fetch_description: bool = False,
    scrape_fn: Callable[..., Any] | None = None,
) -> ConnectorResult:
    """Coleta vagas cirurgicas via python-jobspy (lazy/opcional), isolando falhas por query."""
    resolved_scrape = scrape_fn if scrape_fn is not None else _load_jobspy_scrape_fn()
    if resolved_scrape is None:
        return ConnectorResult(
            connector=CONNECTOR_NAME,
            jobs=[],
            errors=["python-jobspy not installed"],
            fetched_count=0,
            skipped_count=0,
        )

    query_list = [str(q).strip() for q in (queries if queries is not None else DEFAULT_SURGICAL_QUERIES) if str(q).strip()]
    site_list = [str(s).strip().lower() for s in sites if str(s).strip()] or list(DEFAULT_JOBSPY_SITES)
    country_indeed = "Brazil" if pipeline.norm(location) in _BR_COUNTRY_TOKENS else location

    jobs: list[dict[str, Any]] = []
    errors: list[str] = []
    seen_urls: set[str] = set()
    fetched_count = 0
    skipped_count = 0

    for query in query_list:
        try:
            raw_result = resolved_scrape(
                site_name=site_list,
                search_term=query,
                location=location,
                results_wanted=max(1, int(results_wanted)),
                hours_old=max(1, int(hours_old)),
                is_remote=bool(is_remote),
                country_indeed=country_indeed,
                linkedin_fetch_description=bool(linkedin_fetch_description),
            )
            raw_rows = _coerce_records_list(raw_result)
            fetched_count += len(raw_rows)
            for row in raw_rows:
                mapped, record_source = _map_jobspy_record(row, default_source=f"jobspy_{site_list[0]}")
                normalized = normalize_connector_job(mapped, source=record_source)
                if normalized is None:
                    skipped_count += 1
                    continue
                direct_url = _resolve_direct_url(row)
                if direct_url:
                    normalized["direct_url"] = direct_url
                dedup_key = url_dedup_key(normalized["url"])
                if dedup_key in seen_urls:
                    skipped_count += 1
                    continue
                seen_urls.add(dedup_key)
                jobs.append(normalized)
        except Exception as exc:
            errors.append(f"query={query!r}: {sanitize_error(exc)}")

    return ConnectorResult(
        connector=CONNECTOR_NAME,
        jobs=jobs,
        errors=errors,
        fetched_count=fetched_count,
        skipped_count=skipped_count,
    )
