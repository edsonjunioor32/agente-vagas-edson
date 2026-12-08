#!/usr/bin/env python3
"""Carregador e validador de perfil do Radar v3 (público/privado)."""

from __future__ import annotations

import json
import os
import re
import unicodedata
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]

DEFAULT_LOCAL_CITIES: tuple[str, ...] = ("joao pessoa", "cabedelo", "bayeux", "santa rita")
DEFAULT_MIN_SCORE: int = 70

LOCAL_PROFILE_RELPATH = Path("config") / "local" / "perfil_mestre_edson.json"
EXAMPLE_PROFILE_RELPATH = Path("config") / "perfil.example.json"
LEGACY_PROFILE_RELPATH = Path("perfil.json")

ENV_PROFILE_VARS = ("RADAR_PROFILE_PATH", "PROFILE_PATH")

REQUIRED_PROFILE_KEYS: tuple[str, ...] = (
    "versao_schema",
    "atualizado_em",
    "fontes_documentais",
    "candidato",
    "trilhas_cv",
    "experiencias_comprovadas",
    "projetos_proprios",
    "competencias_evidenciadas",
    "nao_evidenciado_nao_afirmar",
    "cargos_alvo_prioritarios",
    "hard_constraints_rejeicao",
    "fontes_suporte_locais",
)

REQUIRED_TRACK_CODES: tuple[str, ...] = ("A", "B", "C")

LEGACY_PROFILE_SIGNATURE_KEYS = frozenset({
    "titulos_prioritarios",
    "competencias_prioritarias",
    "segmentos_prioritarios",
    "penalizar",
})

V3_CORE_MARKER_KEYS = frozenset({
    "versao_schema",
    "trilhas_cv",
    "competencias_evidenciadas",
    "nao_evidenciado_nao_afirmar",
    "hard_constraints_rejeicao",
})


class ProfileValidationError(ValueError):
    """Erro explícito de validação do schema de perfil do Radar v3."""


def _is_legacy_profile(data: Any) -> bool:
    if not isinstance(data, dict):
        return False
    if V3_CORE_MARKER_KEYS.intersection(data.keys()):
        return False
    return LEGACY_PROFILE_SIGNATURE_KEYS.issubset(data.keys())


def adapt_legacy_profile(legacy: dict[str, Any]) -> dict[str, Any]:
    """Adapta o perfil legado (perfil.json v1) para o schema v3 de 12 chaves + trilhas A/B/C."""
    prefs = legacy.get("preferencias") if isinstance(legacy.get("preferencias"), dict) else {}
    exp = legacy.get("experiencia") if isinstance(legacy.get("experiencia"), dict) else {}
    destaques = [str(item) for item in (exp.get("destaques") or []) if str(item).strip()]
    competencias = [str(item) for item in (legacy.get("competencias_prioritarias") or []) if str(item).strip()]
    segmentos = [str(item) for item in (legacy.get("segmentos_prioritarios") or []) if str(item).strip()]
    titulos = [str(item) for item in (legacy.get("titulos_prioritarios") or []) if str(item).strip()]
    penalizar = [str(item) for item in (legacy.get("penalizar") or []) if str(item).strip()]
    foco = str(legacy.get("foco") or "Suporte Técnico N2 e Sustentação de Sistemas").strip()

    comp_map: dict[str, list[str]] = {}
    if competencias:
        comp_map["competencias_legado"] = competencias
    if segmentos:
        comp_map["segmentos_legado"] = segmentos

    hard_constraints: list[dict[str, Any]] = [
        {
            "id": "hc_modalidade_inelegivel",
            "regra": "Modalidade híbrida ou presencial fora da política elegível (incluindo falso remoto)",
        },
        {
            "id": "hc_tipo_vaga_inelegivel",
            "regra": "Banco de talentos, estágio, jovem aprendiz ou vaga exclusiva PcD",
        },
        {
            "id": "hc_vaga_inativa",
            "regra": "Vaga encerrada, expirada, HTTP 404/410 ou respondendo soft-404",
        },
        {
            "id": "hc_score_conservador_minimo",
            "regra": "Score de aderência conservadora abaixo de 70%",
            "piso_percentual": 70,
        },
    ]

    adapted: dict[str, Any] = {
        "versao_schema": "1.0.0-legacy-adapter",
        "atualizado_em": "legacy",
        "fontes_documentais": ["perfil.json (adaptador legado para Radar v3)"],
        "candidato": {
            "nome": str(legacy.get("nome") or "Candidato (Perfil Legado)"),
            "pais": str(legacy.get("mercado") or prefs.get("pais") or "Brasil"),
            "modalidade_prioritaria": str(legacy.get("modelo_trabalho") or "100% remoto nacional"),
            "elegibilidade_local_opcional": ["João Pessoa", "Cabedelo", "Bayeux", "Santa Rita"],
            "disponibilidade": "imediata" if prefs.get("disponibilidade_imediata") else "",
            "idioma": {
                "portugues": "nativo",
                "ingles": "básico/técnico",
            },
        },
        "trilhas_cv": {
            "trilha_a_operacoes_cartoes": {
                "titulo": f"Operações de Cartões, Pagamentos e Integrações — {foco}",
                "paginas": 3,
                "foco": "Operações de cartões/pagamentos, integrações, APIs e suporte técnico",
            },
            "trilha_b_especialista_n2_n3": {
                "titulo": f"Especialista em Sustentação de Sistemas N2/N3 — {foco}",
                "paginas": 2,
                "foco": "Sustentação N2/N3, RCA, SQL/Oracle, APIs e operações críticas",
            },
            "trilha_c_suporte_n2_incidentes": {
                "titulo": f"Analista de Suporte N2 & Gestão de Incidentes — {foco}",
                "paginas": 2,
                "foco": "Suporte N2, Application Support, ITSM, SLA, backlog e incidentes",
            },
        },
        "experiencias_comprovadas": (
            [{"empresa": "Histórico legado", "cargo": foco, "escopo_comprovado": destaques}]
            if destaques
            else []
        ),
        "projetos_proprios": [],
        "competencias_evidenciadas": comp_map,
        "nao_evidenciado_nao_afirmar": [],
        "cargos_alvo_prioritarios": titulos,
        "hard_constraints_rejeicao": hard_constraints,
        "fontes_suporte_locais": {"modo_acesso": "read-only"},
        # Preserva campos legados para compatibilidade com chamadas antigas.
        "titulos_prioritarios": titulos,
        "competencias_prioritarias": competencias,
        "segmentos_prioritarios": segmentos,
        "penalizar": penalizar,
    }
    return adapted


def _match_track_code(track_key: str) -> str | None:
    normalized = str(track_key).strip().lower()
    for code in REQUIRED_TRACK_CODES:
        lc = code.lower()
        if normalized == lc or normalized == f"trilha_{lc}" or normalized.startswith(f"trilha_{lc}_"):
            return code
    return None


def _norm_text(value: str) -> str:
    cleaned = str(value or "").lower().strip()
    decomposed = unicodedata.normalize("NFKD", cleaned)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", stripped)


def get_local_cities(
    profile: dict[str, Any] | None,
    default: tuple[str, ...] = DEFAULT_LOCAL_CITIES,
) -> tuple[str, ...]:
    """Retorna a tupla normalizada de cidades elegíveis localmente no perfil."""
    if isinstance(profile, dict):
        candidate = profile.get("candidato")
        if isinstance(candidate, dict):
            raw_cities = candidate.get("elegibilidade_local_opcional")
            if isinstance(raw_cities, list):
                cleaned = tuple(_norm_text(str(city)) for city in raw_cities if str(city).strip())
                if cleaned:
                    return cleaned
    return tuple(default)


def get_min_score(
    profile: dict[str, Any] | None,
    default: int = DEFAULT_MIN_SCORE,
) -> int:
    """Retorna o piso conservador de aderência definido em hard_constraints_rejeicao."""
    if isinstance(profile, dict):
        constraints = profile.get("hard_constraints_rejeicao")
        if isinstance(constraints, list):
            for item in constraints:
                if not isinstance(item, dict):
                    continue
                if str(item.get("id") or "").strip() == "hc_score_conservador_minimo":
                    raw = item.get("piso_percentual")
                    if raw is not None and not isinstance(raw, bool):
                        try:
                            parsed = int(raw)
                        except (TypeError, ValueError):
                            parsed = -1
                        if 0 <= parsed <= 100:
                            return parsed
        raw_top = profile.get("min_score")
        if raw_top is not None and not isinstance(raw_top, bool):
            try:
                parsed = int(raw_top)
            except (TypeError, ValueError):
                parsed = -1
            if 0 <= parsed <= 100:
                return parsed
    return int(default)


def get_cv_tracks(profile: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Extrai o mapeamento normalizado {'A': ..., 'B': ..., 'C': ...} de trilhas_cv."""
    tracks_raw = profile.get("trilhas_cv") if isinstance(profile, dict) else None
    if not isinstance(tracks_raw, dict):
        return {}
    mapped: dict[str, dict[str, Any]] = {}
    for key, value in tracks_raw.items():
        code = _match_track_code(key)
        if code and isinstance(value, dict) and code not in mapped:
            mapped[code] = value
    return mapped


def validate_profile_schema(profile: dict[str, Any]) -> list[str]:
    """Valida as 12 chaves obrigatórias do perfil v3 e as 3 trilhas A/B/C."""
    if not isinstance(profile, dict):
        return ["Perfil inválido: esperado objeto JSON (dict)."]

    errors: list[str] = []
    for key in REQUIRED_PROFILE_KEYS:
        if key not in profile:
            errors.append(f"Chave obrigatória ausente: {key}")

    if "versao_schema" in profile and (
        not isinstance(profile["versao_schema"], str) or not profile["versao_schema"].strip()
    ):
        errors.append("versao_schema deve ser string não vazia.")

    if "atualizado_em" in profile and (
        not isinstance(profile["atualizado_em"], str) or not profile["atualizado_em"].strip()
    ):
        errors.append("atualizado_em deve ser string não vazia.")

    for list_key in (
        "fontes_documentais",
        "experiencias_comprovadas",
        "projetos_proprios",
        "nao_evidenciado_nao_afirmar",
    ):
        if list_key in profile and not isinstance(profile[list_key], list):
            errors.append(f"{list_key} deve ser uma lista.")

    if "candidato" in profile and (
        not isinstance(profile["candidato"], dict) or not profile["candidato"]
    ):
        errors.append("candidato deve ser um objeto JSON não vazio.")

    if "fontes_suporte_locais" in profile and not isinstance(profile["fontes_suporte_locais"], dict):
        errors.append("fontes_suporte_locais deve ser um objeto JSON.")

    if "trilhas_cv" in profile:
        trilhas = profile["trilhas_cv"]
        if not isinstance(trilhas, dict) or not trilhas:
            errors.append("trilhas_cv deve ser um objeto JSON com as trilhas A, B e C.")
        else:
            mapped = get_cv_tracks(profile)
            for code in REQUIRED_TRACK_CODES:
                if code not in mapped:
                    errors.append(f"trilhas_cv ausente para a trilha obrigatória {code}.")
                    continue
                track_obj = mapped[code]
                if not isinstance(track_obj.get("titulo"), str) or not track_obj["titulo"].strip():
                    errors.append(f"trilhas_cv[{code}] deve possuir 'titulo' não vazio.")
                if not isinstance(track_obj.get("foco"), str) or not track_obj["foco"].strip():
                    errors.append(f"trilhas_cv[{code}] deve possuir 'foco' não vazio.")

    if "competencias_evidenciadas" in profile:
        comp = profile["competencias_evidenciadas"]
        if not isinstance(comp, dict) or not comp:
            errors.append("competencias_evidenciadas deve ser um objeto JSON não vazio.")
        else:
            has_any_skill = False
            for group_name, items in comp.items():
                if not isinstance(items, list):
                    errors.append(f"competencias_evidenciadas[{group_name}] deve ser uma lista.")
                elif any(isinstance(x, str) and x.strip() for x in items):
                    has_any_skill = True
            if not has_any_skill:
                errors.append("competencias_evidenciadas deve conter ao menos uma competência.")

    if "cargos_alvo_prioritarios" in profile:
        cargos = profile["cargos_alvo_prioritarios"]
        if not isinstance(cargos, list) or not any(isinstance(x, str) and x.strip() for x in cargos):
            errors.append("cargos_alvo_prioritarios deve ser uma lista não vazia de strings.")

    if "hard_constraints_rejeicao" in profile:
        constraints = profile["hard_constraints_rejeicao"]
        if not isinstance(constraints, list) or not constraints:
            errors.append("hard_constraints_rejeicao deve ser uma lista não vazia.")
        else:
            for idx, item in enumerate(constraints):
                if not isinstance(item, dict) or not item.get("id") or not item.get("regra"):
                    errors.append(f"hard_constraints_rejeicao[{idx}] deve conter 'id' e 'regra'.")

    return errors


def _sanitize_path_for_error(path: Path, base_root: Path) -> str:
    """Evita expor caminhos absolutos fora do diretório raiz em mensagens de erro."""
    try:
        resolved_path = path.resolve(strict=False)
        for anchor in (base_root, ROOT):
            resolved_anchor = anchor.resolve(strict=False)
            if resolved_path.is_relative_to(resolved_anchor):
                return resolved_path.relative_to(resolved_anchor).as_posix()
    except (OSError, ValueError):
        pass
    return path.name or "<path>"


def _resolve_explicit(raw_path: str | Path, base_root: Path, root_was_explicit: bool) -> Path:
    candidate = Path(raw_path)
    if not candidate.is_absolute():
        if root_was_explicit:
            resolved_root = base_root.resolve()
            resolved_candidate = (base_root / candidate).resolve()
            if not resolved_candidate.is_relative_to(resolved_root):
                raise ValueError(
                    f"Caminho relativo de perfil escapa do diretório raiz permitido: {candidate.name or '<path>'}"
                )
            candidate = base_root / candidate
        elif not candidate.exists():
            alt = base_root / candidate
            if alt.exists():
                candidate = alt
    if not candidate.is_file():
        raise FileNotFoundError(
            f"Arquivo de perfil informado não encontrado: {_sanitize_path_for_error(candidate, base_root)}"
        )
    return candidate


def resolve_profile_path(
    explicit_path: str | Path | None = None,
    root: Path | None = None,
) -> Path:
    """Resolve o caminho do perfil segundo precedência oficial do Radar v3."""
    root_was_explicit = root is not None
    base_root = Path(root) if root_was_explicit else ROOT

    if explicit_path is not None and str(explicit_path).strip():
        return _resolve_explicit(explicit_path, base_root, root_was_explicit)

    for env_var in ENV_PROFILE_VARS:
        env_val = os.getenv(env_var, "").strip()
        if env_val:
            return _resolve_explicit(env_val, base_root, root_was_explicit)

    candidates = (
        base_root / LOCAL_PROFILE_RELPATH,
        base_root / EXAMPLE_PROFILE_RELPATH,
        base_root / LEGACY_PROFILE_RELPATH,
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate

    searched = ", ".join(_sanitize_path_for_error(p, base_root) for p in candidates)
    raise FileNotFoundError(f"Nenhum arquivo de perfil encontrado em: {searched}")


def load_profile(
    explicit_path: str | Path | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Carrega, adapta (se legado v1) e valida o perfil do candidato."""
    base_root = Path(root) if root is not None else ROOT
    path = resolve_profile_path(explicit_path=explicit_path, root=root)
    display_path = _sanitize_path_for_error(path, base_root)
    try:
        raw_text = path.read_text(encoding="utf-8-sig")
        data = json.loads(raw_text)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProfileValidationError(f"JSON inválido no perfil {display_path}: {exc}") from exc

    if _is_legacy_profile(data):
        data = adapt_legacy_profile(data)

    errors = validate_profile_schema(data)
    if errors:
        detail = "; ".join(errors)
        raise ProfileValidationError(f"Perfil inválido ({display_path}): {detail}")

    return data
