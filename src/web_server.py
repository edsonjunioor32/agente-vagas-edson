#!/usr/bin/env python3
"""Servidor Web privado, seguro e sem dependencias externas do Radar v3."""

from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import hmac
import ipaddress
import json
import mimetypes
import os
import re
import secrets
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import unicodedata
from collections import deque
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, unquote, urlsplit

SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import dedup_store
import hard_gate
import pipeline
import profile_loader
import semantic_evaluator

ROOT = Path(__file__).resolve().parents[1]
BR_TZ = timezone(timedelta(hours=-3))

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8096
DEFAULT_GEMINI_MODEL = semantic_evaluator.DEFAULT_GEMINI_MODEL
FORBIDDEN_LEGACY_MODEL_PREFIXES = semantic_evaluator.FORBIDDEN_LEGACY_MODEL_PREFIXES

LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})
LOOPBACK_PEERS: frozenset[str] = frozenset({"127.0.0.1", "::1", "::ffff:127.0.0.1"})


def _passes_display_modality_gate(item: dict[str, Any]) -> bool:
    """Barra vagas híbridas/presenciais fora da Grande João Pessoa ou reprovadas no Hard Gate."""
    raw_sec = pipeline.norm(item.get("section") or "")
    state_norm = pipeline.norm(item.get("state") or "")
    if raw_sec == "grande_joao_pessoa" and (
        pipeline._matches_local_cities(item, pipeline.GRANDE_JOAO_PESSOA_CITIES)
        or (not str(item.get("city") or "").strip() and state_norm in {"", "pb", "paraiba"})
    ):
        effective_sec: str | None = "grande_joao_pessoa"
    elif raw_sec == "remoto_br" or pipeline.is_remote(item):
        effective_sec = "remoto_br"
    else:
        effective_sec = None

    # Fast-path seguro: vagas abaixo de 55 já validadas na versão vigente checam metadados;
    # >= 55, LinkedIn, JSON latest, ou versões antigas passam pelo Hard Gate completo.
    score_val = int(item.get("score") or 0)
    sv = str(item.get("scoring_version") or "").strip()
    if sv == dedup_store.CURRENT_SCORING_VERSION and score_val < 55 and not pipeline.is_linkedin_job(item):
        wm_norm = pipeline.norm(item.get("work_model") or "")
        if wm_norm and pipeline._HYBRID_ONSITE_RE.search(wm_norm) and effective_sec != "grande_joao_pessoa":
            return False
        if effective_sec is None and (wm_norm or str(item.get("city") or "").strip()):
            return pipeline.classify_section(item) is not None
        return True

    gate_res = hard_gate.evaluate_hard_gate(item, section=effective_sec)
    return bool(gate_res.passed)


def _apply_display_section(item: dict[str, Any]) -> None:
    resolved_section = pipeline.resolve_display_section(item)
    item["section"] = resolved_section
    item["modality_verified"] = resolved_section != "unknown"

ALLOWED_CONNECTORS: tuple[str, ...] = (
    "gupy_mcp",
    "ats_watchlist",
    "remotar",
    "jobspy",
    "devops_brasil",
)
ALLOWED_CONNECTORS_SET: frozenset[str] = frozenset(ALLOWED_CONNECTORS)
DEFAULT_RUN_CONNECTORS: tuple[str, ...] = (
    "gupy_mcp",
    "ats_watchlist",
    "remotar",
    "jobspy",
)

SESSION_COOKIE_NAME = "radar_session"
SESSION_TTL_SECONDS = 86400
MAX_JSON_BODY_BYTES = 64 * 1024
LOGIN_RATE_LIMIT_MAX_FAILURES = 5
LOGIN_RATE_LIMIT_WINDOW_SECONDS = 15 * 60
MAX_TRACKED_IPS = 4096
LOGIN_SEMAPHORE_LIMIT = 2
MAX_RUN_LOG_LINES = 300
MAX_RUN_LOG_LINE_CHARS = 4096
MAX_RUN_LOG_BYTES = 5 * 1024 * 1024
MAX_RUN_HISTORY = 30

SCRYPT_N = 16384
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32

GEMINI_MODEL_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{2,63}$")
RUN_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{4,64}$")

CSP_HEADER = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "font-src 'self' data:; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)

_FORBIDDEN_DATA_DIRS: tuple[Path, ...] = (
    ROOT / "docs",
    ROOT / "web",
    ROOT / ".git",
)

_MIME_TYPES: dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".txt": "text/plain; charset=utf-8",
}

_PII_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PII_PHONE_RE = re.compile(
    r"(?:\+55[\s-]*\(?\d{2}\)?[\s-]*9?\d{4}[-\s]?\d{4}"
    r"|\(\d{2}\)\s*9?\d{4}[-\s]?\d{4}"
    r"|\b[1-9]\d\s+9\d{4}[-\s]?\d{4}\b"
    r"|\bwa\.me/\d{8,15}\b)",
    re.IGNORECASE,
)
_PII_CPF_RE = re.compile(r"\b\d{3}\.\d{3}\.\d{3}-\d{2}\b")
_PII_WIN_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_])[A-Za-z]:(?:"
    r"\\{1,2}(?:(?:[^\\/\r\n'\"<>|:;,]+\\{1,2})+[^\s'\"<>|;,]*|[^\s'\"<>|;,]+)"
    r"|/(?:(?:[^\\/\r\n'\"<>|:;,]+/)+[^\s'\"<>|;,]*|[^\s'\"<>|;,]+)"
    r")"
)
_PII_UNIX_HOME_RE = re.compile(r"(?<![A-Za-z0-9_:/.-])/(?:home|Users)/[^\s'\"<>`]+")
_LOG_UNIX_ABS_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_:/.-])/(?:home|Users|opt|etc|var|root|srv|tmp|mnt|usr|private)/[^\s'\"<>`]+"
)
_LOG_GOOGLE_API_KEY_RE = re.compile(r"(?<![A-Za-z0-9_])AI" + r"za[0-9A-Za-z\-_]{20,}")
_LOG_BEARER_RE = re.compile(r"\b(Bearer\s+)[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE)
_LOG_KV_SECRET_RE = re.compile(
    r"(\b(?:api[_-]?key|access[_-]?token|auth[_-]?token|x-goog-api-key|key|token)\s*[=:]\s*)([^\s&'\"`,;)}\]]+)",
    re.IGNORECASE,
)
_LOG_OTHER_TOKENS_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:"
    + "gh" + r"[pousr]_[0-9A-Za-z]{20,}"
    + r"|github_" + r"pat_[0-9A-Za-z_]{20,}"
    + r"|sk" + r"-(?:ant-|proj-|svcacct-)?[0-9A-Za-z_-]{20,}"
    + r"|nv" + r"api-[0-9A-Za-z_-]{20,}"
    + r")"
)


def _now_iso() -> str:
    return datetime.now(BR_TZ).isoformat(timespec="seconds")


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(token: str) -> bytes:
    padding = "=" * ((-len(token)) % 4)
    return base64.urlsafe_b64decode((token + padding).encode("ascii"))


def _norm_search_text(value: Any) -> str:
    cleaned = str(value or "").strip().lower()
    if not cleaned:
        return ""
    decomposed = unicodedata.normalize("NFKD", cleaned)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def _sanitize_profile_text(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    text = _PII_EMAIL_RE.sub("[redacted]", text)
    text = _PII_PHONE_RE.sub("[redacted]", text)
    text = _PII_CPF_RE.sub("[redacted]", text)
    text = _PII_WIN_PATH_RE.sub("[redacted]", text)
    text = _PII_UNIX_HOME_RE.sub("[redacted]", text)
    return text


def _sanitize_log_line(raw_line: str) -> str:
    """Redige segredos, caminhos do host e PII de linhas de log e aplica teto de tamanho."""
    text = str(raw_line or "").rstrip("\r\n")
    if not text:
        return ""
    if len(text) > MAX_RUN_LOG_LINE_CHARS * 2:
        text = text[: MAX_RUN_LOG_LINE_CHARS * 2]

    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    if gemini_key:
        text = text.replace(gemini_key, "[redacted-secret]")

    text = _LOG_GOOGLE_API_KEY_RE.sub("[redacted-secret]", text)
    text = _LOG_OTHER_TOKENS_RE.sub("[redacted-secret]", text)
    text = _LOG_BEARER_RE.sub(r"\1[redacted-secret]", text)
    text = _LOG_KV_SECRET_RE.sub(r"\1[redacted-secret]", text)
    text = _PII_WIN_PATH_RE.sub("[redacted]", text)
    text = _LOG_UNIX_ABS_PATH_RE.sub("[redacted]", text)

    try:
        home_path = Path.home()
        home_candidates = (str(home_path), home_path.as_posix())
    except Exception:
        home_candidates = ()
    for host_path in (*home_candidates, str(ROOT), ROOT.as_posix()):
        if host_path and len(host_path) >= 4:
            text = text.replace(host_path, "[redacted]")

    text = _PII_EMAIL_RE.sub("[redacted]", text)
    text = _PII_PHONE_RE.sub("[redacted]", text)
    text = _PII_CPF_RE.sub("[redacted]", text)

    if len(text) > MAX_RUN_LOG_LINE_CHARS:
        suffix = "...[truncated]"
        text = text[: MAX_RUN_LOG_LINE_CHARS - len(suffix)] + suffix
    return text


def _extract_host_without_port(raw_host: str) -> str | None:
    host = str(raw_host or "").strip()
    if not host:
        return None
    if host.startswith("["):
        end_bracket = host.find("]")
        if end_bracket == -1:
            return None
        inner = host[1:end_bracket]
        rest = host[end_bracket + 1 :]
        if rest:
            if not rest.startswith(":") or not rest[1:].isdigit():
                return None
        return inner.lower()
    if host.count(":") == 1:
        hostname, port_str = host.rsplit(":", 1)
        if not port_str.isdigit():
            return None
        return hostname.lower()
    return host.lower()


def _is_within_protected_dir(candidate: Path, protected: Path) -> bool:
    cand_norm = Path(os.path.normcase(str(candidate.resolve(strict=False))))
    prot_norm = Path(os.path.normcase(str(protected.resolve(strict=False))))
    return cand_norm == prot_norm or cand_norm.is_relative_to(prot_norm)


def _validate_non_protected_path(path: Path, label: str) -> Path:
    for protected in _FORBIDDEN_DATA_DIRS:
        if _is_within_protected_dir(path, protected):
            raise ValueError(
                f"Caminho {label} proibido dentro de diretorio protegido ({protected.name}/)."
            )
    return path


def is_loopback_host(host: str) -> bool:
    cleaned = str(host or "").strip().lower()
    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1]
    return cleaned in LOOPBACK_HOSTS


def _atomic_write_text(path: Path, content: str, *, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.parent / f".{path.name}.{secrets.token_hex(6)}.tmp"
    try:
        if mode is not None and os.name != "nt":
            fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
            try:
                fp = os.fdopen(fd, "w", encoding="utf-8", newline="\n")
            except Exception:
                os.close(fd)
                raise
            with fp:
                fp.write(content)
            try:
                os.chmod(tmp_path, mode)
            except OSError:
                pass
        else:
            tmp_path.write_text(content, encoding="utf-8", newline="\n")

        os.replace(str(tmp_path), str(path))
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    if mode is not None and os.name != "nt":
        try:
            os.chmod(path, mode)
        except OSError:
            pass


def _hash_password_scrypt(
    password: str,
    salt: bytes,
    *,
    n: int = SCRYPT_N,
    r: int = SCRYPT_R,
    p: int = SCRYPT_P,
    dklen: int = SCRYPT_DKLEN,
) -> bytes:
    return hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=n,
        r=r,
        p=p,
        dklen=dklen,
    )


def save_credentials(auth_file: str | Path, username: str, password: str) -> dict[str, str]:
    """Cria ou atualiza auth.json com scrypt e session_secret aleatorio (0o600 em POSIX)."""
    clean_user = str(username or "").strip()
    if not clean_user or len(clean_user) > 64:
        raise ValueError("Usuario deve ter entre 1 e 64 caracteres.")
    if not isinstance(password, str) or not password:
        raise ValueError("Senha nao pode ser vazia.")

    auth_path = _validate_non_protected_path(Path(auth_file), "--auth-file")
    salt = secrets.token_bytes(16)
    pwd_hash = _hash_password_scrypt(password, salt)
    session_secret = secrets.token_bytes(32)

    record = {
        "username": clean_user,
        "salt_b64": base64.b64encode(salt).decode("ascii"),
        "password_hash_b64": base64.b64encode(pwd_hash).decode("ascii"),
        "session_secret_b64": base64.b64encode(session_secret).decode("ascii"),
        "kdf": {
            "name": "scrypt",
            "n": SCRYPT_N,
            "r": SCRYPT_R,
            "p": SCRYPT_P,
            "dklen": SCRYPT_DKLEN,
        },
        "updated_at": _now_iso(),
    }
    serialized = json.dumps(record, ensure_ascii=False, indent=2) + "\n"
    _atomic_write_text(auth_path, serialized, mode=0o600)
    return {"username": clean_user, "updated_at": record["updated_at"]}


class LoginRateLimiter:
    """Rate limiter por IP em janela deslizante com reserva atomica anti-TOCTOU e teto de RAM."""

    MAX_TRACKED_IPS = MAX_TRACKED_IPS

    def __init__(
        self,
        *,
        max_failures: int = LOGIN_RATE_LIMIT_MAX_FAILURES,
        window_seconds: int = LOGIN_RATE_LIMIT_WINDOW_SECONDS,
        max_tracked_ips: int = MAX_TRACKED_IPS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._max_failures = int(max_failures)
        self._window_seconds = float(window_seconds)
        self._max_tracked_ips = max(1, int(max_tracked_ips))
        self._clock = clock
        self._lock = threading.Lock()
        self._failures: dict[str, deque[float]] = {}
        self._in_flight: dict[str, int] = {}

    def _prune_locked(self, ip: str, now: float) -> deque[float]:
        bucket = self._failures.get(ip)
        if bucket is None:
            return deque()
        cutoff = now - self._window_seconds
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if not bucket:
            self._failures.pop(ip, None)
        return bucket

    def _prune_all_locked(self, now: float) -> None:
        cutoff = now - self._window_seconds
        stale_ips: list[str] = []
        for tracked_ip, bucket in self._failures.items():
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if not bucket:
                stale_ips.append(tracked_ip)
        for tracked_ip in stale_ips:
            self._failures.pop(tracked_ip, None)

    def _ensure_capacity_locked(self, ip: str, now: float) -> None:
        if ip in self._failures or len(self._failures) < self._max_tracked_ips:
            return
        self._prune_all_locked(now)
        while len(self._failures) >= self._max_tracked_ips:
            evict_ip = next(
                (k for k in self._failures if self._in_flight.get(k, 0) == 0),
                next(iter(self._failures)),
            )
            self._failures.pop(evict_ip, None)

    def _record_failure_locked(self, ip: str, now: float) -> int:
        bucket = self._prune_locked(ip, now)
        if ip not in self._failures:
            self._ensure_capacity_locked(ip, now)
            bucket = deque()
            self._failures[ip] = bucket
        else:
            # Mantem ordem LRU para expurgo deterministico sob teto de IPs
            bucket = self._failures.pop(ip)
            self._failures[ip] = bucket
        bucket.append(now)
        return len(bucket)

    def is_limited(self, ip: str) -> tuple[bool, int]:
        now = self._clock()
        with self._lock:
            bucket = self._prune_locked(ip, now)
            in_flight = self._in_flight.get(ip, 0)
            if len(bucket) + in_flight >= self._max_failures:
                if bucket:
                    retry_after = max(1, int(self._window_seconds - (now - bucket[0])))
                else:
                    retry_after = 5
                return True, retry_after
            return False, 0

    def try_reserve(self, ip: str) -> tuple[bool, int]:
        """Reserva atomicamente uma tentativa de verificacao para fechar TOCTOU sob rajada."""
        now = self._clock()
        with self._lock:
            bucket = self._prune_locked(ip, now)
            in_flight = self._in_flight.get(ip, 0)
            if len(bucket) + in_flight >= self._max_failures:
                if bucket:
                    retry_after = max(1, int(self._window_seconds - (now - bucket[0])))
                else:
                    retry_after = 5
                return False, retry_after
            self._in_flight[ip] = in_flight + 1
            return True, 0

    def complete_attempt(self, ip: str, *, outcome: str) -> int:
        """Finaliza reserva atomica: outcome in {'succeeded', 'failed', 'aborted'}."""
        now = self._clock()
        with self._lock:
            remaining = self._in_flight.get(ip, 0) - 1
            if remaining > 0:
                self._in_flight[ip] = remaining
            else:
                self._in_flight.pop(ip, None)

            if outcome == "succeeded":
                self._failures.pop(ip, None)
                return 0
            if outcome == "failed":
                return self._record_failure_locked(ip, now)
            return len(self._prune_locked(ip, now))

    def record_failure(self, ip: str) -> int:
        now = self._clock()
        with self._lock:
            return self._record_failure_locked(ip, now)

    def reset(self, ip: str) -> None:
        with self._lock:
            self._failures.pop(ip, None)


class AuthManager:
    """Autenticacao por scrypt + sessoes stateless assinadas com HMAC-SHA256."""

    def __init__(
        self,
        auth_file: Path,
        *,
        no_auth: bool = False,
        session_ttl: int = SESSION_TTL_SECONDS,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.auth_file = Path(auth_file)
        self.no_auth = bool(no_auth)
        self.session_ttl = int(session_ttl)
        self._clock = clock
        self._lock = threading.Lock()
        self._cached_mtime: float | None = None
        self._cached_data: dict[str, Any] | None = None
        self._no_auth_csrf = secrets.token_urlsafe(24)

    @property
    def auth_enabled(self) -> bool:
        return not self.no_auth

    @property
    def no_auth_csrf_token(self) -> str:
        return self._no_auth_csrf

    def _load_config(self) -> dict[str, Any] | None:
        with self._lock:
            if not self.auth_file.is_file():
                self._cached_mtime = None
                self._cached_data = None
                return None
            try:
                stat = self.auth_file.stat()
            except OSError:
                return None
            if self._cached_data is not None and self._cached_mtime == stat.st_mtime:
                return self._cached_data
            try:
                raw = json.loads(self.auth_file.read_text(encoding="utf-8"))
                username = str(raw["username"])
                salt = base64.b64decode(raw["salt_b64"])
                pwd_hash = base64.b64decode(raw["password_hash_b64"])
                session_secret = base64.b64decode(raw["session_secret_b64"])
                kdf = raw.get("kdf") if isinstance(raw.get("kdf"), dict) else {}
                parsed = {
                    "username": username,
                    "salt": salt,
                    "password_hash": pwd_hash,
                    "session_secret": session_secret,
                    "n": int(kdf.get("n") or SCRYPT_N),
                    "r": int(kdf.get("r") or SCRYPT_R),
                    "p": int(kdf.get("p") or SCRYPT_P),
                    "dklen": int(kdf.get("dklen") or len(pwd_hash) or SCRYPT_DKLEN),
                }
            except Exception:
                return None
            self._cached_mtime = stat.st_mtime
            self._cached_data = parsed
            return parsed

    def is_configured(self) -> bool:
        if self.no_auth:
            return True
        return self._load_config() is not None

    def verify_credentials(self, username: str, password: str) -> tuple[bool, str]:
        cfg = self._load_config()
        if cfg is None:
            return False, "auth_not_configured"
        submitted_user = str(username or "").strip()
        submitted_pass = str(password or "")
        computed = _hash_password_scrypt(
            submitted_pass,
            cfg["salt"],
            n=cfg["n"],
            r=cfg["r"],
            p=cfg["p"],
            dklen=cfg["dklen"],
        )
        user_ok = hmac.compare_digest(
            submitted_user.encode("utf-8"),
            cfg["username"].encode("utf-8"),
        )
        pass_ok = hmac.compare_digest(computed, cfg["password_hash"])
        if user_ok and pass_ok:
            return True, cfg["username"]
        return False, "invalid_credentials"

    def issue_session(self, username: str) -> tuple[str, str]:
        cfg = self._load_config()
        if cfg is None:
            raise RuntimeError("Arquivo de credenciais nao configurado.")
        csrf_token = secrets.token_urlsafe(24)
        payload = {
            "u": username,
            "exp": int(self._clock()) + self.session_ttl,
            "csrf": csrf_token,
        }
        payload_bytes = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        payload_b64 = _b64url_encode(payload_bytes)
        sig = hmac.new(
            cfg["session_secret"],
            payload_b64.encode("ascii"),
            hashlib.sha256,
        ).digest()
        sig_b64 = _b64url_encode(sig)
        return f"{payload_b64}.{sig_b64}", csrf_token

    def verify_session(self, token: str) -> dict[str, Any] | None:
        if not token or "." not in token:
            return None
        parts = token.split(".")
        if len(parts) != 2:
            return None
        payload_b64, sig_b64 = parts
        if not payload_b64 or not sig_b64:
            return None
        if not payload_b64.isascii() or not sig_b64.isascii():
            return None

        cfg = self._load_config()
        if cfg is None:
            return None

        expected_sig = hmac.new(
            cfg["session_secret"],
            payload_b64.encode("utf-8"),
            hashlib.sha256,
        ).digest()
        expected_sig_b64 = _b64url_encode(expected_sig)
        if not hmac.compare_digest(expected_sig_b64.encode("utf-8"), sig_b64.encode("utf-8")):
            return None

        try:
            payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
        except Exception:
            return None
        if not isinstance(payload, dict):
            return None

        u = payload.get("u")
        exp = payload.get("exp")
        csrf = payload.get("csrf")
        if not isinstance(u, str) or not u:
            return None
        if not hmac.compare_digest(u.encode("utf-8"), cfg["username"].encode("utf-8")):
            return None
        if not isinstance(csrf, str) or not csrf:
            return None
        if not isinstance(exp, (int, float)) or isinstance(exp, bool):
            return None
        if float(exp) <= self._clock():
            return None
        return {"u": u, "exp": int(exp), "csrf": csrf}


def _parse_int_field(
    data: dict[str, Any],
    field: str,
    default: int,
    minimum: int,
    maximum: int,
) -> int:
    if field not in data or data[field] is None:
        return default
    raw = data[field]
    if isinstance(raw, bool):
        raise ValueError(f"Campo '{field}' deve ser inteiro entre {minimum} e {maximum}.")
    try:
        val = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Campo '{field}' deve ser inteiro entre {minimum} e {maximum}.") from exc
    if val < minimum or val > maximum:
        raise ValueError(f"Campo '{field}' fora do intervalo permitido ({minimum}..{maximum}).")
    return val


def _parse_bool_field(data: dict[str, Any], field: str, default: bool) -> bool:
    if field not in data or data[field] is None:
        return default
    raw = data[field]
    if isinstance(raw, bool):
        return raw
    raise ValueError(f"Campo '{field}' deve ser booleano.")


def validate_run_params(body: dict[str, Any]) -> dict[str, Any]:
    """Valida e normaliza parametros para disparo do pipeline v3."""
    if not isinstance(body, dict):
        raise ValueError("Payload JSON deve ser um objeto.")

    max_age_days = _parse_int_field(body, "max_age_days", 7, 1, 30)
    min_score = _parse_int_field(body, "min_score", 70, 0, 100)
    enable_semantic = _parse_bool_field(body, "enable_semantic", True)
    semantic_limit = _parse_int_field(body, "semantic_limit", 12, 0, 30)
    semantic_workers = _parse_int_field(body, "semantic_workers", 4, 1, 6)
    persist_observations = _parse_bool_field(body, "persist_observations", True)

    if "connectors" not in body or body["connectors"] is None:
        connectors = list(DEFAULT_RUN_CONNECTORS)
    else:
        raw_conn = body["connectors"]
        if not isinstance(raw_conn, list):
            raise ValueError("Campo 'connectors' deve ser uma lista de strings.")
        connectors = []
        for item in raw_conn:
            if not isinstance(item, str):
                raise ValueError("Cada item em 'connectors' deve ser string.")
            cleaned = item.strip().lower()
            if cleaned not in ALLOWED_CONNECTORS_SET:
                raise ValueError(
                    f"Conector invalido: {item!r}. Permitidos: {', '.join(ALLOWED_CONNECTORS)}."
                )
            if cleaned not in connectors:
                connectors.append(cleaned)

    raw_model_provided = (
        "gemini_model" in body
        and body["gemini_model"] is not None
        and str(body["gemini_model"]).strip() != ""
    )
    default_model = os.getenv("GEMINI_MODEL", "").strip() or DEFAULT_GEMINI_MODEL
    if not raw_model_provided:
        gemini_model = default_model
    else:
        raw_model = body["gemini_model"]
        if not isinstance(raw_model, str):
            raise ValueError("Campo 'gemini_model' deve ser string.")
        gemini_model = raw_model.strip()

    if raw_model_provided or enable_semantic:
        if not GEMINI_MODEL_RE.fullmatch(gemini_model):
            raise ValueError("Campo 'gemini_model' contem formato invalido.")
        if any(gemini_model.lower().startswith(prefix) for prefix in FORBIDDEN_LEGACY_MODEL_PREFIXES):
            raise ValueError(
                f"Modelo Gemini legado proibido: {gemini_model!r}. Use {DEFAULT_GEMINI_MODEL!r} ou modelo atual."
            )

    return {
        "max_age_days": max_age_days,
        "min_score": min_score,
        "connectors": connectors,
        "enable_semantic": enable_semantic,
        "semantic_limit": semantic_limit,
        "semantic_workers": semantic_workers,
        "persist_observations": persist_observations,
        "gemini_model": gemini_model,
    }


def _default_pipeline_cmd_builder(
    params: dict[str, Any],
    run_dir: Path,
    db_path: Path,
) -> list[str]:
    cmd: list[str] = [
        sys.executable,
        "-u",
        str(ROOT / "src" / "pipeline_v2.py"),
        "--max-age-days",
        str(params["max_age_days"]),
        "--min-score",
        str(params["min_score"]),
        "--db-path",
        str(db_path),
        "--output-dir",
        str(run_dir),
        "--semantic-limit",
        str(params["semantic_limit"]),
        "--semantic-workers",
        str(params["semantic_workers"]),
    ]
    if params["persist_observations"]:
        cmd.append("--persist-observations")
    if params["enable_semantic"]:
        cmd.append("--enable-semantic")
        selected_model = str(params.get("gemini_model") or "").strip()
        if selected_model:
            cmd.extend(["--gemini-model", selected_model])
    else:
        cmd.append("--no-llm")
    if params["connectors"]:
        cmd.extend(["--local-connectors", "--connectors", ",".join(params["connectors"])])
    return cmd


def _copy_atomic(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp_dst = dst.parent / f".{dst.name}.{secrets.token_hex(6)}.tmp"
    try:
        shutil.copy2(str(src), str(tmp_dst))
        os.replace(str(tmp_dst), str(dst))
    except Exception:
        tmp_dst.unlink(missing_ok=True)
        raise


class RunManager:
    """Gerencia execucoes do pipeline_v2 em background com lock, logs e historico."""

    def __init__(
        self,
        runs_dir: Path,
        db_path: Path,
        *,
        pipeline_cmd_builder: Callable[[dict[str, Any], Path, Path], list[str]] | None = None,
    ) -> None:
        self.runs_dir = Path(runs_dir)
        self.db_path = Path(db_path)
        self._cmd_builder = pipeline_cmd_builder or _default_pipeline_cmd_builder
        self._lock = threading.Lock()
        self._history_path = self.runs_dir / "history.json"
        self._history: list[dict[str, Any]] = []
        self._log_buffers: dict[str, deque[str]] = {}
        self._active_run_id: str | None = None
        self._active_proc: subprocess.Popen[str] | None = None
        self._active_monitor: threading.Thread | None = None
        self._cancel_requested_ids: set[str] = set()
        self._load_history()

    def _load_history(self) -> None:
        if not self._history_path.is_file():
            return
        try:
            raw = json.loads(self._history_path.read_text(encoding="utf-8"))
        except Exception:
            return
        if not isinstance(raw, list):
            return
        loaded: list[dict[str, Any]] = []
        changed = False
        for item in raw[:MAX_RUN_HISTORY]:
            if not isinstance(item, dict) or not item.get("run_id"):
                continue
            entry = dict(item)
            if entry.get("status") == "running":
                entry["status"] = "interrupted"
                entry["finished_at"] = entry.get("finished_at") or _now_iso()
                changed = True
            loaded.append(entry)
        self._history = loaded
        if changed:
            self._save_history_locked()

    def _save_history_locked(self) -> None:
        try:
            self.runs_dir.mkdir(parents=True, exist_ok=True)
            trimmed = self._history[:MAX_RUN_HISTORY]
            content = json.dumps(trimmed, ensure_ascii=False, indent=2) + "\n"
            _atomic_write_text(self._history_path, content)
        except OSError:
            pass

    def _find_run_locked(self, run_id: str) -> dict[str, Any] | None:
        for item in self._history:
            if item.get("run_id") == run_id:
                return item
        return None

    def get_active_run(self) -> dict[str, Any] | None:
        with self._lock:
            if not self._active_run_id:
                return None
            rec = self._find_run_locked(self._active_run_id)
            return dict(rec) if rec is not None else None

    def get_latest_run(self) -> dict[str, Any] | None:
        with self._lock:
            return dict(self._history[0]) if self._history else None

    def list_runs(self) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        with self._lock:
            active = None
            if self._active_run_id:
                found = self._find_run_locked(self._active_run_id)
                if found is not None:
                    active = dict(found)
            return active, [dict(item) for item in self._history[:MAX_RUN_HISTORY]]

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            rec = self._find_run_locked(run_id)
            if rec is None:
                return None
            snapshot = dict(rec)
            buf = self._log_buffers.get(run_id)
            if buf is not None:
                snapshot["log_lines"] = list(buf)
                return snapshot

        log_path = self.runs_dir / run_id / "run.log"
        lines: list[str] = []
        if log_path.is_file():
            try:
                with log_path.open("r", encoding="utf-8", errors="replace") as fp:
                    tail = deque((_sanitize_log_line(line) for line in fp), maxlen=MAX_RUN_LOG_LINES)
                    lines = list(tail)
            except OSError:
                lines = []
        snapshot["log_lines"] = lines
        return snapshot

    def start_run(self, params: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        """Inicia novo run; retorna (True, run) ou (False, active_run) em conflito."""
        with self._lock:
            if self._active_run_id is not None:
                active = self._find_run_locked(self._active_run_id)
                if active is not None and active.get("status") == "running":
                    return False, dict(active)

            run_id = datetime.now(BR_TZ).strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)
            run_dir = self.runs_dir / run_id
            run_dir.mkdir(parents=True, exist_ok=True)
            cmd = self._cmd_builder(dict(params), run_dir, self.db_path)

            env = os.environ.copy()
            env["PYTHONUNBUFFERED"] = "1"
            env["PYTHONIOENCODING"] = "utf-8"

            popen_kwargs: dict[str, Any] = {
                "cwd": str(ROOT),
                "stdout": subprocess.PIPE,
                "stderr": subprocess.STDOUT,
                "text": True,
                "encoding": "utf-8",
                "errors": "replace",
                "bufsize": 1,
                "shell": False,
                "env": env,
            }
            if os.name == "posix":
                popen_kwargs["start_new_session"] = True

            proc = subprocess.Popen(cmd, **popen_kwargs)

            started_at = _now_iso()
            record: dict[str, Any] = {
                "run_id": run_id,
                "status": "running",
                "started_at": started_at,
                "finished_at": "",
                "duration_seconds": 0.0,
                "exit_code": None,
                "params": dict(params),
                "summary": {},
                "log_lines_count": 0,
            }
            self._history.insert(0, record)
            evicted = self._history[MAX_RUN_HISTORY:]
            del self._history[MAX_RUN_HISTORY:]
            valid_ids = {str(item.get("run_id") or "") for item in self._history}
            for old in evicted:
                old_id = old.get("run_id")
                if isinstance(old_id, str):
                    self._log_buffers.pop(old_id, None)
                    self._cancel_requested_ids.discard(old_id)
            for stale_id in [k for k in self._log_buffers if k not in valid_ids]:
                self._log_buffers.pop(stale_id, None)

            self._log_buffers[run_id] = deque(maxlen=MAX_RUN_LOG_LINES)
            self._active_run_id = run_id
            self._active_proc = proc
            self._save_history_locked()

            monitor = threading.Thread(
                target=self._monitor_run,
                args=(run_id, proc, run_dir, time.monotonic()),
                name=f"radar-run-{run_id}",
                daemon=True,
            )
            self._active_monitor = monitor
            monitor.start()
            return True, dict(record)

    def _monitor_run(
        self,
        run_id: str,
        proc: subprocess.Popen[str],
        run_dir: Path,
        started_monotonic: float,
    ) -> None:
        log_path = run_dir / "run.log"
        bytes_written = 0
        truncated_notice_written = False
        try:
            with log_path.open("a", encoding="utf-8", newline="\n") as log_fp:
                if proc.stdout is not None:
                    for raw_line in proc.stdout:
                        safe_line = _sanitize_log_line(raw_line)
                        encoded_len = len((safe_line + "\n").encode("utf-8"))
                        if bytes_written + encoded_len <= MAX_RUN_LOG_BYTES:
                            log_fp.write(safe_line + "\n")
                            log_fp.flush()
                            bytes_written += encoded_len
                            with self._lock:
                                buf = self._log_buffers.get(run_id)
                                if buf is not None:
                                    buf.append(safe_line)
                                rec = self._find_run_locked(run_id)
                                if rec is not None:
                                    rec["log_lines_count"] = int(rec.get("log_lines_count") or 0) + 1
                        elif not truncated_notice_written:
                            truncated_notice_written = True
                            notice = "[log truncated: max size 5 MiB reached]"
                            log_fp.write(notice + "\n")
                            log_fp.flush()
                            with self._lock:
                                buf = self._log_buffers.get(run_id)
                                if buf is not None:
                                    buf.append(notice)
                                rec = self._find_run_locked(run_id)
                                if rec is not None:
                                    rec["log_lines_count"] = int(rec.get("log_lines_count") or 0) + 1
        except Exception:
            pass
        finally:
            if proc.stdout is not None:
                try:
                    proc.stdout.close()
                except OSError:
                    pass

        exit_code = proc.wait()
        duration = round(max(0.0, time.monotonic() - started_monotonic), 2)
        finished_at = _now_iso()

        summary: dict[str, Any] = {}
        with self._lock:
            was_cancelled = run_id in self._cancel_requested_ids

        if not was_cancelled and exit_code == 0:
            ranked_src = run_dir / "vagas_ranqueadas.json"
            if ranked_src.is_file():
                latest_dir = self.runs_dir / "latest"
                try:
                    _copy_atomic(ranked_src, latest_dir / "vagas_ranqueadas.json")
                    for aux in ("vagas_ranqueadas.csv", "resumo.md"):
                        aux_src = run_dir / aux
                        if aux_src.is_file():
                            _copy_atomic(aux_src, latest_dir / aux)
                except OSError:
                    pass
                try:
                    payload = json.loads(ranked_src.read_text(encoding="utf-8"))
                    if isinstance(payload, dict):
                        summary = {
                            "count": int(payload.get("count") or 0),
                            "sections": dict(payload.get("sections") or {}),
                            "hard_gate": dict(payload.get("hard_gate") or {}),
                            "enrichment": dict(payload.get("enrichment") or {}),
                            "generated_at": str(payload.get("generated_at") or ""),
                        }
                except Exception:
                    summary = {}

        with self._lock:
            was_cancelled = was_cancelled or (run_id in self._cancel_requested_ids)
            if was_cancelled:
                final_status = "cancelled"
            elif exit_code == 0:
                final_status = "succeeded"
            else:
                final_status = "failed"
            rec = self._find_run_locked(run_id)
            if rec is not None:
                rec["status"] = final_status
                rec["exit_code"] = int(exit_code)
                rec["finished_at"] = finished_at
                rec["duration_seconds"] = duration
                if final_status == "succeeded" and summary:
                    rec["summary"] = summary
            if self._active_run_id == run_id:
                self._active_run_id = None
                self._active_proc = None
                self._active_monitor = None
            self._cancel_requested_ids.discard(run_id)
            self._save_history_locked()

    @staticmethod
    def _terminate_process(proc: subprocess.Popen[str]) -> None:
        try:
            if os.name == "posix":
                try:
                    pgid = os.getpgid(proc.pid)
                    os.killpg(pgid, signal.SIGTERM)
                except ProcessLookupError:
                    return
                except OSError:
                    proc.terminate()
            else:
                proc.terminate()
            try:
                proc.wait(timeout=2.5)
            except subprocess.TimeoutExpired:
                if os.name == "posix":
                    try:
                        pgid = os.getpgid(proc.pid)
                        os.killpg(pgid, signal.SIGKILL)
                    except ProcessLookupError:
                        return
                    except OSError:
                        proc.kill()
                else:
                    proc.kill()
                try:
                    proc.wait(timeout=1.5)
                except subprocess.TimeoutExpired:
                    pass
        except OSError:
            pass

    def cancel_run(self, run_id: str) -> tuple[str, dict[str, Any] | None]:
        """Cancela um run ativo de forma race-free. Retorna ('ok'|'not_found'|'not_running', run_dict)."""
        with self._lock:
            rec = self._find_run_locked(run_id)
            if rec is None:
                return "not_found", None
            if self._active_run_id != run_id or self._active_proc is None or rec.get("status") != "running":
                return "not_running", dict(rec)
            proc = self._active_proc
            monitor = self._active_monitor
            self._cancel_requested_ids.add(run_id)

        self._terminate_process(proc)

        if monitor is not None and monitor is not threading.current_thread():
            monitor.join(timeout=4.0)

        with self._lock:
            rec = self._find_run_locked(run_id)
            if rec is None:
                return "ok", None
            snapshot = dict(rec)
            if snapshot.get("status") == "running":
                snapshot["status"] = "cancelling"
            return "ok", snapshot

    def shutdown(self) -> None:
        with self._lock:
            active_id = self._active_run_id
        if active_id:
            self.cancel_run(active_id)


def _split_reasons(raw_reasons: Any) -> list[str]:
    if isinstance(raw_reasons, (list, tuple)):
        return [str(x).strip() for x in raw_reasons if str(x).strip()]
    text = str(raw_reasons or "").strip()
    if not text:
        return []
    return [part.strip() for part in text.split(" | ") if part.strip()]


def _load_latest_ranked_payload(runs_dir: Path) -> dict[str, Any] | None:
    latest_path = Path(runs_dir) / "latest" / "vagas_ranqueadas.json"
    if not latest_path.is_file():
        return None
    try:
        data = json.loads(latest_path.read_text(encoding="utf-8"))
    except Exception:
        return None
    return data if isinstance(data, dict) else None


class RadarWebApp:
    """Camada de aplicacao e servicos de dados do servidor Web do Radar v3."""

    def __init__(
        self,
        *,
        host: str = DEFAULT_HOST,
        db_path: str | Path | None = None,
        web_dir: str | Path | None = None,
        auth_file: str | Path | None = None,
        runs_dir: str | Path | None = None,
        no_auth: bool = False,
        trust_proxy: bool | None = None,
        profile_path: str | Path | None = None,
        watchlist_path: str | Path | None = None,
        pipeline_cmd_builder: Callable[[dict[str, Any], Path, Path], list[str]] | None = None,
        quiet: bool = False,
    ) -> None:
        raw_host = str(host or DEFAULT_HOST).strip()
        if raw_host.startswith("[") and raw_host.endswith("]"):
            raw_host = raw_host[1:-1]
        self.host = raw_host
        if no_auth and not is_loopback_host(self.host):
            raise ValueError(
                f"--no-auth e permitido somente em enderecos loopback (127.0.0.1, localhost, ::1); recebido: {self.host!r}"
            )

        if trust_proxy is None:
            env_trust = os.getenv("RADAR_TRUST_PROXY", "").strip().lower()
            self.trust_proxy = env_trust in {"1", "true", "yes", "on"}
        else:
            self.trust_proxy = bool(trust_proxy)

        resolved_db = Path(db_path) if db_path is not None else (ROOT / "data" / "radar.sqlite3")
        resolved_auth = Path(auth_file) if auth_file is not None else (ROOT / "data" / "auth.json")
        resolved_runs = Path(runs_dir) if runs_dir is not None else (ROOT / "data" / "web_runs")
        resolved_web = Path(web_dir) if web_dir is not None else (ROOT / "web")

        self.db_path = _validate_non_protected_path(resolved_db, "--db-path")
        self.auth_file = _validate_non_protected_path(resolved_auth, "--auth-file")
        self.runs_dir = _validate_non_protected_path(resolved_runs, "--runs-dir")
        self.web_dir = resolved_web.resolve(strict=False)
        self.profile_path = Path(profile_path) if profile_path is not None else None
        self.watchlist_path = Path(watchlist_path) if watchlist_path is not None else None
        self.quiet = bool(quiet)

        self.auth = AuthManager(self.auth_file, no_auth=no_auth)
        self.rate_limiter = LoginRateLimiter()
        self.login_semaphore = threading.BoundedSemaphore(value=LOGIN_SEMAPHORE_LIMIT)
        self._unified_cache_lock = threading.Lock()
        self._unified_cache_sig: tuple[Any, ...] | None = None
        self._unified_cache_data: tuple[list[dict[str, Any]], dict[str, Any]] | None = None
        self.runs = RunManager(
            self.runs_dir,
            self.db_path,
            pipeline_cmd_builder=pipeline_cmd_builder,
        )

    def _invalidate_unified_cache(self) -> None:
        with self._unified_cache_lock:
            self._unified_cache_sig = None
            self._unified_cache_data = None

    def _unified_cache_signature(self, store: dedup_store.RadarStore | None = None) -> tuple[Any, ...]:
        def _stat_sig(path: Path) -> tuple[int, int]:
            try:
                st = path.stat()
                return (int(st.st_mtime_ns), int(st.st_size))
            except OSError:
                return (0, 0)

        db_sig: tuple[Any, ...]
        if store is not None and store.enabled and store.conn is not None:
            try:
                r1 = store.conn.execute(
                    "SELECT COUNT(*), COALESCE(MAX(last_seen_at),''), COALESCE(MAX(decision),''), "
                    "COALESCE(MAX(enrichment_method),''), COALESCE(MAX(modality_confirmed),0) FROM job_history"
                ).fetchone()
                r2 = store.conn.execute(
                    "SELECT COUNT(*), COALESCE(MAX(updated_at),'') FROM applications"
                ).fetchone()
                db_sig = (int(r1[0]), str(r1[1]), str(r1[2]), str(r1[3]), int(r1[4]), int(r2[0]), str(r2[1]))
            except sqlite3.Error:
                db_sig = _stat_sig(self.db_path)
        else:
            db_sig = _stat_sig(self.db_path)

        latest_run_json = self.runs_dir / "latest" / "vagas_ranqueadas.json"
        return (
            db_sig,
            _stat_sig(latest_run_json),
            _stat_sig(ROOT / "data" / "latest" / "vagas_ranqueadas.json"),
        )

    def _open_store(self) -> dedup_store.RadarStore:
        return dedup_store.RadarStore(self.db_path)

    def is_gemini_configured(self) -> bool:
        return bool(os.getenv("GEMINI_API_KEY", "").strip())

    def shutdown(self) -> None:
        self.runs.shutdown()

    def _load_unified_jobs(
        self,
        store: dedup_store.RadarStore,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        sig = self._unified_cache_signature(store)
        with self._unified_cache_lock:
            if self._unified_cache_sig == sig and self._unified_cache_data is not None:
                cached_jobs, cached_latest = self._unified_cache_data
                return [dict(j) for j in cached_jobs], cached_latest

        latest_payload = _load_latest_ranked_payload(self.runs_dir) or {}
        raw_latest_jobs = latest_payload.get("jobs")
        latest_jobs: list[dict[str, Any]] = (
            [j for j in raw_latest_jobs if isinstance(j, dict)]
            if isinstance(raw_latest_jobs, list)
            else []
        )

        by_url: dict[str, int] = {}
        by_cbk: dict[str, int] = {}
        for idx, ljob in enumerate(latest_jobs):
            url_norm = dedup_store.normalize_url(str(ljob.get("url") or ljob.get("job_url") or ""))
            cbk = dedup_store.build_cross_board_key(
                str(ljob.get("company") or ""),
                str(ljob.get("title") or ""),
            )
            if url_norm and url_norm not in by_url:
                by_url[url_norm] = idx
            if cbk and cbk not in by_cbk:
                by_cbk[cbk] = idx

        consumed_indices: set[int] = set()
        unified: list[dict[str, Any]] = []
        seen_job_keys: set[str] = set()

        if store.enabled and store.conn is not None:
            rows = store.conn.execute(
                """
                SELECT j.*,
                       COALESCE(a.status, 'nova') AS app_status,
                       COALESCE(a.track_used, '') AS app_track_used,
                       COALESCE(a.note, '') AS app_note,
                       COALESCE(a.updated_at, '') AS app_updated_at
                FROM job_history j
                LEFT JOIN applications a ON a.job_key = j.job_key
                WHERE COALESCE(j.decision, '') != 'gate_rejected'
                """
            ).fetchall()

            for row in rows:
                r = dict(row)
                job_key = str(r.get("job_key") or "")
                url_norm = str(r.get("url_norm") or "")
                raw_url = str(r.get("raw_url") or "")
                title = str(r.get("title") or "")
                company = str(r.get("company") or "")
                cbk = str(r.get("cross_board_key") or "") or dedup_store.build_cross_board_key(company, title)

                match_idx: int | None = None
                if url_norm and url_norm in by_url:
                    match_idx = by_url[url_norm]
                elif cbk and cbk in by_cbk:
                    match_idx = by_cbk[cbk]

                has_latest = match_idx is not None
                ljob: dict[str, Any] = {}
                if has_latest:
                    assert match_idx is not None
                    consumed_indices.add(match_idx)
                    ljob = latest_jobs[match_idx]

                reasons = _split_reasons(r.get("reasons"))
                if not reasons and ljob.get("reasons"):
                    reasons = _split_reasons(ljob.get("reasons"))

                score = int(r.get("last_score") or 0)
                if score == 0 and ljob.get("score") is not None:
                    try:
                        score = int(ljob.get("score") or 0)
                    except (TypeError, ValueError):
                        score = 0

                evidence_spans = list(ljob.get("evidence_spans") or ljob.get("matched_evidence") or [])
                gaps = list(ljob.get("gaps") or [])
                track_scores = dict(ljob.get("track_scores") or {}) if isinstance(ljob.get("track_scores"), dict) else {}
                rationale_ptbr = str(ljob.get("rationale_ptbr") or "")
                cv_facts_verified = bool(ljob.get("cv_facts_verified", True))

                coverage: int | None = None
                if has_latest and ljob.get("coverage") is not None:
                    try:
                        coverage = int(ljob["coverage"])
                    except (TypeError, ValueError):
                        coverage = None

                observed_fit: int | None = None
                if has_latest and ljob.get("observed_fit") is not None:
                    try:
                        observed_fit = int(ljob["observed_fit"])
                    except (TypeError, ValueError):
                        observed_fit = None

                first_pub = str(r.get("first_published_at") or "")
                last_pub = str(r.get("last_published_at") or "")
                pub_display = last_pub or first_pub or str(ljob.get("published_at_br") or ljob.get("published_at") or "")
                app_status = str(r.get("app_status") or "nova")

                item = {
                    "job_key": job_key,
                    "url": raw_url or url_norm or str(ljob.get("url") or ""),
                    "url_norm": url_norm,
                    "title": title or str(ljob.get("title") or ""),
                    "company": company or str(ljob.get("company") or ""),
                    "score": score,
                    "track_winner": str(r.get("track_winner") or ljob.get("track_winner") or ""),
                    "section": str(r.get("section") or ljob.get("section") or ""),
                    "work_model": str(r.get("work_model") or ljob.get("work_model") or ""),
                    "city": str(r.get("city") or ljob.get("city") or ""),
                    "source": str(r.get("source") or ljob.get("source") or ""),
                    "description": str(r.get("description") or ljob.get("description") or ""),
                    "reasons": reasons,
                    "decision": str(r.get("decision") or ""),
                    "scoring_version": str(r.get("scoring_version") or ""),
                    "score_method": str(r.get("score_method") or ljob.get("score_method") or ""),
                    "first_published_at": first_pub,
                    "last_published_at": last_pub,
                    "published_at": pub_display,
                    "first_seen_at": str(r.get("first_seen_at") or ""),
                    "last_seen_at": str(r.get("last_seen_at") or ""),
                    "seen_count": int(r.get("seen_count") or 1),
                    "is_repost": bool(r.get("is_repost", 0)),
                    "repost_count": int(r.get("repost_count") or 1),
                    "liveness_status": str(r.get("liveness_status") or ljob.get("liveness_status") or "unknown"),
                    "enrichment_method": str(r.get("enrichment_method") or ljob.get("enrichment_method") or ""),
                    "modality_confirmed_by_source": bool(r.get("modality_confirmed") or ljob.get("modality_confirmed_by_source")),
                    "status": app_status,
                    "application_status": app_status,
                    "track_used": str(r.get("app_track_used") or ""),
                    "note": str(r.get("app_note") or ""),
                    "updated_at": str(r.get("app_updated_at") or ""),
                    "evidence_spans": evidence_spans,
                    "gaps": gaps,
                    "track_scores": track_scores,
                    "rationale_ptbr": rationale_ptbr,
                    "cv_facts_verified": cv_facts_verified,
                    "coverage": coverage,
                    "observed_fit": observed_fit,
                }
                if not _passes_display_modality_gate(item):
                    continue
                _apply_display_section(item)
                unified.append(item)
                if job_key:
                    seen_job_keys.add(job_key)

        for idx, ljob in enumerate(latest_jobs):
            if idx in consumed_indices:
                continue
            keys = dedup_store.extract_dedup_keys(ljob)
            job_key = keys.primary_key or keys.url_norm
            if not job_key or job_key in seen_job_keys:
                continue
            seen_job_keys.add(job_key)

            raw_url = str(ljob.get("url") or ljob.get("job_url") or "")
            pub_iso = str(ljob.get("published_at_br") or ljob.get("published_at") or "")
            score = int(ljob.get("score") or 0)
            evidence_spans = list(ljob.get("evidence_spans") or ljob.get("matched_evidence") or [])
            track_scores = dict(ljob.get("track_scores") or {}) if isinstance(ljob.get("track_scores"), dict) else {}

            coverage_val: int | None = None
            if ljob.get("coverage") is not None:
                try:
                    coverage_val = int(ljob["coverage"])
                except (TypeError, ValueError):
                    coverage_val = None
            observed_fit_val: int | None = None
            if ljob.get("observed_fit") is not None:
                try:
                    observed_fit_val = int(ljob["observed_fit"])
                except (TypeError, ValueError):
                    observed_fit_val = None

            item_latest = {
                "job_key": job_key,
                "url": raw_url or keys.url_norm,
                "url_norm": keys.url_norm,
                "title": str(ljob.get("title") or ""),
                "company": str(ljob.get("company") or ""),
                "score": score,
                "track_winner": str(ljob.get("track_winner") or ""),
                "section": str(ljob.get("section") or ""),
                "work_model": str(ljob.get("work_model") or ""),
                "city": str(ljob.get("city") or ""),
                "source": str(ljob.get("source") or ""),
                "description": str(ljob.get("description") or ""),
                "reasons": _split_reasons(ljob.get("reasons")),
                "decision": "recommended" if score >= 70 else "below_min_score",
                "score_method": str(ljob.get("score_method") or ""),
                "first_published_at": pub_iso,
                "last_published_at": pub_iso,
                "published_at": pub_iso,
                "first_seen_at": "",
                "last_seen_at": "",
                "seen_count": 1,
                "is_repost": bool(ljob.get("is_repost", False)),
                "repost_count": 1,
                "liveness_status": str(ljob.get("liveness_status") or "unknown"),
                "enrichment_method": str(ljob.get("enrichment_method") or ""),
                "modality_confirmed_by_source": bool(ljob.get("modality_confirmed_by_source") or ljob.get("modality_confirmed")),
                "status": "nova",
                "application_status": "nova",
                "track_used": "",
                "note": "",
                "updated_at": "",
                "evidence_spans": evidence_spans,
                "gaps": list(ljob.get("gaps") or []),
                "track_scores": track_scores,
                "rationale_ptbr": str(ljob.get("rationale_ptbr") or ""),
                "cv_facts_verified": bool(ljob.get("cv_facts_verified", True)),
                "coverage": coverage_val,
                "observed_fit": observed_fit_val,
            }
            if not _passes_display_modality_gate(item_latest):
                continue
            _apply_display_section(item_latest)
            unified.append(item_latest)

        final_sig = self._unified_cache_signature(store)
        with self._unified_cache_lock:
            self._unified_cache_sig = final_sig
            self._unified_cache_data = ([dict(j) for j in unified], latest_payload)

        return unified, latest_payload

    def get_overview(self) -> dict[str, Any]:
        with self._open_store() as store:
            stats = store.stats()
            jobs, latest_payload = self._load_unified_jobs(store)

        counts = {
            "total_jobs": len(jobs),
            "approved_70": sum(1 for j in jobs if int(j.get("score") or 0) >= 70),
            "tactical_60_69": sum(1 for j in jobs if 60 <= int(j.get("score") or 0) < 70),
            "below_60": sum(1 for j in jobs if int(j.get("score") or 0) < 60),
            "remoto_br": sum(1 for j in jobs if j.get("section") == "remoto_br"),
            "grande_joao_pessoa": sum(1 for j in jobs if j.get("section") == "grande_joao_pessoa"),
            "unknown_modality": sum(1 for j in jobs if j.get("section") == "unknown"),
        }
        return {
            "stats": stats,
            "counts": counts,
            "generated_at": str(latest_payload.get("generated_at") or ""),
            "active_run": self.runs.get_active_run(),
            "latest_run": self.runs.get_latest_run(),
            "gemini_configured": self.is_gemini_configured(),
            "schedule": {
                "daily_brt": "10:00",
                "timezone": "America/Sao_Paulo",
            },
        }

    def get_jobs(self, query_params: dict[str, list[str]]) -> dict[str, Any]:
        def _param(name: str, default: str = "") -> str:
            vals = query_params.get(name)
            return vals[0].strip() if vals and vals[0] is not None else default

        q_raw = _param("q", "")
        q_norm = _norm_search_text(q_raw)
        section = _param("section", "all").lower() or "all"
        band = _param("band", "all").lower() or "all"
        track = _param("track", "all").upper() or "ALL"
        status = _param("status", "all").lower() or "all"
        source_filter = _param("source", "all").strip()
        sort_by = _param("sort", "score").lower() or "score"

        try:
            limit = int(_param("limit", "200"))
        except ValueError:
            limit = 200
        limit = max(1, min(limit, 500))

        with self._open_store() as store:
            all_jobs, latest_payload = self._load_unified_jobs(store)

        sources = sorted({str(j.get("source") or "").strip() for j in all_jobs if str(j.get("source") or "").strip()})

        filtered: list[dict[str, Any]] = []
        for job in all_jobs:
            if section != "all" and str(job.get("section") or "").lower() != section:
                continue

            score = int(job.get("score") or 0)
            if band in {"approved", "approved_70"} and score < 70:
                continue
            elif band in {"tactical", "tactical_60_69"} and not (60 <= score < 70):
                continue
            elif band in {"below", "below_60"} and score >= 60:
                continue

            if track != "ALL" and str(job.get("track_winner") or "").upper() != track:
                continue

            if status != "all" and str(job.get("application_status") or job.get("status") or "nova").lower() != status:
                continue

            if source_filter and source_filter.lower() != "all":
                if str(job.get("source") or "").strip().lower() != source_filter.lower():
                    continue

            if q_norm:
                haystack = _norm_search_text(
                    " ".join(
                        [
                            str(job.get("title") or ""),
                            str(job.get("company") or ""),
                            str(job.get("city") or ""),
                            str(job.get("source") or ""),
                            str(job.get("description") or ""),
                            " ".join(str(x) for x in (job.get("reasons") or [])),
                            " ".join(str(x) for x in (job.get("evidence_spans") or [])),
                            " ".join(str(x) for x in (job.get("gaps") or [])),
                            str(job.get("rationale_ptbr") or ""),
                        ]
                    )
                )
                if q_norm not in haystack:
                    continue

            filtered.append(job)

        if sort_by == "recent":
            filtered.sort(
                key=lambda j: (
                    str(j.get("published_at") or j.get("last_published_at") or ""),
                    str(j.get("last_seen_at") or ""),
                    int(j.get("score") or 0),
                ),
                reverse=True,
            )
        elif sort_by == "company":
            filtered.sort(
                key=lambda j: (
                    _norm_search_text(j.get("company") or ""),
                    -int(j.get("score") or 0),
                    _norm_search_text(j.get("title") or ""),
                )
            )
        else:
            filtered.sort(
                key=lambda j: (
                    int(j.get("score") or 0),
                    str(j.get("published_at") or j.get("last_published_at") or ""),
                    str(j.get("last_seen_at") or ""),
                ),
                reverse=True,
            )

        generated_at = str(latest_payload.get("generated_at") or "") or _now_iso()
        return {
            "jobs": filtered[:limit],
            "total": len(filtered),
            "sources": sources,
            "generated_at": generated_at,
        }

    def get_crm_applications(self, query_params: dict[str, list[str]]) -> dict[str, Any]:
        status_raw = (query_params.get("status") or [""])[0].strip().lower()
        status_filter: str | None = None
        if status_raw and status_raw != "all":
            if status_raw not in dedup_store.VALID_APPLICATION_STATUSES:
                raise ValueError(
                    f"Status invalido: {status_raw!r}. Permitidos: {', '.join(dedup_store.VALID_APPLICATION_STATUSES)}."
                )
            status_filter = status_raw

        try:
            limit = int((query_params.get("limit") or ["100"])[0])
        except ValueError:
            limit = 100
        limit = max(1, min(limit, 500))

        counts_by_status = {st: 0 for st in dedup_store.VALID_APPLICATION_STATUSES}
        with self._open_store() as store:
            apps = store.list_applications(status=status_filter, limit=limit)
            if store.enabled and store.conn is not None:
                rows = store.conn.execute(
                    "SELECT status, COUNT(*) AS cnt FROM applications GROUP BY status"
                ).fetchall()
                for row in rows:
                    st = str(row["status"])
                    if st in counts_by_status:
                        counts_by_status[st] = int(row["cnt"])

        enriched_apps = []
        for app in apps:
            item = dict(app)
            item["url"] = str(app.get("raw_url") or app.get("url_norm") or "")
            item["score"] = int(app.get("last_score") or 0)
            _apply_display_section(item)
            item.pop("description", None)
            enriched_apps.append(item)

        return {
            "applications": enriched_apps,
            "counts_by_status": counts_by_status,
        }

    def update_crm_status(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if not isinstance(body, dict):
            return 400, {"error": "invalid_json"}

        job_key = str(body.get("job_key") or "").strip()
        if not job_key:
            return 400, {"error": "missing_job_key"}

        status = str(body.get("status") or "").strip().lower()
        if status not in dedup_store.VALID_APPLICATION_STATUSES:
            return 400, {
                "error": "invalid_status",
                "allowed": list(dedup_store.VALID_APPLICATION_STATUSES),
            }

        track_used = str(body.get("track_used") or "").strip().upper()
        if track_used not in dedup_store.VALID_TRACKS:
            return 400, {
                "error": "invalid_track",
                "allowed": list(dedup_store.VALID_TRACKS),
            }

        note = str(body.get("note") or "")[:4000]
        optional_job = body.get("job") if isinstance(body.get("job"), dict) else None

        with self._open_store() as store:
            existing = store.get_job(job_key)
            resolved_key = job_key

            if existing is None:
                latest_match: dict[str, Any] | None = None
                latest = _load_latest_ranked_payload(self.runs_dir) or {}
                for candidate in latest.get("jobs") or []:
                    if not isinstance(candidate, dict):
                        continue
                    keys = dedup_store.extract_dedup_keys(candidate)
                    if job_key in {keys.primary_key, keys.url_norm}:
                        latest_match = candidate
                        break

                if latest_match is not None and optional_job is not None:
                    seed_job: dict[str, Any] | None = {
                        **optional_job,
                        **{
                            k: v
                            for k, v in latest_match.items()
                            if v is not None and v != "" and v != []
                        },
                    }
                    for k, v in latest_match.items():
                        seed_job.setdefault(k, v)
                elif latest_match is not None:
                    seed_job = dict(latest_match)
                elif optional_job is not None:
                    seed_job = dict(optional_job)
                else:
                    seed_job = None

                if seed_job is None:
                    return 404, {"error": "job_not_found"}

                score_val: int | None = None
                if seed_job.get("score") is not None:
                    try:
                        score_val = int(seed_job["score"])
                    except (TypeError, ValueError):
                        score_val = None
                obs = store.record_job_observation(
                    seed_job,
                    decision=str(seed_job.get("decision") or ""),
                    score=score_val,
                    track_winner=str(seed_job.get("track_winner") or ""),
                )
                resolved_key = str(obs.get("job_key") or job_key)

            saved = store.set_application_status(
                resolved_key,
                status,
                track_used=track_used,
                note=note,
            )

        self._invalidate_unified_cache()
        return 200, {"application": saved}

    def search_crm(self, query_params: dict[str, list[str]]) -> dict[str, Any]:
        q = (query_params.get("q") or [""])[0].strip()
        try:
            limit = int((query_params.get("limit") or ["30"])[0])
        except ValueError:
            limit = 30
        limit = max(1, min(limit, 100))

        if not q:
            return {"query": "", "results": []}

        with self._open_store() as store:
            rows = store.search_fts(q, limit=limit)
            app_map: dict[str, dict[str, Any]] = {}
            if rows and store.enabled and store.conn is not None:
                keys = [str(r.get("job_key") or "") for r in rows if r.get("job_key")]
                if keys:
                    placeholders = ",".join("?" for _ in keys)
                    app_rows = store.conn.execute(
                        f"SELECT job_key, status, track_used, note, updated_at FROM applications WHERE job_key IN ({placeholders})",
                        keys,
                    ).fetchall()
                    for arow in app_rows:
                        app_map[str(arow["job_key"])] = dict(arow)

        results: list[dict[str, Any]] = []
        for row in rows:
            if str(row.get("decision") or "").strip().lower() == "gate_rejected":
                continue
            jk = str(row.get("job_key") or "")
            app = app_map.get(jk) or {}
            item = dict(row)
            app_st = str(app.get("status") or "nova")
            item["url"] = str(row.get("raw_url") or row.get("url_norm") or "")
            item["score"] = int(row.get("last_score") or 0)
            if not _passes_display_modality_gate(item):
                continue
            _apply_display_section(item)
            item.pop("description", None)
            item["status"] = app_st
            item["application_status"] = app_st
            item["track_used"] = str(app.get("track_used") or "")
            item["note"] = str(app.get("note") or "")
            item["updated_at"] = str(app.get("updated_at") or "")
            results.append(item)

        return {"query": q, "results": results}

    def get_audit_gate(self, query_params: dict[str, list[str]]) -> dict[str, Any]:
        rule_id = (query_params.get("rule_id") or [""])[0].strip()
        try:
            limit = int((query_params.get("limit") or ["100"])[0])
        except ValueError:
            limit = 100
        limit = max(1, min(limit, 500))

        by_rule: dict[str, int] = {}
        total = 0
        with self._open_store() as store:
            rejections = store.list_gate_rejections(rule_id=rule_id or None, limit=limit)
            if store.enabled and store.conn is not None:
                agg_rows = store.conn.execute(
                    "SELECT rule_id, COUNT(*) AS cnt FROM gate_audit_log GROUP BY rule_id ORDER BY cnt DESC, rule_id ASC"
                ).fetchall()
                for row in agg_rows:
                    by_rule[str(row["rule_id"])] = int(row["cnt"])
                if rule_id:
                    total = int(by_rule.get(rule_id, len(rejections)))
                else:
                    total = int(sum(by_rule.values()))
            else:
                total = len(rejections)

        latest = _load_latest_ranked_payload(self.runs_dir) or {}
        raw_last_by_rule = (latest.get("hard_gate") or {}).get("by_rule") if isinstance(latest.get("hard_gate"), dict) else {}
        last_run_by_rule: dict[str, int] = {}
        if isinstance(raw_last_by_rule, dict):
            for k, v in raw_last_by_rule.items():
                try:
                    last_run_by_rule[str(k)] = int(v)
                except (TypeError, ValueError):
                    continue

        return {
            "rejections": rejections,
            "by_rule": by_rule,
            "last_run_by_rule": last_run_by_rule,
            "total": total,
        }

    def get_audit_reposts(self, query_params: dict[str, list[str]]) -> dict[str, Any]:
        try:
            limit = int((query_params.get("limit") or ["100"])[0])
        except ValueError:
            limit = 100
        limit = max(1, min(limit, 500))

        try:
            min_seen = max(1, int((query_params.get("min_seen") or ["2"])[0]))
        except ValueError:
            min_seen = 2

        only_flagged_raw = (query_params.get("only_flagged") or ["false"])[0].strip().lower()
        only_flagged = only_flagged_raw in {"1", "true", "yes"}

        with self._open_store() as store:
            reposts = store.list_reposts(
                min_seen_count=min_seen,
                only_flagged=only_flagged,
                limit=limit,
            )

        return {"reposts": reposts, "total": len(reposts)}

    def _load_sanitized_watchlist(self) -> dict[str, Any]:
        source_kind = "none"
        candidates: list[tuple[Path, str]] = []
        if self.watchlist_path is not None:
            candidates.append((self.watchlist_path, "custom"))
        else:
            candidates.append((ROOT / "config" / "local" / "watchlist.json", "local"))
            candidates.append((ROOT / "config" / "watchlist.example.json", "example"))

        raw_data: dict[str, Any] = {}
        for path, kind in candidates:
            if path.is_file():
                try:
                    parsed = json.loads(path.read_text(encoding="utf-8-sig"))
                    if isinstance(parsed, dict):
                        raw_data = parsed
                        source_kind = kind
                        break
                except Exception:
                    continue

        keywords = [
            _sanitize_profile_text(item)
            for item in (raw_data.get("title_filter_keywords") or [])
            if isinstance(item, str) and item.strip()
        ]
        inhire = [
            _sanitize_profile_text(item)
            for item in (raw_data.get("inhire") or [])
            if isinstance(item, str) and item.strip()
        ]
        greenhouse = [
            _sanitize_profile_text(item)
            for item in (raw_data.get("greenhouse") or [])
            if isinstance(item, str) and item.strip()
        ]
        workday = []
        for entry in raw_data.get("workday") or []:
            if isinstance(entry, dict):
                workday.append(
                    {
                        "company": _sanitize_profile_text(entry.get("company") or ""),
                        "host": _sanitize_profile_text(entry.get("host") or ""),
                        "tenant": _sanitize_profile_text(entry.get("tenant") or ""),
                        "site": _sanitize_profile_text(entry.get("site") or ""),
                    }
                )
        oracle = []
        for entry in raw_data.get("oracle") or []:
            if isinstance(entry, dict):
                oracle.append(
                    {
                        "company": _sanitize_profile_text(entry.get("company") or ""),
                        "host": _sanitize_profile_text(entry.get("host") or ""),
                        "site": _sanitize_profile_text(entry.get("site") or ""),
                    }
                )

        return {
            "source_kind": source_kind,
            "title_filter_keywords": keywords,
            "inhire": inhire,
            "greenhouse": greenhouse,
            "workday": workday,
            "oracle": oracle,
        }

    def get_sanitized_profile(self) -> dict[str, Any]:
        """Retorna visao estritamente sanitizada (whitelist) do perfil sem PII ou caminhos."""
        profile = profile_loader.load_profile(explicit_path=self.profile_path)
        tracks_map = profile_loader.get_cv_tracks(profile)

        trilhas: list[dict[str, Any]] = []
        for code in ("A", "B", "C"):
            track = tracks_map.get(code)
            if not isinstance(track, dict):
                continue
            raw_kw = track.get("palavras_chave") or track.get("keywords") or []
            if isinstance(raw_kw, list):
                palavras_chave = [_sanitize_profile_text(x) for x in raw_kw if isinstance(x, str) and x.strip()]
            else:
                palavras_chave = []
            trilhas.append(
                {
                    "codigo": code,
                    "titulo": _sanitize_profile_text(track.get("titulo") or ""),
                    "foco": _sanitize_profile_text(track.get("foco") or ""),
                    "paginas": int(track["paginas"]) if isinstance(track.get("paginas"), int) else None,
                    "palavras_chave": palavras_chave,
                }
            )

        cargos = [
            _sanitize_profile_text(item)
            for item in (profile.get("cargos_alvo_prioritarios") or [])
            if isinstance(item, str) and item.strip()
        ]

        comp_raw = profile.get("competencias_evidenciadas") or {}
        competencias: dict[str, list[str]] = {}
        if isinstance(comp_raw, dict):
            for group, items in comp_raw.items():
                if isinstance(items, list):
                    clean_items = [
                        _sanitize_profile_text(x)
                        for x in items
                        if isinstance(x, str) and x.strip()
                    ]
                    if clean_items:
                        competencias[_sanitize_profile_text(group)] = clean_items

        nao_evidenciado = [
            _sanitize_profile_text(item)
            for item in (profile.get("nao_evidenciado_nao_afirmar") or [])
            if isinstance(item, str) and item.strip()
        ]

        restricoes_duras: list[dict[str, Any]] = []
        for item in profile.get("hard_constraints_rejeicao") or []:
            if not isinstance(item, dict):
                continue
            entry: dict[str, Any] = {
                "id": _sanitize_profile_text(item.get("id") or ""),
                "regra": _sanitize_profile_text(item.get("regra") or ""),
            }
            if isinstance(item.get("piso_percentual"), int) and not isinstance(item.get("piso_percentual"), bool):
                entry["piso_percentual"] = int(item["piso_percentual"])
            restricoes_duras.append(entry)

        cand = profile.get("candidato") if isinstance(profile.get("candidato"), dict) else {}
        modalidade_e_localizacao = {
            "cidade": _sanitize_profile_text(cand.get("cidade") or ""),
            "estado": _sanitize_profile_text(cand.get("estado") or ""),
            "pais": _sanitize_profile_text(cand.get("pais") or "Brasil"),
            "modalidade_prioritaria": _sanitize_profile_text(cand.get("modalidade_prioritaria") or ""),
            "elegibilidade_local_opcional": [
                _sanitize_profile_text(c)
                for c in (cand.get("elegibilidade_local_opcional") or [])
                if isinstance(c, str) and c.strip()
            ],
        }

        return {
            "versao_schema": _sanitize_profile_text(profile.get("versao_schema") or ""),
            "min_score": profile_loader.get_min_score(profile),
            "trilhas": trilhas,
            "cargos_alvo_prioritarios": cargos,
            "competencias_evidenciadas": competencias,
            "nao_evidenciado_nao_afirmar": nao_evidenciado,
            "restricoes_duras": restricoes_duras,
            "modalidade_e_localizacao": modalidade_e_localizacao,
            "watchlist": self._load_sanitized_watchlist(),
            "connectors": list(ALLOWED_CONNECTORS),
        }


class RadarHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_class: type[BaseHTTPRequestHandler],
        app: RadarWebApp,
    ) -> None:
        self.app = app
        host = str(server_address[0]) if server_address else ""
        if host.startswith("[") and host.endswith("]"):
            host = host[1:-1]
            server_address = (host, server_address[1])
        if ":" in host:
            self.address_family = socket.AF_INET6
        super().__init__(server_address, handler_class)

    def server_close(self) -> None:
        try:
            self.app.shutdown()
        finally:
            super().server_close()


class RadarRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "RadarV3"
    sys_version = ""
    timeout = 15

    @property
    def app(self) -> RadarWebApp:
        return self.server.app  # type: ignore[attr-defined]

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        if self.app.quiet:
            return
        safe_path = urlsplit(getattr(self, "path", "")).path
        sys.stderr.write(
            f"[{_now_iso()}] {self._client_ip()} {getattr(self, 'command', '-')} {safe_path} - {format % args}\n"
        )

    def _client_ip(self) -> str:
        peer = str(self.client_address[0]) if self.client_address else "unknown"
        headers = getattr(self, "headers", None)
        if self.app.trust_proxy and peer in LOOPBACK_PEERS and headers is not None:
            real_ip = (headers.get("X-Real-IP") or "").strip()
            if real_ip:
                try:
                    return str(ipaddress.ip_address(real_ip))
                except ValueError:
                    pass
        return peer

    def _preflight_checks(self) -> bool:
        """Valida Transfer-Encoding (anti-desync) e Host loopback em modo --no-auth (anti-DNS rebinding)."""
        headers = getattr(self, "headers", None)
        if headers is not None and headers.get("Transfer-Encoding") is not None:
            self.close_connection = True
            self._send_json(
                411,
                {"error": "transfer_encoding_not_supported"},
                close_connection=True,
            )
            return False

        if not self.app.auth.auth_enabled:
            raw_host = headers.get("Host") if headers is not None else ""
            host_only = _extract_host_without_port(raw_host or "")
            if not host_only or not is_loopback_host(host_only):
                self._send_json(403, {"error": "invalid_host"})
                return False

        return True

    def send_error(
        self,
        code: int,
        message: str | None = None,
        explain: str | None = None,
    ) -> None:
        try:
            shortmsg, _ = self.responses[code]
        except KeyError:
            shortmsg = "Error"
        if message is None:
            message = shortmsg
        self.log_error("code %d, message %s", code, message)

        error_slug = {
            400: "bad_request",
            403: "forbidden",
            404: "not_found",
            405: "method_not_allowed",
            411: "length_required",
            413: "payload_too_large",
            414: "uri_too_long",
            415: "unsupported_media_type",
            431: "request_header_fields_too_large",
            501: "not_implemented",
            505: "http_version_not_supported",
        }.get(int(code), "request_error")

        body = json.dumps({"error": error_slug, "status": int(code)}, ensure_ascii=False).encode("utf-8")
        self.close_connection = True
        self.send_response(code, message)
        self._send_security_headers(is_api=True)
        self.send_header("Connection", "close")
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if getattr(self, "command", "") != "HEAD" and code >= 200 and code not in (204, 205, 304):
            self.wfile.write(body)

    def _is_secure_cookie(self) -> bool:
        env_flag = os.getenv("RADAR_COOKIE_SECURE", "").strip().lower()
        if env_flag in {"1", "true", "yes", "on"}:
            return True
        xfp = (self.headers.get("X-Forwarded-Proto") or "").strip()
        if xfp:
            first_proto = xfp.split(",", 1)[0].strip().lower()
            if first_proto == "https":
                return True
        return False

    def _extract_session_cookie(self) -> str:
        raw_cookie = self.headers.get("Cookie") or ""
        if not raw_cookie:
            return ""
        for part in raw_cookie.split(";"):
            if "=" not in part:
                continue
            name, val = part.split("=", 1)
            if name.strip() == SESSION_COOKIE_NAME:
                return val.strip().strip('"')
        return ""

    def _build_session_cookie(self, token: str, *, max_age: int) -> str:
        attrs = [
            f"{SESSION_COOKIE_NAME}={token}",
            "HttpOnly",
            "SameSite=Lax",
            "Path=/",
            f"Max-Age={max_age}",
        ]
        if self._is_secure_cookie():
            attrs.append("Secure")
        return "; ".join(attrs)

    def _send_security_headers(self, *, is_api: bool) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", CSP_HEADER)
        if is_api:
            self.send_header("Cache-Control", "no-store")
        else:
            self.send_header("Cache-Control", "no-cache")

    def _send_json(
        self,
        status: int,
        payload: dict[str, Any],
        *,
        extra_headers: list[tuple[str, str]] | None = None,
        is_api: bool = True,
        close_connection: bool = False,
    ) -> None:
        headers = getattr(self, "headers", None)
        has_unread_body = (
            getattr(self, "command", "") in {"POST", "PUT", "PATCH", "DELETE"}
            and not getattr(self, "_body_consumed", False)
            and headers is not None
            and (
                (headers.get("Content-Length") or "0").strip() not in {"", "0"}
                or bool(headers.get("Transfer-Encoding"))
            )
        )
        should_close = bool(close_connection or status == 413 or has_unread_body)
        if should_close:
            self.close_connection = True

        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self._send_security_headers(is_api=is_api)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        if should_close:
            self.send_header("Connection", "close")
        for key, value in extra_headers or []:
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _read_json_body(self, *, allow_empty: bool = False) -> tuple[bool, dict[str, Any] | None, int, dict[str, Any]]:
        self._body_consumed = False
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            self._body_consumed = True
            if allow_empty:
                return True, {}, 200, {}
            return False, None, 400, {"error": "invalid_json"}
        try:
            content_length = int(raw_len.strip())
        except ValueError:
            self.close_connection = True
            return False, None, 400, {"error": "invalid_content_length"}
        if content_length < 0:
            self.close_connection = True
            return False, None, 400, {"error": "invalid_content_length"}
        if content_length > MAX_JSON_BODY_BYTES:
            self.close_connection = True
            return False, None, 413, {"error": "payload_too_large"}
        if content_length == 0:
            self._body_consumed = True
            if allow_empty:
                return True, {}, 200, {}
            return False, None, 400, {"error": "invalid_json"}

        raw_bytes = self.rfile.read(content_length)
        self._body_consumed = True
        if len(raw_bytes) > MAX_JSON_BODY_BYTES:
            self.close_connection = True
            return False, None, 413, {"error": "payload_too_large"}
        try:
            parsed = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return False, None, 400, {"error": "invalid_json"}
        if not isinstance(parsed, dict):
            return False, None, 400, {"error": "invalid_json"}
        return True, parsed, 200, {}

    def _require_auth(self, *, require_csrf: bool = False) -> dict[str, Any] | None:
        if not self.app.auth.auth_enabled:
            session = {
                "u": "local",
                "csrf": self.app.auth.no_auth_csrf_token,
            }
        else:
            token = self._extract_session_cookie()
            session = self.app.auth.verify_session(token)
            if session is None:
                self._send_json(401, {"error": "unauthorized"})
                return None

        if require_csrf:
            sent_csrf = (self.headers.get("X-CSRF-Token") or "").strip()
            expected_csrf = str(session.get("csrf") or "")
            if (
                not sent_csrf
                or not sent_csrf.isascii()
                or not hmac.compare_digest(sent_csrf.encode("utf-8"), expected_csrf.encode("utf-8"))
            ):
                self._send_json(403, {"error": "invalid_csrf"})
                return None

        return session

    def _has_traversal_attempt(self, raw_path: str) -> bool:
        if "\x00" in raw_path or "\\" in raw_path:
            return True
        decoded_once = unquote(raw_path)
        decoded_twice = unquote(decoded_once)
        for variant in (raw_path, decoded_once, decoded_twice):
            if "\x00" in variant or "\\" in variant:
                return True
            if any(seg == ".." for seg in variant.split("/")):
                return True
        return False

    def _serve_static(self, raw_path: str, *, head_only: bool = False) -> None:
        if self._has_traversal_attempt(raw_path):
            self._send_json(403, {"error": "forbidden"}, is_api=False)
            return

        decoded = unquote(raw_path)
        rel = decoded.lstrip("/")
        if not rel:
            rel = "index.html"

        parts = [p for p in rel.split("/") if p]
        if any(p.startswith(".") or p in {".", ".."} for p in parts):
            self._send_json(403, {"error": "forbidden"}, is_api=False)
            return

        web_root = self.app.web_dir.resolve(strict=False)
        target = (web_root / rel).resolve(strict=False)
        if not target.is_relative_to(web_root):
            self._send_json(403, {"error": "forbidden"}, is_api=False)
            return

        if target.is_dir():
            self._send_json(403, {"error": "forbidden"}, is_api=False)
            return

        if not target.is_file():
            self._send_json(404, {"error": "not_found"}, is_api=False)
            return

        try:
            content = target.read_bytes()
        except OSError:
            self._send_json(500, {"error": "internal_error"}, is_api=False)
            return

        ext = target.suffix.lower()
        content_type = _MIME_TYPES.get(ext)
        if not content_type:
            guessed, _ = mimetypes.guess_type(str(target))
            content_type = guessed or "application/octet-stream"

        self.send_response(HTTPStatus.OK)
        self._send_security_headers(is_api=False)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        if not head_only:
            self.wfile.write(content)

    def do_HEAD(self) -> None:
        try:
            if not self._preflight_checks():
                return
            parsed = urlsplit(self.path)
            raw_path = parsed.path or "/"
            if raw_path == "/api/health":
                self._send_json(200, {"ok": True, "service": "radar-v3-web"})
                return
            if raw_path.startswith("/api/"):
                self._send_json(405, {"error": "method_not_allowed"})
                return
            self._serve_static(raw_path, head_only=True)
        except Exception:
            self._send_json(500, {"error": "internal_error"})

    def do_GET(self) -> None:
        try:
            if not self._preflight_checks():
                return
            parsed = urlsplit(self.path)
            raw_path = parsed.path or "/"
            query_params = parse_qs(parsed.query, keep_blank_values=False)

            if not raw_path.startswith("/api/"):
                self._serve_static(raw_path, head_only=False)
                return

            if raw_path == "/api/health":
                self._send_json(200, {"ok": True, "service": "radar-v3-web"})
                return

            if raw_path == "/api/auth/me":
                gemini_cfg = self.app.is_gemini_configured()
                if not self.app.auth.auth_enabled:
                    self._send_json(
                        200,
                        {
                            "authenticated": True,
                            "auth_enabled": False,
                            "username": "local",
                            "csrf_token": self.app.auth.no_auth_csrf_token,
                            "gemini_configured": gemini_cfg,
                        },
                    )
                    return

                session = self.app.auth.verify_session(self._extract_session_cookie())
                if session is not None:
                    self._send_json(
                        200,
                        {
                            "authenticated": True,
                            "auth_enabled": True,
                            "username": session["u"],
                            "csrf_token": session["csrf"],
                            "gemini_configured": gemini_cfg,
                        },
                    )
                else:
                    self._send_json(
                        200,
                        {
                            "authenticated": False,
                            "auth_enabled": True,
                            "username": "",
                            "csrf_token": "",
                            "gemini_configured": gemini_cfg,
                        },
                    )
                return

            if self._require_auth(require_csrf=False) is None:
                return

            if raw_path == "/api/overview":
                self._send_json(200, self.app.get_overview())
                return

            if raw_path == "/api/jobs":
                self._send_json(200, self.app.get_jobs(query_params))
                return

            if raw_path == "/api/crm/applications":
                try:
                    data = self.app.get_crm_applications(query_params)
                except ValueError as exc:
                    self._send_json(400, {"error": "invalid_status", "detail": str(exc)})
                    return
                self._send_json(200, data)
                return

            if raw_path == "/api/crm/search":
                self._send_json(200, self.app.search_crm(query_params))
                return

            if raw_path == "/api/runs":
                active_run, runs = self.app.runs.list_runs()
                self._send_json(200, {"active_run": active_run, "runs": runs})
                return

            if raw_path.startswith("/api/runs/"):
                run_id = raw_path[len("/api/runs/") :]
                if "/" in run_id or not RUN_ID_RE.fullmatch(run_id):
                    self._send_json(400, {"error": "invalid_run_id"})
                    return
                run_detail = self.app.runs.get_run(run_id)
                if run_detail is None:
                    self._send_json(404, {"error": "run_not_found"})
                    return
                self._send_json(200, {"run": run_detail})
                return

            if raw_path == "/api/audit/gate":
                self._send_json(200, self.app.get_audit_gate(query_params))
                return

            if raw_path == "/api/audit/reposts":
                self._send_json(200, self.app.get_audit_reposts(query_params))
                return

            if raw_path == "/api/profile":
                self._send_json(200, self.app.get_sanitized_profile())
                return

            self._send_json(404, {"error": "not_found"})
        except (sqlite3.Error, profile_loader.ProfileValidationError, FileNotFoundError):
            self._send_json(500, {"error": "internal_error"})
        except Exception:
            self._send_json(500, {"error": "internal_error"})

    def do_POST(self) -> None:
        self._body_consumed = False
        try:
            if not self._preflight_checks():
                return
            parsed = urlsplit(self.path)
            raw_path = parsed.path or "/"

            if not raw_path.startswith("/api/"):
                self._send_json(405, {"error": "method_not_allowed"}, is_api=False)
                return

            if raw_path == "/api/auth/login":
                self._handle_login()
                return

            if self._require_auth(require_csrf=True) is None:
                return

            if raw_path == "/api/auth/logout":
                ok, _, err_code, err_payload = self._read_json_body(allow_empty=True)
                if not ok:
                    self._send_json(err_code, err_payload)
                    return
                expired_cookie = self._build_session_cookie("", max_age=0)
                self._send_json(
                    200,
                    {"ok": True},
                    extra_headers=[("Set-Cookie", expired_cookie)],
                )
                return

            if raw_path == "/api/crm/status":
                ok, body, err_code, err_payload = self._read_json_body(allow_empty=False)
                if not ok or body is None:
                    self._send_json(err_code, err_payload)
                    return
                status_code, payload = self.app.update_crm_status(body)
                self._send_json(status_code, payload)
                return

            if raw_path == "/api/runs/start":
                ok, body, err_code, err_payload = self._read_json_body(allow_empty=True)
                if not ok or body is None:
                    self._send_json(err_code, err_payload)
                    return
                try:
                    params = validate_run_params(body)
                except ValueError as exc:
                    self._send_json(400, {"error": "invalid_params", "detail": str(exc)})
                    return
                started, run_data = self.app.runs.start_run(params)
                if not started:
                    self._send_json(409, {"error": "run_already_active", "active_run": run_data})
                    return
                self._send_json(202, {"run": run_data})
                return

            if raw_path.startswith("/api/runs/") and raw_path.endswith("/cancel"):
                ok, _, err_code, err_payload = self._read_json_body(allow_empty=True)
                if not ok:
                    self._send_json(err_code, err_payload)
                    return
                run_id = raw_path[len("/api/runs/") : -len("/cancel")]
                if "/" in run_id or not RUN_ID_RE.fullmatch(run_id):
                    self._send_json(400, {"error": "invalid_run_id"})
                    return
                outcome, run_data = self.app.runs.cancel_run(run_id)
                if outcome == "not_found":
                    self._send_json(404, {"error": "run_not_found"})
                    return
                if outcome == "not_running":
                    self._send_json(409, {"error": "run_not_running", "run": run_data})
                    return
                self._send_json(200, {"ok": True, "run": run_data})
                return

            self._send_json(404, {"error": "not_found"})
        except Exception:
            self._send_json(500, {"error": "internal_error"})

    def _handle_login(self) -> None:
        if not self.app.auth.auth_enabled:
            self._send_json(
                200,
                {
                    "authenticated": True,
                    "username": "local",
                    "csrf_token": self.app.auth.no_auth_csrf_token,
                },
            )
            return

        media_type = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if media_type != "application/json":
            self._send_json(415, {"error": "unsupported_media_type"})
            return

        client_ip = self._client_ip()
        limited, retry_after = self.app.rate_limiter.is_limited(client_ip)
        if limited:
            self._send_json(
                429,
                {"error": "too_many_attempts"},
                extra_headers=[("Retry-After", str(retry_after))],
            )
            return

        ok, body, err_code, err_payload = self._read_json_body(allow_empty=False)
        if not ok or body is None:
            self._send_json(err_code, err_payload)
            return

        reserved, retry_after = self.app.rate_limiter.try_reserve(client_ip)
        if not reserved:
            self._send_json(
                429,
                {"error": "too_many_attempts"},
                extra_headers=[("Retry-After", str(retry_after))],
            )
            return

        outcome = "aborted"
        try:
            if not self.app.login_semaphore.acquire(blocking=False):
                self._send_json(
                    429,
                    {"error": "login_busy"},
                    extra_headers=[("Retry-After", "5")],
                )
                return
            try:
                username = str(body.get("username") or "")
                password = str(body.get("password") or "")
                verified, detail = self.app.auth.verify_credentials(username, password)
            finally:
                self.app.login_semaphore.release()

            if not verified:
                if detail == "auth_not_configured":
                    self._send_json(503, {"error": "auth_not_configured"})
                    return
                outcome = "failed"
                self.app.rate_limiter.complete_attempt(client_ip, outcome=outcome)
                outcome = "done"
                self._send_json(401, {"error": "invalid_credentials"})
                return

            outcome = "succeeded"
            self.app.rate_limiter.complete_attempt(client_ip, outcome=outcome)
            outcome = "done"
        finally:
            if outcome != "done":
                self.app.rate_limiter.complete_attempt(client_ip, outcome="aborted")

        token, csrf_token = self.app.auth.issue_session(detail)
        cookie_val = self._build_session_cookie(token, max_age=SESSION_TTL_SECONDS)
        self._send_json(
            200,
            {
                "authenticated": True,
                "username": detail,
                "csrf_token": csrf_token,
            },
            extra_headers=[("Set-Cookie", cookie_val)],
        )

    def _handle_unsupported_mutation(self) -> None:
        self._body_consumed = False
        try:
            if not self._preflight_checks():
                return
            parsed = urlsplit(self.path)
            raw_path = parsed.path or "/"
            if raw_path.startswith("/api/"):
                if self._require_auth(require_csrf=True) is None:
                    return
                self._send_json(405, {"error": "method_not_allowed"})
                return
            self._send_json(405, {"error": "method_not_allowed"}, is_api=False)
        except Exception:
            self._send_json(500, {"error": "internal_error"})

    def do_PUT(self) -> None:
        self._handle_unsupported_mutation()

    def do_PATCH(self) -> None:
        self._handle_unsupported_mutation()

    def do_DELETE(self) -> None:
        self._handle_unsupported_mutation()


def create_server(
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    db_path: str | Path | None = None,
    web_dir: str | Path | None = None,
    auth_file: str | Path | None = None,
    runs_dir: str | Path | None = None,
    no_auth: bool = False,
    trust_proxy: bool | None = None,
    profile_path: str | Path | None = None,
    watchlist_path: str | Path | None = None,
    pipeline_cmd_builder: Callable[[dict[str, Any], Path, Path], list[str]] | None = None,
    quiet: bool = False,
) -> RadarHTTPServer:
    """Cria instancia ThreadingHTTPServer configurada e validada."""
    app = RadarWebApp(
        host=host,
        db_path=db_path,
        web_dir=web_dir,
        auth_file=auth_file,
        runs_dir=runs_dir,
        no_auth=no_auth,
        trust_proxy=trust_proxy,
        profile_path=profile_path,
        watchlist_path=watchlist_path,
        pipeline_cmd_builder=pipeline_cmd_builder,
        quiet=quiet,
    )
    return RadarHTTPServer((app.host, int(port)), RadarRequestHandler, app)


def build_arg_parser() -> argparse.ArgumentParser:
    default_host = os.getenv("RADAR_WEB_HOST", "").strip() or DEFAULT_HOST
    raw_port = os.getenv("RADAR_WEB_PORT", "").strip()
    try:
        default_port = int(raw_port) if raw_port else DEFAULT_PORT
    except ValueError:
        default_port = DEFAULT_PORT
    default_db = os.getenv("RADAR_DB_PATH", "").strip() or str(ROOT / "data" / "radar.sqlite3")
    default_auth = os.getenv("RADAR_AUTH_FILE", "").strip() or str(ROOT / "data" / "auth.json")
    default_trust_proxy = os.getenv("RADAR_TRUST_PROXY", "").strip().lower() in {"1", "true", "yes", "on"}

    parser = argparse.ArgumentParser(
        description="Servidor Web privado e CRM do Radar v3 (Python stdlib puro)."
    )
    parser.add_argument("--host", default=default_host, help="Host de bind (padrao env RADAR_WEB_HOST ou 127.0.0.1).")
    parser.add_argument("--port", type=int, default=default_port, help="Porta TCP (padrao env RADAR_WEB_PORT ou 8096).")
    parser.add_argument("--db-path", default=default_db, help="Caminho do SQLite local (padrao data/radar.sqlite3).")
    parser.add_argument("--web-dir", default=str(ROOT / "web"), help="Diretorio de arquivos estaticos da UI.")
    parser.add_argument("--auth-file", default=default_auth, help="Caminho do arquivo auth.json (padrao data/auth.json).")
    parser.add_argument("--runs-dir", default=str(ROOT / "data" / "web_runs"), help="Diretorio de execucoes web_runs.")
    parser.add_argument(
        "--no-auth",
        action="store_true",
        default=False,
        help="Desativa autenticacao (somente permitido em loopback 127.0.0.1/localhost/::1).",
    )
    parser.add_argument(
        "--trust-proxy",
        action="store_true",
        default=default_trust_proxy,
        help="Confia em X-Real-IP valido quando o peer for loopback (env RADAR_TRUST_PROXY=1).",
    )
    parser.add_argument(
        "--set-credentials",
        action="store_true",
        default=False,
        help="Cria ou atualiza o arquivo de credenciais com hash scrypt e encerra.",
    )
    parser.add_argument("--username", default="", help="Nome de usuario para --set-credentials.")
    parser.add_argument("--password-env", default="", help="Nome da variavel de ambiente com a senha para --set-credentials.")
    parser.add_argument(
        "--password-stdin",
        action="store_true",
        default=False,
        help="Le a senha pela entrada padrao (stdin) para --set-credentials.",
    )
    return parser


def _resolve_password_for_cli(args: argparse.Namespace) -> str:
    if args.password_env:
        env_name = str(args.password_env).strip()
        val = os.getenv(env_name, "")
        if not val:
            raise ValueError(f"Variavel de ambiente {env_name!r} vazia ou nao definida.")
        return val
    if args.password_stdin:
        raw = sys.stdin.readline()
        return raw.rstrip("\r\n")
    return getpass.getpass("Senha: ")


def _register_sigterm_handler(server: RadarHTTPServer) -> Any:
    if not hasattr(signal, "SIGTERM"):
        return None
    shutdown_started = threading.Event()

    def _on_sigterm(_signum: int, _frame: Any) -> None:
        if shutdown_started.is_set():
            return
        shutdown_started.set()
        threading.Thread(
            target=server.shutdown,
            name="radar-sigterm-shutdown",
            daemon=True,
        ).start()

    try:
        return signal.signal(signal.SIGTERM, _on_sigterm)
    except (ValueError, OSError):
        return None


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.set_credentials:
        username = str(args.username or "").strip()
        if not username:
            print("Erro: informe --username ao usar --set-credentials.", file=sys.stderr)
            return 2
        try:
            password = _resolve_password_for_cli(args)
            info = save_credentials(args.auth_file, username, password)
        except ValueError as exc:
            print(f"Erro: {exc}", file=sys.stderr)
            return 2
        print(f"Credenciais gravadas com sucesso para usuario '{info['username']}'.")
        return 0

    try:
        server = create_server(
            host=args.host,
            port=args.port,
            db_path=args.db_path,
            web_dir=args.web_dir,
            auth_file=args.auth_file,
            runs_dir=args.runs_dir,
            no_auth=args.no_auth,
            trust_proxy=args.trust_proxy,
        )
    except ValueError as exc:
        print(f"Erro de configuracao: {exc}", file=sys.stderr)
        return 2

    actual_host, actual_port = server.server_address[:2]
    host_display = f"[{actual_host}]" if ":" in str(actual_host) else str(actual_host)
    mode = "no-auth (loopback)" if args.no_auth else "auth-enabled"
    print(f"Radar v3 Web Server ouvindo em http://{host_display}:{actual_port} ({mode})")
    prev_sigterm = _register_sigterm_handler(server)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if prev_sigterm is not None and hasattr(signal, "SIGTERM"):
            try:
                signal.signal(signal.SIGTERM, prev_sigterm)
            except (ValueError, OSError):
                pass
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
