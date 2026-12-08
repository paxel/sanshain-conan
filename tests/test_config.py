import os
import shutil
import tempfile
import unittest
from typing import Any

import yaml

from sanshainconan.config import ConfigError, SanshainConfig, load_config, require_file_name


class TestSanshainConfig(unittest.TestCase):
    def setUp(self) -> None:
        self.test_dir = tempfile.mkdtemp()

    def _write(self, data: dict[str, Any]) -> str:
        config_file = os.path.join(self.test_dir, "sanshain.yaml")
        with open(config_file, "w") as f:
            yaml.dump(data, f)
        return config_file

    def _valid_data(self) -> dict[str, Any]:
        return {
            "sanshainUrl": "http://localhost:8080",
            "serviceName": "test-service",
            "provide": {"file": "api.yaml"},
            "requires": [
                {
                    "serviceName": "other-service",
                    "version": "1.2.0",
                    "outputDirectory": "gen",
                    "endpoints": [{"path": "/foo", "method": "GET"}],
                }
            ],
        }

    def tearDown(self) -> None:
        shutil.rmtree(self.test_dir)

    def test_load_config_valid(self) -> None:
        config_file = self._write(self._valid_data())

        config = load_config(config_file)
        self.assertEqual(config.sanshain_url, "http://localhost:8080")
        self.assertEqual(config.service_name, "test-service")
        self.assertEqual(config.provide["file"], "api.yaml")
        self.assertEqual(len(config.requires), 1)
        self.assertEqual(config.requires[0]["version"], "1.2.0")

    def test_load_config_missing_required(self) -> None:
        config_file = self._write({"serviceName": "x"})  # missing sanshainUrl

        with self.assertRaisesRegex(ConfigError, "Missing required field: sanshainUrl"):
            load_config(config_file)

    def test_load_config_not_found(self) -> None:
        with self.assertRaisesRegex(ConfigError, "Config file not found"):
            load_config("nonexistent.yaml")

    def test_a_file_without_a_mapping_of_settings_is_a_config_error_naming_it(self) -> None:
        config_file = os.path.join(self.test_dir, "sanshain.yaml")
        for text in ("just a string\n", "- sanshainUrl: http://localhost:8080\n", "42\n"):
            with self.subTest(text=text):
                with open(config_file, "w") as f:
                    f.write(text)
                with self.assertRaises(ConfigError) as ctx:
                    load_config(config_file)
                self.assertEqual(
                    str(ctx.exception),
                    f"{config_file} must be a mapping of settings, such as sanshainUrl: <url>",
                )

    def test_yaml_that_cannot_be_built_is_a_config_error(self) -> None:
        config_file = os.path.join(self.test_dir, "sanshain.yaml")
        base = "sanshainUrl: http://localhost:8080\n"
        for text in (
            base + "released: 2001-99-99\n",
            base + "retries: !!int many\n",
            base + "a: " + "[" * 5000,
        ):
            with self.subTest(text=text[:60]):
                with open(config_file, "w") as f:
                    f.write(text)
                with self.assertRaisesRegex(ConfigError, "^Failed to parse YAML: "):
                    load_config(config_file)

    def test_an_entry_that_is_no_mapping_is_a_config_error_naming_it(self) -> None:
        cases: list[tuple[dict[str, Any], str]] = [
            ({"provide": 7}, "provide: must be an entry with a file"),
            ({"provides": [None]}, "provides[0]: must be an entry with a file"),
            ({"provides": [{"file": "a.yaml"}, "b.yaml"]}, "provides[1]: must be an entry with a file"),
            ({"provides": 7}, "provides must be a list of entries"),
            ({"provides": "a.yaml"}, "provides must be a list of entries"),
            ({"requires": {"serviceName": "users"}}, "requires must be a list of entries"),
            (
                {"requires": [None]},
                "requires[0]: must be an entry with serviceName, version, outputDirectory and endpoints",
            ),
            (
                {"requires": ["users"]},
                "requires[0]: must be an entry with serviceName, version, outputDirectory and endpoints",
            ),
        ]
        for extra, message in cases:
            with self.subTest(extra=extra):
                config_file = self._write({"sanshainUrl": "http://localhost:8080", **extra})
                with self.assertRaises(ConfigError) as ctx:
                    load_config(config_file)
                self.assertEqual(str(ctx.exception), message)

    def test_an_empty_provides_or_requires_holds_no_entry(self) -> None:
        config_file = os.path.join(self.test_dir, "sanshain.yaml")
        with open(config_file, "w") as f:
            f.write("sanshainUrl: http://localhost:8080\nprovides:\nrequires:\n")
        config = load_config(config_file)
        self.assertEqual(config.provides, [])
        self.assertEqual(config.requires, [])

    def test_require_missing_version_names_entry_and_hints_migration(self) -> None:
        data = self._valid_data()
        del data["requires"][0]["version"]
        config_file = self._write(data)

        with self.assertRaises(ConfigError) as ctx:
            load_config(config_file)

        msg = str(ctx.exception)
        self.assertIn("requires[0] (other-service): missing 'version'", msg)
        self.assertIn("Sanshain 2.0 pins exact versions", msg)
        self.assertIn("GET /producers/other-service/versions", msg)

    def test_unknown_require_api_type_is_a_config_error(self) -> None:
        data = self._valid_data()
        data["requires"][0]["apiType"] = "graphql"
        config_file = self._write(data)

        with self.assertRaises(ConfigError) as ctx:
            load_config(config_file)

        self.assertEqual(
            str(ctx.exception),
            "requires[0] (other-service): unsupported apiType 'graphql' — use openapi, asyncapi or proto "
            "(grpc means proto)",
        )

    def test_every_provide_api_type_spelling_is_taken_on_a_require(self) -> None:
        for api_type in ("openapi", "asyncapi", "proto", "grpc"):
            with self.subTest(api_type=api_type):
                data = self._valid_data()
                data["requires"][0]["apiType"] = api_type
                self.assertEqual(load_config(self._write(data)).requires[0]["apiType"], api_type)

    def test_require_branch_is_rejected_by_name(self) -> None:
        data = self._valid_data()
        data["requires"][0]["branch"] = "main"
        config_file = self._write(data)

        with self.assertRaises(ConfigError) as ctx:
            load_config(config_file)

        msg = str(ctx.exception)
        self.assertIn("requires[0] (other-service)", msg)
        self.assertIn("'branch' is no longer supported", msg)
        self.assertIn("branch model was removed in Sanshain 2.0", msg)
        self.assertIn("'version' pin", msg)

    def test_require_timeout_is_rejected_by_name(self) -> None:
        data = self._valid_data()
        data["requires"][0]["timeout"] = 60
        config_file = self._write(data)

        with self.assertRaises(ConfigError) as ctx:
            load_config(config_file)

        msg = str(ctx.exception)
        self.assertIn("requires[0] (other-service): 'timeout' is no longer supported", msg)
        self.assertIn("no long-polling", msg)

    def test_top_level_timeout_is_rejected_by_name(self) -> None:
        data = self._valid_data()
        data["timeout"] = 30
        config_file = self._write(data)

        with self.assertRaisesRegex(ConfigError, r"sanshain\.yaml: 'timeout' is no longer supported"):
            load_config(config_file)

    def test_provide_branch_is_rejected_with_spec_file_hint(self) -> None:
        data = self._valid_data()
        data["provide"]["branch"] = "release/1.x"
        config_file = self._write(data)

        with self.assertRaises(ConfigError) as ctx:
            load_config(config_file)

        msg = str(ctx.exception)
        self.assertIn("provide: 'branch' is no longer supported", msg)
        self.assertIn("info.version", msg)
        self.assertIn("sanshain-version", msg)

    def test_provide_base_version_is_rejected_by_name(self) -> None:
        data = self._valid_data()
        data["provides"] = [{"file": "api.yaml", "baseVersion": 5}]
        config_file = self._write(data)

        with self.assertRaises(ConfigError) as ctx:
            load_config(config_file)

        msg = str(ctx.exception)
        self.assertIn("provides[0]: 'baseVersion' is no longer supported", msg)
        self.assertIn("GA immutability", msg)

    def test_release_branches_is_rejected_by_name(self) -> None:
        data = self._valid_data()
        data["releaseBranches"] = ["main", "release/*"]
        config_file = self._write(data)

        with self.assertRaises(ConfigError) as ctx:
            load_config(config_file)

        msg = str(ctx.exception)
        self.assertIn("'releaseBranches' is no longer supported", msg)
        self.assertIn("SANSHAIN_GA=true", msg)

    def test_output_file_is_taken_as_written(self) -> None:
        data = self._valid_data()
        data["requires"][0]["outputFile"] = "users-api.yml"
        config = load_config(self._write(data))
        self.assertEqual(config.requires[0]["outputFile"], "users-api.yml")
        self.assertEqual(config.unknown_fields, [])

    def test_an_output_file_with_no_value_counts_as_absent(self) -> None:
        data = self._valid_data()
        data["requires"][0]["outputFile"] = None
        config = load_config(self._write(data))
        self.assertEqual(require_file_name(config.requires[0]), "other-service.yaml")

    def test_an_output_file_that_is_no_plain_file_name_is_refused_by_name(self) -> None:
        plain = "must be a plain file name inside outputDirectory, without / or \\ and not . or .."
        cases: list[tuple[Any, str]] = [
            ("gen/users.yaml", f"requires[0] (other-service): 'outputFile' 'gen/users.yaml' {plain}"),
            ("gen\\users.yaml", f"requires[0] (other-service): 'outputFile' 'gen\\\\users.yaml' {plain}"),
            (".", f"requires[0] (other-service): 'outputFile' '.' {plain}"),
            ("..", f"requires[0] (other-service): 'outputFile' '..' {plain}"),
            ("", "requires[0] (other-service): 'outputFile' must not be blank"),
            ("  ", "requires[0] (other-service): 'outputFile' must not be blank"),
            (7, "requires[0] (other-service): 'outputFile' must be a string, not 7"),
            (["a.yaml"], "requires[0] (other-service): 'outputFile' must be a string, not ['a.yaml']"),
            ({"a": 1}, "requires[0] (other-service): 'outputFile' must be a string, not {'a': 1}"),
        ]
        for value, message in cases:
            with self.subTest(value=value):
                data = self._valid_data()
                data["requires"][0]["outputFile"] = value
                with self.assertRaises(ConfigError) as ctx:
                    load_config(self._write(data))
                self.assertEqual(str(ctx.exception), message)

    def test_two_entries_writing_one_file_are_refused_naming_both(self) -> None:
        def entry(name: str, directory: str = "gen", **extra: Any) -> dict[str, Any]:
            return {
                "serviceName": name,
                "version": "1.2.0",
                "outputDirectory": directory,
                "endpoints": [{"path": "/foo", "method": "GET"}],
                **extra,
            }

        cases: list[tuple[list[dict[str, Any]], str]] = [
            (
                [entry("users", outputFile="api.yaml"), entry("orders", "./gen/", outputFile="api.yaml")],
                "requires[0] (users) and requires[1] (orders) both write gen/api.yaml",
            ),
            (
                [entry("users"), entry("orders", "gen\\", outputFile="users.yaml")],
                "requires[0] (users) and requires[1] (orders) both write gen/users.yaml",
            ),
            (
                [entry("users"), entry("orders"), entry("users", version="2.0.0")],
                "requires[0] (users) and requires[2] (users) both write gen/users.yaml",
            ),
        ]
        for requires, message in cases:
            with self.subTest(message=message):
                data = self._valid_data()
                data["requires"] = requires
                with self.assertRaises(ConfigError) as ctx:
                    load_config(self._write(data))
                self.assertEqual(str(ctx.exception), f"{message} — give one of them another outputFile")

    def test_entries_writing_different_files_are_taken(self) -> None:
        data = self._valid_data()
        base = data["requires"][0]
        data["requires"] = [
            base,
            {**base, "outputFile": "other-service-v2.yaml"},
            {**base, "outputDirectory": "gen/b"},
            {**base, "apiType": "proto"},
        ]
        self.assertEqual(len(load_config(self._write(data)).requires), 4)


class TestRetiredEntries(unittest.TestCase):
    def test_a_retired_entry_needs_no_file(self) -> None:
        # The project no longer provides the family, so demanding a spec file
        # would force a dead file to stay on disk forever.
        config = SanshainConfig(
            {
                "sanshainUrl": "http://localhost:8080",
                "serviceName": "svc",
                "provides": [{"apiType": "asyncapi", "retired": True}],
            }
        )
        self.assertTrue(config.provides[0]["retired"])
