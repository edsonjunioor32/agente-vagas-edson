#!/usr/bin/env python3
"""CLI local do CRM/Tracker SQLite do Radar v3 (sobre data/radar.sqlite3 gitignored)."""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any

SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import dedup_store

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB_PATH = Path("data") / "radar.sqlite3"
_FORBIDDEN_DB_DIRS: tuple[Path, ...] = (
    ROOT / "docs",
    ROOT / ".git",
)
_WIN_ABS_PATH_RE = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:(?:\\{1,2}|/)[^\s'\"<>]+")
_UNIX_ABS_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_:/.-])/(?:home|Users|tmp|var|private|mnt|etc|root|opt|srv)(?:/[^\s'\"<>]*)+"
)


def _is_within_protected_dir(candidate: Path, protected: Path) -> bool:
    cand_norm = Path(os.path.normcase(str(candidate.resolve(strict=False))))
    prot_norm = Path(os.path.normcase(str(protected.resolve(strict=False))))
    return cand_norm == prot_norm or cand_norm.is_relative_to(prot_norm)


def _resolve_db_path(raw_db_path: str | Path | None) -> Path | str:
    raw = str(raw_db_path or "").strip()
    if not raw:
        raise ValueError("Caminho --db-path não pode ser vazio.")
    if raw == ":memory:":
        return raw
    candidate = Path(raw)
    for protected in _FORBIDDEN_DB_DIRS:
        if _is_within_protected_dir(candidate, protected):
            raise ValueError(
                f"Caminho --db-path proibido dentro de diretório protegido ({protected.name}/)."
            )
    return candidate


def _redact_local_path(match: re.Match[str]) -> str:
    full = match.group(0)
    raw = full.rstrip(".,;:)]}")
    suffix = full[len(raw):]
    normalized = raw.replace("\\", "/").rstrip("/")
    basename = normalized.rsplit("/", 1)[-1] if "/" in normalized else ""
    if basename and "." in basename and not basename.startswith("."):
        return f"<caminho-local>/{basename}{suffix}"
    return f"<caminho-local>{suffix}"


def _sanitize_error_message(exc_or_msg: Any, max_len: int = 220) -> str:
    if isinstance(exc_or_msg, BaseException):
        text = str(exc_or_msg).strip() or type(exc_or_msg).__name__
    else:
        text = str(exc_or_msg or "").strip()
    text = _WIN_ABS_PATH_RE.sub(_redact_local_path, text)
    text = _UNIX_ABS_PATH_RE.sub(_redact_local_path, text)
    text = re.sub(r"[\r\n\t]+", " ", text).strip()
    if len(text) > max_len:
        text = text[: max_len - 3].rstrip() + "..."
    return text or "erro inesperado ao acessar o banco local."


def _clamp_limit(limit: int) -> int:
    return max(1, min(int(limit), dedup_store.MAX_QUERY_LIMIT))


def _emit_json(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _error(msg: Any, code: int = 1) -> int:
    print(f"Erro: {_sanitize_error_message(msg)}", file=sys.stderr)
    return code


def _handle_bootstrap(args: argparse.Namespace, store: dedup_store.RadarStore) -> int:
    if not args.blacklist and not args.seen:
        return _error("Informe ao menos --blacklist ou --seen para o subcomando bootstrap.", code=2)

    try:
        summary = store.bootstrap_historical_lists(
            blacklist_path=args.blacklist,
            seen_path=args.seen,
            strict=not args.non_strict,
            missing_ok=args.missing_ok,
        )
    except (FileNotFoundError, ValueError) as exc:
        return _error(str(exc), code=1)

    if args.as_json:
        _emit_json(summary)
        return 0

    print("Bootstrap histórico concluído:")
    print(f"- files_processed: {summary['files_processed']}")
    print(f"- urls_read: {summary['urls_read']}")
    print(f"- skipped_invalid_entries: {summary['skipped_invalid_entries']}")
    print(f"- keys_inserted: {summary['keys_inserted']}")
    print(f"- keys_skipped: {summary['keys_skipped']}")
    rejected = summary.get("rejected_files") or []
    if rejected:
        print(f"- rejected_files: {len(rejected)}")
        for item in rejected:
            print(f"  - {item.get('file', '')}: {item.get('reason', '')}")
    return 0


def _handle_search(args: argparse.Namespace, store: dedup_store.RadarStore) -> int:
    limit = _clamp_limit(args.limit)
    rows = store.search_fts(args.query, limit=limit, raw_fts=args.raw_fts)
    projected = [
        {
            "job_key": row.get("job_key", ""),
            "title": row.get("title", ""),
            "company": row.get("company", ""),
            "last_score": int(row.get("last_score") or 0),
            "track_winner": row.get("track_winner", ""),
            "liveness_status": row.get("liveness_status", "unknown"),
            "url_norm": row.get("url_norm", ""),
        }
        for row in rows
    ]

    if args.as_json:
        _emit_json(
            {
                "query": args.query,
                "limit": limit,
                "raw_fts": bool(args.raw_fts),
                "count": len(projected),
                "results": projected,
            }
        )
        return 0

    if not projected:
        print(f"Nenhuma vaga encontrada para a busca: {args.query!r}")
        return 0

    print(f"Resultados da busca ({len(projected)} encontrada(s)):")
    for idx, row in enumerate(projected, start=1):
        track = row["track_winner"] or "-"
        print(
            f"{idx}. [{row['last_score']}% | Trilha {track} | {row['liveness_status']}] "
            f"{row['title']} — {row['company']}"
        )
        print(f"   job_key: {row['job_key']}")
        print(f"   url_norm: {row['url_norm']}")
    return 0


def _handle_list(args: argparse.Namespace, store: dedup_store.RadarStore) -> int:
    limit = _clamp_limit(args.limit)
    try:
        rows = store.list_applications(status=args.status, limit=limit)
    except ValueError as exc:
        return _error(str(exc), code=1)

    if args.as_json:
        _emit_json(
            {
                "status_filter": args.status,
                "limit": limit,
                "count": len(rows),
                "applications": rows,
            }
        )
        return 0

    if not rows:
        filtro = f" com status '{args.status}'" if args.status else ""
        print(f"Nenhuma candidatura registrada{filtro}.")
        return 0

    print(f"Candidaturas registradas ({len(rows)}):")
    for idx, row in enumerate(rows, start=1):
        track = row.get("track_used") or "-"
        score = int(row.get("last_score") or 0)
        note = row.get("note") or ""
        print(
            f"{idx}. [{row['status']} | Trilha {track} | {score}%] "
            f"{row.get('title', '')} — {row.get('company', '')}"
        )
        print(f"   job_key: {row['job_key']} · atualizado em: {row.get('updated_at', '')}")
        if note:
            print(f"   nota: {note}")
        if row.get("url_norm"):
            print(f"   url_norm: {row['url_norm']}")
    return 0


def _handle_set_status(args: argparse.Namespace, store: dedup_store.RadarStore) -> int:
    job_key = str(args.job_key or "").strip()
    if not job_key:
        return _error("job_key não pode ser vazio.", code=1)

    try:
        saved = store.set_application_status(
            job_key=job_key,
            status=args.status,
            track_used=args.track or "",
            note=args.note or "",
        )
    except sqlite3.IntegrityError:
        if store.get_job(job_key) is None:
            return _error(f"job_key não encontrado no histórico: {job_key!r}", code=1)
        return _error("Falha de integridade ao atualizar candidatura no banco SQLite.", code=1)
    except ValueError as exc:
        return _error(exc, code=1)

    if args.as_json:
        _emit_json(saved)
        return 0

    track_display = saved.get("track_used") or "-"
    print(
        f"Status atualizado: {saved['job_key']} -> {saved['status']} "
        f"(trilha={track_display}, atualizado_em={saved['updated_at']})"
    )
    if saved.get("note"):
        print(f"Nota: {saved['note']}")
    return 0


def _handle_repost_report(args: argparse.Namespace, store: dedup_store.RadarStore) -> int:
    min_seen = max(1, int(args.min_seen))
    limit = _clamp_limit(args.limit)
    rows = store.list_reposts(
        min_seen_count=min_seen,
        only_flagged=args.only_flagged,
        limit=limit,
    )
    projected = [
        {
            "job_key": row.get("job_key", ""),
            "title": row.get("title", ""),
            "company": row.get("company", ""),
            "first_published_at": row.get("first_published_at", ""),
            "last_published_at": row.get("last_published_at", ""),
            "seen_count": int(row.get("seen_count") or 0),
            "repost_count": int(row.get("repost_count") or 0),
            "distinct_url_count": int(row.get("distinct_url_count") or 0),
            "is_repost": bool(row.get("is_repost", False)),
            "url_norm": row.get("url_norm", ""),
        }
        for row in rows
    ]

    if args.as_json:
        _emit_json(
            {
                "min_seen": min_seen,
                "only_flagged": bool(args.only_flagged),
                "limit": limit,
                "count": len(projected),
                "reposts": projected,
            }
        )
        return 0

    if not projected:
        print("Nenhuma vaga recorrente/repostada encontrada com os filtros informados.")
        return 0

    print(f"Relatório de repostagens ({len(projected)} vaga(s)):")
    for idx, row in enumerate(projected, start=1):
        flag_str = "SIM" if row["is_repost"] else "NÃO"
        print(f"{idx}. {row['title']} — {row['company']} (is_repost={flag_str})")
        print(
            f"   first_published_at={row['first_published_at'] or '-'} · "
            f"last_published_at={row['last_published_at'] or '-'} · "
            f"seen_count={row['seen_count']} · repost_count={row['repost_count']}"
        )
        print(f"   job_key: {row['job_key']}")
    return 0


def _handle_gate_report(args: argparse.Namespace, store: dedup_store.RadarStore) -> int:
    limit = _clamp_limit(args.limit)
    rows = store.list_gate_rejections(rule_id=args.rule, limit=limit)
    projected = [
        {
            "rule_id": row.get("rule_id", ""),
            "span": row.get("span", ""),
            "reason": row.get("reason", ""),
            "title": row.get("title", ""),
            "company": row.get("company", ""),
            "job_key": row.get("job_key", ""),
            "url_norm": row.get("url_norm", ""),
            "rejected_at": row.get("rejected_at", ""),
        }
        for row in rows
    ]

    if args.as_json:
        _emit_json(
            {
                "rule_filter": args.rule,
                "limit": limit,
                "count": len(projected),
                "rejections": projected,
            }
        )
        return 0

    if not projected:
        filtro = f" para a regra '{args.rule}'" if args.rule else ""
        print(f"Nenhuma rejeição registrada no gate_audit_log{filtro}.")
        return 0

    print(f"Relatório do Hard-Constraint Gate ({len(projected)} rejeição(ões)):")
    for idx, row in enumerate(projected, start=1):
        print(f"{idx}. [{row['rule_id']}] {row['title']} — {row['company']}")
        print(f"   span: {row['span']!r}")
        print(f"   reason: {row['reason']}")
    return 0


def _handle_stats(args: argparse.Namespace, store: dedup_store.RadarStore) -> int:
    data = store.stats()
    if args.as_json:
        _emit_json(data)
        return 0

    print("Estatísticas do CRM/Tracker SQLite:")
    print(f"- seen_urls: {data['seen_urls']}")
    print(f"- job_history: {data['job_history']}")
    print(f"- reposts: {data['reposts']}")
    print(f"- gate_audit_log: {data['gate_audit_log']}")
    print(f"- applications: {data['applications']}")
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    common_sub = argparse.ArgumentParser(add_help=False)
    common_sub.add_argument(
        "--db-path",
        "--db",
        dest="db_path",
        default=argparse.SUPPRESS,
        help=argparse.SUPPRESS,
    )
    common_sub.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        default=argparse.SUPPRESS,
        help=argparse.SUPPRESS,
    )

    parser = argparse.ArgumentParser(
        description="CRM/Tracker local SQLite do Radar v3 (dados locais gitignored)."
    )
    parser.add_argument(
        "--db-path",
        "--db",
        dest="db_path",
        default=str(DEFAULT_DB_PATH),
        help="Caminho do banco SQLite local (padrão: data/radar.sqlite3).",
    )
    parser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        default=False,
        help="Emite saída em JSON estruturado para automação/agentes.",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    p_boot = subparsers.add_parser(
        "bootstrap",
        parents=[common_sub],
        help="Importa listas históricas (blacklist/seen) de forma idempotente.",
    )
    p_boot.add_argument("--blacklist", default=None, help="JSON list[str] de master_blacklist_urls.")
    p_boot.add_argument("--seen", default=None, help="JSON list[str] de all_seen_urls.")
    p_boot.add_argument(
        "--non-strict",
        action="store_true",
        default=False,
        help="Registra arquivos inválidos em rejected_files sem abortar.",
    )
    p_boot.add_argument(
        "--missing-ok",
        action="store_true",
        default=False,
        help="Ignora arquivos informados que não existam em disco.",
    )
    p_boot.set_defaults(handler=_handle_bootstrap)

    p_search = subparsers.add_parser(
        "search",
        parents=[common_sub],
        help="Busca vagas no índice FTS5 local.",
    )
    p_search.add_argument("query", help="Termo ou expressão de busca.")
    p_search.add_argument("--limit", type=int, default=20, help="Limite de resultados (1..1000).")
    p_search.add_argument(
        "--raw-fts",
        action="store_true",
        default=False,
        help="Permite sintaxe FTS5 avançada (ex.: title:Suporte OR company:Dock).",
    )
    p_search.set_defaults(handler=_handle_search)

    p_list = subparsers.add_parser(
        "list",
        parents=[common_sub],
        help="Lista candidaturas do funil pessoal.",
    )
    p_list.add_argument(
        "--status",
        default=None,
        help="Filtra por status (nova|salva|aplicada|entrevista|descartada).",
    )
    p_list.add_argument("--limit", type=int, default=50, help="Limite de registros (1..1000).")
    p_list.set_defaults(handler=_handle_list)

    p_set = subparsers.add_parser(
        "set-status",
        parents=[common_sub],
        help="Define status, trilha e nota de uma candidatura.",
    )
    p_set.add_argument("job_key", help="Chave primária (job_key) registrada em job_history.")
    p_set.add_argument("status", help="Status (nova|salva|aplicada|entrevista|descartada).")
    p_set.add_argument("--track", default="", help="Trilha de CV utilizada (A|B|C).")
    p_set.add_argument("--note", default="", help="Nota pessoal sobre a candidatura.")
    p_set.set_defaults(handler=_handle_set_status)

    p_repost = subparsers.add_parser(
        "repost-report",
        parents=[common_sub],
        help="Relatório de vagas recorrentes e repostagens detectadas.",
    )
    p_repost.add_argument(
        "--min-seen",
        type=int,
        default=2,
        help="Contagem mínima de aparições (padrão: 2).",
    )
    p_repost.add_argument(
        "--only-flagged",
        action="store_true",
        default=False,
        help="Lista apenas vagas marcadas com is_repost=True.",
    )
    p_repost.add_argument("--limit", type=int, default=100, help="Limite de registros (1..1000).")
    p_repost.set_defaults(handler=_handle_repost_report)

    p_gate = subparsers.add_parser(
        "gate-report",
        parents=[common_sub],
        help="Relatório de rejeições auditadas pelo Hard-Constraint Gate.",
    )
    p_gate.add_argument("--rule", default=None, help="Filtra por rule_id específico.")
    p_gate.add_argument("--limit", type=int, default=100, help="Limite de registros (1..1000).")
    p_gate.set_defaults(handler=_handle_gate_report)

    p_stats = subparsers.add_parser(
        "stats",
        parents=[common_sub],
        help="Exibe estatísticas consolidadas do banco SQLite local.",
    )
    p_stats.set_defaults(handler=_handle_stats)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    try:
        db_path = _resolve_db_path(args.db_path)
        with dedup_store.RadarStore(db_path) as store:
            return int(args.handler(args, store))
    except (sqlite3.Error, OSError, ValueError, FileNotFoundError) as exc:
        return _error(exc, code=1)


if __name__ == "__main__":
    raise SystemExit(main())
