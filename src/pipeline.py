#!/usr/bin/env python3
import csv
import json
import os
import re
import sys
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import Request

_SRC_DIR = str(Path(__file__).resolve().parent)
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from enrichment import safe_urlopen

ROOT = Path(__file__).resolve().parents[1]
PROFILE_PATH = ROOT / "perfil.json"
OUT = ROOT / "output"
DEFAULT_SOURCE = "https://raw.githubusercontent.com/edsonjunioor32/todas-as-vagas/public-data/data/vagas.json"
SOURCE_URL = os.getenv("SOURCE_URL", DEFAULT_SOURCE)
BR_TZ = timezone(timedelta(hours=-3))


def env_int(name, default, minimum=0, maximum=None, *, strict=False):
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError) as exc:
        if strict:
            raise RuntimeError(f"{name} deve ser um número inteiro; recebido: {raw!r}") from exc
        return default
    if value < minimum or (maximum is not None and value > maximum):
        if strict:
            raise RuntimeError(f"{name} fora do intervalo permitido: {value}")
        return default
    return value


MAX_JOBS = env_int("MAX_JOBS", 100, 1, 1000)
MIN_SCORE = env_int("MIN_SCORE", 35, 0, 100)
DEFAULT_MAX_AGE_DAYS = 7
MAX_AGE_DAYS = env_int("MAX_AGE_DAYS", DEFAULT_MAX_AGE_DAYS, 1, 365)
ONLY_REMOTE = os.getenv("ONLY_REMOTE", "true").strip().lower() not in {"0", "false", "no"}

GRANDE_JOAO_PESSOA_CITIES = ("joao pessoa", "cabedelo", "bayeux", "santa rita")

_BR_MARKET_TOKENS = frozenset({"br", "brasil", "brazil"})
_NON_PB_UF_CODES = (
    "ac", "al", "ap", "am", "ba", "ce", "df", "es", "go", "ma", "mt", "ms", "mg",
    "pa", "pr", "pe", "pi", "rj", "rn", "rs", "ro", "rr", "sc", "sp", "se", "to",
)
_NON_PB_STATE_NAMES = (
    "acre", "alagoas", "amapa", "amazonas", "bahia", "ceara", "distrito federal",
    "espirito santo", "goias", "maranhao", "mato grosso", "minas gerais", "parana",
    "pernambuco", "piaui", "rio de janeiro", "rio grande do norte", "rio grande do sul",
    "rondonia", "roraima", "santa catarina", "sao paulo", "sergipe", "tocantins",
)
_FOREIGN_LOCATION_MARKERS = (
    "united states", "estados unidos", "usa", "us only", "eua", "portugal", "lisboa",
    "lisbon", "united kingdom", "great britain", "england", "london", "londres",
    "madrid", "barcelona", "spain", "espanha", "argentina", "buenos aires", "chile",
    "santiago", "colombia", "bogota", "mexico", "canada", "toronto", "germany",
    "alemanha", "berlin", "france", "paris", "ireland", "dublin", "netherlands",
    "amsterdam", "emea", "europe", "europa",
)
_HYBRID_ONSITE_RE = re.compile(
    r"\b(?:hybrid|hibrid\w*|presencial|on[\s-]?site|in[\s-]?person|in[\s-]?office|semi[\s-]?presencial)\b"
)
_NON_PB_UF_SUFFIX_RE = re.compile(
    r"(?:[-,/]\s*|\(\s*)(" + "|".join(_NON_PB_UF_CODES) + r")(?:\s*\)|\s*$|\s*[-,/])"
)
_SANTA_RITA_OTHER_RE = re.compile(r"\bsanta rita\s+(?:do|da|de|d)\b")
_FOREIGN_ISO_SUFFIX_RE = re.compile(
    r"(?:[-,/]\s*|\(\s*)(?:us|uk|pt|ca|de|fr|nl|ie|au|nz|mx|cl|ar|uy)(?:\s*\)|\s*$|\s*[-,/])"
)


def resolve_max_age_days(override=None):
    """Retorna janela temporal (padrao 7d, aceitando 14d via override ou env MAX_AGE_DAYS)."""
    if override is not None:
        try:
            value = int(override)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"max_age_days inválido: {override!r}") from exc
        if value < 1 or value > 365:
            raise ValueError(f"max_age_days fora do intervalo permitido (1..365): {value}")
        return value
    return env_int("MAX_AGE_DAYS", DEFAULT_MAX_AGE_DAYS, 1, 365)


def text(value):
    if value is None:
        return ""
    if isinstance(value, (list, dict)):
        return flatten(value)
    return str(value)


def norm(value):
    value = text(value)
    value = value.lower().strip()
    value = unicodedata.normalize("NFKD", value)
    value = "".join(c for c in value if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", value)


def _to_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "sim", "yes", "y"}
    return False


def _parse_salary(value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        cleaned = value.strip()
        if not cleaned:
            return None
        try:
            return int(cleaned)
        except ValueError:
            try:
                return float(cleaned)
            except ValueError:
                return None
    return None


def is_safe_http_url(url):
    if not isinstance(url, str):
        return False
    cleaned = url.strip()
    if not cleaned or any(ord(ch) < 32 for ch in cleaned):
        return False
    try:
        parsed = urlparse(cleaned)
    except ValueError:
        return False
    return parsed.scheme.lower() in {"http", "https"} and bool(parsed.netloc and parsed.hostname)


def load_json_url(url, timeout=30, max_bytes=120_000_000):
    if not is_safe_http_url(url):
        raise ValueError("Unsafe URL/IP blocked: scheme must be http or https with valid host")
    if max_bytes is None or int(max_bytes) <= 0:
        raise ValueError(f"max_bytes inválido: {max_bytes!r}")
    limit = int(max_bytes)
    req = Request(url, headers={"User-Agent": "agente-vagas-edson/1.1", "Accept": "application/json"})
    with safe_urlopen(req, timeout=timeout) as response:
        content_type = response.headers.get("Content-Type", "")
        payload = response.read(limit + 1)
    if len(payload) > limit:
        raise ValueError(f"Resposta da fonte excedeu o limite de {limit} bytes")
    if not payload:
        raise RuntimeError("Fonte retornou conteúdo vazio")
    try:
        return json.loads(payload.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Fonte não retornou JSON válido (Content-Type: {content_type})") from exc


def decode_snapshot(data):
    if isinstance(data, list):
        return data
    if not isinstance(data, dict):
        raise RuntimeError(f"Snapshot inválido: esperado objeto/lista, recebido {type(data).__name__}")

    for key in ("vagas", "data", "items"):
        value = data.get(key)
        if isinstance(value, list):
            return value

    if isinstance(data.get("jobs"), list):
        return data["jobs"]

    if isinstance(data.get("jobs"), dict) and isinstance(data.get("dict"), dict):
        dictionaries = data.get("dict") or {}
        jobs = data.get("jobs") or {}
        titles = jobs.get("title")
        if not isinstance(titles, list):
            raise RuntimeError("Snapshot compacto sem jobs.title")
        try:
            count = int(data.get("count", len(titles)))
        except (TypeError, ValueError) as exc:
            raise RuntimeError("Snapshot compacto com count inválido") from exc
        if count < 0 or count > len(titles):
            raise RuntimeError(f"Snapshot compacto inconsistente: count={count}, títulos={len(titles)}")

        def arr(name):
            value = jobs.get(name)
            return value if isinstance(value, list) else []

        def at(name, index, default=""):
            values = arr(name)
            return values[index] if index < len(values) else default

        def lookup(name, code):
            values = dictionaries.get(name)
            if not isinstance(values, list):
                return ""
            if isinstance(code, bool) or code is None:
                return ""
            try:
                idx = int(code)
            except (TypeError, ValueError):
                return ""
            return values[idx] if 0 <= idx < len(values) else ""

        def lookup_or_text(dict_name, raw_value):
            if raw_value is None:
                return ""
            if isinstance(raw_value, int) and not isinstance(raw_value, bool):
                if isinstance(dictionaries.get(dict_name), list):
                    return lookup(dict_name, raw_value)
            return text(raw_value)

        def lookup_currency(raw_value):
            if raw_value is None or isinstance(raw_value, bool):
                return ""
            if isinstance(raw_value, str) and not raw_value.strip().isdigit():
                return raw_value.strip()
            return lookup("currency", raw_value)

        output = []
        for index in range(count):
            contracts_raw = text(at("ct", index))
            output.append({
                "title": at("title", index),
                "company": lookup("company", at("cmp", index)),
                "source": lookup("source", at("src", index)),
                "work_model": lookup("work_model", at("wm", index)),
                "city": at("city", index),
                "country": lookup("country", at("co", index)),
                "market": lookup("market", at("mk", index)),
                "published_date": at("pub", index),
                "last_seen_at": at("seen", index),
                "url": at("url", index),
                "skills": at("sk", index),
                "categories": [lookup("area", at("area", index))],
                "seniority": lookup("seniority", at("sen", index)),
                "contract_types": [x.strip() for x in contracts_raw.split(" · ") if x.strip()],
                "description": "",
                "pcd": _to_bool(at("pcd", index, 0)),
                "expires_at": text(at("exp", index, "")),
                "job_status": lookup_or_text("status", at("status", index, "")),
                "vacancy_type": lookup_or_text("type", at("type", index, "")),
                "publication_type": lookup_or_text("publication_type", at("publication_type", index, "")),
                "salary_min": _parse_salary(at("smin", index, None)),
                "salary_max": _parse_salary(at("smax", index, None)),
                "salary_currency": lookup_currency(at("cur", index, None)),
            })
        return output

    raise RuntimeError("Formato de snapshot não reconhecido")


def parse_date(value):
    if not value:
        return None
    raw = text(value).strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        try:
            return datetime.strptime(raw, "%Y-%m-%d").replace(hour=12, tzinfo=BR_TZ)
        except ValueError:
            return None
    raw = raw.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=BR_TZ)
    return dt.astimezone(BR_TZ)


def field(job, *names, default=""):
    for name in names:
        value = job.get(name)
        if value not in (None, "", []):
            return value
    return default


def canonical(job):
    pcd_raw = job.get("pcd") if "pcd" in job else job.get("is_pcd", False)
    return {
        "id": text(field(job, "id", "job_id")),
        "title": text(field(job, "title", "name", "job_title")),
        "company": text(field(job, "company", "company_name")),
        "url": text(field(job, "url", "job_url", "apply_url")),
        "source": text(field(job, "source", "portal")),
        "work_model": text(field(job, "work_model", "workModel", "remote")),
        "city": text(field(job, "city", "location")),
        "state": text(field(job, "state")),
        "country": text(field(job, "country", default="BR")),
        "market": text(field(job, "market", default="BR")),
        "published_date": field(job, "published_date", "publishedAt", "created_at", "date", "last_seen_at"),
        "description": text(field(job, "description", "summary")),
        "skills": field(job, "skills", default=[]),
        "categories": field(job, "categories", "category", default=[]),
        "contract_types": field(job, "contract_types", "contractTypes", default=[]),
        "seniority": text(field(job, "seniority")),
        "pcd": _to_bool(pcd_raw),
        "expires_at": text(field(job, "expires_at", "exp", "expiresAt")),
        "job_status": text(field(job, "job_status", "status")),
        "vacancy_type": text(field(job, "vacancy_type", "type", "vacancyType")),
        "publication_type": text(field(job, "publication_type", "publicationType")),
        "salary_min": _parse_salary(field(job, "salary_min", "smin", "salaryMin", default=None)),
        "salary_max": _parse_salary(field(job, "salary_max", "smax", "salaryMax", default=None)),
        "salary_currency": text(field(job, "salary_currency", "currency", "salaryCurrency")),
    }


def flatten(value):
    if isinstance(value, list):
        return " ".join(text(x) for x in value)
    if isinstance(value, dict):
        return " ".join(f"{k} {text(v)}" for k, v in value.items())
    return str(value or "")


def is_remote(job):
    model = norm(f"{job.get('work_model', '')} {job.get('city', '')}")
    return any(x in model for x in ("remote", "remoto", "home office", "home-office", "anywhere", "totalmente remoto"))


def _ensure_br_tz(dt):
    if dt.tzinfo is None:
        return dt.replace(tzinfo=BR_TZ)
    return dt.astimezone(BR_TZ)


def is_within_window(published, now, max_age_days=DEFAULT_MAX_AGE_DAYS, *, allow_missing=False):
    """Valida janela de 7 dias (padrao) ou 14 dias (fallback explicito)."""
    if max_age_days < 1:
        raise ValueError(f"max_age_days deve ser >= 1; recebido: {max_age_days}")
    if isinstance(published, str):
        published = parse_date(published)
    if published is None:
        return bool(allow_missing)
    now_br = _ensure_br_tz(now)
    pub_br = _ensure_br_tz(published)
    cutoff = now_br - timedelta(days=max_age_days)
    return pub_br >= cutoff


def _is_brazil_eligible(job):
    country_norm = norm(job.get("country", ""))
    market_norm = norm(job.get("market", ""))
    country_tokens = set(re.findall(r"[a-z0-9]+", country_norm))
    market_tokens = set(re.findall(r"[a-z0-9]+", market_norm))

    if country_tokens:
        if not country_tokens.intersection(_BR_MARKET_TOKENS):
            return False
    elif market_tokens:
        if not market_tokens.intersection(_BR_MARKET_TOKENS):
            return False

    location_norm = norm(f"{job.get('city', '')} {job.get('state', '')}")
    if _FOREIGN_ISO_SUFFIX_RE.search(location_norm):
        return False
    for marker in _FOREIGN_LOCATION_MARKERS:
        if re.search(rf"\b{re.escape(marker)}\b", location_norm):
            return False
    return True


def _matches_local_cities(job, local_cities):
    if not _is_brazil_eligible(job):
        return False
    state_norm = norm(job.get("state", ""))
    if state_norm and state_norm not in {"pb", "paraiba"}:
        return False

    city_norm = norm(job.get("city", ""))
    if not city_norm:
        return False

    if _NON_PB_UF_SUFFIX_RE.search(city_norm):
        return False

    for state_name in _NON_PB_STATE_NAMES:
        if re.search(rf"\b{re.escape(state_name)}\b", city_norm):
            return False

    if _SANTA_RITA_OTHER_RE.search(city_norm):
        return False

    for city in local_cities:
        city_key = norm(city)
        if city_key and re.search(rf"\b{re.escape(city_key)}\b", city_norm):
            return True
    return False


def classify_section(job, local_cities=GRANDE_JOAO_PESSOA_CITIES):
    """Retorna 'remoto_br', 'grande_joao_pessoa' ou None (descartar)."""
    if not isinstance(job, dict):
        return None
    if not _is_brazil_eligible(job):
        return None

    work_model_norm = norm(job.get("work_model", ""))
    combined_model = norm(f"{job.get('work_model', '')} {job.get('city', '')}")

    if _HYBRID_ONSITE_RE.search(combined_model):
        return "grande_joao_pessoa" if _matches_local_cities(job, local_cities) else None

    if is_remote(job) or work_model_norm == "true":
        return "remoto_br"

    if _matches_local_cities(job, local_cities):
        return "grande_joao_pessoa"

    return None


_GENERIC_REMOTE_CITY_TOKENS = frozenset({
    "", "br", "bra", "brasil", "brazil", "latam", "america latina",
    "south america", "america do sul", "worldwide", "global", "anywhere",
    "remote", "remoto", "remoto br", "remoto brasil", "home office",
    "home-office", "nao informada", "localizacao nao informada", "100%",
})
_NEGATED_CITY_REMOTE_RE = re.compile(
    r"\b(?:nao\s+(?:e\s+)?remot[ao]|non[\s-]?remote|not\s+remote|sem\s+remoto)\b"
)
_GENERIC_OR_REMOTE_CITY_SUBSTRINGS = (
    "home office",
    "home-office",
    "remoto",
    "remote",
    "anywhere",
    "localizacao nao informada",
    "nao informada",
)
_AUTHORITATIVE_REMOTE_METHODS = frozenset({
    "inhire-api",
    "json-ld",
    "json",
    "gupy-api",
    "greenhouse-api",
})


def is_linkedin_job(job):
    """Identifica vagas do LinkedIn por fonte ou hostname/path canônicos."""
    if not isinstance(job, dict):
        return False
    src_norm = norm(job.get("source") or "")
    if src_norm in {"linkedin", "jobspy_linkedin"}:
        return True
    raw_url = str(job.get("url") or job.get("raw_url") or "").strip()
    if not raw_url:
        return False
    try:
        parsed = urlparse(raw_url)
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    if host == "linkedin.com" or host.endswith(".linkedin.com"):
        return "/jobs/" in (parsed.path or "").lower()
    return False


def _is_generic_or_remote_city(city_norm):
    val = norm(city_norm)
    if _NEGATED_CITY_REMOTE_RE.search(val):
        return False
    if val in _GENERIC_REMOTE_CITY_TOKENS:
        return True
    return any(tok in val for tok in _GENERIC_OR_REMOTE_CITY_SUBSTRINGS)


_REMOTE_BENEFIT_PHRASE_RE = re.compile(
    r"\b(?:auxilio|ajuda\s+de\s+custo|beneficio(?:s)?|vale)(?:\s+[a-z0-9]+){0,2}\s+(?:para\s+|de\s+)?(?:trabalho\s+remoto|home\s*-?\s*office|remoto)\b"
)
_NEGATED_REMOTE_CLAIM_RE = re.compile(
    r"\b(?:nao\s+(?:e|eh|sera|somos|atuamos|trabalha(?:mos)?)\s+(?:100%\s*|totalmente\s+)?(?:remot[ao]|home\s*-?\s*office|telecommute|work\s+from\s+anywhere)|"
    r"not\s+(?:a\s+)?(?:fully\s+)?remote|no\s+remote)\b"
)
_DESC_HYBRID_CONFLICT_RE = re.compile(
    r"\b(?:modelo\s+(?:de\s+trabalho\s+)?(?:hibrid\w*|presencial)|atuacao\s+(?:hibrid\w*|presencial)|"
    r"regime\s+(?:hibrid\w*|presencial)|vaga\s+(?:hibrid\w*|presencial)|trabalho\s+presencial|"
    r"hybrid\s+(?:model|role|work|position)|on[\s-]?site\s+(?:only|role|position))\b"
)
_UNEQUIVOCAL_REMOTE_CLAIM_RE = re.compile(
    r"\b(?:100%\s*remot[ao]|totalmente\s+remot[ao]|full(?:y)?\s+remote|work\s+from\s+anywhere|telecommute|"
    r"modelo\s+(?:de\s+trabalho\s+)?(?:100%\s*)?remot[ao]|regime\s+(?:de\s+trabalho\s+)?(?:100%\s*)?remot[ao]|"
    r"atuacao\s+(?:100%\s*)?remot[ao]|trabalho\s+(?:100%\s*)?remot[ao]|vaga\s+(?:100%\s*)?remot[ao]|"
    r"remoto\s+(?:br|brasil|brazil)|remote\s*[-–—|/]\s*(?:br|brazil|latam|not\s+hybrid)|"
    r"modalidade\s*:\s*remot[ao]|formato\s+(?:100%\s*)?remot[ao]|local\s*:\s*home\s*-?\s*office|"
    r"liberdade\s+do\s+trabalho\s+remoto)\b|"
    r"\(\s*100%\s*remot[ao]\s*\)|\(\s*remot[ao]\s*\)|\|\s*remot[ao]\b"
)


def _has_unequivocal_remote_text(title, description):
    for raw in (title, description):
        txt = norm(raw)
        if not txt:
            continue
        if _DESC_HYBRID_CONFLICT_RE.search(_NEGATED_REMOTE_CLAIM_RE.sub(" ", txt)):
            return False
    for raw in (title, description):
        txt = norm(raw)
        if not txt:
            continue
        cleaned = _REMOTE_BENEFIT_PHRASE_RE.sub(" ", txt)
        cleaned = _NEGATED_REMOTE_CLAIM_RE.sub(" ", cleaned)
        if _UNEQUIVOCAL_REMOTE_CLAIM_RE.search(cleaned):
            return True
    return False


def has_verified_remote_modality(job):
    """Retorna True somente se a vaga tem modalidade remota verificada ou texto inequívoco 100% remoto."""
    if not isinstance(job, dict):
        return False
    liveness = norm(job.get("liveness_status") or "")
    if liveness == "cached":
        return False
    if not _is_brazil_eligible(job):
        return False

    wm_raw = str(job.get("work_model") or "").strip()
    wm_norm = norm(wm_raw)
    city_norm = norm(job.get("city") or "")

    if wm_norm and _HYBRID_ONSITE_RE.search(wm_norm):
        return False
    if city_norm and _HYBRID_ONSITE_RE.search(city_norm):
        return False

    if _has_unequivocal_remote_text(job.get("title") or "", job.get("description") or ""):
        return True

    structured_remote = bool(wm_norm and is_remote({"work_model": wm_raw, "city": ""}))
    if not structured_remote:
        return False

    desc_len = len(str(job.get("description") or "").strip())
    source_norm = norm(job.get("source") or "")
    confirmed_flag = bool(job.get("modality_confirmed_by_source"))
    is_generic_city = _is_generic_or_remote_city(city_norm)
    is_linkedin = is_linkedin_job(job)

    if not is_generic_city:
        if liveness not in {"alive", "active", "ativa"}:
            return False
        if not confirmed_flag:
            return False
        if source_norm == "remotar":
            return False
        return True

    if desc_len == 0 and (liveness not in {"alive", "active", "ativa"} or source_norm in {"remotar", "himalayas"}):
        return False

    if liveness in {"alive", "active", "ativa"}:
        return True

    if desc_len < 120:
        return False
    if is_linkedin or source_norm in {"remotar", "himalayas", "indeed_zohorecruit_live"}:
        return False
    return True


def resolve_display_section(job, local_cities=GRANDE_JOAO_PESSOA_CITIES):
    """Retorna 'grande_joao_pessoa', 'remoto_br' ou 'unknown' ('Desconhecida' na UI) para exibição segura."""
    if not isinstance(job, dict):
        return "unknown"
    raw_sec = norm(job.get("section") or "")
    state_norm = norm(job.get("state") or "")
    wm_norm = norm(job.get("work_model") or "")
    local_pb_match = _matches_local_cities(job, local_cities) or (
        raw_sec == "grande_joao_pessoa"
        and not str(job.get("city") or "").strip()
        and state_norm in {"", "pb", "paraiba"}
    )
    if wm_norm and _HYBRID_ONSITE_RE.search(wm_norm):
        return "grande_joao_pessoa" if local_pb_match else "unknown"
    if has_verified_remote_modality(job):
        return "remoto_br"
    if local_pb_match:
        return "grande_joao_pessoa"
    return "unknown"


def score_job(job, profile):
    title = norm(job["title"])
    body = norm(" ".join([
        job["title"], job["company"], job["description"], job["work_model"],
        job["city"], job["seniority"], flatten(job["skills"]), flatten(job["categories"]),
        flatten(job["contract_types"]),
    ]))
    score = 0
    reasons = []

    title_hits = [x for x in profile["titulos_prioritarios"] if norm(x) in title]
    if title_hits:
        score += min(38, 18 + 5 * len(title_hits))
        reasons.append("cargo aderente: " + ", ".join(title_hits[:3]))

    skill_hits = [x for x in profile["competencias_prioritarias"] if norm(x) in body]
    if skill_hits:
        score += min(35, 4 * len(skill_hits))
        reasons.append("competências: " + ", ".join(skill_hits[:6]))

    segment_hits = [x for x in profile["segmentos_prioritarios"] if norm(x) in body]
    if segment_hits:
        score += min(15, 5 * len(segment_hits))
        reasons.append("segmento: " + ", ".join(segment_hits[:3]))

    if is_remote(job):
        score += 15
        reasons.append("trabalho remoto")
    else:
        model = norm(f"{job['work_model']} {job['city']}")
        if "hibr" in model or "hybrid" in model:
            score -= 15
            reasons.append("modelo híbrido")
        elif any(x in model for x in ("presencial", "on-site", "onsite")):
            score -= 30
            reasons.append("modelo presencial")

    penalties = [x for x in profile["penalizar"] if norm(x) in body]
    if penalties:
        score -= min(35, 10 * len(penalties))
        reasons.append("penalidades: " + ", ".join(penalties[:3]))

    if "customer success" in title and not any(
        token in body for token in ("api", "integr", "technical", "tecnico", "técnico", "sql", "b2b", "pagament", "payment")
    ):
        score -= 12
        reasons.append("CS sem sinal técnico forte")

    if any(x in title for x in ("estagio", "estágio", "trainee", "aprendiz")):
        score -= 30

    return max(0, min(100, score)), reasons


def main():
    profile = json.loads(PROFILE_PATH.read_text(encoding="utf-8"))
    required_profile_keys = {"titulos_prioritarios", "competencias_prioritarias", "segmentos_prioritarios", "penalizar"}
    missing = required_profile_keys.difference(profile)
    if missing:
        raise RuntimeError("Perfil incompleto; faltam: " + ", ".join(sorted(missing)))

    print(f"Fonte: {SOURCE_URL}")
    raw = decode_snapshot(load_json_url(SOURCE_URL))
    if not raw:
        raise RuntimeError("Fonte decodificada sem vagas")

    print(f"Vagas recebidas da fonte: {len(raw)}")
    now = datetime.now(BR_TZ)
    cutoff = now - timedelta(days=MAX_AGE_DAYS)
    unique = {}

    for source_job in raw:
        if not isinstance(source_job, dict):
            continue
        job = canonical(source_job)
        if not job["title"] or not is_safe_http_url(job["url"]):
            continue

        market = norm(f"{job['market']} {job['country']}")
        if market and not any(x in market for x in ("br", "brasil", "brazil")):
            continue
        if ONLY_REMOTE and not is_remote(job):
            continue

        published = parse_date(job["published_date"])
        if published and published > now + timedelta(minutes=5):
            published = now
        if published and published < cutoff:
            continue

        job["published_at_br"] = published.isoformat() if published else ""
        job["score"], job["reasons"] = score_job(job, profile)
        if job["score"] < MIN_SCORE:
            continue

        key = norm(job["url"]) or f"{norm(job['title'])}|{norm(job['company'])}"
        current = unique.get(key)
        if not current or job["score"] > current["score"]:
            unique[key] = job

    jobs = list(unique.values())
    jobs.sort(key=lambda j: (j["score"], j["published_at_br"]), reverse=True)
    jobs = jobs[:MAX_JOBS]

    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "vagas_ranqueadas.json").write_text(
        json.dumps({"generated_at": now.isoformat(), "count": len(jobs), "jobs": jobs}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )

    columns = ["score", "published_at_br", "title", "company", "work_model", "city", "source", "url", "reasons"]
    with (OUT / "vagas_ranqueadas.csv").open("w", encoding="utf-8-sig", newline="") as fp:
        writer = csv.DictWriter(fp, fieldnames=columns, extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        for job in jobs:
            row = dict(job)
            row["reasons"] = " | ".join(job["reasons"])
            writer.writerow(row)

    lines = [f"# Vagas priorizadas — {now.strftime('%d/%m/%Y %H:%M')} (UTC-3)", "", f"Total: **{len(jobs)}**", ""]
    for idx, job in enumerate(jobs[:30], 1):
        lines += [
            f"## {idx}. {job['title']} — {job['company']} ({job['score']}%)",
            f"- Modelo/local: {job['work_model'] or 'não informado'} · {job['city'] or 'não informado'}",
            f"- Fonte: {job['source'] or 'não informada'}",
            f"- Publicação: {job['published_at_br'] or 'não informada'}",
            f"- Motivos: {'; '.join(job['reasons'])}",
            f"- Link: {job['url']}", "",
        ]
    (OUT / "resumo.md").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(f"Pipeline concluído: {len(jobs)} vagas com score >= {MIN_SCORE}.")


if __name__ == "__main__":
    main()
