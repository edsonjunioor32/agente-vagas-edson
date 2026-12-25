#!/usr/bin/env python3
"""Conector cirurgico para o portal brasileiro Remotar (API JSON + fallback HTML/JSON-LD)."""

from __future__ import annotations

import html
import json
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode, urljoin, urlsplit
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

REMOTAR_BASE_URL = "https://remotar.com.br"
REMOTAR_API_URL = "https://api.remotar.com.br/jobs"
REMOTAR_WEB_URL = "https://remotar.com.br/search/jobs"
_REMOTAR_ALLOWED_HOSTS = frozenset({"remotar.com.br", "www.remotar.com.br"})

DEFAULT_LIMIT = 50
DEFAULT_TIMEOUT = 12
DEFAULT_MAX_BYTES = 4_000_000
USER_AGENT = "AgenteVagasEdson/3.0"

_JSON_LD_ATTR_RE = re.compile(r"\btype\s*=\s*[\"']application/ld\+json(?:\s*;[^\"']*)?[\"']", re.I)
_NEXT_DATA_ATTR_RE = re.compile(r"\bid\s*=\s*[\"']__NEXT_DATA__[\"']", re.I)
_SAFE_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$")
_ISO_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2}(?:[T\s]\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:?\d{2})?)?)\b")
_BR_DATE_RE = re.compile(r"\b(\d{2})/(\d{2})/(\d{4})\b")
_REL_HA_DIAS_RE = re.compile(r"\bha\s+(?:mais\s+de\s+)?(\d+)\+?\s*dias?\b")
_REL_DIAS_ATRAS_RE = re.compile(r"\b(\d+)\+?\s*dias?\s*atras\b")
_REL_EN_DAYS_AGO_RE = re.compile(r"\b(\d+)\+?\s*days?\s*ago\b")
_REL_HA_SEMANAS_RE = re.compile(r"\bha\s+(\d+)\s*semanas?\b")
_REL_HOURS_RE = re.compile(r"(?:\bha\s+(?:menos\s+de\s+)?\d+\s*horas?\b|\b\d+\s*hours?\s*ago\b)")

_NON_REMOTE_MODEL_RE = re.compile(
    r"\b(?:hybrid|hibrid\w*|presencial|presential|on[\s-]?site|onsite|in[\s-]?person|in[\s-]?office|semi[\s-]?presencial)\b"
)
_NON_REMOTE_DESC_RE = re.compile(
    r"\b(?:modelo\s+hibrid\w*|atuacao\s+hibrid\w*|vaga\s+hibrid\w*|hibrid\w*\s+\d+x|"
    r"100%\s*presencial|vaga\s+presencial|presencial\s+em|atuacao\s+presencial|"
    r"trabalho\s+presencial|regime\s+(?:presencial|hibrid\w*)|formato\s+(?:presencial|hibrid\w*)|"
    r"hybrid\s+(?:role|position|work)|on[\s-]?site\s+only)\b"
)
_BR_OR_GLOBAL_TOKENS = frozenset({
    "br", "bra", "brasil", "brazil", "latam", "america latina",
    "south america", "america do sul", "worldwide", "global", "anywhere",
})
_BR_EXPLICIT_RE = re.compile(
    r"\b(?:brasil|brazil|latam|america\s+latina|south\s+america|america\s+do\s+sul|"
    r"todo\s+o\s+brasil|worldwide|anywhere)\b"
)
_FOREIGN_ONLY_RE = re.compile(
    r"\b(?:"
    r"united states|estados unidos|usa|us only|u\.s\. only|eua|north america|emea|apac|europe|europa|"
    r"united kingdom|great britain|england|london|portugal|lisboa|lisbon|spain|espanha|madrid|barcelona|"
    r"argentina|buenos aires|chile|santiago|colombia|bogota|mexico|canada|toronto|germany|alemanha|berlin|"
    r"france|paris|ireland|dublin|netherlands|amsterdam|india|bengaluru|singapore|australia|sydney"
    r")\b"
)
_FOREIGN_ISO_SUFFIX_RE = re.compile(
    r"(?:[-,/]\s*|\(\s*)(?:us|uk|gb|pt|ca|de|fr|nl|ie|au|nz|mx|cl|ar|uy|co|pe|es|in|pl|sg|jp)(?:\s*\)|\s*$|\s*[-,/])"
)
_REMOTAR_JOB_HREF_RE = re.compile(r"^/(?:job|vaga|vagas|jobs)/", re.I)


@dataclass
class RemotarResult:
    connector: str = "remotar"
    jobs: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    fetched_count: int = 0
    skipped_count: int = 0
    method: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "connector": self.connector,
            "jobs": list(self.jobs),
            "errors": list(self.errors),
            "warnings": list(self.warnings),
            "fetched_count": self.fetched_count,
            "skipped_count": self.skipped_count,
            "method": self.method,
        }


def _sanitize_error_text(raw_text: Any, max_len: int = 180) -> str:
    return sanitize_error(raw_text, max_len=max_len)


def _clean_query(raw: Any) -> str:
    text = str(raw or "")
    cleaned = "".join(ch for ch in text if ord(ch) >= 32 and ord(ch) != 127).strip()
    return cleaned[:100]


def _normalize_queries(queries: Sequence[str] | str | None) -> list[str]:
    if queries is None:
        return [""]
    if isinstance(queries, str):
        cleaned = _clean_query(queries)
        return [cleaned] if cleaned else [""]
    result: list[str] = []
    for item in queries:
        cleaned = _clean_query(item)
        if cleaned and cleaned not in result:
            result.append(cleaned)
    return result or [""]


def _build_remotar_request(url: str, accept: str) -> Request:
    return Request(
        url,
        headers={
            "Accept": accept,
            "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.7",
            "User-Agent": USER_AGENT,
        },
    )


def _request_bytes(
    url: str,
    *,
    accept: str,
    timeout: int = DEFAULT_TIMEOUT,
    max_bytes: int = DEFAULT_MAX_BYTES,
    opener: Any = None,
    strict_max_bytes: bool = True,
) -> tuple[bytes, str]:
    req = _build_remotar_request(url, accept=accept)
    payload, headers, _status = safe_fetch_raw(
        req,
        timeout=timeout,
        max_bytes=max_bytes,
        opener=opener,
        strict_max_bytes=strict_max_bytes,
    )
    if not payload:
        raise ValueError("Resposta vazia")
    return payload, headers.get("content-type", "")


def _iter_script_blocks(html_text: str):
    lower = html_text.lower()
    pos = 0
    length = len(html_text)
    while pos < length:
        start = lower.find("<script", pos)
        if start == -1:
            break
        after_tag = start + 7
        if after_tag < length and (lower[after_tag].isalnum() or lower[after_tag] in {"_", "-"}):
            pos = after_tag
            continue
        gt = lower.find(">", after_tag)
        if gt == -1:
            break
        next_lt = lower.find("<", after_tag, gt)
        if next_lt != -1:
            pos = next_lt
            continue
        attrs_raw = html_text[after_tag:gt]
        end = lower.find("</script", gt + 1)
        if end == -1:
            break
        close_gt = lower.find(">", end + 8)
        yield attrs_raw, html_text[gt + 1:end]
        pos = (close_gt + 1) if close_gt != -1 else (end + 8)


def _collect_jobpostings(value: Any, found: list[dict[str, Any]]) -> None:
    if isinstance(value, list):
        for item in value:
            _collect_jobpostings(item, found)
        return
    if not isinstance(value, dict):
        return
    kind = value.get("@type")
    kinds = kind if isinstance(kind, list) else [kind]
    if any(str(k).lower() == "jobposting" for k in kinds if k):
        found.append(value)
        return
    for key in ("@graph", "itemListElement"):
        if key in value:
            _collect_jobpostings(value[key], found)
    for key, child in value.items():
        if key in {"@graph", "itemListElement"}:
            continue
        if isinstance(child, (dict, list)):
            _collect_jobpostings(child, found)


def _is_valid_remotar_card_href(href: str) -> bool:
    cleaned = str(href or "").strip()
    if not cleaned or cleaned.startswith("//") or any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        return False
    if cleaned.startswith("/"):
        return bool(_REMOTAR_JOB_HREF_RE.match(cleaned))
    try:
        parts = urlsplit(cleaned)
    except ValueError:
        return False
    if parts.scheme.lower() not in {"http", "https"}:
        return False
    host = (parts.hostname or "").lower()
    if host not in _REMOTAR_ALLOWED_HOSTS:
        return False
    return bool(_REMOTAR_JOB_HREF_RE.match(parts.path or ""))


def _extract_date_from_card_text(raw_text: str, now: datetime | None = None) -> str:
    text = str(raw_text or "").strip()
    if not text:
        return ""
    iso_match = _ISO_DATE_RE.search(text)
    if iso_match:
        candidate = iso_match.group(1)
        if pipeline.parse_date(candidate) is not None:
            return candidate
    br_match = _BR_DATE_RE.search(text)
    if br_match:
        day, month, year = int(br_match.group(1)), int(br_match.group(2)), int(br_match.group(3))
        try:
            return datetime(year, month, day, tzinfo=pipeline.BR_TZ).date().isoformat()
        except ValueError:
            pass
    ref = now or datetime.now(pipeline.BR_TZ)
    norm_text = pipeline.norm(text)
    if re.search(r"\b(?:hoje|today)\b", norm_text) or _REL_HOURS_RE.search(norm_text):
        return ref.date().isoformat()
    if re.search(r"\b(?:ontem|yesterday)\b", norm_text):
        return (ref - timedelta(days=1)).date().isoformat()
    for pattern in (_REL_HA_DIAS_RE, _REL_DIAS_ATRAS_RE, _REL_EN_DAYS_AGO_RE):
        match = pattern.search(norm_text)
        if match:
            return (ref - timedelta(days=int(match.group(1)))).date().isoformat()
    week_match = _REL_HA_SEMANAS_RE.search(norm_text)
    if week_match:
        return (ref - timedelta(days=int(week_match.group(1)) * 7)).date().isoformat()
    return ""


class _RemotarCardParser(HTMLParser):
    """Extrai cards de vagas a partir de HTML simples de listagem do Remotar."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.cards: list[dict[str, str]] = []
        self._in_article = False
        self._article_depth = 0
        self._in_link = False
        self._company_stack: list[str] = []
        self._in_time = False
        self._current_href = ""
        self._current_published_date = ""
        self._current_title_parts: list[str] = []
        self._current_company_parts: list[str] = []
        self._current_time_parts: list[str] = []
        self._current_text_parts: list[str] = []

    def _reset_current(self) -> None:
        self._current_href = ""
        self._current_published_date = ""
        self._current_title_parts = []
        self._current_company_parts = []
        self._current_time_parts = []
        self._current_text_parts = []
        self._in_link = False
        self._company_stack = []
        self._in_time = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        attr_map = {k.lower(): str(v or "") for k, v in attrs}

        if tag_l == "article" and not self._in_article:
            self._in_article = True
            self._article_depth = 1
            self._reset_current()
            return
        if not self._in_article:
            return

        if tag_l == "article":
            self._article_depth += 1
            return

        if tag_l == "time":
            self._in_time = True
            dt_attr = attr_map.get("datetime", "").strip()
            if dt_attr and not self._current_published_date:
                parsed = _extract_date_from_card_text(dt_attr) or (
                    dt_attr if pipeline.parse_date(dt_attr) is not None else ""
                )
                if parsed:
                    self._current_published_date = parsed

        cls = attr_map.get("class", "").lower()
        if tag_l == "a" and not self._current_href:
            href = attr_map.get("href", "").strip()
            if href and _is_valid_remotar_card_href(href):
                self._current_href = href
                self._in_link = True
                return

        if self._company_stack:
            if tag_l not in enrichment.VOID_TAGS:
                self._company_stack.append(tag_l)
        elif any(tok in cls for tok in ("company", "empresa", "org")):
            if tag_l not in enrichment.VOID_TAGS:
                self._company_stack.append(tag_l)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if not self._in_article:
            return
        tag_l = tag.lower()
        if tag_l == "time":
            attr_map = {k.lower(): str(v or "") for k, v in attrs}
            dt_attr = attr_map.get("datetime", "").strip()
            if dt_attr and not self._current_published_date:
                parsed = _extract_date_from_card_text(dt_attr) or (
                    dt_attr if pipeline.parse_date(dt_attr) is not None else ""
                )
                if parsed:
                    self._current_published_date = parsed

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        if not self._in_article:
            return
        if tag_l == "a" and self._in_link:
            self._in_link = False
        if tag_l == "time" and self._in_time:
            self._in_time = False
        if self._company_stack:
            for idx in range(len(self._company_stack) - 1, -1, -1):
                if self._company_stack[idx] == tag_l:
                    del self._company_stack[idx:]
                    break
        if tag_l == "article":
            self._article_depth -= 1
            if self._article_depth <= 0:
                title = re.sub(r"\s+", " ", " ".join(self._current_title_parts)).strip()
                company = re.sub(r"\s+", " ", " ".join(self._current_company_parts)).strip()
                snippet = re.sub(r"\s+", " ", " ".join(self._current_text_parts)).strip()
                published_date = self._current_published_date
                if not published_date and self._current_time_parts:
                    published_date = _extract_date_from_card_text(" ".join(self._current_time_parts))
                if not published_date and snippet:
                    published_date = _extract_date_from_card_text(snippet)
                if title and self._current_href:
                    self.cards.append({
                        "title": title,
                        "company": company,
                        "url": self._current_href,
                        "description": snippet,
                        "published_date": published_date,
                    })
                self._in_article = False
                self._reset_current()

    def handle_data(self, data: str) -> None:
        if not self._in_article:
            return
        cleaned = re.sub(r"\s+", " ", data).strip()
        if not cleaned:
            return
        self._current_text_parts.append(cleaned)
        if self._in_time:
            self._current_time_parts.append(cleaned)
        if self._in_link:
            self._current_title_parts.append(cleaned)
        elif self._company_stack:
            self._current_company_parts.append(cleaned)


def _extract_api_items(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if isinstance(data, dict):
        for key in ("data", "jobs", "items", "results", "vacancies"):
            val = data.get(key)
            if isinstance(val, list):
                return [item for item in val if isinstance(item, dict)]
    return []


def _extract_location_from_posting(posting: dict[str, Any]) -> tuple[str, str]:
    loc_parts: list[str] = []
    country_parts: list[str] = []

    req = posting.get("applicantLocationRequirements")
    reqs = req if isinstance(req, list) else ([req] if req is not None else [])
    for entry in reqs:
        if isinstance(entry, dict):
            name = str(entry.get("name") or "").strip()
            if name:
                country_parts.append(name)
        elif isinstance(entry, str) and entry.strip():
            country_parts.append(entry.strip())

    job_loc = posting.get("jobLocation")
    locs = job_loc if isinstance(job_loc, list) else ([job_loc] if job_loc is not None else [])
    for entry in locs:
        if isinstance(entry, dict):
            addr = entry.get("address")
            if isinstance(addr, dict):
                for key in ("addressLocality", "addressRegion"):
                    val = str(addr.get(key) or "").strip()
                    if val:
                        loc_parts.append(val)
                country = str(addr.get("addressCountry") or "").strip()
                if country:
                    country_parts.append(country)
            elif entry.get("name"):
                loc_parts.append(str(entry["name"]).strip())
        elif isinstance(entry, str) and entry.strip():
            loc_parts.append(entry.strip())

    return ", ".join(loc_parts), ", ".join(country_parts)


def parse_remotar_html(html_text: str) -> tuple[list[dict[str, Any]], str]:
    """Extrai registros brutos do HTML do Remotar (JSON-LD -> __NEXT_DATA__ -> cards HTML)."""
    raw_html = str(html_text or "")
    if not raw_html.strip():
        return [], ""

    html_lower = raw_html.lower()

    # 1. JSON-LD JobPosting
    if "application/ld+json" in html_lower and "</script" in html_lower:
        postings: list[dict[str, Any]] = []
        for attrs_raw, script_body in _iter_script_blocks(raw_html):
            if not _JSON_LD_ATTR_RE.search(attrs_raw):
                continue
            body = html.unescape(script_body).strip()
            if not body:
                continue
            try:
                parsed = json.loads(body)
            except json.JSONDecodeError:
                continue
            _collect_jobpostings(parsed, postings)

        if postings:
            normalized_raw: list[dict[str, Any]] = []
            for posting in postings:
                org = posting.get("hiringOrganization")
                company = str(org.get("name") or "").strip() if isinstance(org, dict) else str(org or "").strip()
                loc_str, country_str = _extract_location_from_posting(posting)
                loc_type = str(posting.get("jobLocationType") or "").strip()
                work_model = "remote" if loc_type.upper() == "TELECOMMUTE" else loc_type
                emp_type = posting.get("employmentType")
                contracts = emp_type if isinstance(emp_type, list) else ([emp_type] if emp_type else [])
                raw_identifier = posting.get("identifier")
                if isinstance(raw_identifier, dict):
                    job_id = str(raw_identifier.get("value") or raw_identifier.get("name") or "").strip()
                elif isinstance(raw_identifier, list) and raw_identifier:
                    first_ident = raw_identifier[0]
                    if isinstance(first_ident, dict):
                        job_id = str(first_ident.get("value") or first_ident.get("name") or "").strip()
                    else:
                        job_id = str(first_ident or "").strip()
                else:
                    job_id = str(raw_identifier or "").strip()
                normalized_raw.append({
                    "id": job_id,
                    "title": str(posting.get("title") or "").strip(),
                    "company": company,
                    "url": str(posting.get("url") or posting.get("sameAs") or "").strip(),
                    "description": str(posting.get("description") or ""),
                    "published_date": str(posting.get("datePosted") or "").strip(),
                    "expires_at": str(posting.get("validThrough") or "").strip(),
                    "work_model": work_model,
                    "location": loc_str,
                    "country": country_str,
                    "contract_types": [str(c).strip() for c in contracts if str(c).strip()],
                })
            return normalized_raw, "html-jsonld"

    # 2. Next.js __NEXT_DATA__
    if "__next_data__" in html_lower and "</script" in html_lower:
        for attrs_raw, script_body in _iter_script_blocks(raw_html):
            if not _NEXT_DATA_ATTR_RE.search(attrs_raw):
                continue
            try:
                next_data = json.loads(html.unescape(script_body).strip())
                page_props = (next_data.get("props") or {}).get("pageProps") or {}
                if isinstance(page_props, dict):
                    for key in ("jobs", "initialJobs", "data", "vacancies"):
                        items = page_props.get(key)
                        if isinstance(items, list) and items:
                            return [item for item in items if isinstance(item, dict)], "html-nextdata"
            except (json.JSONDecodeError, AttributeError):
                pass
            break

    # 3. Cards HTML fallback
    parser = _RemotarCardParser()
    try:
        parser.feed(raw_html)
        parser.close()
    except Exception:
        return [], ""

    if parser.cards:
        return parser.cards, "html-cards"
    return [], ""


def _is_closed_item(item: dict[str, Any]) -> bool:
    status_val = str(item.get("status") or "").strip().lower()
    if status_val in enrichment.CLOSED_JOB_STATUSES:
        return True
    for flag in ("isActive", "active", "isPublished", "published"):
        if item.get(flag) is False:
            return True
    return False


def _is_strictly_remote_brazil(
    *,
    work_model: str,
    location: str,
    country: str,
    title: str,
    description: str,
    remote_flag: Any = None,
) -> bool:
    if remote_flag is False:
        return False

    model_norm = pipeline.norm(work_model)
    loc_norm = pipeline.norm(location)
    country_norm = pipeline.norm(country)
    title_norm = pipeline.norm(title)
    desc_norm = pipeline.norm(description)

    if model_norm and _NON_REMOTE_MODEL_RE.search(model_norm):
        return False
    if loc_norm and _NON_REMOTE_MODEL_RE.search(loc_norm):
        return False
    if title_norm and _NON_REMOTE_MODEL_RE.search(title_norm):
        return False
    if desc_norm and _NON_REMOTE_DESC_RE.search(desc_norm):
        return False

    # Rejeitar restricoes estrangeiras quando nao ha elegibilidade BR/LATAM/Global
    combined_geo = " ".join(part for part in (country_norm, loc_norm) if part).strip()
    if country_norm:
        country_tokens = set(re.findall(r"[a-z]+", country_norm))
        has_br_country = bool(
            country_norm in _BR_OR_GLOBAL_TOKENS
            or country_tokens.intersection({"br", "bra", "brasil", "brazil", "latam", "worldwide", "global"})
            or _BR_EXPLICIT_RE.search(country_norm)
        )
        if not has_br_country:
            return False

    if combined_geo:
        if not _BR_EXPLICIT_RE.search(combined_geo):
            if _FOREIGN_ONLY_RE.search(combined_geo) or _FOREIGN_ISO_SUFFIX_RE.search(combined_geo):
                return False

    return True


def _matches_query(job: dict[str, Any], query: str) -> bool:
    q_norm = pipeline.norm(query)
    if not q_norm:
        return True
    haystack = pipeline.norm(
        " ".join([
            str(job.get("title") or ""),
            str(job.get("description") or ""),
            pipeline.flatten(job.get("skills") or []),
            pipeline.flatten(job.get("categories") or []),
        ])
    )
    if len(q_norm) <= 3:
        return bool(re.search(rf"\b{re.escape(q_norm)}\b", haystack))
    return q_norm in haystack


def _build_remotar_url(item: dict[str, Any]) -> str:
    saw_non_mailto_invalid = False
    for key in ("externalLink", "applyUrl", "apply_url", "url", "link"):
        raw = str(item.get(key) or "").strip()
        if not raw:
            continue
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
            saw_non_mailto_invalid = True
            continue
        if raw.startswith("//"):
            saw_non_mailto_invalid = True
            continue
        if raw.startswith("/"):
            candidate = urljoin(REMOTAR_BASE_URL, raw)
            if pipeline.is_safe_http_url(candidate):
                return candidate
            saw_non_mailto_invalid = True
            continue
        if pipeline.is_safe_http_url(raw):
            return raw
        if not raw.lower().startswith("mailto:"):
            saw_non_mailto_invalid = True

    if saw_non_mailto_invalid:
        return ""

    raw_id = str(item.get("id") or "").strip()
    raw_slug = str(item.get("slug") or "").strip()
    if raw_id and _SAFE_SLUG_RE.fullmatch(raw_id) and ".." not in raw_id:
        if raw_slug and _SAFE_SLUG_RE.fullmatch(raw_slug) and ".." not in raw_slug:
            candidate = f"{REMOTAR_BASE_URL}/job/{quote(raw_id, safe='')}/{quote(raw_slug, safe='')}"
        else:
            candidate = f"{REMOTAR_BASE_URL}/job/{quote(raw_id, safe='')}"
        return candidate if pipeline.is_safe_http_url(candidate) else ""
    return ""


def _extract_list_names(raw: Any) -> list[str]:
    if isinstance(raw, str):
        return [raw.strip()] if raw.strip() else []
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for elem in raw:
        if isinstance(elem, dict):
            name = str(elem.get("name") or elem.get("label") or elem.get("title") or "").strip()
            if name:
                out.append(name)
        elif isinstance(elem, str) and elem.strip():
            out.append(elem.strip())
    return out


_EXPLICIT_REMOTE_RE = re.compile(
    r"\b(?:100%\s*remoto|trabalho\s+remoto|vaga\s+remota|remot[oa]|remote|home\s*-?\s*office|telecommute|anywhere)\b"
)
_GENERIC_BR_LOCATION_TOKENS = frozenset({"brasil", "brazil", "todo o brasil", "latam", "america latina", "global", "worldwide"})


def _has_explicit_remote_signal(
    *,
    work_model: str,
    location: str,
    title: str,
    description: str,
    remote_flag: Any = None,
) -> bool:
    if remote_flag is True:
        return True
    model_norm = pipeline.norm(work_model)
    if model_norm and _EXPLICIT_REMOTE_RE.search(model_norm):
        return True
    for raw_text in (location, title):
        text_norm = pipeline.norm(raw_text)
        if not text_norm:
            continue
        cleaned_norm = pipeline._REMOTE_BENEFIT_PHRASE_RE.sub(" ", text_norm)
        cleaned_norm = pipeline._NEGATED_REMOTE_CLAIM_RE.sub(" ", cleaned_norm)
        if _EXPLICIT_REMOTE_RE.search(cleaned_norm):
            return True
    return pipeline._has_unequivocal_remote_text("", description)


def _normalize_remotar_item(item: dict[str, Any], query: str) -> dict[str, Any] | None:
    if not isinstance(item, dict) or _is_closed_item(item):
        return None

    title = str(item.get("title") or item.get("name") or "").strip()
    if not title:
        return None

    raw_company = item.get("company")
    if isinstance(raw_company, dict):
        company = str(raw_company.get("name") or "").strip()
    else:
        company = str(raw_company or item.get("company_name") or "").strip()

    job_url = _build_remotar_url(item)
    if not job_url or not pipeline.is_safe_http_url(job_url):
        return None

    raw_desc = str(item.get("description") or item.get("summary") or "")
    description = enrichment.clean_html_text(html.unescape(raw_desc))[:30000] if raw_desc else ""

    raw_type = str(item.get("type") or "").strip()
    if raw_type and _NON_REMOTE_MODEL_RE.search(pipeline.norm(raw_type)):
        return None
    work_model = str(
        item.get("workModel")
        or item.get("work_model")
        or item.get("modality")
        or item.get("workplaceType")
        or raw_type
        or ""
    ).strip()
    location = str(item.get("location") or item.get("city") or "").strip()
    country = str(item.get("country") or "").strip()
    remote_flag = item.get("isRemote") if "isRemote" in item else item.get("remote")

    if not _is_strictly_remote_brazil(
        work_model=work_model,
        location=location,
        country=country,
        title=title,
        description=description,
        remote_flag=remote_flag,
    ):
        return None

    loc_norm = pipeline.norm(location)
    if _has_explicit_remote_signal(
        work_model=work_model,
        location=location,
        title=title,
        description=description,
        remote_flag=remote_flag,
    ):
        resolved_work_model = "remote"
    elif not work_model and (not loc_norm or loc_norm in _GENERIC_BR_LOCATION_TOKENS):
        resolved_work_model = ""
    else:
        resolved_work_model = work_model

    skills = _extract_list_names(item.get("tags") or item.get("skills"))
    categories = _extract_list_names(item.get("categories") or item.get("category"))
    contracts = _extract_list_names(item.get("contract_types") or item.get("contractTypes") or item.get("contractType"))

    canonical_job = normalize_connector_job(
        {
            "id": str(item.get("id") or "").strip(),
            "title": title,
            "company": company,
            "url": job_url,
            "work_model": resolved_work_model,
            "city": location or "Brasil",
            "state": str(item.get("state") or "").strip(),
            "country": "BR",
            "market": "BR",
            "published_date": (
                item.get("published_date")
                or item.get("publishedAt")
                or item.get("createdAt")
                or item.get("updatedAt")
                or ""
            ),
            "description": description,
            "skills": skills,
            "categories": categories,
            "contract_types": contracts,
            "seniority": str(item.get("seniority") or item.get("experienceLevel") or "").strip(),
            "expires_at": str(item.get("expires_at") or item.get("expiresAt") or "").strip(),
            "job_status": str(item.get("status") or "").strip(),
        },
        source="remotar",
    )
    if canonical_job is None:
        return None

    if query and not _matches_query(canonical_job, query):
        return None
    return canonical_job


def _fetch_query_items(
    query: str,
    *,
    timeout: int,
    max_bytes: int,
    opener: Any,
) -> tuple[list[dict[str, Any]], str, list[str], list[str]]:
    qs = f"?{urlencode({'search': query})}" if query else ""
    api_url = f"{REMOTAR_API_URL}{qs}"
    api_error = ""

    # 1. Tentativa primaria: API JSON publica
    try:
        api_req = _build_remotar_request(api_url, accept="application/json")
        data = safe_fetch_json(
            api_req,
            timeout=timeout,
            max_bytes=max_bytes,
            opener=opener,
        )
        if not isinstance(data, (dict, list)):
            raise ValueError("Payload JSON inesperado da API Remotar")
        items = _extract_api_items(data)
        return items, "api", [], []
    except Exception as exc:
        api_error = f"remotar:api: {sanitize_error(exc, max_len=180)}"

    # 2. Fallback: pagina HTML/JSON-LD do Remotar
    web_url = f"{REMOTAR_WEB_URL}{qs}"
    try:
        payload, _ = _request_bytes(
            web_url,
            accept="text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
            timeout=timeout,
            max_bytes=max_bytes,
            opener=opener,
            strict_max_bytes=False,
        )
        body = payload.decode("utf-8", errors="replace")
        items, method = parse_remotar_html(body)
        if items:
            # Fallback bem-sucedido: erro da API vai para warnings, mantendo errors vazio (ok=True)
            warnings = [api_error] if api_error else []
            return items, method, [], warnings
        errors = [api_error] if api_error else []
        errors.append("remotar:html: nenhuma vaga extraida da pagina HTML")
        return [], "", errors, []
    except Exception as exc:
        errors = [api_error] if api_error else []
        errors.append(f"remotar:html: {sanitize_error(exc, max_len=180)}")
        return [], "", errors, []


def fetch_remotar_jobs(
    queries: Sequence[str] | str | None = None,
    *,
    limit: int = DEFAULT_LIMIT,
    timeout: int = DEFAULT_TIMEOUT,
    opener: Any = None,
    max_bytes: int = DEFAULT_MAX_BYTES,
) -> RemotarResult:
    """Coleta vagas 100% remotas elegiveis ao Brasil no portal Remotar com fallback seguro."""
    result = RemotarResult()
    try:
        max_items = int(limit)
    except (TypeError, ValueError):
        max_items = DEFAULT_LIMIT
    if max_items <= 0:
        return result

    normalized_queries = _normalize_queries(queries)
    seen_urls: set[str] = set()

    for query in normalized_queries:
        if len(result.jobs) >= max_items:
            break
        raw_items, method, query_errors, query_warnings = _fetch_query_items(
            query,
            timeout=timeout,
            max_bytes=max_bytes,
            opener=opener,
        )
        if method and not result.method:
            result.method = method
        if query_errors:
            result.errors.extend(query_errors)
        if query_warnings:
            result.warnings.extend(query_warnings)

        for item in raw_items:
            if len(result.jobs) >= max_items:
                break
            job = _normalize_remotar_item(item, query)
            if job is None:
                result.skipped_count += 1
                continue
            url_key = url_dedup_key(job["url"])
            if url_key in seen_urls:
                result.skipped_count += 1
                continue
            seen_urls.add(url_key)
            result.jobs.append(job)

    result.fetched_count = len(result.jobs)
    return result
