#!/usr/bin/env python3
"""Orquestrador e registry dos conectores cirurgicos locais do Radar v3."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from . import (
    ats_watchlist,
    base,
    github_devops_brasil,
    gupy_mcp_adapter,
    jobspy_adapter,
    remotar,
)
from .base import ConnectorResult, run_connectors_safely

AVAILABLE_CONNECTORS: tuple[str, ...] = (
    "gupy_mcp",
    "jobspy",
    "devops_brasil",
    "ats_watchlist",
    "remotar",
)

CONNECTOR_ALIASES: dict[str, str] = {
    "watchlist": "ats_watchlist",
}


def parse_connector_selection(
    enabled_connectors: str | Iterable[str] | None,
) -> list[str]:
    """Normaliza e valida a selecao de conectores locais."""
    if enabled_connectors is None:
        return list(AVAILABLE_CONNECTORS)

    if isinstance(enabled_connectors, str):
        raw_items = [part.strip().lower() for part in enabled_connectors.split(",") if part.strip()]
    else:
        raw_items = [str(part).strip().lower() for part in enabled_connectors if str(part).strip()]

    if not raw_items:
        raise ValueError("Nenhum conector informado em --connectors")

    resolved_items = [CONNECTOR_ALIASES.get(name, name) for name in raw_items]

    unknown = [name for name in resolved_items if name != "all" and name not in AVAILABLE_CONNECTORS]
    if unknown:
        raise ValueError(
            f"Conector(es) desconhecido(s): {', '.join(unknown)}. "
            f"Disponiveis: {', '.join(AVAILABLE_CONNECTORS)}"
        )

    if "all" in resolved_items:
        return list(AVAILABLE_CONNECTORS)

    selected: list[str] = []
    for name in resolved_items:
        if name not in selected:
            selected.append(name)
    return selected


def _coerce_connector_result(name: str, result: Any) -> Any:
    """Adapta WatchlistResult/RemotarResult ou ConnectorResult para o nome canonico do registry."""
    if isinstance(result, ConnectorResult):
        if result.connector == name:
            return result
        return ConnectorResult(
            connector=name,
            jobs=list(result.jobs or []),
            errors=list(result.errors or []),
            fetched_count=int(result.fetched_count or 0),
            skipped_count=int(result.skipped_count or 0),
        )

    if hasattr(result, "jobs") and hasattr(result, "errors"):
        jobs = list(getattr(result, "jobs") or [])
        errors = [str(err) for err in (getattr(result, "errors") or [])]
        fetched = int(getattr(result, "fetched_count", len(jobs)) or 0)
        skipped = int(getattr(result, "skipped_count", 0) or 0)
        return ConnectorResult(
            connector=name,
            jobs=jobs,
            errors=errors,
            fetched_count=fetched,
            skipped_count=skipped,
        )

    # Tipos inesperados sao repassados para run_connectors_safely isolar o TypeError
    return result


def _build_default_runner(
    name: str,
    *,
    watchlist_path: str | Path | None,
    timeout: int,
    opener: Any,
    queries: Iterable[str] | None,
    max_age_days: int = 7,
) -> Callable[[], ConnectorResult]:
    def _runner() -> ConnectorResult:
        if name == "gupy_mcp":
            res = gupy_mcp_adapter.fetch_gupy_mcp_jobs(
                queries=queries,
                timeout=timeout,
                opener=opener,
            )
        elif name == "jobspy":
            resolved_days = 7 if max_age_days is None else int(max_age_days)
            hours_old = max(24, resolved_days * 24)
            res = jobspy_adapter.fetch_jobspy_jobs(
                queries=queries,
                hours_old=hours_old,
            )
        elif name == "devops_brasil":
            res = github_devops_brasil.fetch_devops_brasil_jobs(
                timeout=timeout,
                opener=opener,
            )
        elif name == "ats_watchlist":
            res = ats_watchlist.fetch_watchlist_jobs(
                explicit_path=watchlist_path,
                timeout=timeout,
                opener=opener,
            )
        elif name == "remotar":
            query_seq = list(queries) if queries is not None else None
            res = remotar.fetch_remotar_jobs(
                queries=query_seq,
                timeout=timeout,
                opener=opener,
            )
        else:
            raise ValueError(f"Conector desconhecido: {name}")
        return _coerce_connector_result(name, res)

    _runner.connector_name = name  # type: ignore[attr-defined]
    return _runner


def _wrap_override_runner(name: str, override_fn: Callable[[], Any]) -> Callable[[], Any]:
    def _runner() -> Any:
        return _coerce_connector_result(name, override_fn())

    _runner.connector_name = name  # type: ignore[attr-defined]
    return _runner


def collect_local_connector_jobs(
    enabled_connectors: str | Iterable[str] | None = None,
    *,
    watchlist_path: str | Path | None = None,
    timeout: int = 12,
    opener: Any = None,
    queries: Iterable[str] | None = None,
    max_age_days: int = 7,
    runner_overrides: Mapping[str, Callable[[], Any]] | None = None,
    parallel: bool | None = None,
    max_workers: int = 5,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Executa conectores locais selecionados com isolamento de excecoes via run_connectors_safely."""
    selected = parse_connector_selection(enabled_connectors)
    raw_overrides = runner_overrides or {}
    overrides: dict[str, Callable[[], Any]] = {}
    for key, fn in raw_overrides.items():
        canonical_key = CONNECTOR_ALIASES.get(str(key).strip().lower(), str(key).strip().lower())
        if canonical_key not in overrides or str(key).strip().lower() == canonical_key:
            overrides[canonical_key] = fn

    runners: list[Callable[[], Any]] = []
    for name in selected:
        if name in overrides:
            runners.append(_wrap_override_runner(name, overrides[name]))
        else:
            runners.append(
                _build_default_runner(
                    name,
                    watchlist_path=watchlist_path,
                    timeout=timeout,
                    opener=opener,
                    queries=queries,
                    max_age_days=max_age_days,
                )
            )

    effective_parallel = (runner_overrides is None) if parallel is None else bool(parallel)
    jobs, summary = run_connectors_safely(runners, parallel=effective_parallel, max_workers=max_workers)
    summary["enabled"] = list(selected)
    return jobs, summary


__all__ = [
    "AVAILABLE_CONNECTORS",
    "CONNECTOR_ALIASES",
    "ConnectorResult",
    "ats_watchlist",
    "base",
    "collect_local_connector_jobs",
    "github_devops_brasil",
    "gupy_mcp_adapter",
    "jobspy_adapter",
    "parse_connector_selection",
    "remotar",
    "run_connectors_safely",
]
