import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import profile_loader


def _sample_v3_profile() -> dict:
    example_path = ROOT / "config" / "perfil.example.json"
    return json.loads(example_path.read_text(encoding="utf-8"))


class ProfileLoaderTests(unittest.TestCase):
    def test_resolve_precedence_prefers_local_over_example_and_legacy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            local_path = root / "config" / "local" / "perfil_mestre_edson.json"
            example_path = root / "config" / "perfil.example.json"
            legacy_path = root / "perfil.json"
            for path in (local_path, example_path, legacy_path):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("{}", encoding="utf-8")

            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("RADAR_PROFILE_PATH", None)
                os.environ.pop("PROFILE_PATH", None)
                resolved = profile_loader.resolve_profile_path(root=root)

            self.assertEqual(resolved, local_path)

    def test_resolve_fallbacks_to_example_in_ci_and_then_legacy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            example_path = root / "config" / "perfil.example.json"
            legacy_path = root / "perfil.json"
            example_path.parent.mkdir(parents=True, exist_ok=True)
            example_path.write_text("{}", encoding="utf-8")
            legacy_path.write_text("{}", encoding="utf-8")

            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("RADAR_PROFILE_PATH", None)
                os.environ.pop("PROFILE_PATH", None)
                self.assertEqual(profile_loader.resolve_profile_path(root=root), example_path)

                example_path.unlink()
                self.assertEqual(profile_loader.resolve_profile_path(root=root), legacy_path)

                legacy_path.unlink()
                with self.assertRaises(FileNotFoundError):
                    profile_loader.resolve_profile_path(root=root)

    def test_resolve_explicit_and_env_precedence_and_missing_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            local_path = root / "config" / "local" / "perfil_mestre_edson.json"
            env_radar = root / "radar_env.json"
            env_plain = root / "plain_env.json"
            explicit = root / "explicit.json"
            for path in (local_path, env_radar, env_plain, explicit):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("{}", encoding="utf-8")

            with patch.dict(os.environ, {"PROFILE_PATH": str(env_plain)}, clear=False):
                os.environ.pop("RADAR_PROFILE_PATH", None)
                self.assertEqual(profile_loader.resolve_profile_path(root=root), env_plain)

            with patch.dict(
                os.environ,
                {"RADAR_PROFILE_PATH": str(env_radar), "PROFILE_PATH": str(env_plain)},
                clear=False,
            ):
                self.assertEqual(profile_loader.resolve_profile_path(root=root), env_radar)
                self.assertEqual(
                    profile_loader.resolve_profile_path(explicit_path=explicit, root=root),
                    explicit,
                )

            with self.assertRaises(FileNotFoundError):
                profile_loader.resolve_profile_path(explicit_path=root / "nao_existe.json", root=root)

            with patch.dict(os.environ, {"RADAR_PROFILE_PATH": str(root / "ausente.json")}, clear=False):
                with self.assertRaises(FileNotFoundError):
                    profile_loader.resolve_profile_path(root=root)

    def test_validate_profile_schema_accepts_example_and_flags_missing_required_keys(self):
        valid = _sample_v3_profile()
        self.assertEqual(profile_loader.validate_profile_schema(valid), [])
        self.assertEqual(len(profile_loader.REQUIRED_PROFILE_KEYS), 12)

        for key in (
            "trilhas_cv",
            "competencias_evidenciadas",
            "nao_evidenciado_nao_afirmar",
            "hard_constraints_rejeicao",
            "versao_schema",
            "fontes_suporte_locais",
        ):
            broken = _sample_v3_profile()
            broken.pop(key)
            errors = profile_loader.validate_profile_schema(broken)
            self.assertTrue(any(key in err for err in errors), f"Esperava erro para chave {key}: {errors}")

        self.assertTrue(profile_loader.validate_profile_schema("not-a-dict"))

    def test_validate_profile_schema_requires_all_three_tracks_abc(self):
        broken = _sample_v3_profile()
        broken["trilhas_cv"].pop("trilha_c_suporte_n2_incidentes")
        errors = profile_loader.validate_profile_schema(broken)
        self.assertTrue(any("C" in err or "trilha" in err.lower() for err in errors), errors)

        tracks = profile_loader.get_cv_tracks(_sample_v3_profile())
        self.assertEqual(set(tracks.keys()), {"A", "B", "C"})
        self.assertIn("Cartões", tracks["A"]["titulo"])

    def test_load_profile_uses_local_file_when_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            local_profile = _sample_v3_profile()
            local_profile["candidato"]["nome"] = "Candidato Local Sintético"
            local_path = root / "config" / "local" / "perfil_mestre_edson.json"
            local_path.parent.mkdir(parents=True, exist_ok=True)
            local_path.write_text(json.dumps(local_profile, ensure_ascii=False), encoding="utf-8")

            example_path = root / "config" / "perfil.example.json"
            example_path.write_text(json.dumps(_sample_v3_profile(), ensure_ascii=False), encoding="utf-8")

            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("RADAR_PROFILE_PATH", None)
                os.environ.pop("PROFILE_PATH", None)
                loaded = profile_loader.load_profile(root=root)

            self.assertEqual(loaded["candidato"]["nome"], "Candidato Local Sintético")
            self.assertEqual(profile_loader.validate_profile_schema(loaded), [])

    def test_load_profile_ci_fallback_to_example_when_local_absent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            example_path = root / "config" / "perfil.example.json"
            example_path.parent.mkdir(parents=True, exist_ok=True)
            example_path.write_text(json.dumps(_sample_v3_profile(), ensure_ascii=False), encoding="utf-8")

            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("RADAR_PROFILE_PATH", None)
                os.environ.pop("PROFILE_PATH", None)
                loaded = profile_loader.load_profile(root=root)

            self.assertEqual(loaded["versao_schema"], "1.0.0")
            self.assertEqual(set(profile_loader.get_cv_tracks(loaded).keys()), {"A", "B", "C"})

    def test_load_profile_legacy_fallback_adapts_to_valid_v3_schema(self):
        legacy_payload = {
            "nome": "Candidato Legado",
            "foco": "Suporte Técnico N2, Sustentação e Pagamentos",
            "senioridade": ["pleno", "senior"],
            "modelo_trabalho": "100% remoto no Brasil",
            "mercado": "Brasil",
            "competencias_prioritarias": ["suporte n2", "sql", "oracle", "apis", "splunk", "itil"],
            "titulos_prioritarios": ["analista de suporte", "application support"],
            "segmentos_prioritarios": ["fintech", "pagamentos"],
            "experiencia": {"anos_ti": 8, "destaques": ["Suporte N2 em cartões", "SQL e Oracle"]},
            "preferencias": {"remoto": True, "pais": "BR", "disponibilidade_imediata": True},
            "penalizar": ["estágio", "trainee", "presencial"],
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "perfil.json").write_text(json.dumps(legacy_payload, ensure_ascii=False), encoding="utf-8")

            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("RADAR_PROFILE_PATH", None)
                os.environ.pop("PROFILE_PATH", None)
                loaded = profile_loader.load_profile(root=root)

            self.assertEqual(profile_loader.validate_profile_schema(loaded), [])
            self.assertEqual(set(profile_loader.get_cv_tracks(loaded).keys()), {"A", "B", "C"})
            self.assertIn("analista de suporte", loaded["cargos_alvo_prioritarios"])
            self.assertEqual(loaded["candidato"]["nome"], "Candidato Legado")

    def test_load_profile_raises_explicit_error_on_missing_required_keys_or_bad_json(self):
        for missing_key in (
            "trilhas_cv",
            "competencias_evidenciadas",
            "nao_evidenciado_nao_afirmar",
            "hard_constraints_rejeicao",
        ):
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "broken.json"
                broken = _sample_v3_profile()
                broken.pop(missing_key)
                path.write_text(json.dumps(broken, ensure_ascii=False), encoding="utf-8")

                with self.assertRaises(ValueError) as ctx:
                    profile_loader.load_profile(explicit_path=path)
                self.assertIn(missing_key, str(ctx.exception))

        with tempfile.TemporaryDirectory() as tmp:
            bad_json = Path(tmp) / "invalid.json"
            bad_json.write_text("{not valid json", encoding="utf-8")
            with self.assertRaises(ValueError):
                profile_loader.load_profile(explicit_path=bad_json)

    def test_load_profile_accepts_repository_example_profile(self):
        loaded = profile_loader.load_profile(explicit_path=ROOT / "config" / "perfil.example.json")
        self.assertEqual(profile_loader.validate_profile_schema(loaded), [])
        self.assertEqual(len(loaded["nao_evidenciado_nao_afirmar"]), 22)

    def test_resolve_explicit_relative_path_rejects_root_traversal(self):
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp)
            outside = parent / "secret_outside.json"
            outside.write_text("{}", encoding="utf-8")
            root = parent / "repo"
            inside = root / "config" / "perfil.example.json"
            inside.parent.mkdir(parents=True, exist_ok=True)
            inside.write_text("{}", encoding="utf-8")

            # Caminho relativo dentro de root funciona
            resolved = profile_loader.resolve_profile_path(
                explicit_path="config/perfil.example.json",
                root=root,
            )
            self.assertEqual(resolved.resolve(), inside.resolve())

            # Path traversal relativo escapando root e bloqueado
            with self.assertRaises(ValueError):
                profile_loader.resolve_profile_path(explicit_path="../secret_outside.json", root=root)

            with self.assertRaises(ValueError):
                profile_loader.resolve_profile_path(explicit_path="config/../../secret_outside.json", root=root)

            with patch.dict(os.environ, {"RADAR_PROFILE_PATH": "../secret_outside.json"}, clear=False):
                with self.assertRaises(ValueError):
                    profile_loader.resolve_profile_path(root=root)

    def test_error_messages_sanitize_absolute_paths_outside_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            secret_dir = Path(tmp) / "segredo_usuario_privado"
            secret_dir.mkdir(parents=True, exist_ok=True)

            missing = secret_dir / "ausente.json"
            with self.assertRaises(FileNotFoundError) as ctx_missing:
                profile_loader.resolve_profile_path(explicit_path=missing)
            self.assertNotIn("segredo_usuario_privado", str(ctx_missing.exception))
            self.assertNotIn(str(Path(tmp)), str(ctx_missing.exception))

            bad_json = secret_dir / "invalido.json"
            bad_json.write_text("{json invalido", encoding="utf-8")
            with self.assertRaises(profile_loader.ProfileValidationError) as ctx_json:
                profile_loader.load_profile(explicit_path=bad_json)
            self.assertNotIn("segredo_usuario_privado", str(ctx_json.exception))
            self.assertNotIn(str(Path(tmp)), str(ctx_json.exception))

            broken_schema = secret_dir / "quebrado.json"
            broken = _sample_v3_profile()
            broken.pop("trilhas_cv")
            broken_schema.write_text(json.dumps(broken, ensure_ascii=False), encoding="utf-8")
            with self.assertRaises(profile_loader.ProfileValidationError) as ctx_schema:
                profile_loader.load_profile(explicit_path=broken_schema)
            self.assertNotIn("segredo_usuario_privado", str(ctx_schema.exception))
            self.assertNotIn(str(Path(tmp)), str(ctx_schema.exception))
            self.assertIn("trilhas_cv", str(ctx_schema.exception))

    def test_public_accessors_get_local_cities_and_get_min_score(self):
        example = _sample_v3_profile()
        self.assertEqual(
            profile_loader.get_local_cities(example),
            ("joao pessoa", "cabedelo", "bayeux", "santa rita"),
        )
        self.assertEqual(profile_loader.get_min_score(example), 70)

        custom = {
            "candidato": {"elegibilidade_local_opcional": ["Campina Grande", " Patos "]},
            "hard_constraints_rejeicao": [
                {"id": "hc_score_conservador_minimo", "regra": "Minimo 78%", "piso_percentual": 78},
            ],
        }
        self.assertEqual(profile_loader.get_local_cities(custom), ("campina grande", "patos"))
        self.assertEqual(profile_loader.get_min_score(custom), 78)

        self.assertEqual(
            profile_loader.get_local_cities(None),
            ("joao pessoa", "cabedelo", "bayeux", "santa rita"),
        )
        self.assertEqual(profile_loader.get_min_score(None), 70)
        self.assertEqual(
            profile_loader.get_min_score(
                {"hard_constraints_rejeicao": [{"id": "hc_score_conservador_minimo", "piso_percentual": "invalid"}]}
            ),
            70,
        )
        self.assertEqual(
            profile_loader.get_min_score(
                {"hard_constraints_rejeicao": [{"id": "hc_score_conservador_minimo", "piso_percentual": True}]}
            ),
            70,
        )


if __name__ == "__main__":
    unittest.main()
