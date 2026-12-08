import importlib.util
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location("pipeline", Path(__file__).parents[1] / "src" / "pipeline.py")
pipeline = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pipeline)


class PipelineTests(unittest.TestCase):
    def test_default_source_uses_published_catalog(self):
        self.assertEqual(
            pipeline.DEFAULT_SOURCE,
            "https://raw.githubusercontent.com/edsonjunioor32/todas-as-vagas/public-data/data/vagas.json",
        )

    def test_decode_compact_snapshot(self):
        sample = {
            "count": 2,
            "dict": {
                "source": ["gupy"], "company": ["Empresa A", "Empresa B"],
                "area": ["Suporte"], "seniority": ["Pleno"], "work_model": ["remote"],
                "market": ["BR"], "country": ["BR"],
            },
            "jobs": {
                "title": ["Analista de Suporte N2", "Outra vaga"], "src": [0, 0], "cmp": [0, 1],
                "area": [0, 0], "sen": [0, 0], "wm": [0, 0], "mk": [0, 0], "co": [0, 0],
                "city": ["Home Office", ""], "pub": ["2026-08-14T10:00:00-03:00", "2026-08-13"],
                "seen": ["", ""], "url": ["https://example.com/1", "https://example.com/2"],
                "sk": ["SQL · API · ITIL", ""], "ct": ["CLT", "PJ"],
            },
        }
        rows = pipeline.decode_snapshot(sample)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["company"], "Empresa A")
        self.assertEqual(rows[0]["work_model"], "remote")
        self.assertEqual(rows[0]["contract_types"], ["CLT"])

    def test_decode_rejects_bad_count(self):
        with self.assertRaises(RuntimeError):
            pipeline.decode_snapshot({"count": 2, "dict": {}, "jobs": {"title": ["uma"]}})

    def test_canonical_accepts_boolean_remote(self):
        row = pipeline.canonical({"title": "Suporte", "url": "x", "remote": True})
        self.assertEqual(row["work_model"], "True")

    def test_date_only_uses_midday(self):
        dt = pipeline.parse_date("2026-08-14")
        self.assertEqual(dt.hour, 12)
        self.assertEqual(dt.utcoffset().total_seconds(), -10800)

    def test_future_datetime_can_be_parsed(self):
        self.assertIsNotNone(pipeline.parse_date("2026-08-14T13:30:00Z"))

    def test_remote_detection(self):
        self.assertTrue(pipeline.is_remote({"work_model": "remote", "city": ""}))
        self.assertTrue(pipeline.is_remote({"work_model": "", "city": "Home Office"}))
        self.assertFalse(pipeline.is_remote({"work_model": "hybrid", "city": "São Paulo"}))

    def test_unknown_snapshot_fails(self):
        with self.assertRaises(RuntimeError):
            pipeline.decode_snapshot({"foo": "bar"})

    def test_decode_snapshot_v4_extracts_extended_fields_and_canonical_preserves_them(self):
        sample = {
            "schema_version": 4,
            "count": 2,
            "dict": {
                "source": ["gupy"],
                "company": ["Empresa A", "Empresa B"],
                "area": ["Suporte"],
                "seniority": ["Pleno"],
                "work_model": ["remote"],
                "market": ["BR"],
                "country": ["BR"],
                "currency": ["", "BRL"],
            },
            "jobs": {
                "title": ["Vaga Banco Talentos PcD", "Analista de Suporte N2"],
                "src": [0, 0],
                "cmp": [0, 1],
                "area": [0, 0],
                "sen": [0, 0],
                "wm": [0, 0],
                "mk": [0, 0],
                "co": [0, 0],
                "city": ["Brasil", "Brasil"],
                "pub": ["2026-12-01", "2026-12-06"],
                "seen": ["", ""],
                "url": ["https://example.com/1", "https://example.com/2"],
                "sk": ["SQL", "SQL · Oracle"],
                "ct": ["CLT", "CLT"],
                "pcd": [1, 0],
                "exp": ["2026-12-01", "2027-01-15"],
                "status": ["closed", "public_search"],
                "type": ["vacancy_type_talent_pool", "vacancy_type_effective"],
                "publication_type": ["candidate_mcp", ""],
                "smin": [None, 8000],
                "smax": [None, 11000],
                "cur": [0, 1],
            },
        }
        rows = pipeline.decode_snapshot(sample)
        first = pipeline.canonical(rows[0])
        second = pipeline.canonical(rows[1])

        self.assertIs(first["pcd"], True)
        self.assertEqual(first["expires_at"], "2026-12-01")
        self.assertEqual(first["job_status"], "closed")
        self.assertEqual(first["vacancy_type"], "vacancy_type_talent_pool")
        self.assertEqual(first["publication_type"], "candidate_mcp")
        self.assertIsNone(first["salary_min"])
        self.assertIsNone(first["salary_max"])
        self.assertEqual(first["salary_currency"], "")

        self.assertIs(second["pcd"], False)
        self.assertEqual(second["expires_at"], "2027-01-15")
        self.assertEqual(second["job_status"], "public_search")
        self.assertEqual(second["vacancy_type"], "vacancy_type_effective")
        self.assertEqual(second["publication_type"], "")
        self.assertEqual(second["salary_min"], 8000)
        self.assertEqual(second["salary_max"], 11000)
        self.assertEqual(second["salary_currency"], "BRL")

    def test_decode_snapshot_v3_legacy_without_v4_fields_uses_safe_defaults(self):
        legacy_sample = {
            "count": 1,
            "dict": {
                "source": ["gupy"],
                "company": ["Empresa Legado"],
                "area": ["Suporte"],
                "seniority": ["Pleno"],
                "work_model": ["remote"],
                "market": ["BR"],
                "country": ["BR"],
            },
            "jobs": {
                "title": ["Analista de Suporte N2"],
                "src": [0],
                "cmp": [0],
                "area": [0],
                "sen": [0],
                "wm": [0],
                "mk": [0],
                "co": [0],
                "city": ["Remoto"],
                "pub": ["2026-12-05"],
                "seen": [""],
                "url": ["https://example.com/legacy"],
                "sk": ["SQL"],
                "ct": ["CLT"],
            },
        }
        rows = pipeline.decode_snapshot(legacy_sample)
        item = pipeline.canonical(rows[0])

        self.assertIs(item["pcd"], False)
        self.assertEqual(item["expires_at"], "")
        self.assertEqual(item["job_status"], "")
        self.assertEqual(item["vacancy_type"], "")
        self.assertEqual(item["publication_type"], "")
        self.assertIsNone(item["salary_min"])
        self.assertIsNone(item["salary_max"])
        self.assertEqual(item["salary_currency"], "")

    def test_temporal_window_default_7d_and_optional_14d(self):
        self.assertEqual(pipeline.DEFAULT_MAX_AGE_DAYS, 7)
        now = datetime(2026, 12, 7, 12, 0, 0, tzinfo=pipeline.BR_TZ)
        five_days_ago = pipeline.parse_date("2026-12-02")
        seven_days_ago = datetime(2026, 11, 30, 12, 0, 0, tzinfo=pipeline.BR_TZ)
        nine_days_ago = pipeline.parse_date("2026-11-28")
        fifteen_days_ago = pipeline.parse_date("2026-11-22")

        self.assertTrue(pipeline.is_within_window(five_days_ago, now))
        self.assertTrue(pipeline.is_within_window(seven_days_ago, now))
        self.assertFalse(pipeline.is_within_window(nine_days_ago, now))

        self.assertTrue(pipeline.is_within_window(five_days_ago, now, max_age_days=14))
        self.assertTrue(pipeline.is_within_window(nine_days_ago, now, max_age_days=14))
        self.assertFalse(pipeline.is_within_window(fifteen_days_ago, now, max_age_days=14))

        morning_now = datetime(2026, 12, 7, 8, 0, 0, tzinfo=pipeline.BR_TZ)
        today_midday = pipeline.parse_date("2026-12-07")
        self.assertTrue(pipeline.is_within_window(today_midday, morning_now))

        naive_recent = datetime(2026, 12, 5, 10, 0, 0)
        self.assertTrue(pipeline.is_within_window(naive_recent, now))

        self.assertFalse(pipeline.is_within_window(None, now))
        self.assertTrue(pipeline.is_within_window(None, now, allow_missing=True))

        with self.assertRaises(ValueError):
            pipeline.is_within_window(five_days_ago, now, max_age_days=0)

        with patch.dict(os.environ, {"MAX_AGE_DAYS": "14"}, clear=False):
            self.assertEqual(pipeline.resolve_max_age_days(), 14)
            self.assertEqual(pipeline.resolve_max_age_days(7), 7)

    def test_classify_section_remoto_br_vs_grande_joao_pessoa_vs_rejected(self):
        self.assertEqual(
            pipeline.GRANDE_JOAO_PESSOA_CITIES,
            ("joao pessoa", "cabedelo", "bayeux", "santa rita"),
        )

        # Remoto BR
        self.assertEqual(
            pipeline.classify_section({"work_model": "remote", "country": "BR", "market": "BR", "city": "Brasil"}),
            "remoto_br",
        )
        self.assertEqual(
            pipeline.classify_section({"work_model": "remote", "country": "BR", "city": "João Pessoa - PB"}),
            "remoto_br",
        )
        self.assertEqual(
            pipeline.classify_section(pipeline.canonical({"title": "Suporte N2", "url": "https://x", "remote": True})),
            "remoto_br",
        )

        # Grande João Pessoa (presencial/híbrido nos 4 municípios)
        for city, work_model in (
            ("João Pessoa - PB", "presencial"),
            ("Cabedelo - PB", "hybrid"),
            ("Bayeux, Paraíba", "onsite"),
            ("Santa Rita - PB", "híbrido"),
        ):
            self.assertEqual(
                pipeline.classify_section({"work_model": work_model, "city": city, "country": "BR"}),
                "grande_joao_pessoa",
                f"Falha para {city} ({work_model})",
            )

        # Rejeita presencial/híbrido de outras cidades (incluindo homônimo Santa Rita fora da PB)
        for job in (
            {"work_model": "hybrid", "city": "São Paulo - SP", "country": "BR"},
            {"work_model": "presencial", "city": "Recife - PE", "country": "BR"},
            {"work_model": "híbrido", "city": "Santa Rita do Sapucaí - MG", "country": "BR"},
            {"work_model": "presencial", "city": "Santa Rita - MA", "country": "BR"},
            {"work_model": "presencial", "city": "Santa Rita", "state": "SP", "country": "BR"},
            {"work_model": "remote", "city": "Híbrido - São Paulo", "country": "BR"},
        ):
            self.assertIsNone(pipeline.classify_section(job), f"Deveria descartar: {job}")

        # Rejeita vagas fora do Brasil (inclusive "Great Britain" que contém substring "br")
        for foreign_job in (
            {"work_model": "remote", "country": "US", "market": "US", "city": "Remote"},
            {"work_model": "remote", "country": "PT", "market": "EU", "city": "Lisboa"},
            {"work_model": "remote", "country": "Great Britain", "market": "UK", "city": "London"},
            {"work_model": "remote", "country": "", "market": "INTL", "city": "Remote"},
            {"work_model": "remote", "country": "", "market": "", "city": "Lisboa, Portugal"},
            {"work_model": "remote", "country": "", "market": "", "city": "Remote - US"},
        ):
            self.assertIsNone(pipeline.classify_section(foreign_job), f"Deveria descartar externa: {foreign_job}")

        # Não confunde Espírito Santo (- ES) com Espanha em vaga remota BR
        self.assertEqual(
            pipeline.classify_section({"work_model": "remote", "country": "BR", "city": "Vitória - ES"}),
            "remoto_br",
        )

        # Respeita local_cities customizado
        self.assertEqual(
            pipeline.classify_section(
                {"work_model": "presencial", "city": "Campina Grande - PB", "country": "BR"},
                local_cities=("campina grande",),
            ),
            "grande_joao_pessoa",
        )

    def test_is_safe_http_url_validates_scheme_and_netloc(self):
        self.assertTrue(pipeline.is_safe_http_url("https://example.com/jobs/1"))
        self.assertTrue(pipeline.is_safe_http_url("http://boards.greenhouse.io/acme/jobs/123"))
        for bad in (
            "file:///etc/passwd",
            "ftp://example.com/vagas.json",
            "javascript:alert(1)",
            "data:text/plain,hello",
            "http://",
            "https:///only-path",
            "",
            None,
            123,
            "https://example.com/vaga\nX-Injected: 1",
        ):
            with self.subTest(url=bad):
                self.assertFalse(pipeline.is_safe_http_url(bad))

    def test_load_json_url_blocks_unsafe_schemes_and_private_ips(self):
        import socket

        for bad_url in (
            "file:///etc/passwd",
            "ftp://example.com/vagas.json",
            "http://127.0.0.1/vagas.json",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.5/vagas.json",
        ):
            with self.subTest(url=bad_url):
                with self.assertRaises(ValueError):
                    pipeline.load_json_url(bad_url)

        private_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.42", 443))]
        with patch("enrichment.socket.getaddrinfo", return_value=private_dns):
            with self.assertRaises(ValueError):
                pipeline.load_json_url("https://internal.corp.example/vagas.json")

    def test_load_json_url_enforces_max_bytes_limit(self):
        class _FakeResp:
            def __init__(self, payload_bytes):
                self._payload = payload_bytes
                self.headers = {"Content-Type": "application/json"}

            def read(self, n=-1):
                return self._payload if n < 0 else self._payload[:n]

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

        oversized = b'{"vagas": ["' + (b"a" * 200) + b'"]}'
        with patch.object(pipeline, "safe_urlopen", return_value=_FakeResp(oversized)):
            with self.assertRaises(ValueError):
                pipeline.load_json_url("https://example.com/vagas.json", timeout=5, max_bytes=100)

        valid_small = b'{"vagas": []}'
        with patch.object(pipeline, "safe_urlopen", return_value=_FakeResp(valid_small)):
            data = pipeline.load_json_url("https://example.com/vagas.json", timeout=5, max_bytes=100)
        self.assertEqual(data, {"vagas": []})

    def test_env_int_falls_back_to_default_on_invalid_and_module_import_survives(self):
        with patch.dict(
            os.environ,
            {"MAX_JOBS": "not-a-number", "MIN_SCORE": "-10", "MAX_AGE_DAYS": ""},
            clear=False,
        ):
            self.assertEqual(pipeline.env_int("MAX_JOBS", 100, 1, 1000), 100)
            self.assertEqual(pipeline.env_int("MIN_SCORE", 35, 0, 100), 35)
            self.assertEqual(pipeline.env_int("MAX_AGE_DAYS", 7, 1, 365), 7)

            # Importar modulo fresco com env invalido nao deve derrubar o import
            fresh_spec = importlib.util.spec_from_file_location(
                "pipeline_env_resilience_test",
                Path(__file__).parents[1] / "src" / "pipeline.py",
            )
            fresh_mod = importlib.util.module_from_spec(fresh_spec)
            fresh_spec.loader.exec_module(fresh_mod)
            self.assertEqual(fresh_mod.MAX_JOBS, 100)
            self.assertEqual(fresh_mod.MIN_SCORE, 35)
            self.assertEqual(fresh_mod.MAX_AGE_DAYS, 7)

    def test_legacy_main_writers_use_lf_newlines(self):
        sample_profile = {
            "titulos_prioritarios": ["analista de suporte"],
            "competencias_prioritarias": ["sql", "oracle", "apis"],
            "segmentos_prioritarios": ["fintech"],
            "penalizar": ["estagio"],
        }
        now_iso = datetime.now(pipeline.BR_TZ).isoformat()
        sample_jobs = [
            {
                "title": "Analista de Suporte N2",
                "company": "Fintech Test",
                "url": "https://example.com/jobs/1",
                "source": "gupy",
                "work_model": "remote",
                "city": "Brasil",
                "country": "BR",
                "market": "BR",
                "published_date": now_iso,
                "description": "Suporte N2 em fintech com SQL, Oracle e APIs.",
                "skills": ["SQL", "Oracle", "APIs"],
            }
        ]
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            profile_path = tmp_path / "perfil.json"
            profile_path.write_text(json.dumps(sample_profile), encoding="utf-8")
            out_dir = tmp_path / "output"

            with (
                patch.object(pipeline, "PROFILE_PATH", profile_path),
                patch.object(pipeline, "OUT", out_dir),
                patch.object(pipeline, "load_json_url", return_value=sample_jobs),
            ):
                pipeline.main()

            for filename in ("vagas_ranqueadas.json", "vagas_ranqueadas.csv", "resumo.md"):
                raw_bytes = (out_dir / filename).read_bytes()
                self.assertNotIn(b"\r\n", raw_bytes, f"{filename} contem CRLF")
            self.assertFalse((out_dir / "vagas_ranqueadas.json").read_bytes().startswith(b"\xef\xbb\xbf"))


if __name__ == "__main__":
    unittest.main()
