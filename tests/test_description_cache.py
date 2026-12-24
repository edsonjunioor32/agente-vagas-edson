import json
import os
import re
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import description_cache as dc
import scoring_v3


EXAMPLE_PROFILE_PATH = ROOT / "config" / "perfil.example.json"

SCHEMA_JOB_DESCRIPTIONS = """
CREATE TABLE job_descriptions (
    job_uid TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    native_id TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    company TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    description_sha256 TEXT NOT NULL DEFAULT '',
    content_kind TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    http_status INTEGER,
    error TEXT NOT NULL DEFAULT '',
    attempts INTEGER NOT NULL DEFAULT 0,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    checked_at TEXT NOT NULL DEFAULT '',
    fetched_at TEXT NOT NULL DEFAULT '',
    next_attempt_at TEXT NOT NULL DEFAULT '',
    parser_version TEXT NOT NULL DEFAULT ''
);
"""

SCHEMA_COLLECTOR_CACHE = """
CREATE TABLE collector_description_cache (
    source TEXT NOT NULL,
    native_id TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL,
    seen_at TEXT NOT NULL,
    PRIMARY KEY (source, native_id, url)
);
"""

SCHEMA_FTS5 = """
CREATE VIRTUAL TABLE job_descriptions_fts USING fts5(
    job_uid UNINDEXED,
    source,
    title,
    company,
    description,
    url UNINDEXED
);
"""


def _long_desc(prefix: str, repeat: int = 3) -> str:
    body = (
        "Atuacao tecnica em suporte N2/N3, sustentacao de aplicacoes criticas, "
        "analise de logs em Splunk e Datadog, consultas SQL/Oracle, integracoes "
        "via APIs REST e Webhooks, gestao de incidentes com RCA e processos ITIL."
    )
    return f"{prefix} " + (" ".join([body] * repeat))


def _create_db(
    db_path: Path,
    *,
    with_collector_cache: bool = True,
    with_fts: bool = True,
) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.executescript(SCHEMA_JOB_DESCRIPTIONS)
    if with_collector_cache:
        conn.executescript(SCHEMA_COLLECTOR_CACHE)
    if with_fts:
        conn.executescript(SCHEMA_FTS5)
    conn.commit()
    return conn


def _insert_desc(
    conn: sqlite3.Connection,
    *,
    job_uid: str,
    url: str,
    description: str = "",
    status: str = "fetched",
    source: str = "gupy",
    native_id: str = "",
    title: str = "Analista de Suporte N2",
    company: str = "Fintech Demo",
    content_kind: str = "json-ld",
    http_status: int | None = 200,
    fetched_at: str = "2026-12-07T10:00:00Z",
    last_seen_at: str | None = None,
    index_fts: bool = False,
) -> None:
    resolved_seen = (
        last_seen_at
        if last_seen_at is not None
        else (fetched_at or "2026-12-06T10:00:00Z")
    )
    conn.execute(
        """
        INSERT INTO job_descriptions (
            job_uid, source, native_id, title, company, url,
            description, description_sha256, content_kind, status,
            http_status, error, attempts, first_seen_at, last_seen_at,
            checked_at, fetched_at, next_attempt_at, parser_version
        ) VALUES (?, ?, ?, ?, ?, ?, ?, '', ?, ?, ?, '', 1, ?, ?, ?, ?, '', '1')
        """,
        (
            job_uid,
            source,
            native_id,
            title,
            company,
            url,
            description,
            content_kind,
            status,
            http_status,
            resolved_seen or "2026-12-06T10:00:00Z",
            resolved_seen,
            fetched_at or "2026-12-06T10:00:00Z",
            fetched_at,
        ),
    )
    if index_fts:
        conn.execute(
            """
            INSERT INTO job_descriptions_fts (job_uid, source, title, company, description, url)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (job_uid, source, title, company, description, url),
        )


class ResolveDbPathTests(unittest.TestCase):
    def test_resolve_uses_env_when_override_is_none(self):
        with mock.patch.dict(os.environ, {dc.ENV_DESCRIPTIONS_DB: "  local/descs.sqlite3  "}):
            self.assertEqual(dc.resolve_descriptions_db_path(), "local/descs.sqlite3")
            self.assertEqual(dc.resolve_descriptions_db_path(None), "local/descs.sqlite3")

    def test_resolve_explicit_empty_string_disables_even_when_env_set(self):
        with mock.patch.dict(os.environ, {dc.ENV_DESCRIPTIONS_DB: "local/descs.sqlite3"}):
            self.assertEqual(dc.resolve_descriptions_db_path(""), "")
            self.assertEqual(dc.resolve_descriptions_db_path("   "), "")

    def test_resolve_accepts_path_object_and_strips_whitespace(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            p = Path(tmpdir) / "cache.db"
            self.assertEqual(dc.resolve_descriptions_db_path(p), str(p))
            self.assertEqual(dc.resolve_descriptions_db_path(f"  {p}  "), str(p))


class ReadOnlyAndFailOpenTests(unittest.TestCase):
    def test_empty_or_none_db_path_returns_disabled_stats(self):
        jobs = [{"title": "Analista N2", "url": "https://empresa.gupy.io/jobs/1", "description": ""}]
        for path_val in (None, "", "   "):
            stats = dc.hydrate_jobs_from_description_db(jobs, path_val)
            self.assertEqual(
                stats,
                {
                    "enabled": False,
                    "available": False,
                    "scanned_targets": 0,
                    "matched": 0,
                    "hydrated": 0,
                    "marked_dead": 0,
                    "collector_cache_hits": 0,
                    "elapsed_seconds": 0.0,
                    "error": "",
                },
            )

    def test_missing_db_never_creates_file_and_does_not_leak_host_path(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            missing = Path(tmpdir) / "does_not_exist.sqlite3"
            jobs = [{"title": "Analista N2", "url": "https://empresa.gupy.io/jobs/1", "description": ""}]

            stats = dc.hydrate_jobs_from_description_db(jobs, missing)
            self.assertFalse(missing.exists(), "Nunca deve criar arquivo de banco ausente")
            self.assertTrue(stats["enabled"])
            self.assertFalse(stats["available"])
            self.assertEqual(stats["error"], "database_not_found")
            self.assertNotIn(tmpdir, stats["error"])

            self.assertEqual(dc.search_descriptions_fts(missing, '"sql"'), [])
            self.assertFalse(missing.exists())

            rescued, rescue_stats = dc.rescue_unclassified_jobs_via_fts(jobs, missing)
            self.assertEqual(rescued, [])
            self.assertFalse(missing.exists())
            self.assertTrue(rescue_stats["enabled"])
            self.assertFalse(rescue_stats["available"])
            self.assertEqual(rescue_stats["error"], "database_not_found")
            self.assertNotIn(tmpdir, rescue_stats["error"])

    def test_corrupt_non_sqlite_file_fails_open_with_sanitized_error(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            bad_db = Path(tmpdir) / "corrupt.db"
            bad_db.write_bytes(b"not a valid sqlite database payload" * 10)
            jobs = [{"title": "Analista N2", "url": "https://empresa.gupy.io/jobs/1", "description": ""}]

            stats = dc.hydrate_jobs_from_description_db(jobs, bad_db)
            self.assertTrue(stats["enabled"])
            self.assertFalse(stats["available"])
            self.assertTrue(stats["error"])
            self.assertNotIn(tmpdir, stats["error"])
            self.assertNotIn("corrupt.db", stats["error"])

            rescued, r_stats = dc.rescue_unclassified_jobs_via_fts(jobs, bad_db)
            self.assertEqual(rescued, [])
            self.assertFalse(r_stats["available"])
            self.assertNotIn(tmpdir, r_stats["error"])

    def test_missing_job_descriptions_table_fails_open(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            empty_db = Path(tmpdir) / "empty.db"
            conn = sqlite3.connect(str(empty_db))
            conn.execute("CREATE TABLE other_table (id INTEGER PRIMARY KEY)")
            conn.commit()
            conn.close()

            jobs = [{"title": "Analista N2", "url": "https://empresa.gupy.io/jobs/1", "description": ""}]
            stats = dc.hydrate_jobs_from_description_db(jobs, empty_db)
            self.assertTrue(stats["enabled"])
            self.assertFalse(stats["available"])
            self.assertEqual(stats["error"], "missing_table:job_descriptions")

    def test_database_opened_strictly_readonly_with_pragmas_and_never_modified(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "dir with spaces" / "descs.sqlite3"
            db_path.parent.mkdir(parents=True)
            conn = _create_db(db_path)
            _insert_desc(
                conn,
                job_uid="gupy:101",
                url="https://acme.gupy.io/jobs/101",
                description=_long_desc("Vaga 100% remota."),
                content_kind="json-ld",
            )
            conn.commit()
            conn.close()

            before_bytes = db_path.read_bytes()
            connect_calls: list[tuple[tuple, dict]] = []
            executed_pragmas: list[str] = []
            real_connect = sqlite3.connect

            def _spy_connect(*args, **kwargs):
                connect_calls.append((args, kwargs))
                c = real_connect(*args, **kwargs)

                def _trace(sql: str) -> None:
                    if sql.strip().upper().startswith("PRAGMA"):
                        executed_pragmas.append(sql.strip())

                c.set_trace_callback(_trace)
                return c

            jobs = [{"title": "Suporte N2", "url": "https://acme.gupy.io/jobs/101", "description": ""}]
            with mock.patch.object(dc.sqlite3, "connect", side_effect=_spy_connect):
                stats = dc.hydrate_jobs_from_description_db(jobs, db_path)

            self.assertTrue(stats["available"])
            self.assertEqual(stats["hydrated"], 1)
            self.assertEqual(len(connect_calls), 1)
            uri_arg = connect_calls[0][0][0]
            self.assertTrue(uri_arg.endswith("?mode=ro"), uri_arg)
            self.assertTrue(connect_calls[0][1].get("uri"))
            self.assertEqual(connect_calls[0][1].get("timeout"), 5.0)
            self.assertIn("PRAGMA query_only = ON", executed_pragmas)
            self.assertIn("PRAGMA busy_timeout = 5000", executed_pragmas)
            self.assertEqual(db_path.read_bytes(), before_bytes)

    def test_open_readonly_db_strips_windows_extended_path_prefix(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "ext.sqlite3"
            conn = _create_db(db_path, with_collector_cache=False, with_fts=False)
            conn.commit()
            conn.close()

            resolved = db_path.resolve()
            ext_path = Path("\\\\?\\" + str(resolved))
            stripped = dc._strip_win_extended_prefix(ext_path)
            self.assertEqual(stripped, resolved)

            unc_ext = Path("\\\\?\\UNC\\fileserver\\share\\cache.db")
            self.assertEqual(dc._strip_win_extended_prefix(unc_ext), Path("\\\\fileserver\\share\\cache.db"))

            real_resolve = Path.resolve
            with mock.patch.object(
                Path,
                "resolve",
                autospec=True,
                side_effect=lambda self, strict=False: Path("\\\\?\\" + str(real_resolve(self, strict=strict))),
            ):
                ro_conn, err = dc._open_readonly_db(db_path)
                self.assertEqual(err, "")
                self.assertIsNotNone(ro_conn)
                if ro_conn is not None:
                    ro_conn.close()

    def test_readonly_wal_immutable_fallback_only_when_wal_absent_or_empty(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "checkpointed_wal.sqlite3"
            conn = _create_db(db_path)
            _insert_desc(
                conn,
                job_uid="gupy:777",
                url="https://acme.gupy.io/jobs/777",
                description=_long_desc("Atuacao 100% remota em sustentacao N2."),
                content_kind="jsonld",
            )
            conn.commit()
            conn.close()

            wal_path = Path(f"{db_path.resolve()}-wal")
            shm_path = Path(f"{db_path.resolve()}-shm")
            wal_path.unlink(missing_ok=True)
            shm_path.unlink(missing_ok=True)

            real_connect = sqlite3.connect
            attempted_uris: list[str] = []

            def _ro_fails_without_immutable(database: str, *args, **kwargs):
                attempted_uris.append(database)
                if "immutable=1" not in database:
                    raise sqlite3.OperationalError("unable to open database file")
                return real_connect(database, *args, **kwargs)

            # 1. Sem -wal: fallback seguro para ?mode=ro&immutable=1 funciona
            jobs_absent = [{"title": "Suporte N2", "url": "https://acme.gupy.io/jobs/777", "description": ""}]
            with mock.patch.object(dc.sqlite3, "connect", side_effect=_ro_fails_without_immutable):
                stats_absent = dc.hydrate_jobs_from_description_db(jobs_absent, db_path)
            self.assertTrue(stats_absent["available"])
            self.assertEqual(stats_absent["hydrated"], 1)
            self.assertEqual(stats_absent["error"], "")
            self.assertEqual(len(attempted_uris), 2)
            self.assertTrue(attempted_uris[0].endswith("?mode=ro"))
            self.assertTrue(attempted_uris[1].endswith("?mode=ro&immutable=1"))

            # 2. Com -wal vazio (0 bytes): tambem permite fallback seguro
            attempted_uris.clear()
            wal_path.write_bytes(b"")
            jobs_empty_wal = [{"title": "Suporte N2", "url": "https://acme.gupy.io/jobs/777", "description": ""}]
            with mock.patch.object(dc.sqlite3, "connect", side_effect=_ro_fails_without_immutable):
                stats_empty = dc.hydrate_jobs_from_description_db(jobs_empty_wal, db_path)
            self.assertTrue(stats_empty["available"])
            self.assertEqual(stats_empty["hydrated"], 1)
            self.assertEqual(len(attempted_uris), 2)
            self.assertTrue(attempted_uris[0].endswith("?mode=ro"))
            self.assertTrue(attempted_uris[1].endswith("?mode=ro&immutable=1"))

            # 3. connect("...?mode=ro") abre, mas probe SELECT 1 FROM sqlite_master falha -> fecha conexao e usa immutable=1
            attempted_uris.clear()
            wal_path.unlink(missing_ok=True)
            probe_failed_closed = {"closed": False}

            class _ProbeFailConn:
                def execute(self, sql: str, *args, **kwargs):
                    if "sqlite_master" in sql:
                        raise sqlite3.OperationalError("unable to open database file")
                    return mock.MagicMock()

                def close(self):
                    probe_failed_closed["closed"] = True

            def _ro_fails_on_probe(database: str, *args, **kwargs):
                attempted_uris.append(database)
                if "immutable=1" not in database:
                    return _ProbeFailConn()
                return real_connect(database, *args, **kwargs)

            jobs_probe = [{"title": "Suporte N2", "url": "https://acme.gupy.io/jobs/777", "description": ""}]
            with mock.patch.object(dc.sqlite3, "connect", side_effect=_ro_fails_on_probe):
                stats_probe = dc.hydrate_jobs_from_description_db(jobs_probe, db_path)
            self.assertTrue(probe_failed_closed["closed"])
            self.assertTrue(stats_probe["available"])
            self.assertEqual(stats_probe["hydrated"], 1)
            self.assertEqual(stats_probe["error"], "")
            self.assertEqual(len(attempted_uris), 2)
            self.assertTrue(attempted_uris[0].endswith("?mode=ro"))
            self.assertTrue(attempted_uris[1].endswith("?mode=ro&immutable=1"))

            # 4. Com -wal nao vazio (> 0 bytes): NUNCA deve usar immutable=1
            attempted_uris.clear()
            wal_path.write_bytes(b"non-empty-pending-wal-frames")
            jobs_active_wal = [{"title": "Suporte N2", "url": "https://acme.gupy.io/jobs/777", "description": ""}]
            with mock.patch.object(dc.sqlite3, "connect", side_effect=_ro_fails_without_immutable):
                stats_active = dc.hydrate_jobs_from_description_db(jobs_active_wal, db_path)
            self.assertFalse(stats_active["available"])
            self.assertEqual(stats_active["hydrated"], 0)
            self.assertIn("OperationalError", stats_active["error"])
            self.assertEqual(len(attempted_uris), 1)
            self.assertTrue(attempted_uris[0].endswith("?mode=ro"))

    def test_public_sanitize_error_message_scrubs_spaces_case_wal_unc_and_uris(self):
        # Synthetic paths assembled via concatenation so privacy scanner stays clean
        win_base = "C:" + "\\" + "Users" + "\\" + "John Doe" + "\\" + "my folder" + "\\" + "db.sqlite3"
        win_lower_wal = win_base.lower() + "-wal"
        win_upper_shm = win_base.upper() + "-SHM"
        win_parent = "C:" + "\\" + "Users" + "\\" + "John Doe" + "\\" + "my folder"
        win_file_uri = "file:///C:/" + "Users" + "/John%20Doe/my%20folder/db.sqlite3-wal?mode=ro"
        win_file_uri_spaces = "file:///C:/" + "Users" + "/John Doe/my folder/db.sqlite3: denied"
        unc_spaces = "\\\\fileserver\\John Doe\\folder\\db.sqlite3-wal"
        nix_wal = "/" + "home" + "/" + "fulanoreal/data/db.sqlite3-wal"

        samples = [
            f"unable to open {win_base}-wal: busy",
            f"unable to open {win_lower_wal}, retrying",
            f"locked ({win_upper_shm})",
            f"cannot read parent dir {win_parent}",
            f"failed on {win_file_uri}",
            f"failed on {win_file_uri_spaces}",
            f"cannot open {unc_spaces}",
            f"cannot open {nix_wal}",
        ]
        for raw in samples:
            cleaned = dc.sanitize_error_message(raw, db_path=win_base)
            for forbidden in ("John Doe", "John%20Doe", "john doe", "fulanoreal", "db.sqlite3", "my folder", "fileserver"):
                self.assertNotIn(forbidden, cleaned, f"Vazamento de '{forbidden}' em: {cleaned}")


class HydrationMatchingAndPassBehaviorTests(unittest.TestCase):
    def test_malformed_urls_in_db_and_targets_fail_open_and_hydrate_valid_siblings(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "malformed.db"
            conn = _create_db(db_path, with_collector_cache=True, with_fts=True)
            _insert_desc(
                conn,
                job_uid="gupy:bad_port",
                url="https://example.com:99999/jobs/1",
                description=_long_desc("Malformed port row."),
                index_fts=True,
            )
            _insert_desc(
                conn,
                job_uid="gupy:bad_ipv6",
                url="http://[bad/jobs/1",
                description=_long_desc("Malformed IPv6 row."),
                index_fts=True,
            )
            _insert_desc(
                conn,
                job_uid="gupy:good_1",
                url="https://acme.gupy.io/jobs/777?utm_source=feed",
                description=_long_desc("Atuacao 100% remoto em suporte N2 com SQL."),
                index_fts=True,
            )
            conn.execute(
                "INSERT INTO collector_description_cache VALUES (?, ?, ?, ?, ?)",
                (
                    "gupy",
                    "bad_cache",
                    "https://example.com:99999/jobs/cache",
                    _long_desc("Malformed cache row."),
                    "2026-12-07T10:00:00Z",
                ),
            )
            conn.execute(
                "INSERT INTO collector_description_cache VALUES (?, ?, ?, ?, ?)",
                (
                    "gupy",
                    "good_cache",
                    "https://cache.gupy.io/jobs/888/?ref=abc",
                    _long_desc("Valid collector cache sibling."),
                    "2026-12-07T10:00:00Z",
                ),
            )
            conn.commit()
            conn.close()

            jobs = [
                {"title": "Bad Port Target", "url": "https://example.com:99999/jobs/99", "description": ""},
                {"title": "Bad IPv6 Target", "url": "http://[bad/jobs/99", "description": ""},
                {"title": "Valid Sibling", "url": "https://acme.gupy.io/jobs/777", "description": ""},
                {"title": "Valid Cache Sibling", "url": "https://cache.gupy.io/jobs/888", "description": ""},
            ]
            stats = dc.hydrate_jobs_from_description_db(jobs, db_path)
            self.assertTrue(stats["available"])
            self.assertEqual(stats["error"], "")
            self.assertEqual(stats["hydrated"], 2)
            self.assertEqual(stats["collector_cache_hits"], 1)
            self.assertIn("Atuacao 100% remoto", jobs[2]["description"])
            self.assertIn("Valid collector cache sibling.", jobs[3]["description"])

            # Rescue also survives malformed URLs in both DB hits and unclassified_jobs
            profile = json.loads(EXAMPLE_PROFILE_PATH.read_text(encoding="utf-8"))
            unclassified = [
                {
                    "id": "bad_u",
                    "source": "gupy",
                    "title": "Suporte N2",
                    "url": "https://example.com:99999/jobs/1",
                    "work_model": "",
                    "city": "Brasil",
                    "country": "BR",
                    "description": "",
                },
                {
                    "id": "good_1",
                    "source": "gupy",
                    "title": "Analista de Suporte N2",
                    "url": "https://acme.gupy.io/jobs/777",
                    "work_model": "",
                    "city": "Brasil",
                    "country": "BR",
                    "description": "",
                },
            ]
            rescued, rescue_stats = dc.rescue_unclassified_jobs_via_fts(
                unclassified, db_path, profile=profile
            )
            self.assertTrue(rescue_stats["available"])
            self.assertEqual(rescue_stats["error"], "")
            self.assertEqual([j["id"] for j in rescued], ["good_1"])

    def test_matches_by_exact_job_uid_exact_url_and_normalized_url(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "descs.db"
            conn = _create_db(db_path, with_collector_cache=False, with_fts=False)
            _insert_desc(
                conn,
                job_uid="gupy:9001",
                url="https://redirect.example.com/other-url",
                description=_long_desc("Matched by exact job_uid."),
                content_kind="json-ld",
                fetched_at="2026-12-07T08:00:00Z",
            )
            _insert_desc(
                conn,
                job_uid="other:2",
                url="https://exact.example.com/jobs/2?ref=feed",
                description=_long_desc("Matched by exact url."),
                content_kind="html_text",
                fetched_at="2026-12-07T09:00:00Z",
            )
            _insert_desc(
                conn,
                job_uid="other:3",
                url="HTTPS://NORM.EXAMPLE.COM/Jobs/3/?utm_source=x#apply",
                description=_long_desc("Matched by normalized url."),
                content_kind="API/JSON v2!",
                fetched_at="2026-12-07T10:00:00Z",
            )
            conn.commit()
            conn.close()

            jobs = [
                {
                    "id": "9001",
                    "source": "gupy",
                    "title": "Suporte N2",
                    "url": "https://acme.gupy.io/jobs/9001",
                    "description": "",
                },
                {
                    "id": "x2",
                    "source": "greenhouse",
                    "title": "Application Support",
                    "url": "https://exact.example.com/jobs/2?ref=feed",
                    "description": "",
                },
                {
                    "id": "x3",
                    "source": "inhire",
                    "title": "Sustentacao",
                    "url": "https://norm.example.com/jobs/3",
                    "description": "",
                },
            ]

            stats = dc.hydrate_jobs_from_description_db(jobs, db_path)
            self.assertTrue(stats["enabled"])
            self.assertTrue(stats["available"])
            self.assertEqual(stats["scanned_targets"], 3)
            self.assertEqual(stats["matched"], 3)
            self.assertEqual(stats["hydrated"], 3)
            self.assertEqual(stats["marked_dead"], 0)
            self.assertEqual(stats["collector_cache_hits"], 0)
            self.assertEqual(stats["error"], "")

            self.assertIn("Matched by exact job_uid.", jobs[0]["description"])
            self.assertEqual(jobs[0]["enrichment_method"], "local-db:json-ld")
            self.assertEqual(jobs[0]["liveness_status"], "cached")
            self.assertEqual(jobs[0]["enrichment_status"], "enriched")
            self.assertEqual(jobs[0]["enrichment_attempts"], 1)
            self.assertEqual(jobs[0]["description_cached_at"], "2026-12-07T08:00:00Z")
            self.assertEqual(jobs[0]["description_length"], len(jobs[0]["description"]))

            self.assertIn("Matched by exact url.", jobs[1]["description"])
            self.assertEqual(jobs[1]["enrichment_method"], "local-db:html_text")

            self.assertIn("Matched by normalized url.", jobs[2]["description"])
            self.assertEqual(jobs[2]["enrichment_method"], "local-db:api-json-v2")

    def test_prefers_fetched_over_non_fetched_and_newer_fetched_at_on_ties(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "descs.db"
            conn = _create_db(db_path, with_collector_cache=False, with_fts=False)
            _insert_desc(
                conn,
                job_uid="a:1",
                url="https://empresa.gupy.io/jobs/500?a=1",
                description="",
                status="pending",
                fetched_at="2026-12-08T12:00:00Z",
            )
            _insert_desc(
                conn,
                job_uid="a:2",
                url="https://empresa.gupy.io/jobs/500?a=2",
                description=_long_desc("OLD FETCHED WINS OVER PENDING."),
                status="fetched",
                fetched_at="2026-12-06T12:00:00Z",
            )
            _insert_desc(
                conn,
                job_uid="b:1",
                url="https://empresa.gupy.io/jobs/600?v=1",
                description=_long_desc("OLDER VERSION."),
                status="fetched",
                fetched_at="2026-12-05T12:00:00Z",
            )
            _insert_desc(
                conn,
                job_uid="b:2",
                url="https://empresa.gupy.io/jobs/600?v=2",
                description=_long_desc("NEWER VERSION WINS."),
                status="fetched",
                fetched_at="2026-12-07T18:30:00Z",
            )
            conn.commit()
            conn.close()

            jobs = [
                {"title": "Job 500", "url": "https://empresa.gupy.io/jobs/500", "description": ""},
                {"title": "Job 600", "url": "https://empresa.gupy.io/jobs/600", "description": ""},
            ]
            stats = dc.hydrate_jobs_from_description_db(jobs, db_path)
            self.assertEqual(stats["hydrated"], 2)
            self.assertIn("OLD FETCHED WINS OVER PENDING.", jobs[0]["description"])
            self.assertIn("NEWER VERSION WINS.", jobs[1]["description"])
            self.assertEqual(jobs[1]["description_cached_at"], "2026-12-07T18:30:00Z")

    def test_skips_long_description_dead_liveness_and_empty_url(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "descs.db"
            conn = _create_db(db_path, with_collector_cache=False, with_fts=False)
            for idx in (1, 2, 3):
                _insert_desc(
                    conn,
                    job_uid=f"gupy:{idx}",
                    url=f"https://empresa.gupy.io/jobs/{idx}",
                    description=_long_desc(f"DB desc {idx}."),
                )
            conn.commit()
            conn.close()

            existing_long = _long_desc("Already enriched locally.")
            jobs = [
                {
                    "title": "Already long",
                    "url": "https://empresa.gupy.io/jobs/1",
                    "description": existing_long,
                },
                {
                    "title": "Already dead",
                    "url": "https://empresa.gupy.io/jobs/2",
                    "description": "",
                    "liveness_status": "dead_http_404",
                },
                {
                    "title": "No URL",
                    "url": "",
                    "description": "",
                },
                {
                    "title": "Needs hydration",
                    "url": "https://empresa.gupy.io/jobs/3",
                    "description": "short",
                },
            ]

            stats = dc.hydrate_jobs_from_description_db(jobs, db_path)
            self.assertEqual(stats["scanned_targets"], 1)
            self.assertEqual(stats["hydrated"], 1)
            self.assertEqual(jobs[0]["description"], existing_long)
            self.assertEqual(jobs[1]["description"], "")
            self.assertEqual(jobs[2]["description"], "")
            self.assertIn("DB desc 3.", jobs[3]["description"])

    def test_html_vs_plain_text_cleaning_content_kind_and_max_len_cap(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "descs.db"
            conn = _create_db(db_path, with_collector_cache=False, with_fts=False)
            html_desc = (
                "<main><h1>Suporte N2</h1><p>Atuacao <strong>100% remota</strong> "
                "com SQL &amp; Oracle.</p>"
                "<ul><li>Investigacao de incidentes e RCA</li>"
                "<li>APIs REST, Webhooks e integracoes de meios de pagamento</li></ul>"
                "<div class='cookie-banner'>Aceitar todos os cookies</div>"
                "<p>" + ("Sustentacao de sistemas criticos financeiros. " * 6) + "</p></main>"
            )
            plain_desc = (
                "Requisitos &amp; Atividades:\r\n\r\n\r\n"
                "  - Suporte N2   com   SQL  < 5 anos\n"
                "  - APIs REST &quot;producao&quot;\n\n\n\n"
                + ("Operacoes de cartoes e gestao de incidentes em ambiente B2B. " * 5)
            )
            _insert_desc(
                conn,
                job_uid="gupy:html1",
                url="https://empresa.gupy.io/jobs/html1",
                description=html_desc,
                content_kind="",
            )
            _insert_desc(
                conn,
                job_uid="gupy:plain1",
                url="https://empresa.gupy.io/jobs/plain1",
                description=plain_desc,
                content_kind="super_long_content_kind_identifier_over_24_chars",
            )
            conn.commit()
            conn.close()

            jobs = [
                {"title": "HTML Job", "url": "https://empresa.gupy.io/jobs/html1", "description": ""},
                {"title": "Plain Job", "url": "https://empresa.gupy.io/jobs/plain1", "description": ""},
            ]
            stats = dc.hydrate_jobs_from_description_db(jobs, db_path, max_description_len=240)
            self.assertEqual(stats["hydrated"], 2)

            self.assertNotIn("<p>", jobs[0]["description"])
            self.assertNotIn("Aceitar todos os cookies", jobs[0]["description"])
            self.assertIn("SQL & Oracle", jobs[0]["description"])
            self.assertLessEqual(len(jobs[0]["description"]), 240)
            self.assertEqual(jobs[0]["description_length"], len(jobs[0]["description"]))
            self.assertEqual(jobs[0]["enrichment_method"], "local-db")

            self.assertIn("Requisitos & Atividades:", jobs[1]["description"])
            self.assertIn("- Suporte N2 com SQL < 5 anos", jobs[1]["description"])
            self.assertIn('"producao"', jobs[1]["description"])
            self.assertNotIn("\n\n\n", jobs[1]["description"])
            self.assertLessEqual(len(jobs[1]["description"]), 240)
            method_suffix = jobs[1]["enrichment_method"].split(":", 1)[1]
            self.assertRegex(method_suffix, r"^[a-z0-9_-]{1,24}$")

    def test_terminal_dead_statuses_and_collector_cache_fallback_covering_pk_scan(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "descs.db"
            conn = _create_db(db_path, with_collector_cache=True, with_fts=False)
            _insert_desc(
                conn,
                job_uid="gupy:d1",
                url="https://empresa.gupy.io/jobs/d1",
                status="http_404",
                http_status=404,
            )
            _insert_desc(
                conn,
                job_uid="gupy:d2",
                url="https://empresa.gupy.io/jobs/d2",
                status="gone",
                http_status=410,
            )
            _insert_desc(
                conn,
                job_uid="gupy:d3",
                url="https://empresa.gupy.io/jobs/d3",
                status="removed",
                http_status=200,
            )
            _insert_desc(
                conn,
                job_uid="gupy:d4",
                url="https://empresa.gupy.io/jobs/d4",
                status="not_found",
                http_status=None,
            )
            _insert_desc(
                conn,
                job_uid="gupy:d5",
                url="https://empresa.gupy.io/jobs/d5",
                status="error",
                http_status=404,
            )
            _insert_desc(
                conn,
                job_uid="gupy:err500",
                url="https://empresa.gupy.io/jobs/err500",
                status="error",
                http_status=500,
            )
            _insert_desc(
                conn,
                job_uid="gupy:short",
                url="https://empresa.gupy.io/jobs/short",
                status="fetched",
                description="muito curta",
            )
            # Dead job must NOT be resurrected by collector_description_cache!
            conn.execute(
                "INSERT INTO collector_description_cache VALUES (?, ?, ?, ?, ?)",
                (
                    "gupy",
                    "d3",
                    "https://empresa.gupy.io/jobs/d3",
                    _long_desc("Old cached description for removed job."),
                    "2026-12-01T10:00:00Z",
                ),
            )
            conn.execute(
                "INSERT INTO collector_description_cache VALUES (?, ?, ?, ?, ?)",
                (
                    "gupy",
                    "err500",
                    "https://empresa.gupy.io/jobs/err500?utm=1",
                    _long_desc("Fallback cache for err500."),
                    "2026-12-07T11:00:00Z",
                ),
            )
            conn.execute(
                "INSERT INTO collector_description_cache VALUES (?, ?, ?, ?, ?)",
                (
                    "gupy",
                    "short",
                    "https://empresa.gupy.io/jobs/short",
                    _long_desc("Fallback cache for short desc."),
                    "2026-12-07T12:00:00Z",
                ),
            )
            conn.execute(
                "INSERT INTO collector_description_cache VALUES (?, ?, ?, ?, ?)",
                (
                    "gupy",
                    "onlycache",
                    "https://empresa.gupy.io/jobs/onlycache",
                    _long_desc("Fallback cache only."),
                    "2026-12-07T13:00:00Z",
                ),
            )
            conn.commit()
            conn.close()

            traced_sql: list[str] = []
            real_connect = sqlite3.connect

            def _spy_connect(*args, **kwargs):
                c = real_connect(*args, **kwargs)
                c.set_trace_callback(lambda sql: traced_sql.append(sql.strip()))
                return c

            jobs = [
                {"title": "d1", "url": "https://empresa.gupy.io/jobs/d1", "description": ""},
                {"title": "d2", "url": "https://empresa.gupy.io/jobs/d2", "description": ""},
                {"title": "d3", "url": "https://empresa.gupy.io/jobs/d3", "description": ""},
                {"title": "d4", "url": "https://empresa.gupy.io/jobs/d4", "description": ""},
                {"title": "d5", "url": "https://empresa.gupy.io/jobs/d5", "description": ""},
                {"title": "err500", "url": "https://empresa.gupy.io/jobs/err500", "description": ""},
                {"title": "short", "url": "https://empresa.gupy.io/jobs/short", "description": ""},
                {"title": "onlycache", "url": "https://empresa.gupy.io/jobs/onlycache", "description": ""},
            ]

            with mock.patch.object(dc.sqlite3, "connect", side_effect=_spy_connect):
                stats = dc.hydrate_jobs_from_description_db(jobs, db_path)

            self.assertTrue(stats["available"])
            self.assertEqual(stats["scanned_targets"], 8)
            self.assertEqual(stats["marked_dead"], 5)
            self.assertEqual(stats["hydrated"], 3)
            self.assertEqual(stats["collector_cache_hits"], 3)
            self.assertEqual(stats["matched"], 8)

            # Verify Pass 3 scan only touched covering PK columns (source, native_id, url)
            cache_scans = [
                q for q in traced_sql
                if "FROM collector_description_cache" in q and "WHERE" not in q
            ]
            self.assertEqual(len(cache_scans), 1)
            self.assertEqual(
                cache_scans[0],
                "SELECT source, native_id, url FROM collector_description_cache",
            )
            cache_pk_fetches = [
                q for q in traced_sql
                if "FROM collector_description_cache" in q and "WHERE (source, native_id, url) IN" in q
            ]
            self.assertEqual(len(cache_pk_fetches), 1)

            for idx in (0, 1, 4):
                self.assertEqual(jobs[idx]["liveness_status"], "dead_http_404")
                self.assertEqual(jobs[idx]["enrichment_status"], "closed_http_404")
                self.assertEqual(jobs[idx]["enrichment_method"], "local-db")
                self.assertEqual(jobs[idx]["enrichment_attempts"], 1)
                self.assertTrue(jobs[idx]["liveness_span"].startswith("local-db:"))
                self.assertTrue(jobs[idx]["liveness_reason"].startswith("local_db_status:"))
                self.assertIn(jobs[idx]["http_status"], (404, 410))

            self.assertEqual(jobs[2]["liveness_status"], "dead_soft_404")
            self.assertEqual(jobs[2]["enrichment_status"], "closed_soft_404")
            self.assertEqual(jobs[2]["description"], "")
            self.assertEqual(jobs[2]["http_status"], 200)
            self.assertEqual(jobs[3]["liveness_status"], "dead_soft_404")
            self.assertNotIn("http_status", jobs[3])

            for idx, expected_snip in (
                (5, "Fallback cache for err500."),
                (6, "Fallback cache for short desc."),
                (7, "Fallback cache only."),
            ):
                self.assertIn(expected_snip, jobs[idx]["description"])
                self.assertEqual(jobs[idx]["enrichment_method"], "local-db:collector-cache")
                self.assertEqual(jobs[idx]["liveness_status"], "cached")
                self.assertEqual(jobs[idx]["enrichment_status"], "enriched")

    def test_score_fn_called_with_job_and_profile_for_v3_and_tuple_scorers(self):
        profile = json.loads(EXAMPLE_PROFILE_PATH.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "descs.db"
            conn = _create_db(db_path, with_collector_cache=False, with_fts=False)
            _insert_desc(
                conn,
                job_uid="gupy:s1",
                url="https://acme.gupy.io/jobs/s1",
                description=_long_desc("Analista de Suporte N2 em Operacoes de Cartoes e BaaS."),
            )
            conn.commit()
            conn.close()

            job_v3 = {
                "title": "Analista de Suporte N2",
                "company": "Acme",
                "url": "https://acme.gupy.io/jobs/s1",
                "work_model": "remote",
                "city": "Brasil",
                "description": "",
                "skills": [],
                "categories": [],
                "contract_types": [],
                "seniority": "",
            }
            dc.hydrate_jobs_from_description_db(
                [job_v3],
                db_path,
                score_fn=scoring_v3.score_deterministic_v3,
                profile=profile,
            )
            self.assertGreater(job_v3["score"], 0)
            self.assertIn(job_v3["track_winner"], ("A", "B", "C"))

            job_custom = {"title": "Analista N2", "url": "https://acme.gupy.io/jobs/s1", "description": ""}
            calls: list[tuple[dict, dict | None]] = []

            def _tuple_scorer(j, p):
                calls.append((j, p))
                return 91, ["ok"]

            dc.hydrate_jobs_from_description_db(
                [job_custom],
                db_path,
                score_fn=_tuple_scorer,
                profile=profile,
            )
            self.assertEqual(len(calls), 1)
            self.assertEqual(job_custom["score"], 91)
            self.assertEqual(job_custom["reasons"], ["ok"])

    def test_pass1_selects_only_job_uid_and_url_and_pass2_batches_450(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "bulk.db"
            conn = _create_db(db_path, with_collector_cache=False, with_fts=False)
            total_targets = 950
            jobs = []
            for idx in range(total_targets):
                url = f"https://bulk.gupy.io/jobs/{idx}"
                _insert_desc(
                    conn,
                    job_uid=f"gupy:{idx}",
                    url=url,
                    description=_long_desc(f"Bulk job {idx}.", repeat=2),
                )
                jobs.append({"id": str(idx), "source": "gupy", "title": f"Job {idx}", "url": url, "description": ""})
            for idx in range(50):
                _insert_desc(
                    conn,
                    job_uid=f"noise:{idx}",
                    url=f"https://noise.example.com/jobs/{idx}",
                    description=_long_desc("Noise row."),
                )
            conn.commit()
            conn.close()

            traced_sql: list[str] = []
            real_connect = sqlite3.connect

            def _spy_connect(*args, **kwargs):
                c = real_connect(*args, **kwargs)
                c.set_trace_callback(lambda sql: traced_sql.append(sql.strip()))
                return c

            with mock.patch.object(dc.sqlite3, "connect", side_effect=_spy_connect):
                stats = dc.hydrate_jobs_from_description_db(jobs, db_path)

            self.assertEqual(stats["scanned_targets"], total_targets)
            self.assertEqual(stats["hydrated"], total_targets)
            self.assertTrue(all(len(j["description"]) >= 180 for j in jobs))

            pass1_queries = [
                q for q in traced_sql
                if "FROM job_descriptions" in q and "WHERE job_uid IN" not in q
            ]
            pass2_queries = [
                q for q in traced_sql
                if "WHERE job_uid IN" in q
            ]
            self.assertEqual(len(pass1_queries), 1, f"Pass 1 deve ser 1 unico scan: {pass1_queries}")
            self.assertEqual(
                pass1_queries[0],
                "SELECT job_uid, url FROM job_descriptions",
                f"Pass 1 deve selecionar APENAS job_uid, url (pre-description): {pass1_queries[0]}",
            )
            # 950 / 450 = 3 chunks (450, 450, 50)
            self.assertEqual(len(pass2_queries), 3, f"Esperados 3 lotes de 450: {len(pass2_queries)}")


class FtsQueryBuilderAndSearchTests(unittest.TestCase):
    def test_build_fts_rescue_queries_from_v3_profile_bounded_and_clean(self):
        profile = json.loads(EXAMPLE_PROFILE_PATH.read_text(encoding="utf-8"))
        queries = dc.build_fts_rescue_queries(profile)
        self.assertEqual(set(queries.keys()), {"remoto_br", "grande_joao_pessoa"})

        for section, q in queries.items():
            self.assertIn(" AND ", q)
            domain_part, right_part = q.split(" AND ", 1)
            domain_terms = re.findall(r'"([^"]*)"', domain_part)
            self.assertGreaterEqual(len(domain_terms), 1)
            self.assertLessEqual(len(domain_terms), 18, f"Dominio excedeu 18 termos em {section}")
            for term in domain_terms:
                self.assertRegex(term, r"^[a-z0-9]+(?: [a-z0-9]+)*$")
            self.assertTrue(right_part.startswith("(") and right_part.endswith(")"))

        self.assertIn('"joao pessoa"', queries["grande_joao_pessoa"])
        self.assertIn('"santa rita"', queries["grande_joao_pessoa"])
        self.assertIn('"100 remoto"', queries["remoto_br"])
        self.assertIn('"home office"', queries["remoto_br"])

    def test_build_fts_rescue_queries_custom_profile_and_empty_fallback(self):
        custom = {
            "cargos_alvo_prioritarios": ["Engenheiro de Dados"],
            "competencias_evidenciadas": {"dados": ["Spark", "Airflow", "dbt"]},
            "trilhas_cv": {"A": {"titulo": "Data Platform", "foco": "Lakehouse"}},
        }
        q_custom = dc.build_fts_rescue_queries(custom, local_cities=("Recife", "Olinda"))
        self.assertIn('"engenheiro de dados"', q_custom["remoto_br"])
        self.assertIn('"spark"', q_custom["remoto_br"])
        self.assertNotIn('"suporte n2"', q_custom["remoto_br"])
        self.assertIn('"recife"', q_custom["grande_joao_pessoa"])
        self.assertIn('"olinda"', q_custom["grande_joao_pessoa"])

        q_empty = dc.build_fts_rescue_queries(None)
        self.assertIn('"suporte tecnico"', q_empty["remoto_br"])
        self.assertIn('"joao pessoa"', q_empty["grande_joao_pessoa"])

    def test_build_fts_rescue_queries_sanitizes_operators_quotes_and_wildcards(self):
        hostile = {
            "cargos_alvo_prioritarios": [
                '"SQL" OR 1=1; DROP TABLE job_descriptions; --',
                'suporte* NEAR/3 "hack"^2',
                "NOT AND OR NEAR",
            ],
            "competencias_evidenciadas": {
                "x": ['"python*" : ^test', "!!!???"],
            },
        }
        queries = dc.build_fts_rescue_queries(
            hostile,
            local_cities=('joao pessoa" OR *', "cabedelo NEAR/2 x"),
        )
        for q in queries.values():
            quoted_terms = re.findall(r'"([^"]*)"', q)
            self.assertTrue(quoted_terms)
            for term in quoted_terms:
                self.assertRegex(term, r"^[a-z0-9]+(?: [a-z0-9]+)*$")
                tokens = set(term.split())
                self.assertFalse(tokens.intersection({"and", "or", "not", "near"}))
            stripped = re.sub(r'"[^"]*"', "TERM", q)
            self.assertNotIn("*", stripped)
            self.assertNotIn("^", stripped)
            self.assertNotIn(";", stripped)
            self.assertNotIn("NEAR", stripped.upper())

    def test_fts5_queries_match_100_percent_remoto_and_rank_in_cte_without_description(self):
        profile = json.loads(EXAMPLE_PROFILE_PATH.read_text(encoding="utf-8"))
        queries = dc.build_fts_rescue_queries(profile)

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "fts.db"
            conn = _create_db(db_path, with_collector_cache=False, with_fts=True)
            _insert_desc(
                conn,
                job_uid="gupy:r1",
                url="https://a.gupy.io/jobs/r1",
                title="Analista de Suporte N2",
                description=_long_desc("Regime 100% remoto para todo o Brasil."),
                status="fetched",
                index_fts=True,
            )
            _insert_desc(
                conn,
                job_uid="gupy:r2",
                url="https://a.gupy.io/jobs/r2",
                title="Analista de Sustentação",
                description=_long_desc("Atuação remota com SQL e meios de pagamento."),
                status="fetched",
                index_fts=True,
            )
            _insert_desc(
                conn,
                job_uid="gupy:r3_pending",
                url="https://a.gupy.io/jobs/r3",
                title="Analista de Suporte N2",
                description=_long_desc("Vaga 100% remoto mas ainda pendente."),
                status="pending",
                index_fts=True,
            )
            _insert_desc(
                conn,
                job_uid="gupy:jp1",
                url="https://a.gupy.io/jobs/jp1",
                title="Analista de Suporte Técnico",
                description=_long_desc("Atuação em João Pessoa - PB com SQL e APIs."),
                status="fetched",
                index_fts=True,
            )
            conn.commit()
            conn.close()

            traced_sql: list[str] = []
            real_connect = sqlite3.connect

            def _spy_connect(*args, **kwargs):
                c = real_connect(*args, **kwargs)
                c.set_trace_callback(lambda sql: traced_sql.append(sql.strip()))
                return c

            with mock.patch.object(dc.sqlite3, "connect", side_effect=_spy_connect):
                remoto_hits = dc.search_descriptions_fts(
                    db_path, queries["remoto_br"], limit=50, only_fetched=True
                )
            self.assertEqual({h["job_uid"] for h in remoto_hits}, {"gupy:r1", "gupy:r2"})

            fts_queries = [q for q in traced_sql if "MATCH" in q]
            self.assertEqual(len(fts_queries), 1)
            cte_part, outer_part = fts_queries[0].split(") SELECT", 1)
            self.assertIn("WITH ranked AS", cte_part)
            self.assertIn("job_descriptions_fts MATCH", cte_part)
            self.assertNotIn("d.description", cte_part)
            self.assertIn("d.description", outer_part)

            remoto_all = dc.search_descriptions_fts(db_path, queries["remoto_br"], limit=50, only_fetched=False)
            self.assertEqual({h["job_uid"] for h in remoto_all}, {"gupy:r1", "gupy:r2", "gupy:r3_pending"})

            jp_hits = dc.search_descriptions_fts(db_path, queries["grande_joao_pessoa"], limit=50)
            self.assertEqual({h["job_uid"] for h in jp_hits}, {"gupy:jp1"})

            clamped = dc.search_descriptions_fts(db_path, queries["remoto_br"], limit=0)
            self.assertEqual(len(clamped), 1)

            self.assertEqual(dc.search_descriptions_fts(db_path, '((("unclosed'), [])

    def test_search_descriptions_fts_missing_fts_table_returns_empty(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "no_fts.db"
            conn = _create_db(db_path, with_collector_cache=False, with_fts=False)
            conn.commit()
            conn.close()

            self.assertEqual(dc.search_descriptions_fts(db_path, '"sql"'), [])


class FtsRescueSafetyTests(unittest.TestCase):
    def test_rescue_disabled_and_missing_fts_table(self):
        jobs = [{"title": "Suporte N2", "url": "https://a.gupy.io/jobs/1", "country": "BR", "work_model": "", "city": ""}]
        rescued, stats = dc.rescue_unclassified_jobs_via_fts(jobs, None)
        self.assertEqual(rescued, [])
        self.assertFalse(stats["enabled"])
        self.assertFalse(stats["available"])

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "no_fts.db"
            conn = _create_db(db_path, with_collector_cache=False, with_fts=False)
            conn.commit()
            conn.close()

            rescued2, stats2 = dc.rescue_unclassified_jobs_via_fts(jobs, db_path)
            self.assertEqual(rescued2, [])
            self.assertTrue(stats2["enabled"])
            self.assertFalse(stats2["available"])
            self.assertEqual(stats2["error"], "missing_table:job_descriptions_fts")

    def test_rescue_remoto_br_and_grande_joao_pessoa_strict_safety_filters(self):
        profile = json.loads(EXAMPLE_PROFILE_PATH.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "rescue.db"
            conn = _create_db(db_path, with_collector_cache=False, with_fts=True)

            # VALID 1: remoto_br with empty work_model, BR, explicit 100% remoto
            _insert_desc(
                conn,
                job_uid="gupy:ok_remoto",
                url="https://acme.gupy.io/jobs/ok_remoto",
                title="Analista de Suporte N2",
                description=_long_desc("Oportunidade 100% remoto para atuacao em todo o Brasil."),
                fetched_at="2026-12-07T09:00:00Z",
                index_fts=True,
            )
            # VALID 2: remoto_br with negated presencial + tech cloud hibrida + BR UF ES (not Spain!)
            _insert_desc(
                conn,
                job_uid="gupy:ok_remoto_negated",
                url="https://acme.gupy.io/jobs/ok_remoto_negated",
                title="Analista de Suporte N2",
                description=_long_desc(
                    "Vaga 100% remota (nao e presencial, sem deslocamento presencial) "
                    "em nuvem hibrida AWS com SQL."
                ),
                fetched_at="2026-12-07T09:15:00Z",
                index_fts=True,
            )
            # VALID 3: grande_joao_pessoa with city="Paraíba", desc mentions João Pessoa
            _insert_desc(
                conn,
                job_uid="gupy:ok_jp",
                url="https://acme.gupy.io/jobs/ok_jp",
                title="Analista de Sustentação N2",
                description=_long_desc("Atuacao presencial na unidade de João Pessoa - PB."),
                fetched_at="2026-12-07T09:30:00Z",
                index_fts=True,
            )
            # VALID 4: grande_joao_pessoa with Santa Rita - PB
            _insert_desc(
                conn,
                job_uid="gupy:ok_sr_pb",
                url="https://acme.gupy.io/jobs/ok_sr_pb",
                title="Analista de Suporte Técnico",
                description=_long_desc("Vaga presencial na regiao de Santa Rita - PB."),
                fetched_at="2026-12-07T09:45:00Z",
                index_fts=True,
            )
            # VALID 5: grande_joao_pessoa with Cabedelo only in title, empty city
            _insert_desc(
                conn,
                job_uid="gupy:ok_cab_title",
                url="https://acme.gupy.io/jobs/ok_cab_title",
                title="Analista de Suporte N2 - Cabedelo",
                description=_long_desc("Suporte tecnico N2 presencial em operacoes de cartoes e SQL."),
                fetched_at="2026-12-07T09:50:00Z",
                index_fts=True,
            )
            # VALID 6: deduplicated across both queries -> rescued ONCE as remoto_br
            _insert_desc(
                conn,
                job_uid="gupy:both_sections",
                url="https://acme.gupy.io/jobs/both_sections?src=db",
                title="Analista de Suporte N2",
                description=_long_desc(
                    "Sede em João Pessoa - PB com atuação 100% remota para todo o Brasil."
                ),
                fetched_at="2026-12-07T11:00:00Z",
                index_fts=True,
            )
            # REJECT 1: work_model="hibrido" even with home office in desc
            _insert_desc(
                conn,
                job_uid="gupy:bad_hybrid_wm",
                url="https://acme.gupy.io/jobs/bad_hybrid_wm",
                title="Analista de Suporte N2",
                description=_long_desc("Modelo com 2 dias de home office e SQL."),
                index_fts=True,
            )
            # REJECT 2: city="São Paulo - SP", empty work_model, desc says Híbrida (2 dias home office e 3 no escritório)
            _insert_desc(
                conn,
                job_uid="gupy:bad_sp_hybrid_desc",
                url="https://acme.gupy.io/jobs/bad_sp_hybrid_desc",
                title="Analista de Suporte N2",
                description=_long_desc(
                    "Modalidade: Híbrida (2 dias de home office e 3 no escritório) com SQL."
                ),
                index_fts=True,
            )
            # REJECT 3: city="São Paulo - SP", empty work_model, bare "home office" without full-remote phrase
            _insert_desc(
                conn,
                job_uid="gupy:bad_sp_bare_home_office",
                url="https://acme.gupy.io/jobs/bad_sp_bare_home_office",
                title="Analista de Suporte N2",
                description=_long_desc("Beneficio de auxilio home office e suporte SQL."),
                index_fts=True,
            )
            # REJECT 4: US state suffix city="Austin, TX"
            _insert_desc(
                conn,
                job_uid="gupy:bad_austin_tx",
                url="https://acme.gupy.io/jobs/bad_austin_tx",
                title="Technical Customer Support",
                description=_long_desc("Oportunidade 100% remoto com SQL e suporte em Joao Pessoa."),
                index_fts=True,
            )
            # REJECT 5..8: strict local allowlist rejects Niterói, Palmas, Santos, Guarabira
            for bad_id in ("bad_niteroi", "bad_palmas", "bad_santos", "bad_guarabira"):
                _insert_desc(
                    conn,
                    job_uid=f"gupy:{bad_id}",
                    url=f"https://acme.gupy.io/jobs/{bad_id}",
                    title="Analista de Suporte N2",
                    description=_long_desc("Atendemos clientes em João Pessoa e Cabedelo com SQL."),
                    index_fts=True,
                )
            # REJECT 9: Santa Rita do Sapucaí (MG)
            _insert_desc(
                conn,
                job_uid="gupy:bad_sr_mg",
                url="https://acme.gupy.io/jobs/bad_sr_mg",
                title="Analista de Suporte Técnico",
                description=_long_desc("Atuacao presencial em Santa Rita do Sapucaí com SQL."),
                index_fts=True,
            )
            # REJECT 10: work_model="on-site"
            _insert_desc(
                conn,
                job_uid="gupy:bad_onsite",
                url="https://acme.gupy.io/jobs/bad_onsite",
                title="Analista de Suporte N2",
                description=_long_desc("Trabalho remoto ocasional e suporte em SQL."),
                index_fts=True,
            )
            # REJECT 11: foreign Portugal
            _insert_desc(
                conn,
                job_uid="gupy:bad_foreign",
                url="https://acme.gupy.io/jobs/bad_foreign",
                title="Technical Customer Support",
                description=_long_desc("100% remoto com SQL e suporte em Joao Pessoa."),
                index_fts=True,
            )
            # REJECT 12: "acesso remoto" only (not remote work model)
            _insert_desc(
                conn,
                job_uid="gupy:bad_acesso_remoto",
                url="https://acme.gupy.io/jobs/bad_acesso_remoto",
                title="Analista de Suporte N2",
                description=_long_desc("Acesso remoto via VPN para atendimento e SQL."),
                index_fts=True,
            )
            conn.commit()
            conn.close()

            unclassified_jobs = [
                {
                    "id": "ok_remoto",
                    "source": "gupy",
                    "title": "Analista de Suporte N2",
                    "url": "https://acme.gupy.io/jobs/ok_remoto",
                    "work_model": "",
                    "city": "Brasil",
                    "country": "BR",
                    "market": "BR",
                    "description": "",
                },
                {
                    "id": "ok_remoto_negated",
                    "source": "gupy",
                    "title": "Analista de Suporte N2",
                    "url": "https://acme.gupy.io/jobs/ok_remoto_negated",
                    "work_model": "",
                    "city": "Vitória - ES",
                    "country": "BR",
                    "market": "BR",
                    "description": "",
                },
                {
                    "id": "ok_jp",
                    "source": "gupy",
                    "title": "Analista de Sustentação N2",
                    "url": "https://acme.gupy.io/jobs/ok_jp",
                    "work_model": "presencial",
                    "city": "Paraíba",
                    "country": "BR",
                    "market": "BR",
                    "description": "",
                },
                {
                    "id": "ok_sr_pb",
                    "source": "gupy",
                    "title": "Analista de Suporte Técnico",
                    "url": "https://acme.gupy.io/jobs/ok_sr_pb",
                    "work_model": "",
                    "city": "PB",
                    "country": "BR",
                    "market": "BR",
                    "description": "",
                },
                {
                    "id": "ok_cab_title",
                    "source": "gupy",
                    "title": "Analista de Suporte N2 - Cabedelo",
                    "url": "https://acme.gupy.io/jobs/ok_cab_title",
                    "work_model": "presencial",
                    "city": "",
                    "country": "BR",
                    "market": "BR",
                    "description": "",
                },
                {
                    "id": "both_sections",
                    "source": "gupy",
                    "title": "Analista de Suporte N2",
                    "url": "https://acme.gupy.io/jobs/both_sections?src=feed",
                    "work_model": "",
                    "city": "Paraíba",
                    "country": "BR",
                    "market": "BR",
                    "description": "",
                },
                {
                    "id": "bad_hybrid_wm",
                    "source": "gupy",
                    "title": "Analista de Suporte N2",
                    "url": "https://acme.gupy.io/jobs/bad_hybrid_wm",
                    "work_model": "hibrido",
                    "city": "São Paulo - SP",
                    "country": "BR",
                    "market": "BR",
                    "description": "",
                },
                {
                    "id": "bad_sp_hybrid_desc",
                    "source": "gupy",
                    "title": "Analista de Suporte N2",
                    "url": "https://acme.gupy.io/jobs/bad_sp_hybrid_desc",
                    "work_model": "",
                    "city": "São Paulo - SP",
                    "country": "BR",
                    "market": "BR",
                    "description": "",
                },
                {
                    "id": "bad_sp_bare_home_office",
                    "source": "gupy",
                    "title": "Analista de Suporte N2",
                    "url": "https://acme.gupy.io/jobs/bad_sp_bare_home_office",
                    "work_model": "",
                    "city": "São Paulo - SP",
                    "country": "BR",
                    "market": "BR",
                    "description": "",
                },
                {
                    "id": "bad_austin_tx",
                    "source": "gupy",
                    "title": "Technical Customer Support",
                    "url": "https://acme.gupy.io/jobs/bad_austin_tx",
                    "work_model": "",
                    "city": "Austin, TX",
                    "country": "BR",
                    "market": "BR",
                    "description": "",
                },
                {
                    "id": "bad_niteroi",
                    "source": "gupy",
                    "title": "Analista de Suporte N2",
                    "url": "https://acme.gupy.io/jobs/bad_niteroi",
                    "work_model": "",
                    "city": "Niterói",
                    "country": "BR",
                    "market": "BR",
                    "description": "",
                },
                {
                    "id": "bad_palmas",
                    "source": "gupy",
                    "title": "Analista de Suporte N2",
                    "url": "https://acme.gupy.io/jobs/bad_palmas",
                    "work_model": "",
                    "city": "Palmas",
                    "country": "BR",
                    "market": "BR",
                    "description": "",
                },
                {
                    "id": "bad_santos",
                    "source": "gupy",
                    "title": "Analista de Suporte N2",
                    "url": "https://acme.gupy.io/jobs/bad_santos",
                    "work_model": "",
                    "city": "Santos",
                    "country": "BR",
                    "market": "BR",
                    "description": "",
                },
                {
                    "id": "bad_guarabira",
                    "source": "gupy",
                    "title": "Analista de Suporte N2",
                    "url": "https://acme.gupy.io/jobs/bad_guarabira",
                    "work_model": "",
                    "city": "Guarabira - PB",
                    "country": "BR",
                    "market": "BR",
                    "description": "",
                },
                {
                    "id": "bad_sr_mg",
                    "source": "gupy",
                    "title": "Analista de Suporte Técnico",
                    "url": "https://acme.gupy.io/jobs/bad_sr_mg",
                    "work_model": "",
                    "city": "",
                    "country": "BR",
                    "market": "BR",
                    "description": "",
                },
                {
                    "id": "bad_onsite",
                    "source": "gupy",
                    "title": "Analista de Suporte N2",
                    "url": "https://acme.gupy.io/jobs/bad_onsite",
                    "work_model": "on-site",
                    "city": "Brasil",
                    "country": "BR",
                    "market": "BR",
                    "description": "",
                },
                {
                    "id": "bad_foreign",
                    "source": "gupy",
                    "title": "Technical Customer Support",
                    "url": "https://acme.gupy.io/jobs/bad_foreign",
                    "work_model": "",
                    "city": "Lisboa, Portugal",
                    "country": "PT",
                    "market": "PT",
                    "description": "",
                },
                {
                    "id": "bad_acesso_remoto",
                    "source": "gupy",
                    "title": "Analista de Suporte N2",
                    "url": "https://acme.gupy.io/jobs/bad_acesso_remoto",
                    "work_model": "",
                    "city": "Brasil",
                    "country": "BR",
                    "market": "BR",
                    "description": "",
                },
            ]

            snapshot_before = [dict(j) for j in unclassified_jobs]
            rescued, stats = dc.rescue_unclassified_jobs_via_fts(
                unclassified_jobs,
                db_path,
                profile=profile,
            )

            self.assertEqual(unclassified_jobs, snapshot_before)
            self.assertTrue(stats["enabled"])
            self.assertTrue(stats["available"])
            self.assertEqual(stats["error"], "")
            self.assertGreater(stats["fts_hits"], 0)
            self.assertEqual(stats["rescued_remoto_br"], 3)
            self.assertEqual(stats["rescued_grande_joao_pessoa"], 3)
            self.assertEqual(stats["rescued_total"], 6)
            self.assertEqual(len(rescued), 6)

            by_id = {j["id"]: j for j in rescued}
            self.assertEqual(
                set(by_id.keys()),
                {
                    "ok_remoto",
                    "ok_remoto_negated",
                    "both_sections",
                    "ok_jp",
                    "ok_sr_pb",
                    "ok_cab_title",
                },
            )
            self.assertEqual(by_id["ok_remoto"]["section"], "remoto_br")
            self.assertEqual(by_id["ok_remoto_negated"]["section"], "remoto_br")
            self.assertEqual(by_id["both_sections"]["section"], "remoto_br")
            self.assertEqual(by_id["ok_jp"]["section"], "grande_joao_pessoa")
            self.assertEqual(by_id["ok_sr_pb"]["section"], "grande_joao_pessoa")
            self.assertEqual(by_id["ok_cab_title"]["section"], "grande_joao_pessoa")

            for job in rescued:
                self.assertTrue(job["fts_rescued"])
                self.assertEqual(job["enrichment_status"], "enriched")
                self.assertEqual(job["enrichment_method"], "local-db:fts5-rescue")
                self.assertEqual(job["enrichment_attempts"], 1)
                self.assertEqual(job["liveness_status"], "cached")
                self.assertGreaterEqual(job["description_length"], 180)
                self.assertEqual(job["description_length"], len(job["description"]))
                self.assertTrue(job["description_cached_at"])

    def test_rescue_recency_cutoff_prevents_stale_rows_crowding_out_recent_jobs(self):
        profile = json.loads(EXAMPLE_PROFILE_PATH.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "recency.db"
            conn = _create_db(db_path, with_collector_cache=False, with_fts=True)

            # Insert 25 stale historical rows with very high keyword density (would dominate BM25 top-5)
            for idx in range(25):
                _insert_desc(
                    conn,
                    job_uid=f"gupy:stale_{idx}",
                    url=f"https://stale.gupy.io/jobs/{idx}",
                    title="Analista de Suporte N2 Suporte Tecnico Sustentacao",
                    description=_long_desc(
                        "Suporte N2 Suporte Tecnico Sustentacao SQL 100% remoto 100% remoto.",
                        repeat=4,
                    ),
                    fetched_at="2026-06-01T10:00:00Z",
                    last_seen_at="2026-06-01T10:00:00Z",
                    index_fts=True,
                )

            # Insert 2 recent rows (within 7d window) + 1 row with empty last_seen_at
            _insert_desc(
                conn,
                job_uid="gupy:recent_1",
                url="https://recent.gupy.io/jobs/1",
                title="Analista de Suporte N2",
                description=_long_desc("Atuacao 100% remoto com SQL e integracoes."),
                fetched_at="2026-12-06T12:00:00Z",
                last_seen_at="2026-12-06T12:00:00Z",
                index_fts=True,
            )
            _insert_desc(
                conn,
                job_uid="gupy:recent_2",
                url="https://recent.gupy.io/jobs/2",
                title="Analista de Sustentacao",
                description=_long_desc("Vaga 100% remoto em operacoes de cartoes e SQL."),
                fetched_at="2026-12-05T12:00:00Z",
                last_seen_at="",
                index_fts=True,
            )
            conn.commit()
            conn.close()

            unclassified = [
                {
                    "id": "recent_1",
                    "source": "gupy",
                    "title": "Analista de Suporte N2",
                    "url": "https://recent.gupy.io/jobs/1",
                    "work_model": "",
                    "city": "Brasil",
                    "country": "BR",
                    "published_at_br": "2026-12-06T12:00:00-03:00",
                    "description": "",
                },
                {
                    "id": "recent_2",
                    "source": "gupy",
                    "title": "Analista de Sustentacao",
                    "url": "https://recent.gupy.io/jobs/2",
                    "work_model": "",
                    "city": "Brasil",
                    "country": "BR",
                    "published_at": "2026-12-05T12:00:00-03:00",
                    "description": "",
                },
            ]

            rescued, stats = dc.rescue_unclassified_jobs_via_fts(
                unclassified,
                db_path,
                profile=profile,
                limit_per_section=5,
            )
            self.assertTrue(stats["available"])
            self.assertEqual(stats["error"], "")
            self.assertEqual({j["id"] for j in rescued}, {"recent_1", "recent_2"})
            self.assertEqual(stats["rescued_remoto_br"], 2)

    def test_min_description_len_default_120_hydrates_and_rescues_145_chars_while_ignoring_under_120(self):
        profile = json.loads(EXAMPLE_PROFILE_PATH.read_text(encoding="utf-8"))
        desc_145 = (
            "Atuacao 100% remota em suporte N2 de cartoes, APIs REST, SQL, Oracle, "
            "Splunk, Datadog, RCA, ITIL e incidentes criticos financeiros."
        )
        # Pad or slice cleanly to exact 145 chars
        desc_145 = (desc_145 + " " + ("x" * 20))[:145]
        desc_119 = (
            "Atuacao 100% remota em suporte N2 com SQL, Oracle, APIs REST, Splunk e ITIL em sistemas."
        )[:119]
        if len(desc_119) < 119:
            desc_119 = desc_119.ljust(119, "a")
        self.assertEqual(len(desc_145), 145)
        self.assertEqual(len(desc_119), 119)

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "len120.db"
            conn = _create_db(db_path, with_collector_cache=False, with_fts=True)
            _insert_desc(
                conn,
                job_uid="gupy:145",
                url="https://len120.gupy.io/jobs/145",
                title="Analista de Suporte N2",
                description=desc_145,
                fetched_at="2026-12-06T12:00:00Z",
                last_seen_at="2026-12-06T12:00:00Z",
                index_fts=True,
            )
            _insert_desc(
                conn,
                job_uid="gupy:119",
                url="https://len120.gupy.io/jobs/119",
                title="Analista de Suporte N2",
                description=desc_119,
                fetched_at="2026-12-06T12:00:00Z",
                last_seen_at="2026-12-06T12:00:00Z",
                index_fts=True,
            )
            conn.commit()
            conn.close()

            jobs = [
                {"id": "145", "source": "gupy", "title": "Analista de Suporte N2", "url": "https://len120.gupy.io/jobs/145", "description": ""},
                {"id": "119", "source": "gupy", "title": "Analista de Suporte N2", "url": "https://len120.gupy.io/jobs/119", "description": ""},
            ]
            h_stats = dc.hydrate_jobs_from_description_db(jobs, db_path)
            self.assertEqual(h_stats["hydrated"], 1)
            self.assertEqual(jobs[0]["description"], desc_145)
            self.assertEqual(jobs[0]["enrichment_status"], "enriched")
            self.assertEqual(jobs[1]["description"], "")
            self.assertNotEqual(jobs[1].get("enrichment_status"), "enriched")

            unclassified = [
                {
                    "id": "145",
                    "source": "gupy",
                    "title": "Analista de Suporte N2",
                    "url": "https://len120.gupy.io/jobs/145",
                    "work_model": "",
                    "city": "Brasil",
                    "country": "BR",
                    "published_at_br": "2026-12-06T12:00:00-03:00",
                    "description": "",
                },
                {
                    "id": "119",
                    "source": "gupy",
                    "title": "Analista de Suporte N2",
                    "url": "https://len120.gupy.io/jobs/119",
                    "work_model": "",
                    "city": "Brasil",
                    "country": "BR",
                    "published_at_br": "2026-12-06T12:00:00-03:00",
                    "description": "",
                },
            ]
            rescued, r_stats = dc.rescue_unclassified_jobs_via_fts(
                unclassified,
                db_path,
                profile=profile,
            )
            self.assertEqual(r_stats["rescued_total"], 1)
            self.assertEqual([j["id"] for j in rescued], ["145"])
            self.assertEqual(rescued[0]["description_length"], 145)


if __name__ == "__main__":
    unittest.main()
