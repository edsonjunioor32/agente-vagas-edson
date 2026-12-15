#!/usr/bin/env python3
"""Orquestrador ponta a ponta do Radar v3 (Estagios 1, 2 e 3 + contratos CI/Pages)."""

from __future__ import annotations

import argparse
import csv
import inspect
import json
import os
import secrets
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import connectors as connectors_pkg
import dedup_store
import description_cache
import enrichment
import hard_gate
import pipeline
import profile_loader
import scoring_v3
import semantic_evaluator

ROOT = Path(__file__).resolve().parents[1]
_FORBIDDEN_OUTPUT_DIRS: tuple[Path, ...] = (
    ROOT / "docs",
    ROOT / ".git",
)
_CSV_FORMULA_PREFIXES: tuple[str, ...] = ("=", "+", "-", "@", "\t", "\r")

SCHEMA_VERSION = "3.0"
DEFAULT_MAX_AGE_DAYS = 7
DEFAULT_MIN_SCORE = 70
DEFAULT_MAX_JOBS = 100
DEFAULT_ENRICH_LIMIT = 40
DEFAULT_ENRICH_SECOND_LIMIT = 60
DEFAULT_ENRICH_WORKERS = 6
DEFAULT_ENRICH_TIMEOUT = 10
DEFAULT_MAX_HTML_BYTES = 2500000
DEFAULT_SEMANTIC_LIMIT = 20
DEFAULT_SEMANTIC_WORKERS = 4

SECTION_LABELS: dict[str, str] = {
    "remoto_br": "100% Remoto Brasil",
    "grande_joao_pessoa": "Grande João Pessoa/PB",
}

CSV_COLUMNS: list[str] = [
    "section",
    "track_winner",
    "score",
    "coverage",
    "observed_fit",
    "score_method",
    "cv_facts_verified",
    "liveness_status",
    "is_repost",
    "published_at_br",
    "title",
    "company",
    "work_model",
    "city",
    "source",
    "enrichment_status",
    "enrichment_method",
    "enrichment_attempts",
    "description_length",
    "url",
    "matched_evidence",
    "gaps",
    "reasons",
]


def _resolve_int(
    override: int | None,
    env_name: str,
    default: int,
    minimum: int = 0,
    maximum: int | None = None,
) -> int:
    if override is not None:
        value = int(override)
        if value < minimum or (maximum is not None and value > maximum):
            raise ValueError(f"{env_name} fora do intervalo permitido ({minimum}..{maximum}): {value}")
        return value
    return pipeline.env_int(env_name, default, minimum, maximum)


def _resolve_enable_semantic(override: bool | None, gemini_client: Any = None) -> bool:
    if override is not None:
        return bool(override)
    raw = os.getenv("ENABLE_SEMANTIC", "").strip().lower()
    if raw in {"0", "false", "no", "off"}:
        return False
    if raw in {"1", "true", "yes", "on"}:
        return True
    if gemini_client is not None:
        return True
    return bool(os.getenv("GEMINI_API_KEY", "").strip())


def _resolve_local_connectors_flag(
    cli_flag: bool | None,
    cli_connectors: list[str] | str | None,
) -> bool:
    if cli_flag:
        return True
    if cli_connectors is not None:
        return True
    raw = os.getenv("ENABLE_LOCAL_CONNECTORS", "false").strip().lower()
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off", ""}:
        return False
    return False


def _resolve_db_path(override: str | Path | None) -> str:
    if override is not None:
        return str(override).strip()
    return os.getenv("RADAR_DB_PATH", "").strip()


def _supports_kwarg(fn: Any, kwarg_name: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    if kwarg_name in sig.parameters:
        return True
    return any(
        param.kind == inspect.Parameter.VAR_KEYWORD
        for param in sig.parameters.values()
    )


def _is_within_protected_dir(candidate: Path, protected: Path) -> bool:
    cand_norm = Path(os.path.normcase(str(candidate.resolve(strict=False))))
    prot_norm = Path(os.path.normcase(str(protected.resolve(strict=False))))
    return cand_norm == prot_norm or cand_norm.is_relative_to(prot_norm)


def _resolve_output_dir(override: str | Path | None) -> Path:
    if override is not None and str(override).strip():
        candidate = Path(str(override).strip())
    else:
        env_out = os.getenv("OUTPUT_DIR", "").strip()
        candidate = Path(env_out) if env_out else pipeline.OUT

    for protected in _FORBIDDEN_OUTPUT_DIRS:
        if _is_within_protected_dir(candidate, protected):
            raise ValueError(
                f"OUTPUT_DIR proibido dentro de diretório protegido ({protected.name}/): {candidate}"
            )
    return candidate


def _atomic_write_text(path: Path, content: str) -> None:
    """Grava arquivo texto UTF-8/LF de forma atomica no mesmo diretorio com limpeza de .tmp em falha."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.parent / f".{path.name}.{secrets.token_hex(6)}.tmp"
    try:
        tmp_path.write_text(content, encoding="utf-8", newline="\n")
        os.replace(str(tmp_path), str(path))
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _csv_safe(val: Any) -> Any:
    """Neutraliza CSV Formula Injection prefixando células iniciadas com caracteres de fórmula."""
    if isinstance(val, str) and val.startswith(_CSV_FORMULA_PREFIXES):
        return "'" + val
    return val


def _ensure_br_now(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(pipeline.BR_TZ)
    if now.tzinfo is None:
        return now.replace(tzinfo=pipeline.BR_TZ)
    return now.astimezone(pipeline.BR_TZ)


def _sort_key_job(job: dict[str, Any]) -> tuple[int, int, str]:
    return (
        int(job.get("score") or 0),
        int(job.get("coverage") or 0),
        str(job.get("published_at_br") or job.get("published_at") or ""),
    )


def _is_hydrated_from_local_db(job: dict[str, Any]) -> bool:
    return (
        job.get("enrichment_status") == "enriched"
        and len(str(job.get("description") or "")) >= 180
        and str(job.get("enrichment_method") or "").startswith("local-db")
    )


def _accumulate_liveness_stats(
    total: dict[str, int],
    delta: dict[str, Any] | None,
) -> None:
    if not isinstance(delta, dict):
        return
    for key in ("checked", "alive", "dead_404", "dead_soft_404", "unchanged_cached"):
        total[key] = int(total.get(key) or 0) + int(delta.get(key) or 0)


def _select_replenish_cached_finalists(
    gate_passed: list[dict[str, Any]],
    checked_ids: set[int],
    *,
    semantic_window: int,
    finalist_liveness_limit: int,
    replenish_limit: int,
) -> list[dict[str, Any]]:
    if replenish_limit <= 0 or not gate_passed:
        return []
    local_pb_quota = max(2, min(10, finalist_liveness_limit // 4))
    urgent: list[dict[str, Any]] = []
    seen_urgent: set[int] = set()

    def _add_if_unchecked_cached(job: dict[str, Any]) -> None:
        jid = id(job)
        if jid in seen_urgent or jid in checked_ids:
            return
        if job.get("liveness_status") == "cached" and job.get("url"):
            seen_urgent.add(jid)
            urgent.append(job)

    for job in gate_passed[:semantic_window]:
        _add_if_unchecked_cached(job)

    local_jobs = [job for job in gate_passed if job.get("section") == "grande_joao_pessoa"]
    for job in local_jobs[:local_pb_quota]:
        _add_if_unchecked_cached(job)

    if not urgent:
        return []
    return _select_enrichment_batch(urgent, replenish_limit)


def _select_enrichment_batch(candidates: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    """Seleciona lote de enriquecimento garantindo cota minima para Grande Joao Pessoa/PB."""
    if limit <= 0 or not candidates:
        return []

    remoto = sorted(
        [job for job in candidates if job.get("section") == "remoto_br"],
        key=_sort_key_job,
        reverse=True,
    )
    local = sorted(
        [job for job in candidates if job.get("section") == "grande_joao_pessoa"],
        key=_sort_key_job,
        reverse=True,
    )

    if not local:
        return remoto[:limit]
    if not remoto:
        return local[:limit]
    if limit == 1:
        return remoto[:1]

    local_quota = min(len(local), max(2, min(10, limit // 4)))
    local_quota = min(local_quota, max(1, limit // 2))
    remote_quota = limit - local_quota

    selected = remoto[:remote_quota] + local[:local_quota]
    remaining = limit - len(selected)
    if remaining > 0:
        leftover = remoto[remote_quota:] + local[local_quota:]
        leftover.sort(key=_sort_key_job, reverse=True)
        selected.extend(leftover[:remaining])
    return selected


def _normalize_output_job(job: dict[str, Any]) -> dict[str, Any]:
    out = dict(job)
    pub_iso = str(out.get("published_at_br") or out.get("published_at") or "")
    out["published_at"] = pub_iso
    out["published_at_br"] = pub_iso
    out["enrichment_attempts"] = int(out.get("enrichment_attempts") or 0)
    out["enrichment_status"] = str(out.get("enrichment_status") or "not_attempted")
    out["enrichment_method"] = str(out.get("enrichment_method") or "")
    out["enrichment_error"] = str(out.get("enrichment_error") or "")
    out["description_length"] = len(str(out.get("description") or ""))
    out["liveness_status"] = str(out.get("liveness_status") or "unknown")
    out["is_repost"] = bool(out.get("is_repost", False))
    out["matched_evidence"] = list(out.get("matched_evidence") or out.get("evidence_spans") or [])
    out["evidence_spans"] = list(out.get("evidence_spans") or out["matched_evidence"])
    out["gaps"] = list(out.get("gaps") or [])
    out["reasons"] = list(out.get("reasons") or [])
    out["cv_facts_verified"] = bool(out.get("cv_facts_verified", True))
    if not isinstance(out.get("hard_gate"), dict):
        out["hard_gate"] = {"passed": True, "violations": []}
    return out


def _format_job_markdown_block(idx: int, job: dict[str, Any]) -> list[str]:
    status = job.get("enrichment_status", "not_attempted")
    method = job.get("enrichment_method")
    if method:
        status += f" ({method})"
    track_winner = job.get("track_winner") or "C"
    track_scores = job.get("track_scores") or {}
    tracks_fmt = " / ".join(
        f"{code}: {track_scores.get(code, 0)}%" for code in ("A", "B", "C") if code in track_scores
    )
    track_line = f"Trilha {track_winner}" + (f" ({tracks_fmt})" if tracks_fmt else "")
    evidence = job.get("evidence_spans") or job.get("matched_evidence") or []
    gaps = job.get("gaps") or []
    reasons = job.get("reasons") or []

    block = [
        f"### {idx}. {job['title']} — {job['company']} ({job['score']}%)",
        f"- Trilha recomendada: **{track_line}** · Método: `{job.get('score_method', '')}`",
        f"- Cobertura: {job.get('coverage', 0)}% · Fit observado: {job.get('observed_fit', 0)}% · Fatos CV verificados: {'sim' if job.get('cv_facts_verified', True) else 'revisar'}",
        f"- Enriquecimento: {status}",
        f"- Modelo/local: {job.get('work_model') or 'não informado'} · {job.get('city') or 'não informado'}",
        f"- Fonte: {job.get('source') or 'não informada'} · Publicação: {job.get('published_at_br') or 'não informada'}",
    ]
    if evidence:
        block.append(f"- Evidências: {'; '.join(str(x) for x in evidence[:8])}")
    if gaps:
        block.append(f"- Lacunas (não evidenciado): {'; '.join(str(x) for x in gaps[:6])}")
    if reasons:
        block.append(f"- Motivos: {'; '.join(str(x) for x in reasons)}")
    # URL completa por extenso (nunca mascarada sem a URL visivel)
    block.append(f"- Link: {job['url']}")
    block.append("")
    return block


def write_outputs(
    jobs: list[dict[str, Any]],
    now: datetime,
    enrichment_stats: dict[str, Any],
    hard_gate_stats: dict[str, Any] | None = None,
    *,
    output_dir: str | Path | None = None,
    window_days: int = DEFAULT_MAX_AGE_DAYS,
    min_score: int = DEFAULT_MIN_SCORE,
    max_jobs: int = DEFAULT_MAX_JOBS,
    connectors_stats: dict[str, Any] | None = None,
    description_cache_stats: dict[str, Any] | None = None,
    elapsed_seconds: float | None = None,
) -> dict[str, Any]:
    out_dir = _resolve_output_dir(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    filtered = [
        _normalize_output_job(job)
        for job in jobs
        if int(job.get("score") or 0) >= min_score
        and not semantic_evaluator.is_unverified_api_fallback(job)
    ]
    filtered.sort(key=_sort_key_job, reverse=True)
    filtered = filtered[:max_jobs]

    remoto_jobs = [job for job in filtered if job.get("section") == "remoto_br"]
    local_jobs = [job for job in filtered if job.get("section") == "grande_joao_pessoa"]

    sections_counts = {
        "remoto_br": len(remoto_jobs),
        "grande_joao_pessoa": len(local_jobs),
    }
    resolved_hard_gate = hard_gate_stats or {
        "evaluated": len(filtered),
        "passed": len(filtered),
        "blocked": 0,
        "by_rule": {},
    }

    rounded_elapsed: float | None = (
        round(max(0.0, float(elapsed_seconds)), 2) if elapsed_seconds is not None else None
    )
    payload: dict[str, Any] = {
        "generated_at": now.isoformat(),
        "schema_version": SCHEMA_VERSION,
        "window_days": int(window_days),
        "min_score": int(min_score),
        "count": len(filtered),
        "sections": sections_counts,
        "enrichment": enrichment_stats,
        "hard_gate": resolved_hard_gate,
        "jobs": filtered,
    }
    if rounded_elapsed is not None:
        payload["elapsed_seconds"] = rounded_elapsed
    if connectors_stats is not None:
        payload["connectors"] = connectors_stats
    if description_cache_stats is not None:
        payload["description_cache"] = description_cache_stats

    _atomic_write_text(
        out_dir / "vagas_ranqueadas.json",
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
    )

    with (out_dir / "vagas_ranqueadas.csv").open("w", encoding="utf-8-sig", newline="") as fp:
        writer = csv.DictWriter(fp, fieldnames=CSV_COLUMNS, extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        for job in filtered:
            row = dict(job)
            row["matched_evidence"] = " | ".join(str(x) for x in (job.get("matched_evidence") or []))
            row["gaps"] = " | ".join(str(x) for x in (job.get("gaps") or []))
            row["reasons"] = " | ".join(str(x) for x in (job.get("reasons") or []))
            safe_row = {col: _csv_safe(row.get(col, "")) for col in CSV_COLUMNS}
            writer.writerow(safe_row)

    methods = ", ".join(
        f"{k}: {v}" for k, v in sorted((enrichment_stats.get("methods") or {}).items())
    ) or "nenhum"
    by_rule = ", ".join(
        f"{k}: {v}" for k, v in sorted((resolved_hard_gate.get("by_rule") or {}).items())
    ) or "nenhum bloqueio"

    lines: list[str] = [
        f"# Radar v3 — Vagas Priorizadas ({now.strftime('%d/%m/%Y %H:%M')} UTC-3)",
        "",
        f"- Janela temporal: **{window_days} dias** · Piso conservador: **{min_score}%**",
        f"- Total aprovado: **{len(filtered)}** (`100% Remoto Brasil`: **{len(remoto_jobs)}** · `Grande João Pessoa/PB`: **{len(local_jobs)}**)",
        (
            f"- Enriquecimento: **{enrichment_stats.get('enriched', 0)}/{enrichment_stats.get('attempted', 0)}** "
            f"(HTTP 404/410: **{enrichment_stats.get('dead_404', 0)}** · Soft-404: **{enrichment_stats.get('dead_soft_404', 0)}** · Métodos: {methods})"
        ),
        (
            f"- Hard-Constraint Gate: **{resolved_hard_gate.get('blocked', 0)}** bloqueadas de "
            f"**{resolved_hard_gate.get('evaluated', 0)}** avaliadas ({by_rule})"
        ),
    ]
    if description_cache_stats is not None:
        lines.append(
            f"- Cache local de descrições: hidratadas **{description_cache_stats.get('hydrated', 0)}/"
            f"{description_cache_stats.get('scanned_targets', 0)}** · "
            f"resgatadas FTS **{description_cache_stats.get('rescued_total', 0)}** "
            f"(remoto: {description_cache_stats.get('rescued_remoto_br', 0)}, "
            f"JP: {description_cache_stats.get('rescued_grande_joao_pessoa', 0)}) · "
            f"liveness finalistas **{description_cache_stats.get('finalists_alive', 0)}/"
            f"{description_cache_stats.get('finalists_checked', 0)}** vivas "
            f"(404: {description_cache_stats.get('finalists_dead_404', 0)}, "
            f"soft-404: {description_cache_stats.get('finalists_dead_soft_404', 0)})"
        )
    if rounded_elapsed is not None:
        lines.append(f"- Tempo de execução: **{rounded_elapsed:.2f}s**")
    lines.extend([
        "",
        "## Seção 1 — 100% Remoto Brasil",
        "",
    ])

    if remoto_jobs:
        for idx, job in enumerate(remoto_jobs[:30], 1):
            lines.extend(_format_job_markdown_block(idx, job))
    else:
        lines.extend(["Nenhuma vaga 100% Remoto Brasil atingiu o piso conservador nesta janela.", ""])

    lines.extend([
        "## Seção 2 — Grande João Pessoa/PB",
        "",
    ])
    if local_jobs:
        for idx, job in enumerate(local_jobs[:20], 1):
            lines.extend(_format_job_markdown_block(idx, job))
    else:
        lines.extend(["Nenhuma vaga elegível na Grande João Pessoa/PB atingiu o piso conservador nesta janela.", ""])

    (out_dir / "resumo.md").write_text("\n".join(lines), encoding="utf-8", newline="\n")
    cache_suffix = (
        f"; description_cache hydrated={description_cache_stats.get('hydrated', 0)}, "
        f"rescued={description_cache_stats.get('rescued_total', 0)}, "
        f"liveness_checked={description_cache_stats.get('finalists_checked', 0)}"
        if description_cache_stats is not None
        else ""
    )
    elapsed_suffix = f"; elapsed_seconds={rounded_elapsed:.2f}s" if rounded_elapsed is not None else ""
    print(
        f"Pipeline Radar v3 concluído: {len(filtered)} vagas "
        f"(remoto_br={len(remoto_jobs)}, grande_joao_pessoa={len(local_jobs)}); "
        f"enriquecimento {enrichment_stats.get('enriched', 0)}/{enrichment_stats.get('attempted', 0)}; "
        f"hard_gate bloqueou {resolved_hard_gate.get('blocked', 0)}/{resolved_hard_gate.get('evaluated', 0)}"
        f"{cache_suffix}"
        f"{elapsed_suffix}."
    )
    return payload


def _ingest_and_prescore_candidates(
    raw_jobs: list[dict[str, Any]],
    resolved_profile: dict[str, Any],
    resolved_now: datetime,
    resolved_max_age_days: int,
    *,
    collect_unclassified: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    local_cities = profile_loader.get_local_cities(resolved_profile)
    candidates: list[dict[str, Any]] = []

    for source_job in raw_jobs:
        if not isinstance(source_job, dict):
            continue
        job = pipeline.canonical(source_job)
        if not job["title"] or not pipeline.is_safe_http_url(job["url"]):
            continue

        section = pipeline.classify_section(job, local_cities=local_cities)
        if section is None and collect_unclassified is None:
            continue

        published = pipeline.parse_date(job["published_date"])
        if published and published > resolved_now + timedelta(minutes=5):
            published = resolved_now
        if not pipeline.is_within_window(
            published,
            resolved_now,
            max_age_days=resolved_max_age_days,
            allow_missing=False,
        ):
            continue

        pub_iso = published.isoformat() if published else ""
        job["published_at"] = pub_iso
        job["published_at_br"] = pub_iso
        job.setdefault("enrichment_attempts", 0)
        job.setdefault("enrichment_status", "not_attempted")
        job.setdefault("enrichment_method", "")
        job.setdefault("enrichment_error", "")
        job.setdefault("liveness_status", "unknown")
        job.setdefault("liveness_span", "")
        job.setdefault("is_repost", False)
        job["description_length"] = len(str(job.get("description") or ""))

        if section is None:
            collect_unclassified.append(job)
            continue

        job["section"] = section

        # Pre-scoring deterministico (Estagio 1) para deduplicacao manter a melhor versao
        scoring_v3.score_deterministic_v3(job, resolved_profile)
        candidates.append(job)

    return candidates


def prepare_jobs(
    profile: dict[str, Any],
    *,
    snapshot: dict[str, Any] | list[dict[str, Any]] | None = None,
    source_url: str | None = None,
    now: datetime | None = None,
    max_age_days: int | None = None,
) -> tuple[list[dict[str, Any]], datetime]:
    """Wrapper leve retrocompativel para ingestao, filtro temporal/geografico e pre-scoring."""
    resolved_profile = (
        profile_loader.adapt_legacy_profile(profile)
        if isinstance(profile, dict) and "trilhas_cv" not in profile and "titulos_prioritarios" in profile
        else profile
    )
    resolved_source_url = str(source_url or os.getenv("SOURCE_URL", pipeline.DEFAULT_SOURCE)).strip()
    resolved_now = _ensure_br_now(now)
    resolved_max_age_days = _resolve_int(max_age_days, "MAX_AGE_DAYS", DEFAULT_MAX_AGE_DAYS, 1, 365)

    raw_source = snapshot if snapshot is not None else pipeline.load_json_url(resolved_source_url)
    raw_jobs = list(pipeline.decode_snapshot(raw_source))
    if not raw_jobs:
        raise RuntimeError("Fonte decodificada sem vagas")

    candidates = _ingest_and_prescore_candidates(
        raw_jobs,
        resolved_profile,
        resolved_now,
        resolved_max_age_days,
    )
    jobs = dedup_store.deduplicate_jobs(candidates, store=None, check_store=False)
    jobs.sort(key=_sort_key_job, reverse=True)
    return jobs, resolved_now


def run_pipeline_v3(
    *,
    snapshot: dict[str, Any] | list[dict[str, Any]] | None = None,
    source_url: str | None = None,
    profile: dict[str, Any] | None = None,
    profile_path: str | Path | None = None,
    output_dir: str | Path | None = None,
    now: datetime | None = None,
    max_age_days: int | None = None,
    min_score: int | None = None,
    max_jobs: int | None = None,
    enrich_limit: int | None = None,
    enrich_second_limit: int | None = None,
    enrich_workers: int | None = None,
    enrich_timeout: int | None = None,
    max_html_bytes: int | None = None,
    enable_enrichment: bool = True,
    db_path: str | Path | None = None,
    descriptions_db: str | Path | None = None,
    store: dedup_store.RadarStore | None = None,
    bootstrap_blacklist: str | Path | None = None,
    bootstrap_seen: str | Path | None = None,
    persist_observations: bool = False,
    enable_semantic: bool | None = None,
    semantic_limit: int | None = None,
    semantic_workers: int | None = None,
    gemini_model: str | None = None,
    gemini_client: Any = None,
    extra_jobs: list[dict[str, Any]] | None = None,
    local_connectors: bool | None = None,
    connectors: list[str] | str | None = None,
    watchlist_path: str | Path | None = None,
    connector_collector: Any = None,
) -> dict[str, Any]:
    """Executa o funil completo Radar v3 (Ingestao -> Dedup -> Estagio 1 -> Enrich -> Estagio 2 -> Estagio 3 -> Saida)."""
    started_monotonic = time.monotonic()
    resolved_output_dir = _resolve_output_dir(output_dir)
    resolved_connectors: list[str] | None = None
    if connectors is not None:
        resolved_connectors = connectors_pkg.parse_connector_selection(connectors)
        resolved_local_connectors = True
    elif local_connectors is not None:
        resolved_local_connectors = bool(local_connectors)
    else:
        resolved_local_connectors = _resolve_local_connectors_flag(None, None)

    resolved_profile = (
        profile
        if isinstance(profile, dict) and profile
        else profile_loader.load_profile(explicit_path=profile_path)
    )
    resolved_source_url = str(source_url or os.getenv("SOURCE_URL", pipeline.DEFAULT_SOURCE)).strip()
    resolved_now = _ensure_br_now(now)
    resolved_max_age_days = _resolve_int(max_age_days, "MAX_AGE_DAYS", DEFAULT_MAX_AGE_DAYS, 1, 365)
    resolved_min_score = _resolve_int(min_score, "MIN_SCORE", DEFAULT_MIN_SCORE, 0, 100)
    resolved_max_jobs = _resolve_int(max_jobs, "MAX_JOBS", DEFAULT_MAX_JOBS, 1, 1000)
    resolved_enrich_limit = _resolve_int(enrich_limit, "ENRICH_LIMIT", DEFAULT_ENRICH_LIMIT, 0, 200)
    resolved_enrich_second_limit = _resolve_int(
        enrich_second_limit, "ENRICH_SECOND_LIMIT", DEFAULT_ENRICH_SECOND_LIMIT, 0, 250
    )
    resolved_enrich_workers = _resolve_int(enrich_workers, "ENRICH_WORKERS", DEFAULT_ENRICH_WORKERS, 1, 16)
    resolved_enrich_timeout = _resolve_int(enrich_timeout, "ENRICH_TIMEOUT", DEFAULT_ENRICH_TIMEOUT, 3, 30)
    resolved_max_html_bytes = _resolve_int(
        max_html_bytes, "MAX_HTML_BYTES", DEFAULT_MAX_HTML_BYTES, 100000, 5000000
    )
    resolved_semantic_limit = _resolve_int(semantic_limit, "SEMANTIC_LIMIT", DEFAULT_SEMANTIC_LIMIT, 0, 30)
    resolved_semantic_workers = _resolve_int(
        semantic_workers, "SEMANTIC_WORKERS", DEFAULT_SEMANTIC_WORKERS, 1, 6
    )
    resolved_enable_semantic = _resolve_enable_semantic(enable_semantic, gemini_client=gemini_client)
    resolved_descriptions_db = description_cache.resolve_descriptions_db_path(descriptions_db)
    fts_rescue_stats: dict[str, Any] | None = None
    hydrate_stats: dict[str, Any] | None = None
    liveness_check_stats: dict[str, Any] | None = None

    owns_store = False
    active_store = store
    if active_store is None:
        resolved_db_path = _resolve_db_path(db_path)
        if resolved_db_path:
            active_store = dedup_store.RadarStore(resolved_db_path)
            owns_store = True

    try:
        if active_store is not None and active_store.enabled:
            if bootstrap_blacklist is not None or bootstrap_seen is not None:
                active_store.bootstrap_historical_lists(
                    blacklist_path=bootstrap_blacklist,
                    seen_path=bootstrap_seen,
                    strict=True,
                    missing_ok=False,
                )

        # Estagio 0: Ingestao read-only + normalizacao v4 + janela temporal + secao geografica
        raw_source = snapshot if snapshot is not None else pipeline.load_json_url(resolved_source_url)
        raw_jobs = list(pipeline.decode_snapshot(raw_source))

        merged_extra_jobs: list[dict[str, Any]] = list(extra_jobs or [])
        connectors_stats: dict[str, Any] | None = None
        if resolved_local_connectors:
            collector = (
                connector_collector
                if connector_collector is not None
                else connectors_pkg.collect_local_connector_jobs
            )
            connector_jobs, connectors_stats = collector(
                resolved_connectors,
                watchlist_path=watchlist_path,
                timeout=resolved_enrich_timeout,
                max_age_days=resolved_max_age_days,
            )
            if connector_jobs:
                merged_extra_jobs.extend(connector_jobs)

        if merged_extra_jobs:
            raw_jobs.extend(merged_extra_jobs)
        if not raw_jobs:
            raise RuntimeError("Fonte decodificada sem vagas")

        print(f"Fonte: {resolved_source_url if snapshot is None else 'in-memory snapshot'}")
        print(f"Vagas recebidas da fonte: {len(raw_jobs)}")

        unclassified_in_window: list[dict[str, Any]] | None = [] if resolved_descriptions_db else None
        candidates = _ingest_and_prescore_candidates(
            raw_jobs,
            resolved_profile,
            resolved_now,
            resolved_max_age_days,
            collect_unclassified=unclassified_in_window,
        )

        if resolved_descriptions_db:
            rescued_jobs, fts_rescue_stats = description_cache.rescue_unclassified_jobs_via_fts(
                unclassified_in_window or [],
                resolved_descriptions_db,
                profile=resolved_profile,
                local_cities=profile_loader.get_local_cities(resolved_profile),
            )
            for rescued_job in rescued_jobs:
                if not rescued_job.get("section"):
                    continue
                scoring_v3.score_deterministic_v3(rescued_job, resolved_profile)
                candidates.append(rescued_job)

        # Deduplicacao multi-chave intra-lote + historico/blacklist + rastreamento de repostagens
        deduped = dedup_store.deduplicate_jobs(
            candidates,
            store=active_store,
            check_store=bool(active_store is not None and active_store.enabled),
            track_reposts=True,
        )

        if resolved_descriptions_db and deduped:
            hydrate_stats = description_cache.hydrate_jobs_from_description_db(
                deduped,
                resolved_descriptions_db,
                score_fn=scoring_v3.score_deterministic_v3,
                profile=resolved_profile,
            )

        # Enriquecimento seletivo com cota justa para Grande Joao Pessoa/PB
        # Vagas que ja falham no Hard Gate por titulo/metadados nao desperdicam cota HTTP,
        # mas continuam sendo avaliadas e contabilizadas no Estagio 2 abaixo.
        if enable_enrichment and resolved_enrich_limit > 0 and deduped:
            enrichable = [
                job
                for job in deduped
                if not _is_hydrated_from_local_db(job)
                and hard_gate.evaluate_hard_gate(
                    job,
                    profile=resolved_profile,
                    section=job["section"],
                    reference_date=resolved_now.date(),
                ).passed
            ]

            batch_1 = _select_enrichment_batch(enrichable, resolved_enrich_limit)
            if batch_1:
                enrichment.enrich_jobs(
                    batch_1,
                    score_fn=scoring_v3.score_deterministic_v3,
                    limit=len(batch_1),
                    workers=resolved_enrich_workers,
                    timeout=resolved_enrich_timeout,
                    max_bytes=resolved_max_html_bytes,
                    max_attempts=1,
                    profile=resolved_profile,
                )

            if resolved_enrich_second_limit > 0 and enrichable:
                batch_2 = _select_enrichment_batch(enrichable, resolved_enrich_second_limit)
                if batch_2:
                    enrichment.enrich_jobs(
                        batch_2,
                        score_fn=scoring_v3.score_deterministic_v3,
                        limit=len(batch_2),
                        workers=resolved_enrich_workers,
                        timeout=resolved_enrich_timeout,
                        max_bytes=resolved_max_html_bytes,
                        max_attempts=2,
                        profile=resolved_profile,
                    )

        enrichment_stats = enrichment.summarize_enrichment(deduped)

        # Estagio 2: Hard-Constraint Gate bloqueante pre-score final citando span literal
        gate_results: list[hard_gate.GateResult] = []
        gate_result_idx_by_job: dict[int, int] = {}
        gate_passed: list[dict[str, Any]] = []
        for job in deduped:
            gate_result = hard_gate.evaluate_hard_gate(
                job,
                profile=resolved_profile,
                section=job["section"],
                reference_date=resolved_now.date(),
            )
            job["hard_gate"] = gate_result.to_dict()
            gate_result_idx_by_job[id(job)] = len(gate_results)
            gate_results.append(gate_result)

            if not gate_result.passed:
                if active_store is not None and active_store.enabled and persist_observations:
                    active_store.record_gate_rejection(
                        job,
                        keys=dedup_store.extract_dedup_keys(job),
                        gate_result=gate_result,
                        rejected_at=resolved_now.isoformat(),
                    )
                continue

            # Defesa em profundidade: nenhuma vaga morta 404/soft-404 pode passar
            if job.get("liveness_status") in enrichment.DEAD_LIVENESS_STATUSES:
                continue

            scoring_v3.score_deterministic_v3(job, resolved_profile)
            gate_passed.append(job)

        hard_gate_stats = hard_gate.summarize_hard_gate(gate_results)
        gate_passed.sort(key=_sort_key_job, reverse=True)

        if enable_enrichment and resolved_descriptions_db and gate_passed:
            finalist_liveness_limit = max(resolved_semantic_limit, 20)
            semantic_window = (
                resolved_semantic_limit if resolved_semantic_limit > 0 else finalist_liveness_limit
            )
            liveness_check_stats = {
                "checked": 0,
                "alive": 0,
                "dead_404": 0,
                "dead_soft_404": 0,
                "unchanged_cached": 0,
            }
            checked_ids: set[int] = set()
            any_recheck_needed = False

            def _execute_liveness_pass(batch: list[dict[str, Any]]) -> int:
                nonlocal gate_passed, any_recheck_needed
                if not batch:
                    return 0
                prev_desc_lens = {
                    id(job): len(str(job.get("description") or ""))
                    for job in batch
                }
                for job in batch:
                    checked_ids.add(id(job))

                pass_stats = enrichment.verify_cached_finalists_liveness(
                    batch,
                    score_fn=None,
                    limit=len(batch),
                    workers=resolved_enrich_workers,
                    timeout=resolved_enrich_timeout,
                    max_bytes=resolved_max_html_bytes,
                    profile=resolved_profile,
                )
                _accumulate_liveness_stats(liveness_check_stats, pass_stats)

                surviving_finalists: list[dict[str, Any]] = []
                dropped_in_pass = 0
                for job in gate_passed:
                    is_dead = job.get("liveness_status") in enrichment.DEAD_LIVENESS_STATUSES
                    desc_grew = (
                        id(job) in prev_desc_lens
                        and len(str(job.get("description") or "")) > prev_desc_lens[id(job)]
                    )
                    if is_dead or desc_grew:
                        any_recheck_needed = True
                        re_gate = hard_gate.evaluate_hard_gate(
                            job,
                            profile=resolved_profile,
                            section=job["section"],
                            reference_date=resolved_now.date(),
                        )
                        job["hard_gate"] = re_gate.to_dict()
                        idx = gate_result_idx_by_job.get(id(job))
                        if idx is not None:
                            gate_results[idx] = re_gate
                        if not re_gate.passed:
                            if active_store is not None and active_store.enabled and persist_observations:
                                active_store.record_gate_rejection(
                                    job,
                                    keys=dedup_store.extract_dedup_keys(job),
                                    gate_result=re_gate,
                                    rejected_at=resolved_now.isoformat(),
                                )
                            dropped_in_pass += 1
                            continue
                        if is_dead:
                            dropped_in_pass += 1
                            continue
                        if desc_grew:
                            scoring_v3.score_deterministic_v3(job, resolved_profile)
                    surviving_finalists.append(job)

                gate_passed = surviving_finalists
                gate_passed.sort(key=_sort_key_job, reverse=True)
                return dropped_in_pass

            cached_candidates = [
                job
                for job in gate_passed
                if job.get("liveness_status") == "cached" and job.get("url")
            ]
            pass1_batch = _select_enrichment_batch(cached_candidates, finalist_liveness_limit)
            dropped_pass1 = _execute_liveness_pass(pass1_batch)

            if dropped_pass1 > 0 and gate_passed:
                replenish_limit = min(dropped_pass1 + 4, finalist_liveness_limit)
                pass2_batch = _select_replenish_cached_finalists(
                    gate_passed,
                    checked_ids,
                    semantic_window=semantic_window,
                    finalist_liveness_limit=finalist_liveness_limit,
                    replenish_limit=replenish_limit,
                )
                if pass2_batch:
                    _execute_liveness_pass(pass2_batch)

            if any_recheck_needed:
                hard_gate_stats = hard_gate.summarize_hard_gate(gate_results)
            enrichment_stats = enrichment.summarize_enrichment(deduped)

        # Estagio 3: Avaliador semantico multi-CV (google-genai) + verify_cv_facts + fallback seguro
        semantic_min_det_score = max(0, resolved_min_score - semantic_evaluator.MAX_SCORE_LIFT)
        semantic_kwargs: dict[str, Any] = {
            "limit": resolved_semantic_limit,
            "model": gemini_model,
            "enabled": resolved_enable_semantic,
            "client": gemini_client,
        }
        if _supports_kwarg(semantic_evaluator.evaluate_finalists_gemini, "workers"):
            semantic_kwargs["workers"] = resolved_semantic_workers
        if _supports_kwarg(semantic_evaluator.evaluate_finalists_gemini, "min_det_score"):
            semantic_kwargs["min_det_score"] = semantic_min_det_score
        evaluated_jobs = semantic_evaluator.evaluate_finalists_gemini(
            gate_passed,
            resolved_profile,
            **semantic_kwargs,
        )

        # Persistencia opcional no RadarStore local (gitignored)
        if active_store is not None and active_store.enabled and persist_observations:
            for job in evaluated_jobs:
                score_val = int(job.get("score") or 0)
                if resolved_enable_semantic and semantic_evaluator.is_unverified_api_fallback(job):
                    decision = "semantic_api_fallback"
                else:
                    decision = "recommended" if score_val >= resolved_min_score else "below_min_score"
                obs = active_store.record_job_observation(
                    job,
                    decision=decision,
                    score=score_val,
                    track_winner=str(job.get("track_winner") or ""),
                    seen_at=resolved_now.isoformat(),
                )
                job["is_repost"] = bool(obs.get("is_repost", False))

        description_cache_stats: dict[str, Any] | None = None
        if resolved_descriptions_db:
            h_stats = hydrate_stats or {}
            f_stats = fts_rescue_stats or {}
            lv_stats = liveness_check_stats or {}
            if hydrate_stats is not None and fts_rescue_stats is not None:
                cache_available = bool(h_stats.get("available") or f_stats.get("available"))
            elif hydrate_stats is not None:
                cache_available = bool(h_stats.get("available"))
            else:
                cache_available = bool(f_stats.get("available"))
            sanitize_cache_err = getattr(
                description_cache,
                "sanitize_error_message",
                getattr(description_cache, "_sanitize_error_message", None),
            )
            if callable(sanitize_cache_err):
                raw_cache_errors = (
                    sanitize_cache_err(h_stats.get("error"), resolved_descriptions_db),
                    sanitize_cache_err(f_stats.get("error"), resolved_descriptions_db),
                )
            else:
                raw_cache_errors = (
                    enrichment._sanitize_error_text(h_stats.get("error") or ""),
                    enrichment._sanitize_error_text(f_stats.get("error") or ""),
                )
            cache_errors = [
                str(err).strip()
                for err in raw_cache_errors
                if str(err or "").strip()
            ]
            description_cache_stats = {
                "enabled": True,
                "available": cache_available,
                "scanned_targets": int(h_stats.get("scanned_targets") or 0),
                "matched": int(h_stats.get("matched") or 0),
                "hydrated": int(h_stats.get("hydrated") or 0),
                "marked_dead": int(h_stats.get("marked_dead") or 0),
                "collector_cache_hits": int(h_stats.get("collector_cache_hits") or 0),
                "fts_hits": int(f_stats.get("fts_hits") or 0),
                "rescued_remoto_br": int(f_stats.get("rescued_remoto_br") or 0),
                "rescued_grande_joao_pessoa": int(f_stats.get("rescued_grande_joao_pessoa") or 0),
                "rescued_total": int(f_stats.get("rescued_total") or 0),
                "finalists_checked": int(lv_stats.get("checked") or 0),
                "finalists_alive": int(lv_stats.get("alive") or 0),
                "finalists_dead_404": int(lv_stats.get("dead_404") or 0),
                "finalists_dead_soft_404": int(lv_stats.get("dead_soft_404") or 0),
                "finalists_unchanged_cached": int(lv_stats.get("unchanged_cached") or 0),
                "elapsed_seconds": round(
                    float(h_stats.get("elapsed_seconds") or 0.0)
                    + float(f_stats.get("elapsed_seconds") or 0.0),
                    3,
                ),
                "error": "; ".join(dict.fromkeys(cache_errors)),
            }

        elapsed_seconds = time.monotonic() - started_monotonic
        return write_outputs(
            evaluated_jobs,
            resolved_now,
            enrichment_stats,
            hard_gate_stats,
            output_dir=resolved_output_dir,
            window_days=resolved_max_age_days,
            min_score=resolved_min_score,
            max_jobs=resolved_max_jobs,
            connectors_stats=connectors_stats,
            description_cache_stats=description_cache_stats,
            elapsed_seconds=elapsed_seconds,
        )
    finally:
        if owns_store and active_store is not None:
            active_store.close()


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Radar v3 — Triagem conservadora de vagas (100% Remoto BR + Grande Joao Pessoa/PB)."
    )
    parser.add_argument("--source-url", default=None, help="URL do snapshot JSON v4 (env SOURCE_URL).")
    parser.add_argument("--profile", default=None, help="Caminho para o perfil JSON (env RADAR_PROFILE_PATH).")
    parser.add_argument("--max-age-days", type=int, default=None, help="Janela temporal em dias (padrao 7, opcional 14).")
    parser.add_argument("--min-score", type=int, default=None, help="Piso conservador de aderencia (padrao 70).")
    parser.add_argument("--max-jobs", type=int, default=None, help="Maximo de vagas no output (padrao 100).")
    parser.add_argument("--enrich-limit", type=int, default=None, help="Limite da 1a rodada de enriquecimento.")
    parser.add_argument("--enrich-second-limit", type=int, default=None, help="Limite da 2a rodada de enriquecimento.")
    parser.add_argument("--enrich-workers", type=int, default=None, help="Numero de workers HTTP de enriquecimento.")
    parser.add_argument("--enrich-timeout", type=int, default=None, help="Timeout HTTP por vaga em segundos.")
    parser.add_argument("--max-html-bytes", type=int, default=None, help="Limite de bytes por pagina HTML.")
    parser.add_argument("--no-enrich", action="store_true", help="Desabilita o enriquecimento HTTP.")
    parser.add_argument("--db-path", default=None, help="Caminho do SQLite local (env RADAR_DB_PATH, vazio desativa).")
    parser.add_argument(
        "--descriptions-db",
        default=None,
        help="Caminho opcional de SQLite somente leitura com descricoes coletadas (env RADAR_DESCRIPTIONS_DB).",
    )
    parser.add_argument("--bootstrap-blacklist", default=None, help="JSON list[str] de blacklist historica para importar.")
    parser.add_argument("--bootstrap-seen", default=None, help="JSON list[str] de URLs ja vistas para importar.")
    parser.add_argument(
        "--persist-observations",
        action="store_true",
        help="Persiste observacoes e rejeicoes do Hard Gate no RadarStore.",
    )
    semantic_group = parser.add_mutually_exclusive_group()
    semantic_group.add_argument(
        "--enable-semantic",
        dest="enable_semantic",
        action="store_true",
        default=None,
        help="Ativa Estagio 3 Gemini (requer GEMINI_API_KEY).",
    )
    semantic_group.add_argument(
        "--no-llm",
        dest="enable_semantic",
        action="store_false",
        help="Desativa Estagio 3 Gemini e usa degradacao deterministica.",
    )
    parser.add_argument("--semantic-limit", type=int, default=None, help="Maximo de finalistas no Estagio 3 (padrao 20).")
    parser.add_argument(
        "--semantic-workers",
        type=int,
        default=None,
        help="Numero de workers paralelos no Estagio 3 Gemini (env SEMANTIC_WORKERS, padrao 4, intervalo 1..6).",
    )
    parser.add_argument("--gemini-model", default=None, help="Modelo Gemini atual (env GEMINI_MODEL).")
    parser.add_argument(
        "--local-connectors",
        action="store_true",
        default=False,
        help="Ativa conectores cirurgicos locais sob demanda (env ENABLE_LOCAL_CONNECTORS, padrao false).",
    )
    parser.add_argument(
        "--connectors",
        default=None,
        help="Lista separada por virgula de conectores locais (ex.: devops_brasil,remotar,ats_watchlist).",
    )
    parser.add_argument(
        "--watchlist",
        default=None,
        help="Caminho opcional de watchlist JSON para ats_watchlist.",
    )
    parser.add_argument("--output-dir", default=None, help="Diretorio de saida (env OUTPUT_DIR, padrao output/).")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    enable_local_connectors = _resolve_local_connectors_flag(args.local_connectors, args.connectors)
    parsed_connectors: list[str] | None = None
    if args.connectors is not None:
        parsed_connectors = connectors_pkg.parse_connector_selection(args.connectors)

    run_pipeline_v3(
        source_url=args.source_url,
        profile_path=args.profile,
        output_dir=args.output_dir,
        max_age_days=args.max_age_days,
        min_score=args.min_score,
        max_jobs=args.max_jobs,
        enrich_limit=args.enrich_limit,
        enrich_second_limit=args.enrich_second_limit,
        enrich_workers=args.enrich_workers,
        enrich_timeout=args.enrich_timeout,
        max_html_bytes=args.max_html_bytes,
        enable_enrichment=not args.no_enrich,
        db_path=args.db_path,
        descriptions_db=args.descriptions_db,
        bootstrap_blacklist=args.bootstrap_blacklist,
        bootstrap_seen=args.bootstrap_seen,
        persist_observations=args.persist_observations,
        enable_semantic=args.enable_semantic,
        semantic_limit=args.semantic_limit,
        semantic_workers=args.semantic_workers,
        gemini_model=args.gemini_model,
        local_connectors=enable_local_connectors,
        connectors=parsed_connectors,
        watchlist_path=args.watchlist,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
