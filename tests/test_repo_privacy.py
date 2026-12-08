import fnmatch
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent

REQUIRED_GITIGNORE_ENTRIES: tuple[str, ...] = (
    "config/local/",
    "data/",
    ".env",
    "master_blacklist_urls.json",
    "all_seen_urls.json",
    "*.sqlite3*",
)

EXPECTED_DOCS_FILES: frozenset[str] = frozenset({"index.html", "app.js", "styles.css"})

_EXCLUDED_WALK_DIRS: frozenset[str] = frozenset({
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
})
_EXCLUDED_WALK_PREFIXES: tuple[str, ...] = (
    "config/local/",
    "data/",
)

# Padroes montados sem conter literais que disparem falso positivo neste proprio arquivo
_WIN_USER_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_])((?:[A-Za-z]:|/mnt/[A-Za-z])(?:\\{1,2}|/)" + "Users" + r"(?:\\{1,2}|/)([^\\/\s`'\"<>]+))",
    re.IGNORECASE,
)
_LINUX_HOME_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_.-])(/" + "home" + r"/([^/\s`'\"<>]+))",
)
_MAC_USER_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_.-])(/" + "Users" + r"/([^/\s`'\"<>]+))",
)
_PLACEHOLDER_USERS: frozenset[str] = frozenset({
    "...",
    "user",
    "username",
    "usuario",
    "example",
    "your-user",
    "your_user",
    "runner",
})

_PERSONAL_EMAIL_DOMAINS: tuple[str, ...] = (
    "gmail.com",
    "hotmail.com",
    "hotmail.com.br",
    "outlook.com",
    "outlook.com.br",
    "yahoo.com",
    "yahoo.com.br",
    "live.com",
    "icloud.com",
    "proton.me",
    "protonmail.com",
    "uol.com.br",
    "bol.com.br",
    "terra.com.br",
)
_PERSONAL_EMAIL_RE = re.compile(
    r"\b[A-Za-z0-9._%+-]+@(?:"
    + "|".join(re.escape(dom) for dom in _PERSONAL_EMAIL_DOMAINS)
    + r")\b",
    re.IGNORECASE,
)
_PERSONAL_PHONE_BR_RE = re.compile(
    r"(?:"
    r"(?<!\d)(?:"
    r"\+55[\s-]*\(?\d{2}\)?[\s-]*9\d{4}[-\s]?\d{4}"
    r"|\(\d{2}\)\s*9\d{4}[-\s]?\d{4}"
    r"|[1-9]\d\s+9\d{4}[-\s]\d{4}"
    r")(?!\d)"
    r"|\bwa\.me/55\d{8,13}\b"
    r")",
    re.IGNORECASE,
)
_CPF_FORMATTED_RE = re.compile(r"\b\d{3}\.\d{3}\.\d{3}-\d{2}\b")

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("google_api_key", re.compile("AI" + "za[0-9A-Za-z\\-_]{30,}")),
    ("github_token", re.compile(r"(?<![A-Za-z0-9_])gh" + r"[pousr]_[0-9A-Za-z]{20,}\b")),
    ("github_pat_fine", re.compile(r"(?<![A-Za-z0-9_])github_" + r"pat_[0-9A-Za-z_]{20,}\b")),
    ("anthropic_api_key", re.compile(r"(?<![A-Za-z0-9_])sk" + r"-ant-[0-9A-Za-z_-]{20,}")),
    ("openai_api_key", re.compile(r"(?<![A-Za-z0-9_])sk" + r"-(?!ant-)(?:proj-|svcacct-)?[0-9A-Za-z_-]{20,}")),
    ("nvidia_nim_key", re.compile(r"(?<![A-Za-z0-9_])nv" + r"api-[0-9A-Za-z_-]{20,}")),
    ("aws_access_key", re.compile(r"(?<![A-Za-z0-9_])AK" + r"IA[0-9A-Z]{16}\b")),
    (
        "private_key_block",
        re.compile("-----BEG" + "IN (?:(?:RSA |EC |OPENSSH |ENCRYPTED )?)PRIVATE KEY-----"),
    ),
)

_ALLOWED_TEST_SYNTHETIC_TOKEN_RE = re.compile(r"^gh" + r"p_TESTFAKE[0-9A-Za-z]+$")


def decode_bytes_for_privacy_scan(raw: bytes) -> str:
    """Decodifica bytes de texto suportando UTF-8, UTF-16 com BOM e UTF-16LE/BE sem BOM."""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace")
    if b"\x00" in raw:
        sample = raw[:4096]
        pairs = len(sample) // 2
        if pairs >= 2:
            even_nulls = sample[0 : pairs * 2 : 2].count(0)
            odd_nulls = sample[1 : pairs * 2 : 2].count(0)
            if odd_nulls / pairs >= 0.4 and even_nulls / pairs <= 0.1:
                return raw.decode("utf-16-le", errors="replace")
            if even_nulls / pairs >= 0.4 and odd_nulls / pairs <= 0.1:
                return raw.decode("utf-16-be", errors="replace")
    return raw.decode("utf-8-sig", errors="replace")


def _run_git(args: list[str], cwd: Path = ROOT) -> tuple[bool, str]:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except OSError:
        return False, ""
    return proc.returncode == 0, proc.stdout


def _collect_versionable_files(root: Path = ROOT) -> list[str]:
    """Lista arquivos rastreados e nao-ignorados do repositorio (com fallback sem git)."""
    if (root / ".git").exists():
        ok_t, out_t = _run_git(["-c", "core.quotepath=false", "ls-files", "-z"], cwd=root)
        ok_u, out_u = _run_git(
            ["-c", "core.quotepath=false", "ls-files", "--others", "--exclude-standard", "-z"],
            cwd=root,
        )
        if ok_t and ok_u:
            combined = sorted(
                {
                    entry.replace("\\", "/")
                    for entry in (out_t.split("\x00") + out_u.split("\x00"))
                    if entry and (root / entry).is_file()
                }
            )
            return combined

    found: list[str] = []
    for current, dirs, files in os.walk(root):
        rel_dir = Path(current).relative_to(root).as_posix()
        dirs[:] = [
            d
            for d in dirs
            if d not in _EXCLUDED_WALK_DIRS
            and not any(
                (f"{rel_dir}/{d}/" if rel_dir != "." else f"{d}/").startswith(prefix)
                for prefix in _EXCLUDED_WALK_PREFIXES
            )
        ]
        for fname in files:
            rel_path = f"{rel_dir}/{fname}" if rel_dir != "." else fname
            if any(rel_path.startswith(prefix) for prefix in _EXCLUDED_WALK_PREFIXES):
                continue
            found.append(rel_path)
    return sorted(found)


def _git_index_eol_map(root: Path = ROOT) -> dict[str, str]:
    ok, out = _run_git(["-c", "core.quotepath=false", "ls-files", "--eol", "-z"], cwd=root)
    if not ok:
        return {}
    mapping: dict[str, str] = {}
    for entry in out.split("\x00"):
        if "\t" not in entry:
            continue
        meta, path = entry.split("\t", 1)
        parts = meta.split()
        index_eol = parts[0] if parts else ""
        if path:
            mapping[path.replace("\\", "/")] = index_eol
    return mapping


def _git_dirty_paths(root: Path = ROOT) -> set[str]:
    ok, out = _run_git(["-c", "core.quotepath=false", "status", "--porcelain", "-z"], cwd=root)
    if not ok:
        return set()
    dirty: set[str] = set()
    tokens = out.split("\x00")
    idx = 0
    while idx < len(tokens):
        entry = tokens[idx]
        idx += 1
        if len(entry) < 4:
            continue
        status_code = entry[:2]
        raw_path = entry[3:]
        if raw_path:
            dirty.add(raw_path.replace("\\", "/"))
        if "R" in status_code or "C" in status_code:
            idx += 1
    return dirty


def _is_git_autocrlf_enabled(root: Path = ROOT) -> bool:
    ok, out = _run_git(["config", "--bool", "core.autocrlf"], cwd=root)
    return ok and out.strip().lower() == "true"


def scan_text_for_privacy_leaks(text: str, rel_path: str = "") -> list[str]:
    """Audita texto versionavel em busca de caminhos locais, PII pessoal e segredos."""
    findings: list[str] = []
    norm_rel = rel_path.replace("\\", "/")
    is_test_file = norm_rel.startswith("tests/")

    for match in _WIN_USER_PATH_RE.finditer(text):
        raw_segment = match.group(2)
        user_segment = raw_segment.strip(".,;:)]}\"")
        if not user_segment or user_segment.lower() in _PLACEHOLDER_USERS or raw_segment.startswith("."):
            continue
        findings.append(f"windows_user_path:{match.group(1)}")

    for match in _LINUX_HOME_PATH_RE.finditer(text):
        raw_segment = match.group(2)
        user_segment = raw_segment.strip(".,;:)]}\"")
        if not user_segment or user_segment.lower() in _PLACEHOLDER_USERS or raw_segment.startswith("."):
            continue
        findings.append(f"linux_home_path:{match.group(1)}")

    for match in _MAC_USER_PATH_RE.finditer(text):
        raw_segment = match.group(2)
        user_segment = raw_segment.strip(".,;:)]}\"")
        if not user_segment or user_segment.lower() in _PLACEHOLDER_USERS or raw_segment.startswith("."):
            continue
        findings.append(f"mac_user_path:{match.group(1)}")

    for match in _PERSONAL_EMAIL_RE.finditer(text):
        findings.append(f"personal_email:{match.group(0)}")

    for match in _PERSONAL_PHONE_BR_RE.finditer(text):
        findings.append(f"personal_phone:{match.group(0)}")

    for match in _CPF_FORMATTED_RE.finditer(text):
        findings.append(f"cpf_br:{match.group(0)}")

    for label, pattern in _SECRET_PATTERNS:
        for match in pattern.finditer(text):
            token = match.group(0)
            if is_test_file and _ALLOWED_TEST_SYNTHETIC_TOKEN_RE.fullmatch(token):
                continue
            findings.append(f"{label}:{token[:12]}...")

    return findings


def find_forbidden_versionable_files(paths: list[str]) -> list[str]:
    """Identifica caminhos privados, segredos ou bancos locais que nao podem ser versionados."""
    violations: list[str] = []
    for rel in paths:
        norm = rel.replace("\\", "/")
        name = Path(norm).name
        name_lower = name.lower()
        if norm.startswith("config/local/"):
            violations.append(f"config/local rastreado: {norm}")
        elif norm.startswith("data/"):
            violations.append(f"data/ rastreado: {norm}")
        elif name_lower == ".env" or (name_lower.startswith(".env.") and name_lower != ".env.example"):
            violations.append(f".env rastreado: {norm}")
        elif name_lower in {"master_blacklist_urls.json", "all_seen_urls.json"}:
            violations.append(f"blacklist privada rastreada: {norm}")
        elif fnmatch.fnmatch(name_lower, "*credentials*.json"):
            violations.append(f"credenciais rastreadas: {norm}")
        elif fnmatch.fnmatch(name_lower, "cookies*.txt"):
            violations.append(f"cookies rastreados: {norm}")
        elif name_lower.endswith(
            (".sqlite3", ".sqlite3-wal", ".sqlite3-shm", ".db", ".db-wal", ".db-shm", ".log", ".pem", ".key")
        ):
            violations.append(f"arquivo local/segredo rastreado: {norm}")
    return violations


def _requires_utf8_lf_check(rel_path: str) -> bool:
    norm = rel_path.replace("\\", "/")
    if norm.startswith("output/") and norm.endswith(".csv"):
        return False
    if norm.startswith("docs/"):
        return True
    if norm.startswith("config/") and norm.endswith(".json"):
        return True
    if "/" not in norm and norm.endswith(".json"):
        return True
    return norm.endswith((".py", ".md", ".yml", ".yaml"))


class RepoPrivacyAndHygieneTests(unittest.TestCase):
    def test_gitignore_protects_all_private_and_local_paths(self):
        gitignore_path = ROOT / ".gitignore"
        self.assertTrue(gitignore_path.is_file(), ".gitignore deve existir na raiz")
        lines = {
            line.strip()
            for line in gitignore_path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        }
        missing = [entry for entry in REQUIRED_GITIGNORE_ENTRIES if entry not in lines]
        self.assertEqual(missing, [], f"Entradas obrigatorias ausentes no .gitignore: {missing}")

    def test_no_private_or_local_files_are_versionable(self):
        versionable = _collect_versionable_files(ROOT)
        self.assertGreater(len(versionable), 0, "Lista de arquivos versionaveis nao pode estar vazia")

        violations = find_forbidden_versionable_files(versionable)
        self.assertEqual(violations, [], f"Arquivos privados versionaveis detectados: {violations}")

    def test_no_versionable_file_contains_local_paths_pii_or_secrets(self):
        versionable = _collect_versionable_files(ROOT)
        all_leaks: list[str] = []

        for rel in versionable:
            file_path = ROOT / rel
            raw = file_path.read_bytes()
            text = decode_bytes_for_privacy_scan(raw)
            leaks = scan_text_for_privacy_leaks(text, rel_path=rel)
            if leaks:
                all_leaks.append(f"{rel} -> {', '.join(leaks)}")

        self.assertEqual(all_leaks, [], f"Vazamentos de privacidade/segredos detectados: {all_leaks}")

    def test_docs_public_pages_directory_contains_only_expected_assets(self):
        docs_dir = ROOT / "docs"
        self.assertTrue(docs_dir.is_dir(), "Diretorio publico docs/ deve existir")
        entries = sorted(
            p.relative_to(docs_dir).as_posix()
            for p in docs_dir.rglob("*")
            if p.name not in {".DS_Store", "Thumbs.db"}
        )
        self.assertEqual(
            set(entries),
            EXPECTED_DOCS_FILES,
            f"docs/ deve conter exclusivamente {sorted(EXPECTED_DOCS_FILES)}, encontrado: {entries}",
        )

    def test_versionable_text_files_use_utf8_without_bom_and_lf(self):
        versionable = _collect_versionable_files(ROOT)
        autocrlf = _is_git_autocrlf_enabled(ROOT)
        index_eol = _git_index_eol_map(ROOT) if autocrlf else {}
        dirty = _git_dirty_paths(ROOT) if autocrlf else set()

        format_errors: list[str] = []
        for rel in versionable:
            if not _requires_utf8_lf_check(rel):
                continue
            file_path = ROOT / rel
            raw = file_path.read_bytes()
            if raw.startswith(b"\xef\xbb\xbf"):
                format_errors.append(f"{rel}: contem BOM UTF-8")
            try:
                raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                format_errors.append(f"{rel}: UTF-8 invalido ({exc})")

            if b"\r\n" in raw or b"\r" in raw:
                # No Windows com core.autocrlf=true, arquivos tracked e inalterados com i/lf no index
                # sao convertidos pelo proprio git checkout; novos/modificados ou i/crlf falham sempre.
                if autocrlf and rel not in dirty and index_eol.get(rel) == "i/lf":
                    continue
                format_errors.append(f"{rel}: contem CRLF/CR (esperado LF puro)")

        self.assertEqual(format_errors, [], f"Violacoes de encoding UTF-8 sem BOM / LF: {format_errors}")

    def test_privacy_scanner_detects_synthetic_leaks_and_allows_generic_placeholders(self):
        # Construcao em memoria por concatenacao para nao deixar literais no proprio codigo
        synthetic_cases = [
            ("win_single", "C:" + "\\" + "Users" + "\\" + "FulanoReal" + "\\projetos"),
            ("win_json_escaped", '{"path": "C:' + "\\\\" + "Users" + "\\\\" + 'FulanoReal\\\\dados.json"}'),
            ("wsl_path", "/mnt/c/" + "Users" + "/FulanoReal/projetos"),
            ("nix_trailing", "/" + "home" + "/" + "fulanoreal" + "/app"),
            ("nix_no_slash", "HOME=/" + "home" + "/" + "fulanoreal"),
            ("mac_no_slash", "DIR=/" + "Users" + "/" + "fulanoreal"),
            ("mail_gmail", "pessoa.real" + "@" + "gmail.com"),
            ("mail_proton", "pessoa.real" + "@" + "proton.me"),
            ("mail_protonmail", "pessoa.real" + "@" + "protonmail.com"),
            ("mail_uol", "pessoa.real" + "@" + "uol.com.br"),
            ("mail_bol", "pessoa.real" + "@" + "bol.com.br"),
            ("mail_terra", "pessoa.real" + "@" + "terra.com.br"),
            ("mail_icloud", "pessoa.real" + "@" + "icloud.com"),
            ("phone_e164", "+55 (83) 9" + "8765-4321"),
            ("phone_parens_no_dash", "(83) 9" + "87654321"),
            ("phone_no_parens", "83 9" + "8765-4321"),
            ("phone_wame", "https://wa" + ".me/55839" + "87654321"),
            ("cpf_br", "CPF: 123" + ".456." + "789-01"),
            ("google_key", "AI" + "za" + ("A1b2C3d4E5" * 4)),
            ("ghp_token", "gh" + "p_" + ("X9y8Z7w6V5" * 3)),
            ("gho_token", "gh" + "o_" + ("X9y8Z7w6V5" * 3)),
            ("ghu_token", "gh" + "u_" + ("X9y8Z7w6V5" * 3)),
            ("ghs_token", "gh" + "s_" + ("X9y8Z7w6V5" * 3)),
            ("ghr_token", "gh" + "r_" + ("X9y8Z7w6V5" * 3)),
            ("ghpat_token", "github_" + "pat_" + ("11AbCdEfGh" * 3)),
            ("sk_classic", "sk" + "-" + ("AbCdEf1234" * 3)),
            ("sk_proj", "sk" + "-proj-" + ("AbCdEf1234" * 3)),
            ("sk_svcacct", "sk" + "-svcacct-" + ("AbCdEf1234" * 3)),
            ("sk_ant", "sk" + "-ant-" + ("AbCdEf1234" * 3)),
            ("nvapi_key", "nv" + "api-" + ("AbCdEf1234" * 3)),
            ("aws_akia", "AK" + "IAIOSFODNN7EXAMPLE"),
            ("pk_rsa", "-----BEG" + "IN RSA PRIVATE KEY-----"),
            ("pk_encrypted", "-----BEG" + "IN ENCRYPTED PRIVATE KEY-----"),
        ]

        for label, sample in synthetic_cases:
            with self.subTest(case=label):
                leaks = scan_text_for_privacy_leaks(sample, rel_path="src/demo.py")
                self.assertTrue(leaks, f"Scanner deveria ter detectado vazamento sintetico ({label})")

        # Decodificacao UTF-16LE com BOM (PowerShell 5.1 >) e sem BOM
        utf16_secret = "C:" + "\\" + "Users" + "\\" + "FulanoPS" + "\\segredo " + "nv" + "api-" + ("ZxYwVu1234" * 3)
        for label, raw_bytes in (
            ("utf16_bom", utf16_secret.encode("utf-16")),
            ("utf16_le_nobom", utf16_secret.encode("utf-16-le")),
        ):
            with self.subTest(encoding=label):
                decoded = decode_bytes_for_privacy_scan(raw_bytes)
                leaks = scan_text_for_privacy_leaks(decoded, rel_path="output/log.txt")
                self.assertTrue(any(item.startswith("windows_user_path:") for item in leaks), leaks)
                self.assertTrue(any(item.startswith("nvidia_nim_key:") for item in leaks), leaks)

        # Arquivos privados/locais bloqueados e checagem UTF-8/LF para JSON na raiz
        forbidden_samples = [
            "client_credentials.json",
            "config/google_credentials_prod.json",
            "cookies_session.txt",
            "debug.log",
            "radar.db-wal",
            "radar.db-shm",
        ]
        found_forbidden = find_forbidden_versionable_files(forbidden_samples)
        self.assertEqual(len(found_forbidden), len(forbidden_samples), found_forbidden)
        self.assertTrue(_requires_utf8_lf_check("perfil.json"))

        # Placeholders genericos de documentacao nao geram falso positivo
        placeholder_doc = (
            "Proibido gravar C:" + "\\" + "Users" + "\\" + "... ou "
            "/" + "home" + "/user ou /" + "home" + "/<USER> ou "
            "/" + "Users" + "/username ou id=100923456789"
        )
        self.assertEqual(scan_text_for_privacy_leaks(placeholder_doc, rel_path="constitution.md"), [])

    def test_collect_versionable_files_uses_quotepath_false_and_nul_delimited_unicode_names(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            (tmp / ".git").mkdir()
            tracked_file = tmp / "relatório_ação.md"
            untracked_file = tmp / "anotação_vaga.txt"
            tracked_file.write_text("ok\n", encoding="utf-8")
            untracked_file.write_text("ok\n", encoding="utf-8")

            recorded_calls: list[list[str]] = []

            def _fake_run_git(args: list[str], cwd: Path = ROOT) -> tuple[bool, str]:
                recorded_calls.append(list(args))
                if "--others" in args:
                    return True, "anotação_vaga.txt\x00"
                return True, "relatório_ação.md\x00"

            with mock.patch.object(sys.modules[__name__], "_run_git", side_effect=_fake_run_git):
                collected = _collect_versionable_files(tmp)

        self.assertEqual(collected, ["anotação_vaga.txt", "relatório_ação.md"])
        self.assertEqual(
            recorded_calls,
            [
                ["-c", "core.quotepath=false", "ls-files", "-z"],
                ["-c", "core.quotepath=false", "ls-files", "--others", "--exclude-standard", "-z"],
            ],
        )


if __name__ == "__main__":
    unittest.main()
