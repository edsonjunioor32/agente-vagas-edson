#!/usr/bin/env python3
"""Orquestrador ponta a ponta do Radar v3 (Estagios 1, 2 e 3 + contratos CI/Pages)."""

from __future__ import annotations

import argparse
import csv
import inspect
import io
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
MAX_LIVENESS_FINALISTS_LIMIT = 100
DEFAULT_ENRICH_LIMIT = 40
DEFAULT_ENRICH_SECOND_LIMIT = 60
DEFAULT_ENRICH_WORKERS = 6
DEFAULT_ENRICH_TIMEOUT = 10
DEFAULT_MAX_HTML_BYTES = 2500000
DEFAULT_SEMANTIC_LIMIT = 20
DEFAULT_SEMANTIC_WORKERS = 4
DEFAULT_FRESHNESS_RETRIES = 3
DEFAULT_FRESHNESS_RETRY_DELAY_SECONDS = 120
MORNING_SNAPSHOT_MIN_HOUR_BRT = 8
MORNING_SNAPSHOT_MIN_MINUTE_BRT = 30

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
        and len(str(job.get("description") or "")) >= enrichment.MIN_DESCRIPTION_CHARS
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


def _is_finalist_liveness_candidate(
    job: dict[str, Any],
    *,
    min_score: int = 70,
    semantic_min_det_score: int = 55,
    enable_semantic: bool = True,
    throttled_ids: set[int] | None = None,
) -> bool:
    if not isinstance(job, dict) or not job.get("url"):
        return False
    if throttled_ids and id(job) in throttled_ids:
        return False
    score_val = int(job.get("score") or 0)
    liveness = str(job.get("liveness_status") or "unknown").strip().lower()
    display_floor = min(int(min_score), int(semantic_min_det_score), 60)
    if liveness == "cached":
        return score_val >= display_floor or bool(enable_semantic and score_val >= semantic_min_det_score)
    if int(job.get("enrichment_attempts") or 0) != 0 or liveness not in {"unknown", ""}:
        return False
    if score_val >= display_floor:
        return True
    return bool(enable_semantic and score_val >= semantic_min_det_score)


def _metadata_signature(job: dict[str, Any]) -> tuple[str, str, str]:
    return (
        str(job.get("work_model") or "").strip(),
        str(job.get("city") or "").strip(),
        str(job.get("location_complement") or "").strip(),
    )


def _reclassify_after_metadata_update(
    job: dict[str, Any],
    local_cities: tuple[str, ...],
) -> None:
    new_sec = pipeline.classify_section(job, local_cities=local_cities)
    job["section"] = new_sec


def is_verified_live_job(job: dict[str, Any]) -> bool:
    return str(job.get("liveness_status") or "").strip().lower() == "alive"


def is_indeed_401_complete_desc_for_gemini(job: dict[str, Any]) -> bool:
    """Permite avaliação no Gemini para jobspy_indeed com descrição completa (>=1800 chars) que tomou HTTP 401."""
    if not isinstance(job, dict):
        return False
    if pipeline.norm(job.get("source") or "") != "jobspy_indeed":
        return False
    liveness = str(job.get("liveness_status") or "").strip().lower()
    if liveness in enrichment.DEAD_LIVENESS_STATUSES or liveness == "alive":
        return False
    status = job.get("http_status")
    if not (isinstance(status, int) and not isinstance(status, bool) and status == 401):
        return False
    return len(str(job.get("description") or "").strip()) >= scoring_v3.SHORT_FULL_DESC_MIN_CHARS


def _select_liveness_targets_batch(
    liveness_candidates: list[dict[str, Any]],
    *,
    finalist_liveness_limit: int,
    enable_semantic: bool,
    semantic_limit: int,
    semantic_min_det_score: int,
    min_score: int,
    reserved_mid_slots: int | None,
) -> list[dict[str, Any]]:
    if finalist_liveness_limit <= 0 or not liveness_candidates:
        return []
    deliverable_floor = min(int(min_score), int(scoring_v3.DEFAULT_MIN_SCORE))
    mid_quota = 0
    mid_band: list[dict[str, Any]] = []
    primary_band: list[dict[str, Any]] = [
        job for job in liveness_candidates if int(job.get("score") or 0) >= deliverable_floor
    ]
    if enable_semantic and semantic_limit > 0:
        mid_floor = max(semantic_min_det_score, semantic_evaluator.RESERVED_MID_BAND_MIN_SCORE)
        mid_max = min(semantic_evaluator.RESERVED_MID_BAND_MAX_SCORE, max(mid_floor, deliverable_floor - 1))
        mid_band = sorted(
            [
                job
                for job in liveness_candidates
                if mid_floor <= int(job.get("score") or 0) <= mid_max
            ],
            key=_sort_key_job,
            reverse=True,
        )
        if primary_band and mid_band:
            mid_quota = min(
                len(mid_band),
                semantic_evaluator._resolve_reserved_mid_slots(semantic_limit, reserved_mid_slots),
            )
    else:
        tactical_floor = min(semantic_min_det_score, 60)
        mid_band = sorted(
            [
                job
                for job in liveness_candidates
                if tactical_floor <= int(job.get("score") or 0) < deliverable_floor
            ],
            key=_sort_key_job,
            reverse=True,
        )
        if not primary_band:
            primary_band = list(mid_band) or list(liveness_candidates)
            mid_band = []

    selected = _select_enrichment_batch(primary_band, finalist_liveness_limit)
    selected_ids = {id(job) for job in selected}
    for job in mid_band[:mid_quota]:
        if id(job) not in selected_ids and len(selected) < finalist_liveness_limit:
            selected.append(job)
            selected_ids.add(id(job))

    remaining_cap = finalist_liveness_limit - len(selected)
    if remaining_cap > 0:
        leftover = [
            job for job in [*primary_band, *mid_band[mid_quota:]] if id(job) not in selected_ids
        ]
        selected.extend(_select_enrichment_batch(leftover, remaining_cap))
    return selected


def _select_replenish_cached_finalists(
    gate_passed: list[dict[str, Any]],
    checked_ids: set[int],
    *,
    semantic_window: int,
    finalist_liveness_limit: int,
    replenish_limit: int,
    candidate_predicate=None,
) -> list[dict[str, Any]]:
    if replenish_limit <= 0 or not gate_passed:
        return []
    local_pb_quota = max(2, min(10, finalist_liveness_limit // 4))
    urgent: list[dict[str, Any]] = []
    seen_urgent: set[int] = set()
    pred = candidate_predicate or _is_finalist_liveness_candidate

    def _add_if_unchecked_target(job: dict[str, Any]) -> None:
        jid = id(job)
        if jid in seen_urgent or jid in checked_ids:
            return
        if pred(job):
            seen_urgent.add(jid)
            urgent.append(job)

    for job in gate_passed[:semantic_window]:
        _add_if_unchecked_target(job)

    local_jobs = [job for job in gate_passed if job.get("section") == "grande_joao_pessoa"]
    for job in local_jobs[:local_pb_quota]:
        _add_if_unchecked_target(job)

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
    out.pop("_backfill_candidate", None)
    out.pop("_reentry_reason", None)
    out.pop("_prev_decision", None)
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
    display_section = pipeline.resolve_display_section(out)
    out["section"] = display_section
    out["modality_verified"] = display_section != "unknown"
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


def _check_snapshot_freshness(
    raw_source: Any,
    now_br: datetime,
    *,
    attempts: int = 1,
    min_hour: int = MORNING_SNAPSHOT_MIN_HOUR_BRT,
    min_minute: int = MORNING_SNAPSHOT_MIN_MINUTE_BRT,
) -> dict[str, Any]:
    raw_gen = ""
    if isinstance(raw_source, dict):
        raw_gen = str(raw_source.get("generated_at") or "").strip()

    parsed_gen: datetime | None = None
    if raw_gen:
        try:
            dt = datetime.fromisoformat(raw_gen.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=pipeline.BR_TZ)
            parsed_gen = dt.astimezone(pipeline.BR_TZ)
        except ValueError:
            parsed_gen = None

    gen_br_str = parsed_gen.isoformat(timespec="seconds") if parsed_gen is not None else ""
    now_past_morning_cutoff = (now_br.hour, now_br.minute) >= (min_hour, min_minute)

    if not now_past_morning_cutoff:
        return {
            "checked": True,
            "fresh": True,
            "status": "before_morning_cutoff",
            "generated_at": raw_gen,
            "generated_at_br": gen_br_str,
            "expected_min_br": f"{now_br.date().isoformat()} {min_hour:02d}:{min_minute:02d} BRT",
            "attempts": int(attempts),
            "warning": "",
        }

    is_fresh = bool(
        parsed_gen is not None
        and parsed_gen.date() == now_br.date()
        and (parsed_gen.hour, parsed_gen.minute) >= (min_hour, min_minute)
    )
    if is_fresh:
        return {
            "checked": True,
            "fresh": True,
            "status": "fresh",
            "generated_at": raw_gen,
            "generated_at_br": gen_br_str,
            "expected_min_br": f"{now_br.date().isoformat()} {min_hour:02d}:{min_minute:02d} BRT",
            "attempts": int(attempts),
            "warning": "",
        }

    status = "missing_generated_at" if not raw_gen else ("invalid_generated_at" if parsed_gen is None else "stale_snapshot")
    warning = (
        f"Snapshot todas-as-vagas defasado após {int(attempts)} tentativa(s): "
        f"generated_at_br={gen_br_str or raw_gen or 'ausente'}, "
        f"esperado >= {now_br.date().isoformat()} {min_hour:02d}:{min_minute:02d} BRT."
    )
    return {
        "checked": True,
        "fresh": False,
        "status": status,
        "generated_at": raw_gen,
        "generated_at_br": gen_br_str,
        "expected_min_br": f"{now_br.date().isoformat()} {min_hour:02d}:{min_minute:02d} BRT",
        "attempts": int(attempts),
        "warning": warning,
    }


def _resolve_bool_flag(explicit: bool | None, env_name: str, default: bool) -> bool:
    if explicit is not None:
        return bool(explicit)
    raw = os.getenv(env_name, "").strip().lower()
    if not raw:
        return default
    if raw in {"1", "true", "sim", "yes", "on"}:
        return True
    if raw in {"0", "false", "nao", "não", "no", "off"}:
        return False
    return default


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
    snapshot_freshness: dict[str, Any] | None = None,
    elapsed_seconds: float | None = None,
    require_live_verification: bool = False,
) -> dict[str, Any]:
    out_dir = _resolve_output_dir(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    eligible_high = [
        _normalize_output_job(job)
        for job in jobs
        if int(job.get("score") or 0) >= min_score
        and not semantic_evaluator.is_unverified_api_fallback(job)
    ]
    eligible_high.sort(key=_sort_key_job, reverse=True)
    if require_live_verification:
        live_gate_floor = max(int(min_score), int(scoring_v3.DEFAULT_MIN_SCORE))
        filtered = [
            job
            for job in eligible_high
            if int(job.get("score") or 0) < live_gate_floor or is_verified_live_job(job)
        ][:max_jobs]
        unverified_live_jobs = [
            job
            for job in eligible_high
            if int(job.get("score") or 0) >= live_gate_floor and not is_verified_live_job(job)
        ]
    else:
        filtered = eligible_high[:max_jobs]
        unverified_live_jobs = []

    remoto_jobs = [job for job in filtered if job.get("section") == "remoto_br"]
    local_jobs = [job for job in filtered if job.get("section") == "grande_joao_pessoa"]
    unknown_modality_jobs = [job for job in filtered if job.get("section") not in {"remoto_br", "grande_joao_pessoa"}]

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
        "unknown_modality_count": len(unknown_modality_jobs),
        "enrichment": enrichment_stats,
        "hard_gate": resolved_hard_gate,
        "jobs": filtered,
        "unverified_live_count": len(unverified_live_jobs),
        "unverified_live_jobs": unverified_live_jobs,
    }
    if rounded_elapsed is not None:
        payload["elapsed_seconds"] = rounded_elapsed
    if connectors_stats is not None:
        payload["connectors"] = connectors_stats
    if description_cache_stats is not None:
        payload["description_cache"] = description_cache_stats
    if snapshot_freshness is not None:
        payload["snapshot_freshness"] = snapshot_freshness

    _atomic_write_text(
        out_dir / "vagas_ranqueadas.json",
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
    )

    csv_buf = io.StringIO()
    writer = csv.DictWriter(csv_buf, fieldnames=CSV_COLUMNS, extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    for job in filtered:
        row = dict(job)
        row["matched_evidence"] = " | ".join(str(x) for x in (job.get("matched_evidence") or []))
        row["gaps"] = " | ".join(str(x) for x in (job.get("gaps") or []))
        row["reasons"] = " | ".join(str(x) for x in (job.get("reasons") or []))
        safe_row = {col: _csv_safe(row.get(col, "")) for col in CSV_COLUMNS}
        writer.writerow(safe_row)
    _atomic_write_text(out_dir / "vagas_ranqueadas.csv", "\ufeff" + csv_buf.getvalue())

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
    if snapshot_freshness is not None:
        gen_disp = snapshot_freshness.get("generated_at_br") or snapshot_freshness.get("generated_at") or "ausente"
        if snapshot_freshness.get("fresh"):
            lines.append(
                f"- Frescor do snapshot (`todas-as-vagas`): **{snapshot_freshness.get('status')}** "
                f"(`generated_at`: `{gen_disp}` · tentativas: {snapshot_freshness.get('attempts', 1)})"
            )
        else:
            lines.append(
                f"- **ALERTA — Snapshot defasado:** {snapshot_freshness.get('warning', '')}"
            )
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

    if unverified_live_jobs:
        live_floor_label = max(int(min_score), int(scoring_v3.DEFAULT_MIN_SCORE))
        lines.extend([
            f"## Seção 3 — Checagem ao vivo indeterminada (>= {live_floor_label}%, não entregues)",
            "",
            (
                f"Foram retidas **{len(unverified_live_jobs)}** vaga(s) >= {live_floor_label}% cujo status/modalidade ao vivo "
                "não pôde ser confirmado nesta execução (sem entrega silenciosa no ranking principal)."
            ),
            "",
        ])
        for idx, job in enumerate(unverified_live_jobs[:30], 1):
            http_info = f"HTTP {job.get('http_status')}" if job.get("http_status") is not None else "sem HTTP"
            raw_reason = job.get("enrichment_error") or job.get("liveness_reason") or job.get("liveness_status") or "indeterminada"
            reason = " ".join(str(raw_reason).split())
            lines.extend([
                f"### {idx}. {job.get('title') or ''} — {job.get('company') or ''} ({job.get('score') or 0}%)",
                (
                    "- Modalidade: **Grande João Pessoa/PB**"
                    if job.get("section") == "grande_joao_pessoa"
                    else "- Modalidade: **Desconhecida** (checagem ao vivo pendente — não exibida como Remoto BR)"
                ),
                f"- Checagem ao vivo: **indeterminada** (`{job.get('liveness_status') or 'unknown'}` · {http_info} · {reason})",
                f"- Link: {job.get('url') or ''}",
                "",
            ])

    _atomic_write_text(out_dir / "resumo.md", "\n".join(lines))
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
    freshness_check: bool | None = None,
    freshness_retries: int | None = None,
    freshness_retry_delay_seconds: int | None = None,
    sleep_fn: Any = None,
    semantic_reserved_mid_slots: int | None = None,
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
    resolved_freshness_check = (
        bool(freshness_check)
        if freshness_check is not None
        else (snapshot is None and _resolve_bool_flag(None, "RADAR_FRESHNESS_CHECK", True))
    )
    resolved_freshness_retries = _resolve_int(
        freshness_retries, "RADAR_FRESHNESS_RETRIES", DEFAULT_FRESHNESS_RETRIES, 0, 10
    )
    resolved_freshness_delay = _resolve_int(
        freshness_retry_delay_seconds,
        "RADAR_FRESHNESS_RETRY_DELAY_SECONDS",
        DEFAULT_FRESHNESS_RETRY_DELAY_SECONDS,
        0,
        900,
    )
    resolved_sleep = sleep_fn if callable(sleep_fn) else time.sleep
    resolved_descriptions_db = description_cache.resolve_descriptions_db_path(descriptions_db)
    fts_rescue_stats: dict[str, Any] | None = None
    hydrate_stats: dict[str, Any] | None = None
    backfill_hydrate_stats: dict[str, Any] | None = None
    backfilled_from_cache = 0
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
        snapshot_freshness: dict[str, Any] | None = None
        if snapshot is not None:
            raw_source = snapshot
            if freshness_check is True:
                snapshot_freshness = _check_snapshot_freshness(raw_source, resolved_now, attempts=1)
                if not snapshot_freshness["fresh"]:
                    print(f"[ALERTA SNAPSHOT DEFASADO] {snapshot_freshness['warning']}")
        else:
            raw_source = pipeline.load_json_url(resolved_source_url)
            if resolved_freshness_check:
                attempt = 1
                snapshot_freshness = _check_snapshot_freshness(raw_source, resolved_now, attempts=attempt)
                while (
                    not snapshot_freshness["fresh"]
                    and snapshot_freshness["status"] == "stale_snapshot"
                    and attempt <= resolved_freshness_retries
                ):
                    print(
                        f"[AVISO] Snapshot todas-as-vagas defasado "
                        f"(generated_at={snapshot_freshness.get('generated_at_br') or snapshot_freshness.get('generated_at') or 'ausente'}); "
                        f"aguardando {resolved_freshness_delay}s para tentativa {attempt + 1}/{resolved_freshness_retries + 1}."
                    )
                    if resolved_freshness_delay > 0:
                        resolved_sleep(resolved_freshness_delay)
                    attempt += 1
                    raw_source = pipeline.load_json_url(resolved_source_url)
                    snapshot_freshness = _check_snapshot_freshness(
                        raw_source,
                        _ensure_br_now(resolved_now if now is not None else None),
                        attempts=attempt,
                    )
                if not snapshot_freshness["fresh"]:
                    print(f"[ALERTA SNAPSHOT DEFASADO] {snapshot_freshness['warning']}")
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

        local_cities = profile_loader.get_local_cities(resolved_profile)
        if resolved_descriptions_db:
            rescue_kwargs: dict[str, Any] = {
                "profile": resolved_profile,
                "local_cities": local_cities,
            }
            if _supports_kwarg(description_cache.rescue_unclassified_jobs_via_fts, "min_description_len"):
                rescue_kwargs["min_description_len"] = enrichment.MIN_DESCRIPTION_CHARS
            rescued_jobs, fts_rescue_stats = description_cache.rescue_unclassified_jobs_via_fts(
                unclassified_in_window or [],
                resolved_descriptions_db,
                **rescue_kwargs,
            )
            for rescued_job in rescued_jobs:
                if not rescued_job.get("section"):
                    continue
                scoring_v3.score_deterministic_v3(rescued_job, resolved_profile)
                candidates.append(rescued_job)

        # Deduplicacao multi-chave intra-lote + historico/blacklist + rastreamento de repostagens
        batch_backfill: list[dict[str, Any]] = []
        dedup_kwargs: dict[str, Any] = {
            "store": active_store,
            "check_store": bool(active_store is not None and active_store.enabled),
            "track_reposts": True,
        }
        if (
            active_store is not None
            and active_store.enabled
            and _supports_kwarg(dedup_store.deduplicate_jobs, "backfill_out")
        ):
            dedup_kwargs["backfill_out"] = batch_backfill
            if _supports_kwarg(dedup_store.deduplicate_jobs, "backfill_min_desc_chars"):
                dedup_kwargs["backfill_min_desc_chars"] = enrichment.MIN_DESCRIPTION_CHARS
            if _supports_kwarg(dedup_store.deduplicate_jobs, "reference_now"):
                dedup_kwargs["reference_now"] = resolved_now

        deduped = dedup_store.deduplicate_jobs(
            candidates,
            **dedup_kwargs,
        )

        hydrate_kwargs: dict[str, Any] = {
            "score_fn": scoring_v3.score_deterministic_v3,
            "profile": resolved_profile,
        }
        if _supports_kwarg(description_cache.hydrate_jobs_from_description_db, "min_description_len"):
            hydrate_kwargs["min_description_len"] = enrichment.MIN_DESCRIPTION_CHARS

        if resolved_descriptions_db and deduped:
            hydrate_stats = description_cache.hydrate_jobs_from_description_db(
                deduped,
                resolved_descriptions_db,
                **hydrate_kwargs,
            )

        if active_store is not None and active_store.enabled:
            store_backfill: list[dict[str, Any]] = []
            if persist_observations and hasattr(active_store, "list_backfill_candidates"):
                cutoff_iso = (resolved_now - timedelta(days=resolved_max_age_days)).isoformat()
                list_kwargs: dict[str, Any] = {
                    "min_description_chars": enrichment.MIN_DESCRIPTION_CHARS,
                    "cutoff_iso": cutoff_iso,
                }
                if _supports_kwarg(active_store.list_backfill_candidates, "reference_now"):
                    list_kwargs["reference_now"] = resolved_now
                store_backfill = active_store.list_backfill_candidates(**list_kwargs)

            store_backfill_by_pkey: dict[str, dict[str, Any]] = {}
            store_titles_with_desc: set[str] = set()
            for sc in store_backfill:
                sc_desc_ok = len(str(sc.get("description") or "").strip()) >= enrichment.MIN_DESCRIPTION_CHARS
                for pk in dedup_store.extract_dedup_keys(sc).as_prefixed_keys():
                    if not pk.startswith("cross_board_key:"):
                        store_backfill_by_pkey.setdefault(pk, sc)
                    elif sc_desc_ok:
                        store_titles_with_desc.add(pk)

            seen_dedup_pkeys: set[str] = set()
            seen_norm_urls: set[str] = set()
            seen_job_keys: set[str] = set()
            for existing_job in deduped:
                existing_jk = str(existing_job.get("job_key") or "").strip()
                if existing_jk:
                    seen_job_keys.add(existing_jk)
                existing_keys = dedup_store.extract_dedup_keys(existing_job)
                if existing_keys.url_norm:
                    seen_norm_urls.add(existing_keys.url_norm)
                seen_dedup_pkeys.update(existing_keys.as_prefixed_keys())

            combined_backfill: list[dict[str, Any]] = []
            for raw_cand in [*batch_backfill, *store_backfill]:
                if not isinstance(raw_cand, dict):
                    continue
                cand_url = str(raw_cand.get("url") or "").strip()
                if not raw_cand.get("title") or not pipeline.is_safe_http_url(cand_url):
                    continue
                cand = dict(raw_cand)
                cand["_backfill_candidate"] = True
                cand_jk = str(cand.get("job_key") or "").strip()
                cand_keys = dedup_store.extract_dedup_keys(cand)
                cand_pkeys_ordered = cand_keys.as_prefixed_keys()
                cand_pkeys = set(cand_pkeys_ordered)
                if (
                    (cand_jk and cand_jk in seen_job_keys)
                    or (cand_keys.url_norm and cand_keys.url_norm in seen_norm_urls)
                    or bool(cand_pkeys & seen_dedup_pkeys)
                ):
                    continue
                # Anuncio com URL/ID ja no historico responde so por si: titulo igual nao suprime outra vaga
                known_identity = bool(cand_jk)
                if not cand.get("_reentry_reason"):
                    for pk in cand_pkeys_ordered:
                        if pk.startswith("cross_board_key:"):
                            continue
                        matched_sc = store_backfill_by_pkey.get(pk)
                        if matched_sc is None:
                            continue
                        known_identity = True
                        if matched_sc.get("_reentry_reason"):
                            cand["_reentry_reason"] = matched_sc["_reentry_reason"]
                        stored_desc = str(matched_sc.get("description") or "")
                        if len(stored_desc.strip()) > len(str(cand.get("description") or "").strip()):
                            cand["description"] = stored_desc
                            cand["description_length"] = len(stored_desc)
                        break
                if (
                    not known_identity
                    and len(str(cand.get("description") or "").strip()) < enrichment.MIN_DESCRIPTION_CHARS
                    and cand_pkeys & store_titles_with_desc
                ):
                    # URL nova sem descricao seria descartada adiante; a versao do historico segue no lugar
                    continue
                if cand_jk:
                    seen_job_keys.add(cand_jk)
                if cand_keys.url_norm:
                    seen_norm_urls.add(cand_keys.url_norm)
                seen_dedup_pkeys.update(
                    pk for pk in cand_pkeys if not (known_identity and pk.startswith("cross_board_key:"))
                )
                combined_backfill.append(cand)

            if combined_backfill:
                if resolved_descriptions_db:
                    backfill_hydrate_stats = description_cache.hydrate_jobs_from_description_db(
                        combined_backfill,
                        resolved_descriptions_db,
                        **hydrate_kwargs,
                    )
                for cand in combined_backfill:
                    if cand.get("liveness_status") in enrichment.DEAD_LIVENESS_STATUSES:
                        if active_store is not None and active_store.enabled and persist_observations:
                            active_store.record_job_observation(
                                cand,
                                decision="dead_url",
                                score=0,
                                track_winner=str(cand.get("track_winner") or ""),
                                seen_at=resolved_now.isoformat(),
                            )
                        continue
                    cand_desc_ok = (
                        len(str(cand.get("description") or "").strip())
                        >= enrichment.MIN_DESCRIPTION_CHARS
                    )
                    cand_reentry_reason = str(cand.get("_reentry_reason") or "").strip()
                    if not cand_desc_ok and cand_reentry_reason not in {"semantic_api_fallback", "awaiting_ai"}:
                        continue
                    if not cand.get("section"):
                        sec = pipeline.classify_section(cand, local_cities=local_cities)
                        if not sec:
                            continue
                        cand["section"] = sec
                    cand.setdefault("enrichment_attempts", 1)
                    cand.setdefault("enrichment_status", "enriched")
                    cand.setdefault("enrichment_method", "local-db")
                    cand.setdefault("enrichment_error", "")
                    # Reentrada de rodada anterior deve sempre revalidar liveness ao vivo neste ciclo
                    cand["liveness_status"] = "cached"
                    cand.setdefault("liveness_span", "")
                    cand.setdefault("is_repost", False)
                    cand["description_length"] = len(str(cand.get("description") or ""))
                    scoring_v3.score_deterministic_v3(cand, resolved_profile)
                    deduped.append(cand)
                    if str(cand.get("enrichment_method") or "").startswith("local-db"):
                        backfilled_from_cache += 1

        # Enriquecimento seletivo com cota justa para Grande Joao Pessoa/PB
        # Vagas que ja falham no Hard Gate por titulo/metadados nao desperdicam cota HTTP,
        # mas continuam sendo avaliadas e contabilizadas no Estagio 2 abaixo.
        throttled_pending_ai_ids: set[int] = set()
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
            # Pendencia de IA com descricao salva so disputa a cota HTTP se ainda couber na IA nesta rodada
            pending_with_desc = [
                job
                for job in enrichable
                if job.get("_reentry_reason") == "awaiting_ai"
                and len(str(job.get("description") or "").strip()) >= enrichment.MIN_DESCRIPTION_CHARS
            ]
            ai_slots = resolved_semantic_limit if resolved_enable_semantic else 0
            kept_ids = {id(job) for job in _select_enrichment_batch(pending_with_desc, ai_slots)}
            throttled_pending_ai_ids = {id(job) for job in pending_with_desc} - kept_ids
            enrichable = [job for job in enrichable if id(job) not in throttled_pending_ai_ids]

            pre_enrich_meta = {id(job): _metadata_signature(job) for job in enrichable}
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

            for job in enrichable:
                if pre_enrich_meta.get(id(job)) != _metadata_signature(job):
                    _reclassify_after_metadata_update(job, local_cities)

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
                if active_store is not None and active_store.enabled and persist_observations:
                    active_store.record_job_observation(
                        job,
                        decision="dead_url",
                        score=0,
                        track_winner=str(job.get("track_winner") or ""),
                        seen_at=resolved_now.isoformat(),
                    )
                continue

            scoring_v3.score_deterministic_v3(job, resolved_profile)
            gate_passed.append(job)

        hard_gate_stats = hard_gate.summarize_hard_gate(gate_results)
        gate_passed.sort(key=_sort_key_job, reverse=True)

        semantic_min_det_score = max(0, resolved_min_score - semantic_evaluator.MAX_SCORE_LIFT)

        def _is_liveness_target(job: dict[str, Any]) -> bool:
            return _is_finalist_liveness_candidate(
                job,
                min_score=resolved_min_score,
                semantic_min_det_score=semantic_min_det_score,
                enable_semantic=bool(resolved_enable_semantic and resolved_semantic_limit > 0),
                throttled_ids=throttled_pending_ai_ids,
            )

        has_liveness_targets = any(_is_liveness_target(job) for job in gate_passed)
        if enable_enrichment and gate_passed and (resolved_descriptions_db or has_liveness_targets):
            finalist_liveness_limit = max(
                resolved_semantic_limit,
                min(resolved_max_jobs, MAX_LIVENESS_FINALISTS_LIMIT),
            )
            semantic_window = (
                resolved_semantic_limit if resolved_semantic_limit > 0 else finalist_liveness_limit
            )
            liveness_check_stats = {
                "checked": 0,
                "alive": 0,
                "dead_404": 0,
                "dead_soft_404": 0,
                "unchanged_cached": 0,
                "unverified_held": 0,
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
                prev_meta = {
                    id(job): _metadata_signature(job)
                    for job in batch
                }
                for job in batch:
                    checked_ids.add(id(job))

                verify_kwargs: dict[str, Any] = {
                    "score_fn": None,
                    "limit": len(batch),
                    "workers": resolved_enrich_workers,
                    "timeout": resolved_enrich_timeout,
                    "max_bytes": resolved_max_html_bytes,
                    "profile": resolved_profile,
                }
                if _supports_kwarg(enrichment.verify_cached_finalists_liveness, "include_unverified"):
                    verify_kwargs["include_unverified"] = True
                pass_stats = enrichment.verify_cached_finalists_liveness(
                    batch,
                    **verify_kwargs,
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
                    meta_changed = (
                        id(job) in prev_meta
                        and prev_meta[id(job)] != _metadata_signature(job)
                    )
                    if meta_changed:
                        _reclassify_after_metadata_update(job, local_cities)
                    if is_dead or desc_grew or meta_changed:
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
                            if active_store is not None and active_store.enabled and persist_observations:
                                active_store.record_job_observation(
                                    job,
                                    decision="dead_url",
                                    score=0,
                                    track_winner=str(job.get("track_winner") or ""),
                                    seen_at=resolved_now.isoformat(),
                                )
                            dropped_in_pass += 1
                            continue
                        if desc_grew or meta_changed:
                            scoring_v3.score_deterministic_v3(job, resolved_profile)
                    surviving_finalists.append(job)

                gate_passed = surviving_finalists
                gate_passed.sort(key=_sort_key_job, reverse=True)
                return dropped_in_pass

            liveness_candidates = [
                job
                for job in gate_passed
                if _is_liveness_target(job)
            ]
            pass1_batch = _select_liveness_targets_batch(
                liveness_candidates,
                finalist_liveness_limit=finalist_liveness_limit,
                enable_semantic=bool(resolved_enable_semantic),
                semantic_limit=resolved_semantic_limit,
                semantic_min_det_score=semantic_min_det_score,
                min_score=resolved_min_score,
                reserved_mid_slots=semantic_reserved_mid_slots,
            )
            dropped_pass1 = _execute_liveness_pass(pass1_batch)

            for _replenish_round in range(2):
                if dropped_pass1 <= 0 or not gate_passed:
                    break
                remaining_liveness_cap = finalist_liveness_limit - sum(
                    1 for job in gate_passed if id(job) in checked_ids
                )
                if remaining_liveness_cap <= 0:
                    break
                unchecked_targets = [
                    job
                    for job in gate_passed
                    if id(job) not in checked_ids and _is_liveness_target(job)
                ]
                pass2_batch = _select_liveness_targets_batch(
                    unchecked_targets,
                    finalist_liveness_limit=remaining_liveness_cap,
                    enable_semantic=bool(resolved_enable_semantic),
                    semantic_limit=max(0, semantic_window - sum(1 for job in gate_passed if id(job) in checked_ids)),
                    semantic_min_det_score=semantic_min_det_score,
                    min_score=resolved_min_score,
                    reserved_mid_slots=semantic_reserved_mid_slots,
                )
                if not pass2_batch:
                    break
                dropped_pass1 = _execute_liveness_pass(pass2_batch)

            if any_recheck_needed:
                hard_gate_stats = hard_gate.summarize_hard_gate(gate_results)
            enrichment_stats = enrichment.summarize_enrichment(deduped)

        # Estagio 3: Avaliador semantico multi-CV (google-genai) + verify_cv_facts + fallback seguro
        require_live_verification = bool(enable_enrichment)
        live_gate_floor = max(resolved_min_score, scoring_v3.DEFAULT_MIN_SCORE)
        if require_live_verification:
            # Somente vagas >= 70 sem checagem ao vivo ficam retidas antes do Gemini,
            # exceto jobspy_indeed com descrição completa (>=1800 chars) que tomou HTTP 401;
            # faixa 55-69 continua entrando no avaliador para receber o marcador awaiting_ai quando aplicavel.
            semantic_candidates = []
            unverified_live_pool = []
            for job in gate_passed:
                if (
                    int(job.get("score") or 0) < live_gate_floor
                    or is_verified_live_job(job)
                    or is_indeed_401_complete_desc_for_gemini(job)
                ):
                    semantic_candidates.append(job)
                else:
                    unverified_live_pool.append(job)
            if liveness_check_stats is not None:
                liveness_check_stats["unverified_held"] = len(unverified_live_pool)
        else:
            semantic_candidates = list(gate_passed)
            unverified_live_pool = []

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
        if (
            semantic_reserved_mid_slots is not None
            and _supports_kwarg(semantic_evaluator.evaluate_finalists_gemini, "reserved_mid_slots")
        ):
            semantic_kwargs["reserved_mid_slots"] = semantic_reserved_mid_slots
        evaluated_verified = semantic_evaluator.evaluate_finalists_gemini(
            semantic_candidates,
            resolved_profile,
            **semantic_kwargs,
        )
        # Defesa em profundidade pos-Gemini: IA nunca ressuscita nem promove vaga barrada no Hard Gate
        post_gemini_verified: list[dict[str, Any]] = []
        post_gemini_recheck = False
        for job in evaluated_verified:
            post_gate = hard_gate.evaluate_hard_gate(
                job,
                profile=resolved_profile,
                section=job.get("section"),
                reference_date=resolved_now.date(),
            )
            job["hard_gate"] = post_gate.to_dict()
            idx = gate_result_idx_by_job.get(id(job))
            if idx is not None:
                gate_results[idx] = post_gate
            if not post_gate.passed:
                post_gemini_recheck = True
                if active_store is not None and active_store.enabled and persist_observations:
                    active_store.record_gate_rejection(
                        job,
                        keys=dedup_store.extract_dedup_keys(job),
                        gate_result=post_gate,
                        rejected_at=resolved_now.isoformat(),
                    )
                continue
            post_gemini_verified.append(job)
        if post_gemini_recheck:
            hard_gate_stats = hard_gate.summarize_hard_gate(gate_results)

        evaluated_jobs = [*post_gemini_verified, *unverified_live_pool]
        evaluated_jobs.sort(key=_sort_key_job, reverse=True)
        if require_live_verification and liveness_check_stats is not None:
            liveness_check_stats["unverified_held"] = sum(
                1
                for job in evaluated_jobs
                if int(job.get("score") or 0) >= live_gate_floor
                and not is_verified_live_job(job)
                and not (resolved_enable_semantic and semantic_evaluator.is_unverified_api_fallback(job))
            )

        # Persistencia opcional no RadarStore local (gitignored)
        if active_store is not None and active_store.enabled and persist_observations:
            for job in evaluated_jobs:
                score_val = int(job.get("score") or 0)
                if resolved_enable_semantic and semantic_evaluator.is_unverified_api_fallback(job):
                    decision = "semantic_api_fallback"
                elif require_live_verification and not is_verified_live_job(job) and score_val >= live_gate_floor:
                    decision = "liveness_unverified"
                elif (
                    semantic_evaluator.is_pending_ai_evaluation(job)
                    and semantic_min_det_score <= score_val < resolved_min_score
                ):
                    decision = "awaiting_ai"
                else:
                    decision = "recommended" if score_val >= resolved_min_score else "below_min_score"
                obs = active_store.record_job_observation(
                    job,
                    decision=decision,
                    score=score_val,
                    track_winner=str(job.get("track_winner") or ""),
                    seen_at=resolved_now.isoformat(),
                    ai_evaluated=semantic_evaluator.has_real_ai_evaluation(job),
                )
                job["is_repost"] = bool(obs.get("is_repost", False))

        description_cache_stats: dict[str, Any] | None = None
        if resolved_descriptions_db:
            h_stats = hydrate_stats or {}
            b_stats = backfill_hydrate_stats or {}
            f_stats = fts_rescue_stats or {}
            lv_stats = liveness_check_stats or {}
            avail_flags = [
                bool(s.get("available"))
                for s in (hydrate_stats, backfill_hydrate_stats, fts_rescue_stats)
                if s is not None
            ]
            cache_available = any(avail_flags)
            sanitize_cache_err = getattr(
                description_cache,
                "sanitize_error_message",
                getattr(description_cache, "_sanitize_error_message", None),
            )
            if callable(sanitize_cache_err):
                raw_cache_errors = (
                    sanitize_cache_err(h_stats.get("error"), resolved_descriptions_db),
                    sanitize_cache_err(b_stats.get("error"), resolved_descriptions_db),
                    sanitize_cache_err(f_stats.get("error"), resolved_descriptions_db),
                )
            else:
                raw_cache_errors = (
                    enrichment._sanitize_error_text(h_stats.get("error") or ""),
                    enrichment._sanitize_error_text(b_stats.get("error") or ""),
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
                "backfilled_from_cache": backfilled_from_cache,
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
                "finalists_unverified_held": int(lv_stats.get("unverified_held") or 0),
                "elapsed_seconds": round(
                    float(h_stats.get("elapsed_seconds") or 0.0)
                    + float(b_stats.get("elapsed_seconds") or 0.0)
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
            snapshot_freshness=snapshot_freshness,
            elapsed_seconds=elapsed_seconds,
            require_live_verification=require_live_verification,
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
    parser.add_argument(
        "--freshness-retries",
        type=int,
        default=None,
        help="Tentativas extras caso generated_at do snapshot nao seja de hoje >= 08:30 BRT (padrao 3).",
    )
    parser.add_argument(
        "--freshness-retry-delay",
        type=int,
        default=None,
        help="Intervalo em segundos entre tentativas de snapshot fresco (padrao 180s).",
    )
    parser.add_argument(
        "--no-freshness-check",
        action="store_true",
        help="Desativa checagem/retry de generated_at do snapshot remoto.",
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
        freshness_check=False if args.no_freshness_check else None,
        freshness_retries=args.freshness_retries,
        freshness_retry_delay_seconds=args.freshness_retry_delay,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
