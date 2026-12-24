#!/usr/bin/env python3
"""Conector cirurgico de Watchlist multi-ATS (InHire, Greenhouse, Workday, Oracle)."""

from __future__ import annotations

import ipaddress
import json
import math
import os
import re
import sys
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request

SRC_DIR = Path(__file__).resolve().parents[1]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import enrichment
import pipeline

try:
    from .base import (
        normalize_connector_job,
        safe_fetch_json,
        safe_fetch_raw,
        sanitize_error,
        url_dedup_key,
    )
except ImportError:
    from connectors.base import (
        normalize_connector_job,
        safe_fetch_json,
        safe_fetch_raw,
        sanitize_error,
        url_dedup_key,
    )

ROOT = Path(__file__).resolve().parents[2]

ENV_WATCHLIST_VAR = "RADAR_WATCHLIST_PATH"
LOCAL_WATCHLIST_RELPATH = Path("config") / "local" / "watchlist.json"
EXAMPLE_WATCHLIST_RELPATH = Path("config") / "watchlist.example.json"
MAX_WATCHLIST_BYTES = 5 * 1024 * 1024

SUPPORTED_ATS: tuple[str, ...] = ("inhire", "greenhouse", "workday", "oracle")

INHIRE_API = "https://api.inhire.app/job-posts/public/pages"
GREENHOUSE_API = "https://boards-api.greenhouse.io/v1/boards"

WORKDAY_ALLOWED_HOST_SUFFIXES: tuple[str, ...] = (".myworkdayjobs.com", ".myworkdaysite.com")
ORACLE_ALLOWED_HOST_SUFFIXES: tuple[str, ...] = (".oraclecloud.com",)

DEFAULT_TIMEOUT = 12
DEFAULT_MAX_BYTES = 5_000_000
DEFAULT_GREENHOUSE_MAX_BYTES = 15_000_000
DEFAULT_WORKDAY_LIMIT = 20
DEFAULT_WORKDAY_MAX_RETRIES = 2
DEFAULT_WORKDAY_BACKOFF_BASE = 1.0
DEFAULT_WORKDAY_MAX_RETRY_AFTER = 5.0
DEFAULT_WORKDAY_SPACING = 0.75
DEFAULT_ORACLE_LIMIT = 50
USER_AGENT = "AgenteVagasEdson/3.0"

_WORKDAY_SEMAPHORE = threading.BoundedSemaphore(1)

_INHIRE_TENANT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_INHIRE_JOB_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{2,119}$")
_GREENHOUSE_BOARD_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
_WORKDAY_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
_ORACLE_SITE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_ORACLE_REQ_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
_HOSTNAME_RE = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$"
)

_HYBRID_RE = re.compile(r"\b(?:hybrid|hibrid\w*|semi[\s-]?presencial)\b")
_ONSITE_RE = re.compile(r"\b(?:presencial|presential|on[\s-]?site|onsite|in[\s-]?person|in[\s-]?office)\b")
_REMOTE_RE = re.compile(r"\b(?:remote|remoto|home[\s-]?office|telecommute|anywhere|100%\s*remoto)\b")

_BR_COUNTRY_TOKENS = frozenset({"br", "bra", "brasil", "brazil"})
_BR_EXPLICIT_RE = re.compile(
    r"\b(?:brasil|brazil|latam|america\s+latina|south\s+america|america\s+do\s+sul|todo\s+o\s+brasil)\b"
)
_BR_UF_SUFFIX_RE = re.compile(
    r"(?:[-,/]\s*|\(\s*)(?:ac|al|ap|am|ba|ce|df|es|go|ma|mt|ms|mg|pa|pb|pr|pe|pi|rj|rn|rs|ro|rr|sc|sp|se|to)"
    r"(?:\s*\)|\s*$|\s*[-,/])"
)
_BR_STATE_OR_CITY_RE = re.compile(
    r"\b(?:"
    r"sao paulo|rio de janeiro|belo horizonte|curitiba|porto alegre|porto velho|porto seguro|"
    r"florianopolis|campinas|recife|olinda|fortaleza|salvador|brasilia|goiania|joao pessoa|cabedelo|"
    r"bayeux|santa rita|vitoria|vila velha|manaus|belem|natal|maceio|aracaju|sao luis|teresina|"
    r"cuiaba|campo grande|palmas|macapa|boa vista|rio branco|barueri|osasco|alphaville|"
    r"joinville|blumenau|sorocaba|ribeirao preto|uberlandia|londrina|maringa|santo andre|sao bernardo|"
    r"guarulhos|niteroi|campina grande|caruaru|sao jose dos campos|"
    r"minas gerais|paraiba|parana|santa catarina|rio grande do sul|rio grande do norte|"
    r"bahia|pernambuco|ceara|distrito federal|espirito santo|goias|maranhao|mato grosso|"
    r"alagoas|sergipe|piaui|amazonas|rondonia|roraima|amapa|tocantins|acre"
    r")\b"
)
_FOREIGN_LOCATION_RE = re.compile(
    r"\b(?:"
    r"united states|estados unidos|usa|us only|u\.s\. only|eua|north america|emea|apac|mena|europe|europa|"
    r"united kingdom|great britain|england|london|londres|portugal|lisboa|lisbon|coimbra|braga|faro|"
    r"spain|espanha|madrid|barcelona|valencia|seville|sevilla|bilbao|malaga|"
    r"sweden|suecia|stockholm|gothenburg|malmo|"
    r"romania|romenia|bucharest|bucarest|cluj|timisoara|"
    r"argentina|buenos aires|chile|santiago|colombia|bogota|medellin|"
    r"mexico|ciudad de mexico|mexico city|cdmx|monterrey|guadalajara|peru|lima|arequipa|uruguay|montevideo|"
    r"costa rica|panama|ecuador|paraguay|bolivia|venezuela|"
    r"canada|toronto|vancouver|montreal|ottawa|calgary|ontario|quebec|"
    r"germany|alemanha|berlin|munich|frankfurt|hamburg|france|paris|lyon|"
    r"ireland|dublin|netherlands|amsterdam|rotterdam|poland|warsaw|krakow|"
    r"switzerland|zurich|geneva|italy|italia|milan|milano|rome|roma|belgium|brussels|austria|vienna|"
    r"denmark|copenhagen|norway|oslo|finland|helsinki|czech|prague|israel|tel aviv|uae|dubai|"
    r"south africa|cape town|india|bengaluru|bangalore|hyderabad|mumbai|pune|chennai|"
    r"singapore|australia|sydney|melbourne|japan|tokyo|south korea|seoul|china|hong kong|taiwan|philippines|manila|"
    r"new york|san francisco|austin|seattle|boston|cambridge|worcester|philadelphia|pittsburgh|"
    r"charleston|chicago|miami|dallas|houston|atlanta|denver|los angeles|san diego|san jose|portland|"
    r"phoenix|detroit|minneapolis|raleigh|charlotte|nashville|salt lake city|indianapolis|columbus|"
    r"orlando|tampa|washington dc|baltimore|st louis|kansas city|cleveland|cincinnati|sacramento|"
    r"las vegas|new orleans|milwaukee|richmond|birmingham|san juan|puerto rico|"
    r"massachusetts|pennsylvania|south carolina|north carolina|california|texas|florida|virginia|"
    r"illinois|georgia|ohio|michigan|washington|colorado|arizona|oregon|minnesota|maryland|"
    r"connecticut|new jersey|indiana|tennessee|utah|wisconsin|missouri|alabama|kentucky|louisiana|"
    r"oklahoma|iowa|kansas|arkansas|nevada|nebraska|new mexico|idaho|hawaii|maine|new hampshire|"
    r"rhode island|delaware|montana|vermont|wyoming|north dakota|south dakota|west virginia|alaska|mississippi"
    r")\b"
)
# Apenas codigos ISO/US que NAO colidem com UFs brasileiras (MA, PA, SC, PE, ES, SE, DF, RO, AL, MT, MS, PR)
_FOREIGN_CODE_SUFFIX_RE = re.compile(
    r"(?:[-,/]\s*|\(\s*)(?:us|uk|gb|pt|ca|de|fr|nl|ie|au|nz|mx|cl|ar|uy|co|in|pl|sg|jp|"
    r"ch|at|be|it|no|dk|fi|cz|il|ae|za|kr|cn|tw|ph|cr|ec|py|bo|ve|"
    r"ny|tx|wa|fl|il|nj|oh|va|nc|ga|az|ut|mn|mi|wi|tn|md|ct|or|nv|mo|ky|la|ok|ia|ks|ne|nm|id|hi|me|nh|ri|vt|wy|nd|sd|wv|ak|dc)"
    r"(?:\s*\)|\s*$|\s*[-,/])"
)
_PT_TITLE_HINT_RE = re.compile(
    r"\b(?:analista|suporte|sustentacao|operacoes|atendimento|pleno|senior|junior|tecnico|"
    r"sistemas|cartoes|pagamentos|integracoes|clt|remoto|vaga|especialista|coordenador)\b"
)
_WORKDAY_EN_DAYS_AGO_RE = re.compile(r"\b(\d+)\+?\s*days?\s*ago\b")
_WORKDAY_PT_HA_DIAS_RE = re.compile(r"\bha\s+(?:mais\s+de\s+)?(\d+)\+?\s*dias?\b")
_WORKDAY_PT_DIAS_ATRAS_RE = re.compile(r"\b(\d+)\+?\s*dias?\s*atras\b")
_WORKDAY_HOURS_AGO_RE = re.compile(r"(?:\bha\s+(?:menos\s+de\s+)?\d+\s*horas?\b|\b\d+\s*hours?\s*ago\b)")


class WatchlistValidationError(ValueError):
    """Erro explicito de validacao do arquivo/estrutura de watchlist ATS."""


@dataclass
class WatchlistResult:
    connector: str = "ats_watchlist"
    jobs: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    fetched_count: int = 0
    skipped_count: int = 0
    per_ats: dict[str, dict[str, int]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "connector": self.connector,
            "jobs": list(self.jobs),
            "errors": list(self.errors),
            "fetched_count": self.fetched_count,
            "skipped_count": self.skipped_count,
            "per_ats": {key: dict(val) for key, val in self.per_ats.items()},
        }


def _sanitize_error_text(raw_text: Any, max_len: int = 180) -> str:
    return sanitize_error(raw_text, max_len=max_len)


def _sanitize_path_for_error(path: Path, base_root: Path) -> str:
    try:
        resolved_path = path.resolve(strict=False)
        for anchor in (base_root, ROOT):
            resolved_anchor = anchor.resolve(strict=False)
            if resolved_path.is_relative_to(resolved_anchor):
                return resolved_path.relative_to(resolved_anchor).as_posix()
    except (OSError, ValueError):
        pass
    return path.name or "<path>"


def _has_control_or_traversal(value: str) -> bool:
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return True
    if ".." in value or "/" in value or "\\" in value:
        return True
    return False


def validate_inhire_tenant(tenant: Any) -> str:
    if not isinstance(tenant, str):
        raise ValueError("Tenant InHire deve ser string")
    cleaned = tenant.strip()
    if not cleaned or _has_control_or_traversal(cleaned) or not _INHIRE_TENANT_RE.fullmatch(cleaned):
        raise ValueError(f"Tenant InHire invalido ou bloqueado: {cleaned[:40]!r}")
    return cleaned


def _validate_inhire_job_id(job_id: Any) -> str:
    if not isinstance(job_id, str):
        raise ValueError("jobId InHire deve ser string")
    cleaned = job_id.strip()
    if not cleaned or _has_control_or_traversal(cleaned) or not _INHIRE_JOB_ID_RE.fullmatch(cleaned):
        raise ValueError("jobId InHire invalido ou bloqueado")
    return cleaned


def validate_greenhouse_board(board: Any) -> str:
    if not isinstance(board, str):
        raise ValueError("Board Greenhouse deve ser string")
    cleaned = board.strip()
    if not cleaned or _has_control_or_traversal(cleaned) or not _GREENHOUSE_BOARD_RE.fullmatch(cleaned):
        raise ValueError(f"Board Greenhouse invalido ou bloqueado: {cleaned[:40]!r}")
    return cleaned


def validate_ats_host(host: Any, allowed_suffixes: tuple[str, ...]) -> str:
    if not isinstance(host, str):
        raise ValueError("Host ATS deve ser string")
    cleaned = host.strip().lower()
    if (
        not cleaned
        or _has_control_or_traversal(cleaned)
        or any(ch in cleaned for ch in ("?", "#", "@", ":", " ", "\t", "%"))
    ):
        raise ValueError(f"Host ATS invalido ou bloqueado: {cleaned[:60]!r}")
    if cleaned in {"localhost", "localhost.localdomain"} or cleaned.endswith(".localhost"):
        raise ValueError("Host ATS localhost bloqueado")
    try:
        ipaddress.ip_address(cleaned)
    except ValueError:
        pass
    else:
        raise ValueError("Host ATS IP literal bloqueado")
    if not _HOSTNAME_RE.fullmatch(cleaned):
        raise ValueError(f"Host ATS malformado: {cleaned[:60]!r}")
    if not any(cleaned.endswith(suffix) and len(cleaned) > len(suffix) for suffix in allowed_suffixes):
        raise ValueError(f"Host ATS fora do dominio permitido: {cleaned[:60]!r}")
    return cleaned


def validate_workday_entry(entry: Any) -> dict[str, str]:
    if not isinstance(entry, dict):
        raise ValueError("Entrada Workday deve ser dict com host, tenant e site")
    host = validate_ats_host(entry.get("host"), WORKDAY_ALLOWED_HOST_SUFFIXES)
    tenant_raw = entry.get("tenant")
    site_raw = entry.get("site")
    if not isinstance(tenant_raw, str) or not tenant_raw.strip():
        raise ValueError("Entrada Workday sem tenant valido")
    if not isinstance(site_raw, str) or not site_raw.strip():
        raise ValueError("Entrada Workday sem site valido")
    tenant = tenant_raw.strip()
    site = site_raw.strip()
    if _has_control_or_traversal(tenant) or not _WORKDAY_SLUG_RE.fullmatch(tenant):
        raise ValueError(f"Tenant Workday invalido: {tenant[:40]!r}")
    if _has_control_or_traversal(site) or not _WORKDAY_SLUG_RE.fullmatch(site):
        raise ValueError(f"Site Workday invalido: {site[:40]!r}")
    company = str(entry.get("company") or tenant).strip() or tenant
    return {"company": company, "host": host, "tenant": tenant, "site": site}


def validate_oracle_entry(entry: Any) -> dict[str, str]:
    if not isinstance(entry, dict):
        raise ValueError("Entrada Oracle deve ser dict com host e site")
    host = validate_ats_host(entry.get("host"), ORACLE_ALLOWED_HOST_SUFFIXES)
    site_raw = entry.get("site")
    if not isinstance(site_raw, str) or not site_raw.strip():
        raise ValueError("Entrada Oracle sem site valido")
    site = site_raw.strip()
    if _has_control_or_traversal(site) or not _ORACLE_SITE_RE.fullmatch(site):
        raise ValueError(f"Site Oracle invalido: {site[:40]!r}")
    company = str(entry.get("company") or site).strip() or site
    return {"company": company, "host": host, "site": site}


def _resolve_explicit_watchlist(raw_path: str | Path, base_root: Path, root_was_explicit: bool) -> Path:
    candidate = Path(raw_path)
    if root_was_explicit:
        resolved_root = base_root.resolve()
        resolved_candidate = (
            candidate.resolve() if candidate.is_absolute() else (base_root / candidate).resolve()
        )
        if not resolved_candidate.is_relative_to(resolved_root):
            raise ValueError(
                f"Caminho de watchlist escapa do diretorio raiz permitido: {candidate.name or '<path>'}"
            )
        candidate = resolved_candidate
    elif not candidate.is_absolute() and not candidate.exists():
        alt = base_root / candidate
        if alt.exists():
            candidate = alt

    if not candidate.is_file():
        raise FileNotFoundError(
            f"Arquivo de watchlist informado nao encontrado: {_sanitize_path_for_error(candidate, base_root)}"
        )
    return candidate


def resolve_watchlist_path(
    explicit_path: str | Path | None = None,
    root: Path | None = None,
) -> Path:
    """Resolve watchlist com precedencia explicit_path -> RADAR_WATCHLIST_PATH -> local -> example."""
    root_was_explicit = root is not None
    base_root = Path(root) if root_was_explicit else ROOT

    if explicit_path is not None and str(explicit_path).strip():
        return _resolve_explicit_watchlist(explicit_path, base_root, root_was_explicit)

    env_val = os.getenv(ENV_WATCHLIST_VAR, "").strip()
    if env_val:
        return _resolve_explicit_watchlist(env_val, base_root, root_was_explicit)

    candidates = (
        base_root / LOCAL_WATCHLIST_RELPATH,
        base_root / EXAMPLE_WATCHLIST_RELPATH,
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate

    searched = ", ".join(_sanitize_path_for_error(p, base_root) for p in candidates)
    raise FileNotFoundError(f"Nenhum arquivo de watchlist encontrado em: {searched}")


def validate_watchlist_schema(watchlist: Any) -> list[str]:
    """Valida a estrutura da watchlist multi-ATS."""
    if not isinstance(watchlist, dict):
        return ["Watchlist invalida: esperado objeto JSON (dict)."]

    errors: list[str] = []
    present_ats = [ats for ats in SUPPORTED_ATS if ats in watchlist]
    if not present_ats:
        errors.append("Watchlist deve conter ao menos uma secao ATS (inhire, greenhouse, workday ou oracle).")

    if "title_filter_keywords" in watchlist and watchlist["title_filter_keywords"] is not None:
        kws = watchlist["title_filter_keywords"]
        if not isinstance(kws, list) or any(not isinstance(k, str) for k in kws):
            errors.append("title_filter_keywords deve ser uma lista de strings.")

    for simple_ats, key_name in (("inhire", "tenant"), ("greenhouse", "board")):
        if simple_ats not in watchlist:
            continue
        entries = watchlist[simple_ats]
        if not isinstance(entries, list):
            errors.append(f"{simple_ats} deve ser uma lista.")
            continue
        for idx, item in enumerate(entries):
            if isinstance(item, str):
                if not item.strip():
                    errors.append(f"{simple_ats}[{idx}] nao pode ser string vazia.")
            elif isinstance(item, dict):
                slug = item.get(key_name) or item.get("slug")
                if not isinstance(slug, str) or not slug.strip():
                    errors.append(f"{simple_ats}[{idx}] deve conter '{key_name}' nao vazio.")
            else:
                errors.append(f"{simple_ats}[{idx}] deve ser string ou objeto.")

    if "workday" in watchlist:
        entries = watchlist["workday"]
        if not isinstance(entries, list):
            errors.append("workday deve ser uma lista.")
        else:
            for idx, item in enumerate(entries):
                if not isinstance(item, dict):
                    errors.append(f"workday[{idx}] deve ser um objeto com host, tenant e site.")
                    continue
                for req_key in ("host", "tenant", "site"):
                    val = item.get(req_key)
                    if not isinstance(val, str) or not val.strip():
                        errors.append(f"workday[{idx}] deve conter '{req_key}' nao vazio.")

    if "oracle" in watchlist:
        entries = watchlist["oracle"]
        if not isinstance(entries, list):
            errors.append("oracle deve ser uma lista.")
        else:
            for idx, item in enumerate(entries):
                if not isinstance(item, dict):
                    errors.append(f"oracle[{idx}] deve ser um objeto com host e site.")
                    continue
                for req_key in ("host", "site"):
                    val = item.get(req_key)
                    if not isinstance(val, str) or not val.strip():
                        errors.append(f"oracle[{idx}] deve conter '{req_key}' nao vazio.")

    return errors


def load_watchlist(
    explicit_path: str | Path | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Carrega e valida a watchlist ATS conforme precedencia oficial com teto de tamanho."""
    base_root = Path(root) if root is not None else ROOT
    path = resolve_watchlist_path(explicit_path=explicit_path, root=root)
    display_path = _sanitize_path_for_error(path, base_root)
    max_bytes = int(MAX_WATCHLIST_BYTES)
    try:
        file_size = path.stat().st_size
    except OSError as exc:
        raise WatchlistValidationError(
            f"Nao foi possivel inspecionar a watchlist {display_path}: {sanitize_error(exc)}"
        ) from exc
    if file_size > max_bytes:
        raise WatchlistValidationError(
            f"Watchlist {display_path} excede o limite de {max_bytes} bytes"
        )
    try:
        with path.open("rb") as fp:
            raw_bytes = fp.read(max_bytes + 1)
    except OSError as exc:
        raise WatchlistValidationError(
            f"Nao foi possivel ler a watchlist {display_path}: {sanitize_error(exc)}"
        ) from exc
    if len(raw_bytes) > max_bytes:
        raise WatchlistValidationError(
            f"Watchlist {display_path} excede o limite de {max_bytes} bytes"
        )
    try:
        data = json.loads(raw_bytes.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise WatchlistValidationError(f"JSON invalido na watchlist {display_path}: {exc}") from exc

    errors = validate_watchlist_schema(data)
    if errors:
        raise WatchlistValidationError(f"Watchlist invalida ({display_path}): {'; '.join(errors)}")
    return data


def matches_title_keywords(title: str, keywords: Sequence[str] | None) -> bool:
    """Pre-filtra titulos de vagas usando keywords normalizadas com fronteira de palavra para siglas."""
    if not keywords:
        return True
    title_norm = pipeline.norm(title)
    if not title_norm:
        return False
    for raw_kw in keywords:
        kw_norm = pipeline.norm(raw_kw)
        if not kw_norm:
            continue
        if len(kw_norm) <= 3:
            if re.search(rf"\b{re.escape(kw_norm)}\b", title_norm):
                return True
        elif kw_norm in title_norm:
            return True
    return False


def _has_explicit_foreign_signal(location_norm: str, country_norm: str = "") -> bool:
    if country_norm:
        if country_norm in _BR_COUNTRY_TOKENS or country_norm == "latam" or _BR_EXPLICIT_RE.search(country_norm):
            return False
        return True
    if not location_norm:
        return False
    if _FOREIGN_LOCATION_RE.search(location_norm):
        return True
    if _FOREIGN_CODE_SUFFIX_RE.search(location_norm):
        return True
    return False


def _has_explicit_brazil_signal(location_norm: str, country_norm: str = "") -> bool:
    if country_norm:
        return bool(
            country_norm in _BR_COUNTRY_TOKENS
            or country_norm == "latam"
            or _BR_EXPLICIT_RE.search(country_norm)
        )
    if not location_norm:
        return False
    if _BR_EXPLICIT_RE.search(location_norm):
        return True
    # Sinais estrangeiros sao avaliados ANTES de siglas UF de 2 letras (ex.: Boston, MA / Madrid, ES)
    if _has_explicit_foreign_signal(location_norm, ""):
        return False
    if _BR_STATE_OR_CITY_RE.search(location_norm):
        return True
    if _BR_UF_SUFFIX_RE.search(location_norm):
        return True
    return False


def is_brazil_eligible_location(
    location: str,
    *,
    country: str = "",
    secondary_locations: Sequence[tuple[str, str]] = (),
    title: str = "",
    default_brazil_board: bool = False,
) -> bool:
    """Retorna True se a vaga e elegivel para o Brasil ou Remoto BR/LATAM."""
    for sec_loc, sec_country in secondary_locations:
        if _has_explicit_brazil_signal(pipeline.norm(sec_loc), pipeline.norm(sec_country)):
            return True

    loc_norm = pipeline.norm(location)
    country_norm = pipeline.norm(country)

    if _has_explicit_brazil_signal(loc_norm, country_norm):
        return True
    if _has_explicit_foreign_signal(loc_norm, country_norm):
        return False
    if default_brazil_board:
        return True

    if not loc_norm or _REMOTE_RE.search(loc_norm) or "global" in loc_norm or "worldwide" in loc_norm:
        return bool(_PT_TITLE_HINT_RE.search(pipeline.norm(title)))
    return False


def _infer_work_model(raw_work_model: str = "", location: str = "", title: str = "") -> str:
    for candidate in (raw_work_model, location, title):
        text_norm = pipeline.norm(candidate)
        if not text_norm:
            continue
        if _HYBRID_RE.search(text_norm):
            return "hybrid"
        if _ONSITE_RE.search(text_norm):
            return "onsite"
        if _REMOTE_RE.search(text_norm):
            return "remote"
    return ""


def _is_closed_job(item: dict[str, Any]) -> bool:
    status_val = str(item.get("status") or "").strip().lower()
    if status_val in enrichment.CLOSED_JOB_STATUSES:
        return True
    for flag in ("isActive", "active", "isPublished", "published"):
        if item.get(flag) is False:
            return True
    return False


def _request_json(
    req: Request,
    *,
    timeout: int = DEFAULT_TIMEOUT,
    max_bytes: int = DEFAULT_MAX_BYTES,
    opener: Any = None,
) -> Any:
    return safe_fetch_json(
        req,
        timeout=timeout,
        max_bytes=max_bytes,
        opener=opener,
    )


def _select_safe_url(item: dict[str, Any], keys: tuple[str, ...]) -> tuple[str, bool]:
    """Retorna (url_segura, viu_url_explicita_invalida_nao_mailto) iterando todas as chaves de fallback."""
    saw_non_mailto_invalid = False
    for key in keys:
        raw = str(item.get(key) or "").strip()
        if not raw:
            continue
        if pipeline.is_safe_http_url(raw):
            return raw, False
        if not raw.lower().startswith("mailto:"):
            saw_non_mailto_invalid = True
    return "", saw_non_mailto_invalid


def _extract_inhire_text(detail: dict[str, Any]) -> str:
    parts: list[str] = []
    for key in ("description", "responsibilities", "requirements", "qualifications", "skills", "benefits"):
        val = detail.get(key)
        if not val:
            continue
        if isinstance(val, list):
            parts.append(" ".join(str(x) for x in val if x))
        else:
            parts.append(str(val))
    if not parts:
        return ""
    return enrichment.clean_html_text(" ".join(parts))[:30000]


def _extract_inhire_items(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if isinstance(data, dict):
        for key in ("jobsPage", "jobs", "data", "items"):
            val = data.get(key)
            if isinstance(val, list):
                return [item for item in val if isinstance(item, dict)]
    return []


def _fetch_inhire_tenant_internal(
    tenant: str | dict[str, Any],
    *,
    timeout: int = DEFAULT_TIMEOUT,
    opener: Any = None,
    fetch_details: bool = True,
    title_keywords: Sequence[str] | None = None,
    max_bytes: int = DEFAULT_MAX_BYTES,
) -> tuple[list[dict[str, Any]], int, list[str]]:
    company_override = ""
    raw_tenant = tenant
    if isinstance(tenant, dict):
        raw_tenant = tenant.get("tenant") or tenant.get("slug") or ""
        company_override = str(tenant.get("company") or "").strip()
    clean_tenant = validate_inhire_tenant(raw_tenant)

    headers = {
        "X-Inhire-Client": "web-inhire",
        "X-Tenant": clean_tenant,
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
    }
    list_req = Request(INHIRE_API, headers=headers)
    listing_data = _request_json(list_req, timeout=timeout, max_bytes=max_bytes, opener=opener)
    items = _extract_inhire_items(listing_data)

    jobs: list[dict[str, Any]] = []
    skipped = 0
    detail_errors: list[str] = []

    for item in items:
        title = str(item.get("displayName") or item.get("title") or item.get("name") or "").strip()
        if not title or _is_closed_job(item):
            skipped += 1
            continue

        raw_location = item.get("location")
        if isinstance(raw_location, dict):
            location_str = str(raw_location.get("name") or raw_location.get("city") or "").strip()
        else:
            location_str = str(raw_location or "").strip()
        country_str = str(item.get("country") or "").strip()
        workplace_str = str(item.get("workplaceType") or item.get("workModel") or item.get("work_model") or "").strip()

        if not is_brazil_eligible_location(
            location_str,
            country=country_str,
            title=title,
            default_brazil_board=True,
        ):
            skipped += 1
            continue

        if not matches_title_keywords(title, title_keywords):
            skipped += 1
            continue

        raw_job_id = str(item.get("jobId") or item.get("id") or "").strip()
        valid_job_id = ""
        if raw_job_id:
            try:
                valid_job_id = _validate_inhire_job_id(raw_job_id)
            except ValueError:
                valid_job_id = ""

        description = _extract_inhire_text(item)
        detail_published_date = ""
        detail_url_candidate = ""
        if fetch_details and valid_job_id:
            detail_url = f"{INHIRE_API}/{quote(valid_job_id, safe='')}"
            detail_req = Request(detail_url, headers=headers)
            try:
                detail_data = _request_json(detail_req, timeout=timeout, max_bytes=max_bytes, opener=opener)
                if isinstance(detail_data, dict):
                    if _is_closed_job(detail_data):
                        skipped += 1
                        continue
                    detail_desc = _extract_inhire_text(detail_data)
                    if detail_desc:
                        description = detail_desc
                    detail_published_date = (
                        detail_data.get("publishedAt")
                        or detail_data.get("publishedDate")
                        or detail_data.get("createdAt")
                        or detail_data.get("updatedAt")
                        or ""
                    )
                    detail_url_candidate, _ = _select_safe_url(detail_data, ("url", "applyUrl"))
            except Exception as exc:
                detail_errors.append(f"inhire:{clean_tenant}:{valid_job_id}: {sanitize_error(exc, max_len=180)}")

        job_url, saw_invalid_url = _select_safe_url(item, ("url", "applyUrl"))
        if not job_url and detail_url_candidate:
            job_url = detail_url_candidate
        if not job_url and not saw_invalid_url and valid_job_id:
            job_url = f"https://{clean_tenant}.inhire.app/vagas/{quote(valid_job_id, safe='')}"
        if not job_url or not pipeline.is_safe_http_url(job_url):
            skipped += 1
            continue

        work_model = _infer_work_model(workplace_str, location_str, title)
        company = company_override or str(item.get("companyName") or item.get("company") or clean_tenant).strip()
        department = item.get("department") or item.get("area") or []
        categories = [str(department).strip()] if isinstance(department, str) and department.strip() else (
            department if isinstance(department, list) else []
        )
        published_date = (
            item.get("publishedAt")
            or item.get("publishedDate")
            or item.get("createdAt")
            or item.get("updatedAt")
            or detail_published_date
            or ""
        )

        normalized = normalize_connector_job(
            {
                "id": valid_job_id,
                "title": title,
                "company": company,
                "url": job_url,
                "work_model": work_model,
                "city": location_str or "Brasil",
                "state": str(item.get("state") or "").strip(),
                "country": "BR",
                "market": "BR",
                "published_date": published_date,
                "description": description,
                "skills": item.get("skills") or [],
                "categories": categories,
                "contract_types": item.get("contractTypes") or ([item["contractType"]] if item.get("contractType") else []),
                "seniority": str(item.get("seniority") or "").strip(),
                "pcd": item.get("pcd") if "pcd" in item else item.get("isPcd", False),
                "job_status": str(item.get("status") or "").strip(),
                "vacancy_type": str(item.get("type") or "").strip(),
            },
            source="inhire",
        )
        if normalized is None:
            skipped += 1
            continue
        jobs.append(normalized)

    return jobs, skipped, detail_errors


def fetch_inhire_tenant(
    tenant: str | dict[str, Any],
    *,
    timeout: int = DEFAULT_TIMEOUT,
    opener: Any = None,
    fetch_details: bool = True,
    title_keywords: Sequence[str] | None = None,
    max_bytes: int = DEFAULT_MAX_BYTES,
) -> list[dict[str, Any]]:
    """Coleta vagas publicas de um tenant InHire, buscando detalhes apenas para titulos filtrados."""
    jobs, _, _ = _fetch_inhire_tenant_internal(
        tenant,
        timeout=timeout,
        opener=opener,
        fetch_details=fetch_details,
        title_keywords=title_keywords,
        max_bytes=max_bytes,
    )
    return jobs


def _fetch_greenhouse_board_internal(
    board: str | dict[str, Any],
    *,
    timeout: int = DEFAULT_TIMEOUT,
    opener: Any = None,
    title_keywords: Sequence[str] | None = None,
    max_bytes: int = DEFAULT_GREENHOUSE_MAX_BYTES,
) -> tuple[list[dict[str, Any]], int]:
    company_override = ""
    raw_board = board
    if isinstance(board, dict):
        raw_board = board.get("board") or board.get("slug") or ""
        company_override = str(board.get("company") or "").strip()
    clean_board = validate_greenhouse_board(raw_board)

    endpoint = f"{GREENHOUSE_API}/{quote(clean_board, safe='')}/jobs?content=true"
    req = Request(endpoint, headers={"Accept": "application/json", "User-Agent": USER_AGENT})
    data = _request_json(req, timeout=timeout, max_bytes=max_bytes, opener=opener)

    raw_jobs = data.get("jobs") if isinstance(data, dict) else (data if isinstance(data, list) else [])
    if not isinstance(raw_jobs, list):
        raw_jobs = []

    jobs: list[dict[str, Any]] = []
    skipped = 0

    for item in raw_jobs:
        if not isinstance(item, dict):
            skipped += 1
            continue
        title = str(item.get("title") or "").strip()
        if not title or _is_closed_job(item):
            skipped += 1
            continue

        if not matches_title_keywords(title, title_keywords):
            skipped += 1
            continue

        loc_raw = item.get("location")
        location_str = str(loc_raw.get("name") or "").strip() if isinstance(loc_raw, dict) else str(loc_raw or "").strip()

        secondary: list[tuple[str, str]] = []
        offices = item.get("offices")
        if isinstance(offices, list):
            for office in offices:
                if isinstance(office, dict):
                    off_loc = str(office.get("location") or office.get("name") or "").strip()
                    if off_loc:
                        secondary.append((off_loc, ""))

        if not is_brazil_eligible_location(
            location_str,
            secondary_locations=secondary,
            title=title,
            default_brazil_board=False,
        ):
            skipped += 1
            continue

        raw_id = str(item.get("id") or "").strip()
        raw_url, saw_invalid_url = _select_safe_url(item, ("absolute_url", "url"))
        if not raw_url and not saw_invalid_url and raw_id and re.fullmatch(r"\d{1,20}", raw_id):
            raw_url = f"https://boards.greenhouse.io/{quote(clean_board, safe='')}/jobs/{raw_id}"
        if not raw_url or not pipeline.is_safe_http_url(raw_url):
            skipped += 1
            continue

        raw_content = str(item.get("content") or "")

        metadata_work_model = ""
        metadata = item.get("metadata")
        if isinstance(metadata, list):
            for entry in metadata:
                if isinstance(entry, dict):
                    m_name = pipeline.norm(entry.get("name", ""))
                    if any(tok in m_name for tok in ("work", "modalidade", "remote", "location", "modelo")):
                        metadata_work_model = str(entry.get("value") or "")
                        break

        chosen_city = location_str
        if not _has_explicit_brazil_signal(pipeline.norm(location_str)):
            for sec_name, sec_country in secondary:
                if _has_explicit_brazil_signal(pipeline.norm(sec_name), pipeline.norm(sec_country)):
                    chosen_city = sec_name or "Brasil"
                    break

        work_model = _infer_work_model(metadata_work_model, chosen_city, title)
        departments = item.get("departments")
        categories = (
            [str(d.get("name")).strip() for d in departments if isinstance(d, dict) and str(d.get("name") or "").strip()]
            if isinstance(departments, list)
            else []
        )
        company = company_override or str(item.get("company_name") or clean_board).strip()

        normalized = normalize_connector_job(
            {
                "id": raw_id,
                "title": title,
                "company": company,
                "url": raw_url,
                "work_model": work_model,
                "city": chosen_city or "Brasil",
                "country": "BR",
                "market": "BR",
                "published_date": item.get("first_published") or item.get("updated_at") or "",
                "description": raw_content,
                "categories": categories,
                "job_status": str(item.get("status") or "").strip(),
            },
            source="greenhouse",
        )
        if normalized is None:
            skipped += 1
            continue
        jobs.append(normalized)

    return jobs, skipped


def fetch_greenhouse_board(
    board: str | dict[str, Any],
    *,
    timeout: int = DEFAULT_TIMEOUT,
    opener: Any = None,
    title_keywords: Sequence[str] | None = None,
    max_bytes: int = DEFAULT_GREENHOUSE_MAX_BYTES,
) -> list[dict[str, Any]]:
    """Coleta vagas de um board publico Greenhouse com ?content=true e filtro BR."""
    jobs, _ = _fetch_greenhouse_board_internal(
        board,
        timeout=timeout,
        opener=opener,
        title_keywords=title_keywords,
        max_bytes=max_bytes,
    )
    return jobs


def _parse_workday_posted_on(raw_posted: Any, now: datetime | None = None) -> str:
    raw = str(raw_posted or "").strip()
    if not raw:
        return ""
    if pipeline.parse_date(raw) is not None:
        return raw
    ref = now or datetime.now(pipeline.BR_TZ)
    norm_text = pipeline.norm(raw)
    if re.search(r"\b(?:today|hoje)\b", norm_text) or _WORKDAY_HOURS_AGO_RE.search(norm_text):
        return ref.date().isoformat()
    if re.search(r"\b(?:yesterday|ontem)\b", norm_text):
        return (ref - timedelta(days=1)).date().isoformat()
    for pattern in (_WORKDAY_EN_DAYS_AGO_RE, _WORKDAY_PT_HA_DIAS_RE, _WORKDAY_PT_DIAS_ATRAS_RE):
        match = pattern.search(norm_text)
        if match:
            days = int(match.group(1))
            return (ref - timedelta(days=days)).date().isoformat()
    return ""


def _build_workday_url(host: str, site: str, external_path: str) -> str:
    cleaned = str(external_path or "").strip()
    if not cleaned:
        return ""
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        return ""
    if cleaned.startswith("//"):
        return ""
    if cleaned.lower().startswith(("http://", "https://")):
        return cleaned if pipeline.is_safe_http_url(cleaned) else ""
    if ":" in cleaned.split("/", 1)[0]:
        return ""
    if ".." in cleaned or "\\" in cleaned:
        return ""
    if not cleaned.startswith("/"):
        cleaned = "/" + cleaned
    site_prefix = f"/{site}/"
    if cleaned.startswith(site_prefix):
        url = f"https://{host}{cleaned}"
    else:
        url = f"https://{host}/{quote(site, safe='')}{cleaned}"
    return url if pipeline.is_safe_http_url(url) else ""


def _parse_workday_retry_after(
    exc: HTTPError,
    default_delay: float,
    *,
    max_delay: float = DEFAULT_WORKDAY_MAX_RETRY_AFTER,
) -> float:
    cap = max(0.0, float(max_delay))
    headers = getattr(exc, "headers", None)
    if headers is not None and hasattr(headers, "get"):
        raw_val = headers.get("Retry-After")
        if raw_val is None:
            raw_val = headers.get("retry-after")
        if raw_val is not None:
            raw_str = str(raw_val).strip()
            try:
                parsed = float(raw_str)
                if math.isfinite(parsed) and parsed >= 0:
                    return min(parsed, cap)
            except ValueError:
                try:
                    retry_dt = parsedate_to_datetime(raw_str)
                    if retry_dt.tzinfo is None:
                        retry_dt = retry_dt.replace(tzinfo=timezone.utc)
                    delta = (retry_dt - datetime.now(timezone.utc)).total_seconds()
                    if math.isfinite(delta):
                        return min(max(0.0, delta), cap)
                except (TypeError, ValueError, OverflowError):
                    pass
    return min(max(0.0, float(default_delay)), cap)


def _request_workday_json(
    endpoint: str,
    payload_bytes: bytes,
    *,
    timeout: int = DEFAULT_TIMEOUT,
    max_bytes: int = DEFAULT_MAX_BYTES,
    opener: Any = None,
    max_retries: int = DEFAULT_WORKDAY_MAX_RETRIES,
    backoff_base: float = DEFAULT_WORKDAY_BACKOFF_BASE,
    max_retry_after: float = DEFAULT_WORKDAY_MAX_RETRY_AFTER,
    sleep_fn: Callable[[float], None] | None = None,
) -> Any:
    """Executa POST no Workday CXS com guarda de concorrencia (1 por vez) e retry leve em HTTP 429."""
    resolved_sleep = sleep_fn if sleep_fn is not None else time.sleep
    attempts = max(1, int(max_retries) + 1)
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
    }
    for attempt in range(attempts):
        req = Request(
            endpoint,
            data=payload_bytes,
            headers=headers,
            method="POST",
        )
        try:
            with _WORKDAY_SEMAPHORE:
                return _request_json(req, timeout=timeout, max_bytes=max_bytes, opener=opener)
        except HTTPError as exc:
            if getattr(exc, "code", None) == 429 and attempt < attempts - 1:
                delay = _parse_workday_retry_after(
                    exc,
                    backoff_base * (2**attempt),
                    max_delay=max_retry_after,
                )
                resolved_sleep(delay)
                continue
            raise
    raise RuntimeError("Falha ao consultar Workday CXS")


def _fetch_workday_site_internal(
    entry: dict[str, Any],
    *,
    timeout: int = DEFAULT_TIMEOUT,
    opener: Any = None,
    title_keywords: Sequence[str] | None = None,
    limit: int = DEFAULT_WORKDAY_LIMIT,
    search_text: str = "",
    max_bytes: int = DEFAULT_MAX_BYTES,
    max_retries: int = DEFAULT_WORKDAY_MAX_RETRIES,
    backoff_base: float = DEFAULT_WORKDAY_BACKOFF_BASE,
    sleep_fn: Callable[[float], None] | None = None,
) -> tuple[list[dict[str, Any]], int]:
    validated = validate_workday_entry(entry)
    host = validated["host"]
    tenant = validated["tenant"]
    site = validated["site"]
    company = validated["company"]

    endpoint = f"https://{host}/wday/cxs/{quote(tenant, safe='')}/{quote(site, safe='')}/jobs"
    payload_bytes = json.dumps({
        "appliedFacets": {},
        "limit": int(limit),
        "offset": 0,
        "searchText": str(search_text or ""),
    }).encode("utf-8")
    data = _request_workday_json(
        endpoint,
        payload_bytes,
        timeout=timeout,
        max_bytes=max_bytes,
        opener=opener,
        max_retries=max_retries,
        backoff_base=backoff_base,
        sleep_fn=sleep_fn,
    )
    postings = data.get("jobPostings") if isinstance(data, dict) else []
    if not isinstance(postings, list):
        postings = []

    jobs: list[dict[str, Any]] = []
    skipped = 0

    for item in postings:
        if not isinstance(item, dict):
            skipped += 1
            continue
        title = str(item.get("title") or "").strip()
        if not title or _is_closed_job(item):
            skipped += 1
            continue

        if not matches_title_keywords(title, title_keywords):
            skipped += 1
            continue

        location_str = str(item.get("locationsText") or item.get("location") or "").strip()
        remote_type = str(item.get("remoteType") or "").strip()

        if not is_brazil_eligible_location(
            location_str,
            title=title,
            default_brazil_board=False,
        ):
            skipped += 1
            continue

        job_url = ""
        for url_key in ("externalPath", "url"):
            candidate_raw = str(item.get(url_key) or "").strip()
            if not candidate_raw:
                continue
            built = _build_workday_url(host, site, candidate_raw)
            if built:
                job_url = built
                break
        if not job_url:
            skipped += 1
            continue

        work_model = _infer_work_model(remote_type, location_str, title)
        bullet_fields = item.get("bulletFields")
        req_id = str(bullet_fields[0]).strip() if isinstance(bullet_fields, list) and bullet_fields else ""

        normalized = normalize_connector_job(
            {
                "id": req_id,
                "title": title,
                "company": company,
                "url": job_url,
                "work_model": work_model,
                "city": location_str or "Brasil",
                "country": "BR",
                "market": "BR",
                "published_date": _parse_workday_posted_on(item.get("postedOn")),
                "description": str(item.get("description") or ""),
                "contract_types": [str(item["timeType"]).strip()] if item.get("timeType") else [],
            },
            source="workday",
        )
        if normalized is None:
            skipped += 1
            continue
        jobs.append(normalized)

    return jobs, skipped


def fetch_workday_site(
    entry: dict[str, Any],
    *,
    timeout: int = DEFAULT_TIMEOUT,
    opener: Any = None,
    title_keywords: Sequence[str] | None = None,
    max_bytes: int = DEFAULT_MAX_BYTES,
    max_retries: int = DEFAULT_WORKDAY_MAX_RETRIES,
    backoff_base: float = DEFAULT_WORKDAY_BACKOFF_BASE,
    sleep_fn: Callable[[float], None] | None = None,
) -> list[dict[str, Any]]:
    """Coleta vagas de um site Workday CXS via POST JSON com filtro BR e retry leve em 429."""
    jobs, _ = _fetch_workday_site_internal(
        entry,
        timeout=timeout,
        opener=opener,
        title_keywords=title_keywords,
        max_bytes=max_bytes,
        max_retries=max_retries,
        backoff_base=backoff_base,
        sleep_fn=sleep_fn,
    )
    return jobs


def _extract_oracle_requisitions(data: Any) -> list[dict[str, Any]]:
    reqs: list[dict[str, Any]] = []
    if isinstance(data, dict):
        if isinstance(data.get("requisitionList"), list):
            reqs.extend(item for item in data["requisitionList"] if isinstance(item, dict))
        items = data.get("items")
        if isinstance(items, list):
            for entry in items:
                if not isinstance(entry, dict):
                    continue
                if isinstance(entry.get("requisitionList"), list):
                    reqs.extend(r for r in entry["requisitionList"] if isinstance(r, dict))
                elif "Title" in entry or "title" in entry:
                    reqs.append(entry)
    elif isinstance(data, list):
        reqs.extend(item for item in data if isinstance(item, dict))
    return reqs


def _build_oracle_url(host: str, site: str, item: dict[str, Any]) -> str:
    safe_url, saw_invalid_non_mailto = _select_safe_url(item, ("ExternalApplyURL", "ApplyUrl", "applyUrl", "url"))
    if safe_url:
        return safe_url
    if saw_invalid_non_mailto:
        return ""
    req_id = str(item.get("Id") or item.get("RequisitionNumber") or item.get("id") or "").strip()
    if not req_id or _has_control_or_traversal(req_id) or not _ORACLE_REQ_ID_RE.fullmatch(req_id):
        return ""
    url = f"https://{host}/hcmUI/CandidateExperience/pt-BR/sites/{quote(site, safe='')}/job/{quote(req_id, safe='')}"
    return url if pipeline.is_safe_http_url(url) else ""


def _fetch_oracle_site_internal(
    entry: dict[str, Any],
    *,
    timeout: int = DEFAULT_TIMEOUT,
    opener: Any = None,
    title_keywords: Sequence[str] | None = None,
    limit: int = DEFAULT_ORACLE_LIMIT,
    max_bytes: int = DEFAULT_MAX_BYTES,
) -> tuple[list[dict[str, Any]], int]:
    validated = validate_oracle_entry(entry)
    host = validated["host"]
    site = validated["site"]
    company = validated["company"]

    endpoint = (
        f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions"
        f"?onlyData=true&expand=requisitionList.secondaryLocations"
        f"&finder=findReqs;siteNumber={quote(site, safe='')},limit={int(limit)}"
    )
    req = Request(endpoint, headers={"Accept": "application/json", "User-Agent": USER_AGENT})
    data = _request_json(req, timeout=timeout, max_bytes=max_bytes, opener=opener)
    requisitions = _extract_oracle_requisitions(data)

    jobs: list[dict[str, Any]] = []
    skipped = 0

    for item in requisitions:
        title = str(item.get("Title") or item.get("title") or "").strip()
        if not title or _is_closed_job(item):
            skipped += 1
            continue

        if not matches_title_keywords(title, title_keywords):
            skipped += 1
            continue

        primary_loc = str(item.get("PrimaryLocation") or item.get("WorkLocation") or "").strip()
        primary_country = str(item.get("PrimaryLocationCountry") or item.get("CountryCode") or "").strip()
        secondary: list[tuple[str, str]] = []
        raw_secondary = item.get("SecondaryLocations") or item.get("secondaryLocations")
        if isinstance(raw_secondary, list):
            for sec in raw_secondary:
                if isinstance(sec, dict):
                    sec_name = str(sec.get("Name") or sec.get("LocationName") or "").strip()
                    sec_country = str(sec.get("CountryCode") or sec.get("Country") or "").strip()
                    secondary.append((sec_name, sec_country))
                elif isinstance(sec, str):
                    secondary.append((sec.strip(), ""))

        if not is_brazil_eligible_location(
            primary_loc,
            country=primary_country,
            secondary_locations=secondary,
            title=title,
            default_brazil_board=False,
        ):
            skipped += 1
            continue

        job_url = _build_oracle_url(host, site, item)
        if not job_url:
            skipped += 1
            continue

        chosen_city = primary_loc
        if not _has_explicit_brazil_signal(pipeline.norm(primary_loc), pipeline.norm(primary_country)):
            for sec_name, sec_country in secondary:
                if _has_explicit_brazil_signal(pipeline.norm(sec_name), pipeline.norm(sec_country)):
                    chosen_city = sec_name or "Brasil"
                    break

        workplace = str(item.get("WorkplaceType") or item.get("WorkLocation") or "").strip()
        work_model = _infer_work_model(workplace, chosen_city, title)

        raw_desc = (
            item.get("ExternalDescriptionStr")
            or item.get("ShortDescriptionStr")
            or item.get("Description")
            or item.get("description")
            or ""
        )

        normalized = normalize_connector_job(
            {
                "id": str(item.get("Id") or item.get("RequisitionNumber") or "").strip(),
                "title": title,
                "company": company,
                "url": job_url,
                "work_model": work_model,
                "city": chosen_city or "Brasil",
                "country": "BR",
                "market": "BR",
                "published_date": item.get("PostedDate") or item.get("ExternalPostedStartDate") or "",
                "description": str(raw_desc),
                "categories": [str(item["Category"]).strip()] if item.get("Category") else [],
            },
            source="oracle",
        )
        if normalized is None:
            skipped += 1
            continue
        jobs.append(normalized)

    return jobs, skipped


def fetch_oracle_site(
    entry: dict[str, Any],
    *,
    timeout: int = DEFAULT_TIMEOUT,
    opener: Any = None,
    title_keywords: Sequence[str] | None = None,
    max_bytes: int = DEFAULT_MAX_BYTES,
) -> list[dict[str, Any]]:
    """Coleta vagas de um site Oracle Recruiting Cloud HCM com filtro BR."""
    jobs, _ = _fetch_oracle_site_internal(
        entry,
        timeout=timeout,
        opener=opener,
        title_keywords=title_keywords,
        max_bytes=max_bytes,
    )
    return jobs


def _normalize_ats_filter(ats_filter: Sequence[str] | set[str] | str | None) -> tuple[str, ...]:
    if ats_filter is None:
        return SUPPORTED_ATS
    if isinstance(ats_filter, str):
        raw_items = [part.strip().lower() for part in ats_filter.split(",") if part.strip()]
    else:
        raw_items = [str(part).strip().lower() for part in ats_filter if str(part).strip()]
    if not raw_items:
        return SUPPORTED_ATS
    unknown = [item for item in raw_items if item not in SUPPORTED_ATS]
    if unknown:
        raise ValueError(f"ATS desconhecido em ats_filter: {', '.join(unknown)}")
    ordered: list[str] = []
    for item in raw_items:
        if item not in ordered:
            ordered.append(item)
    return tuple(ordered)


def _entry_label(entry: Any) -> str:
    if isinstance(entry, dict):
        for key in ("company", "tenant", "board", "site", "host"):
            val = entry.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()[:40]
        return "<entry>"
    return str(entry or "<entry>").strip()[:40]


def fetch_watchlist_jobs(
    watchlist: dict[str, Any] | None = None,
    *,
    explicit_path: str | Path | None = None,
    timeout: int = DEFAULT_TIMEOUT,
    opener: Any = None,
    ats_filter: Sequence[str] | set[str] | str | None = None,
    root: Path | None = None,
    fetch_inhire_details: bool = True,
    max_bytes: int | None = None,
    workday_max_retries: int = DEFAULT_WORKDAY_MAX_RETRIES,
    workday_backoff_base: float = DEFAULT_WORKDAY_BACKOFF_BASE,
    workday_spacing: float | None = None,
    sleep_fn: Callable[[float], None] | None = None,
) -> WatchlistResult:
    """Orquestra a coleta multi-ATS isolando falhas por empresa/endpoint."""
    selected_ats = _normalize_ats_filter(ats_filter)
    effective_default_max_bytes = DEFAULT_MAX_BYTES if max_bytes is None else max_bytes
    effective_greenhouse_max_bytes = DEFAULT_GREENHOUSE_MAX_BYTES if max_bytes is None else max_bytes
    resolved_sleep = sleep_fn if sleep_fn is not None else time.sleep
    if workday_spacing is not None:
        effective_workday_spacing = max(0.0, float(workday_spacing))
    elif opener is None or sleep_fn is not None:
        effective_workday_spacing = DEFAULT_WORKDAY_SPACING
    else:
        effective_workday_spacing = 0.0

    if watchlist is None:
        config = load_watchlist(explicit_path=explicit_path, root=root)
    else:
        if not isinstance(watchlist, dict):
            raise WatchlistValidationError("Watchlist deve ser um dicionario")
        config = watchlist

    raw_keywords = config.get("title_filter_keywords")
    if raw_keywords is not None and not isinstance(raw_keywords, list):
        raise WatchlistValidationError("title_filter_keywords deve ser uma lista de strings")
    title_keywords: list[str] | None = (
        [str(kw) for kw in raw_keywords if isinstance(kw, str) and kw.strip()]
        if isinstance(raw_keywords, list)
        else None
    )

    result = WatchlistResult()
    seen_urls: set[str] = set()

    for ats_name in selected_ats:
        ats_stats = {"fetched": 0, "skipped": 0, "errors": 0}
        result.per_ats[ats_name] = ats_stats

        entries = config.get(ats_name) or []
        if not isinstance(entries, list):
            result.errors.append(f"{ats_name}: secao invalida (esperado list)")
            ats_stats["errors"] += 1
            continue

        for entry_idx, entry in enumerate(entries):
            label = _entry_label(entry)
            if ats_name == "workday" and entry_idx > 0 and effective_workday_spacing > 0:
                resolved_sleep(effective_workday_spacing)
            try:
                if ats_name == "inhire":
                    jobs, skipped, detail_errors = _fetch_inhire_tenant_internal(
                        entry,
                        timeout=timeout,
                        opener=opener,
                        fetch_details=fetch_inhire_details,
                        title_keywords=title_keywords,
                        max_bytes=effective_default_max_bytes,
                    )
                    if detail_errors:
                        result.errors.extend(detail_errors)
                        ats_stats["errors"] += len(detail_errors)
                elif ats_name == "greenhouse":
                    jobs, skipped = _fetch_greenhouse_board_internal(
                        entry,
                        timeout=timeout,
                        opener=opener,
                        title_keywords=title_keywords,
                        max_bytes=effective_greenhouse_max_bytes,
                    )
                elif ats_name == "workday":
                    jobs, skipped = _fetch_workday_site_internal(
                        entry,
                        timeout=timeout,
                        opener=opener,
                        title_keywords=title_keywords,
                        max_bytes=effective_default_max_bytes,
                        max_retries=workday_max_retries,
                        backoff_base=workday_backoff_base,
                        sleep_fn=resolved_sleep,
                    )
                elif ats_name == "oracle":
                    jobs, skipped = _fetch_oracle_site_internal(
                        entry,
                        timeout=timeout,
                        opener=opener,
                        title_keywords=title_keywords,
                        max_bytes=effective_default_max_bytes,
                    )
                else:
                    continue

                ats_stats["skipped"] += skipped
                result.skipped_count += skipped

                for job in jobs:
                    url_key = url_dedup_key(job.get("url", ""))
                    if url_key in seen_urls:
                        ats_stats["skipped"] += 1
                        result.skipped_count += 1
                        continue
                    seen_urls.add(url_key)
                    result.jobs.append(job)
                    ats_stats["fetched"] += 1
            except Exception as exc:
                ats_stats["errors"] += 1
                result.errors.append(f"{ats_name}:{label}: {sanitize_error(exc, max_len=180)}")

    result.fetched_count = len(result.jobs)
    return result
