#!/usr/bin/env python3
"""Conector cirurgico local para issues abertas de DevOps-Brasil/Vagas (GitHub REST API)."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Any
from urllib.request import Request

_SRC_DIR = str(Path(__file__).resolve().parents[1])
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

import pipeline

try:
    from .base import (
        ConnectorResult,
        normalize_connector_job,
        safe_fetch_json,
        sanitize_error,
        url_dedup_key,
    )
except ImportError:
    from connectors.base import (
        ConnectorResult,
        normalize_connector_job,
        safe_fetch_json,
        sanitize_error,
        url_dedup_key,
    )

DEVOPS_BRASIL_ISSUES_URL = "https://api.github.com/repos/DevOps-Brasil/Vagas/issues"
CONNECTOR_NAME = "github_devops_brasil"

_BR_UF_CODES = frozenset({
    "ac", "al", "ap", "am", "ba", "ce", "df", "es", "go", "ma", "mt", "ms", "mg",
    "pa", "pb", "pr", "pe", "pi", "rj", "rn", "rs", "ro", "rr", "sc", "sp", "se", "to",
})
_WORK_MODEL_LABELS: dict[str, str] = {
    "remoto": "remote",
    "100% remoto": "remote",
    "remoto-brasil": "remote",
    "remoto brasil": "remote",
    "remote": "remote",
    "home office": "remote",
    "home-office": "remote",
    "teletrabalho": "remote",
    "hibrido": "hybrid",
    "hybrid": "hybrid",
    "semi-presencial": "hybrid",
    "presencial": "onsite",
    "on-site": "onsite",
    "onsite": "onsite",
    "alocado": "onsite",
}
_CONTRACT_LABELS: dict[str, str] = {
    "clt": "CLT",
    "pj": "PJ",
    "cooperado": "Cooperado",
    "freelancer": "Freelancer",
    "freela": "Freelancer",
    "temporario": "Temporário",
    "estagio": "Estágio",
    "trainee": "Trainee",
    "jovem aprendiz": "Jovem Aprendiz",
    "aprendiz": "Aprendiz",
}
_SENIORITY_LABELS: dict[str, str] = {
    "junior": "Júnior",
    "jr": "Júnior",
    "pleno": "Pleno",
    "pl": "Pleno",
    "senior": "Sênior",
    "sr": "Sênior",
    "especialista": "Especialista",
    "staff": "Staff",
    "lead": "Lead",
    "principal": "Principal",
}
_NON_SKILL_META_LABELS = frozenset({
    "vaga", "vagas", "aberto", "aberta", "alocacao", "exterior", "fora do pais",
    "internacional", "salario", "beneficios", "urgente", "afirmativa", "diversidade",
    "pcd", "mulheres", "consultoria", "startup", "fintech", "banco",
})

_LEADING_BRACKET_RE = re.compile(r"^\s*\[([^\]]{1,80})\]\s*")
_CITY_UF_RE = re.compile(r"^([A-Za-zÀ-ÿ][A-Za-zÀ-ÿ\s.'-]{1,50})\s*[/,\-]\s*([A-Za-z]{2})$")
_COMPANY_AT_RE = re.compile(r"^(?P<role>.+?)\s+@\s*(?P<company>.+?)\s*$")
_COMPANY_PREP_RE = re.compile(
    r"^(?P<role>.+?)\s+(?:na|no|at)\s+(?P<company>[A-Za-z0-9À-ÿ][A-Za-z0-9À-ÿ.&\-/ ]{1,60})\s*$",
    re.I,
)
_BODY_COMPANY_RE = re.compile(
    r"(?:^|\n)\s*(?:\*\*|#+\s*)?(?:empresa|company|sobre\s+a\s+empresa)\s*[:\-]\s*\*?\*?\s*([^\n*#]{2,80})",
    re.I,
)
_PREPOSITION_FALSE_COMPANY = frozenset({
    "area", "equipe", "time", "squad", "nuvem", "cloud", "aws", "azure", "gcp",
    "brasil", "brazil", "sistemas", "operacoes", "suporte", "sustentacao",
})


def _extract_label_names(raw_labels: Any) -> list[str]:
    if not isinstance(raw_labels, list):
        return []
    names: list[str] = []
    for item in raw_labels:
        if isinstance(item, dict):
            name = str(item.get("name") or "").strip()
        else:
            name = str(item or "").strip()
        if name:
            names.append(name)
    return names


def _parse_location_token(token: str) -> tuple[str, str]:
    cleaned = token.strip()
    if not cleaned:
        return "", ""
    match = _CITY_UF_RE.fullmatch(cleaned)
    if match:
        city = match.group(1).strip()
        uf = match.group(2).strip().upper()
        if uf.lower() in _BR_UF_CODES:
            return city, uf
    if pipeline.norm(cleaned) in {"brasil", "brazil", "br"}:
        return "Brasil", ""
    return cleaned, ""


_NEGATED_REMOTE_RE = re.compile(r"\b(?:nao|not|no|non)[\s-]+(?:remoto|remote)\b")
_BODY_HYBRID_CTX_RE = re.compile(r"\bhibrid[oa]\s*(?:\(|em\b|\d+x)")
_BODY_ONSITE_CTX_RE = re.compile(r"\bpresencial\s*(?:\(|em\b|\d+x)")


def _match_work_model_token(text_norm: str) -> str:
    """Resolve modalidade dando precedencia estrita a hibrido/presencial antes de remoto."""
    if not text_norm:
        return ""
    if text_norm in _WORK_MODEL_LABELS:
        return _WORK_MODEL_LABELS[text_norm]
    if any(tok in text_norm for tok in ("hibrid", "hybrid", "semi-presencial", "semi presencial")):
        return "hybrid"
    if any(
        tok in text_norm
        for tok in ("presencial", "presential", "on-site", "onsite", "on_site", "in-office", "in office", "in-person", "alocado")
    ):
        return "onsite"
    if _NEGATED_REMOTE_RE.search(text_norm):
        return "onsite"
    if any(tok in text_norm for tok in ("remoto", "remote", "home office", "home-office", "teletrabalho", "anywhere")):
        return "remote"
    return ""


def _merge_work_model(current: str, candidate: str) -> str:
    if not candidate:
        return current
    if not current:
        return candidate
    if current == "remote" and candidate in {"hybrid", "onsite"}:
        return candidate
    if current == "onsite" and candidate == "hybrid":
        return candidate
    return current


def _split_bracket_segments(bracket_raw: str) -> list[str]:
    if "|" in bracket_raw:
        return [seg.strip() for seg in re.split(r"\s*\|\s*", bracket_raw) if seg.strip()]
    if re.search(r"\s+[-–—/]\s+", bracket_raw):
        return [seg.strip() for seg in re.split(r"\s+[-–—/]\s+", bracket_raw) if seg.strip()]
    if "/" in bracket_raw:
        slash_parts = [seg.strip() for seg in re.split(r"\s*/\s*", bracket_raw) if seg.strip()]
        if len(slash_parts) >= 2 and any(_match_work_model_token(pipeline.norm(p)) for p in slash_parts):
            return slash_parts
    return [bracket_raw.strip()] if bracket_raw.strip() else []


def _parse_title_parts(raw_title: str) -> tuple[str, str, str, str, str]:
    """Extrai (clean_title, company, work_model_hint, city_hint, state_hint) do titulo da issue."""
    remaining = str(raw_title or "").strip()
    work_model_hint = ""
    city_hint = ""
    state_hint = ""

    while True:
        match = _LEADING_BRACKET_RE.match(remaining)
        if not match:
            break
        bracket_raw = match.group(1).strip()
        remaining = remaining[match.end():].strip()

        bracket_norm = pipeline.norm(bracket_raw)
        bracket_has_wm = bool(_match_work_model_token(bracket_norm))

        # Checa modalidade ANTES de _CITY_UF_RE para evitar gravar "Remoto - BR" ou "Hibrido" em city
        if not bracket_has_wm and _CITY_UF_RE.fullmatch(bracket_raw):
            city_cand, state_cand = _parse_location_token(bracket_raw)
            if city_cand and not city_hint:
                city_hint, state_hint = city_cand, state_cand
            continue

        loc_parts: list[str] = []
        bracket_wm = ""
        for part_clean in _split_bracket_segments(bracket_raw):
            part_norm = pipeline.norm(part_clean)
            if not part_norm:
                continue
            wm_cand = _match_work_model_token(part_norm)
            if wm_cand:
                bracket_wm = _merge_work_model(bracket_wm, wm_cand)
            elif len(part_clean) == 2 and part_norm in _BR_UF_CODES:
                state_hint = state_hint or part_clean.upper()
            elif part_norm in _CONTRACT_LABELS or part_norm in _SENIORITY_LABELS or part_norm in _NON_SKILL_META_LABELS:
                continue
            else:
                loc_parts.append(part_clean)

        if not bracket_wm and bracket_has_wm:
            bracket_wm = _match_work_model_token(bracket_norm)
        work_model_hint = _merge_work_model(work_model_hint, bracket_wm)

        if loc_parts and not city_hint:
            city_cand, state_cand = _parse_location_token(" / ".join(loc_parts))
            if city_cand:
                city_hint = city_cand
            if state_cand and not state_hint:
                state_hint = state_cand

    company = ""
    clean_title = remaining
    at_match = _COMPANY_AT_RE.match(remaining)
    if at_match:
        clean_title = at_match.group("role").strip(" -–—|")
        company = at_match.group("company").strip(" -–—|")
    else:
        prep_match = _COMPANY_PREP_RE.match(remaining)
        if prep_match:
            cand_company = prep_match.group("company").strip(" -–—|")
            first_word = pipeline.norm(cand_company.split()[0]) if cand_company.split() else ""
            if cand_company and first_word not in _PREPOSITION_FALSE_COMPANY:
                clean_title = prep_match.group("role").strip(" -–—|")
                company = cand_company

    if not clean_title:
        clean_title = str(raw_title or "").strip()

    return clean_title, company, work_model_hint, city_hint, state_hint


def _infer_work_model_from_body(body: str) -> str:
    body_norm = pipeline.norm(body)
    if not body_norm:
        return ""
    if (
        any(
            tok in body_norm
            for tok in (
                "modelo hibrido",
                "regime hibrido",
                "vaga hibrida",
                "atuacao hibrida",
                "formato hibrido",
                "trabalho hibrido",
                "semi-presencial",
                "semi presencial",
                "hybrid work",
                "hybrid role",
                "hybrid model",
            )
        )
        or _BODY_HYBRID_CTX_RE.search(body_norm)
    ):
        return "hybrid"
    if (
        any(
            tok in body_norm
            for tok in (
                "100% presencial",
                "modelo presencial",
                "regime presencial",
                "vaga presencial",
                "atuacao presencial",
                "formato presencial",
                "trabalho presencial",
                "on-site only",
                "onsite only",
            )
        )
        or _BODY_ONSITE_CTX_RE.search(body_norm)
    ):
        return "onsite"
    if any(
        tok in body_norm
        for tok in (
            "100% remoto",
            "100% remota",
            "totalmente remoto",
            "totalmente remota",
            "home office",
            "home-office",
            "trabalho remoto",
        )
    ):
        return "remote"
    return ""


def _infer_company_from_body(body: str) -> str:
    match = _BODY_COMPANY_RE.search(body or "")
    if not match:
        return ""
    candidate = match.group(1).strip(" *:-–—")
    return candidate if 2 <= len(candidate) <= 80 else ""


def parse_devops_brasil_issue(issue: dict[str, Any]) -> dict[str, Any] | None:
    """Converte uma issue aberta de DevOps-Brasil/Vagas para o schema pipeline.canonical()."""
    if not isinstance(issue, dict):
        return None
    if "pull_request" in issue:
        return None
    state_val = str(issue.get("state") or "open").strip().lower()
    if state_val and state_val != "open":
        return None

    raw_title = str(issue.get("title") or "").strip()
    url = str(issue.get("html_url") or issue.get("url") or "").strip()
    body = str(issue.get("body") or "")
    labels = _extract_label_names(issue.get("labels"))

    clean_title, company, wm_title, city, state = _parse_title_parts(raw_title)
    if not company:
        company = _infer_company_from_body(body)

    work_model = ""
    contract_types: list[str] = []
    seniority = ""
    skills: list[str] = []

    for label in labels:
        label_norm = pipeline.norm(label)
        if not label_norm:
            continue
        if label_norm in _WORK_MODEL_LABELS:
            work_model = _merge_work_model(work_model, _WORK_MODEL_LABELS[label_norm])
            continue
        if label_norm in _CONTRACT_LABELS:
            contract_types.append(_CONTRACT_LABELS[label_norm])
            continue
        if label_norm in _SENIORITY_LABELS:
            if not seniority:
                seniority = _SENIORITY_LABELS[label_norm]
            continue
        if label_norm in _NON_SKILL_META_LABELS:
            continue
        if _CITY_UF_RE.fullmatch(label):
            if not city:
                city, state = _parse_location_token(label)
            continue
        if len(label) <= 32:
            skills.append(label)

    if not work_model:
        work_model = wm_title or _infer_work_model_from_body(body)

    if not seniority:
        title_norm = pipeline.norm(clean_title)
        for token, canonical_sen in (
            ("especialista", "Especialista"),
            ("senior", "Sênior"),
            ("pleno", "Pleno"),
            ("junior", "Júnior"),
        ):
            if re.search(rf"\b{token}\b", title_norm):
                seniority = canonical_sen
                break

    if not city and work_model == "remote":
        city = "Brasil"

    mapped: dict[str, Any] = {
        "id": str(issue.get("number") or issue.get("id") or ""),
        "title": clean_title,
        "company": company,
        "url": url,
        "work_model": work_model,
        "city": city,
        "state": state,
        "country": "BR",
        "market": "BR",
        "published_date": issue.get("created_at") or issue.get("updated_at") or "",
        "description": body,
        "skills": skills,
        "contract_types": contract_types,
        "seniority": seniority,
        "job_status": state_val,
    }
    return normalize_connector_job(mapped, source=CONNECTOR_NAME)


def fetch_devops_brasil_jobs(
    *,
    max_issues: int = 50,
    timeout: int = 12,
    max_bytes: int = 5_000_000,
    opener: Any = None,
) -> ConnectorResult:
    """Coleta issues abertas recentes de DevOps-Brasil/Vagas com GITHUB_TOKEN opcional sem vazamento."""
    per_page = max(1, min(int(max_issues), 100))
    url = f"{DEVOPS_BRASIL_ISSUES_URL}?state=open&per_page={per_page}"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "AgenteVagasEdson/3.0",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    token = os.getenv("GITHUB_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"

    req = Request(url, headers=headers, method="GET")
    try:
        payload = safe_fetch_json(
            req,
            timeout=timeout,
            max_bytes=max_bytes,
            opener=opener,
        )
    except Exception as exc:
        err_text = sanitize_error(exc, secrets=(token,) if token else ())
        return ConnectorResult(
            connector=CONNECTOR_NAME,
            jobs=[],
            errors=[err_text],
            fetched_count=0,
            skipped_count=0,
        )

    if not isinstance(payload, list):
        return ConnectorResult(
            connector=CONNECTOR_NAME,
            jobs=[],
            errors=[f"Resposta inesperada do GitHub API: esperado list, recebido {type(payload).__name__}"],
            fetched_count=0,
            skipped_count=0,
        )

    jobs: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    items = payload[:per_page]
    fetched_count = len(items)
    skipped_count = 0

    for issue in items:
        normalized = parse_devops_brasil_issue(issue)
        if normalized is None:
            skipped_count += 1
            continue
        dedup_key = url_dedup_key(normalized["url"])
        if dedup_key in seen_urls:
            skipped_count += 1
            continue
        seen_urls.add(dedup_key)
        jobs.append(normalized)

    return ConnectorResult(
        connector=CONNECTOR_NAME,
        jobs=jobs,
        errors=[],
        fetched_count=fetched_count,
        skipped_count=skipped_count,
    )
