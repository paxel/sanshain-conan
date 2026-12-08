"""The puzzled cat: unknown sanshain.yaml fields are reported, and rejected under strict."""

import contextlib
import io
import os
import shutil
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from sanshainconan.cli import main
from sanshainconan.config import ConfigError, find_unknown_fields, load_config, puzzled_cat
from sanshainconan.integration import Sanshain

BASE = """sanshainUrl: http://localhost:8080
serviceName: svc
"""

REQUIRES = """requires:
  - serviceName: a
    version: 1.0.0
    outputDirectory: gen
    endpoints:
      - method: GET
        path: /a
"""


def cat(text: str) -> str:
    return f"   /\\_/\\  ?\n  ( O_o )   {text}\n ---U-U---\n"


class TestFindUnknownFields(unittest.TestCase):
    def test_paths_at_every_level_in_file_order(self) -> None:
        data = {
            "sanshainUrl": "x",
            "catalogInf": "c.yaml",
            "provide": {"fiel": "a.yaml"},
            "provides": [{"file": "a.yaml"}, {"file": "b.yaml", "verison": "1"}],
            "requires": [
                {
                    "outputDirectroy": "gen",
                    "endpoints": [{"method": "GET"}, {"path": "/x"}, {"methd": "GET"}],
                }
            ],
            "zzz": 1,
        }
        self.assertEqual(
            find_unknown_fields(data),
            [
                "catalogInf",
                "provide.fiel",
                "provides[1].verison",
                "requires[0].outputDirectroy",
                "requires[0].endpoints[2].methd",
                "zzz",
            ],
        )

    def test_known_but_unsupported_fields_are_not_unknown(self) -> None:
        data = {
            "sanshainUrl": "x",
            "clientName": "c",
            "compression": True,
            "bestEffort": False,
            "strict": False,
            "force": True,
            "insecure": True,
            "combine": True,
            "catalogInfo": "catalog-info.yaml",
            "provide": {"file": "a", "apiType": "openapi", "combine": True, "retired": False},
            "provides": [{"openApiFile": "a", "asyncApiFile": "b", "protoFile": "c"}],
            "requires": [
                {
                    "serviceName": "s",
                    "apiType": "openapi",
                    "version": "1.0.0",
                    "outputDirectory": "g",
                    "outputFile": "s.yaml",
                    "endpoints": [{"method": "GET", "path": "/"}],
                }
            ],
        }
        self.assertEqual(find_unknown_fields(data), [])

    def test_the_cat_is_exact(self) -> None:
        self.assertEqual(
            "\n".join(puzzled_cat(["catalogInf"], False)) + "\n",
            cat("sanshain.yaml: unknown field 'catalogInf' - ignored"),
        )
        self.assertEqual(
            puzzled_cat(["catalogInf", "requires[0].verison"], True)[1],
            "  ( O_o )   sanshain.yaml: unknown fields 'catalogInf', 'requires[0].verison' "
            "- rejected (strict)",
        )


class CliTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = tempfile.mkdtemp()
        self.config_file = os.path.join(self.folder, "sanshain.yaml")

    def tearDown(self) -> None:
        shutil.rmtree(self.folder)

    def write(self, text: str) -> None:
        with open(self.config_file, "w") as f:
            f.write(text)

    def run_cli(
        self, *extra: str, env: dict[str, str] | None = None
    ) -> tuple[str | int | None, str, str, mock.MagicMock]:
        argv = ["sanshain-conan", "--config", self.config_file, *extra, "require"]
        out, err = io.StringIO(), io.StringIO()
        code: str | int | None = 0
        cwd = os.getcwd()
        os.chdir(self.folder)
        try:
            with mock.patch.dict(os.environ, env or {}, clear=True):
                with mock.patch("sanshainconan.cli.SanshainClient") as client_cls:
                    client_cls.return_value.require.return_value = {"not_modified": True}
                    with mock.patch("sys.argv", argv):
                        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                            try:
                                main()
                            except SystemExit as e:
                                code = e.code
        finally:
            os.chdir(cwd)
        return code, out.getvalue(), err.getvalue(), client_cls


class TestCliCat(CliTestCase):
    def test_single_unknown_field_prints_the_cat_once_and_continues(self) -> None:
        self.write(BASE + "catalogInf: catalog-info.yaml\n" + REQUIRES)
        code, out, err, client_cls = self.run_cli()
        self.assertEqual(code, 0)
        self.assertEqual(err, cat("sanshain.yaml: unknown field 'catalogInf' - ignored"))
        self.assertNotIn("O_o", out)
        client_cls.return_value.require.assert_called_once()

    def test_several_unknown_fields_in_file_order(self) -> None:
        self.write(
            BASE + "catalogInf: c.yaml\n" + REQUIRES.replace("version:", "verison: 1.0.0\n    version:")
        )
        code, _, err, _ = self.run_cli()
        self.assertEqual(code, 0)
        self.assertEqual(
            err, cat("sanshain.yaml: unknown fields 'catalogInf', 'requires[0].verison' - ignored")
        )

    def test_nested_endpoint_path(self) -> None:
        self.write(BASE + REQUIRES + "      - methd: GET\n")
        _, _, err, _ = self.run_cli()
        self.assertIn("unknown field 'requires[0].endpoints[1].methd' - ignored", err)

    def test_strict_rejects_even_with_best_effort(self) -> None:
        self.write(BASE + "strict: true\ncatalogInf: c.yaml\n" + REQUIRES)
        for extra, env in (((), {}), (("--best-effort",), {"SANSHAIN_BEST_EFFORT": "true"})):
            with self.subTest(extra=extra):
                code, _, err, client_cls = self.run_cli(*extra, env=env)
                self.assertEqual(code, 1)
                self.assertEqual(err, cat("sanshain.yaml: unknown field 'catalogInf' - rejected (strict)"))
                client_cls.return_value.require.assert_not_called()

    def test_legacy_field_still_errors_without_a_cat(self) -> None:
        self.write(BASE + "timeout: 30\ncatalogInf: c.yaml\n" + REQUIRES)
        code, out, err, _ = self.run_cli()
        self.assertEqual(code, 1)
        self.assertIn("Error: sanshain.yaml: 'timeout' is no longer supported", out)
        self.assertNotIn("Traceback", out + err)
        self.assertNotIn("O_o", err + out)

    def test_a_typo_replacing_a_required_field_shows_the_cat_then_the_error(self) -> None:
        cases = [
            (
                BASE + "provide:\n  fiel: a.yaml\n",
                "provide.fiel",
                "At least one of file, openApiFile, asyncApiFile, or protoFile must be specified in provide",
            ),
            (
                BASE + REQUIRES.replace("outputDirectory:", "outputDirectroy:"),
                "requires[0].outputDirectroy",
                "Missing required field in require entry: outputDirectory",
            ),
            (
                BASE + REQUIRES.replace("version:", "verison:"),
                "requires[0].verison",
                "requires[0] (a): missing 'version'",
            ),
        ]
        for text, field, error in cases:
            with self.subTest(field=field):
                self.write(text)
                code, out, err, client_cls = self.run_cli()
                self.assertEqual(code, 1)
                self.assertEqual(err, cat(f"sanshain.yaml: unknown field '{field}' - ignored"))
                self.assertIn(f"Error: {error}", out)
                client_cls.return_value.require.assert_not_called()

    def test_best_effort_shows_the_cat_then_warns_about_the_broken_config(self) -> None:
        self.write(BASE + "provide:\n  fiel: a.yaml\n")
        code, out, err, client_cls = self.run_cli("--best-effort")
        self.assertEqual(code, 0)
        self.assertEqual(err, cat("sanshain.yaml: unknown field 'provide.fiel' - ignored"))
        self.assertIn("Error: At least one of file", out)
        self.assertIn("Continuing (best effort)", out)
        client_cls.assert_not_called()

    def test_strict_fails_on_the_unknown_field_before_other_validation(self) -> None:
        self.write(BASE + "strict: true\n" + REQUIRES.replace("version:", "verison:"))
        code, out, err, _ = self.run_cli()
        self.assertEqual(code, 1)
        self.assertEqual(err, cat("sanshain.yaml: unknown field 'requires[0].verison' - rejected (strict)"))
        self.assertNotIn("missing 'version'", out)

    def test_best_effort_ignores_the_strict_of_a_file_that_does_not_validate(self) -> None:
        # The file is broken, so its own strict does not count: the cat says
        # ignored, the validation error is the warning, and nothing is called.
        self.write(BASE + "strict: true\n" + REQUIRES.replace("version:", "verison:"))
        for extra, env in ((("--best-effort",), {}), ((), {"SANSHAIN_BEST_EFFORT": "true"})):
            with self.subTest(extra=extra, env=env):
                code, out, err, client_cls = self.run_cli(*extra, env=env)
                self.assertEqual(code, 0)
                self.assertEqual(err, cat("sanshain.yaml: unknown field 'requires[0].verison' - ignored"))
                self.assertIn("Error: requires[0] (a): missing 'version'", out)
                self.assertIn("Continuing (best effort)", out)
                client_cls.assert_not_called()

    def test_known_but_unsupported_field_gives_no_cat(self) -> None:
        self.write(BASE + "insecure: true\nforce: true\ncombine: true\n" + REQUIRES)
        code, out, err, _ = self.run_cli()
        self.assertEqual(code, 0)
        self.assertNotIn("O_o", err + out)


class TestHelperCat(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = tempfile.mkdtemp()
        self.conanfile = SimpleNamespace(
            export_sources_folder=self.folder,
            recipe_folder=self.folder,
            source_folder=self.folder,
            output=mock.Mock(),
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.folder)

    def write(self, text: str) -> None:
        with open(os.path.join(self.folder, "sanshain.yaml"), "w") as f:
            f.write(text)

    def warnings(self) -> list[str]:
        return [c.args[0] for c in self.conanfile.output.warning.call_args_list]

    def test_warns_with_the_cat_line_by_line(self) -> None:
        self.write(BASE + "provide:\n  fiel: a.yaml\n  file: a.yaml\n")
        with mock.patch.dict(os.environ, {}, clear=True):
            Sanshain(self.conanfile)
        self.assertEqual(
            self.warnings(),
            puzzled_cat(["provide.fiel"], False),
        )

    def test_strict_raises_after_the_cat(self) -> None:
        self.write(BASE + "strict: true\nprovides:\n  - file: a.yaml\n  - file: b.yaml\n    verison: 1\n")
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(ConfigError) as ctx:
                Sanshain(self.conanfile)
        self.assertEqual(
            str(ctx.exception), "sanshain.yaml: unknown field 'provides[1].verison' - rejected (strict)"
        )
        self.assertEqual(self.warnings(), puzzled_cat(["provides[1].verison"], True))

    def test_a_typo_replacing_a_required_field_shows_the_cat_then_raises(self) -> None:
        self.write(BASE + "provide:\n  fiel: a.yaml\n")
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ConfigError, "At least one of file"):
                Sanshain(self.conanfile)
        self.assertEqual(self.warnings(), puzzled_cat(["provide.fiel"], False))

    def test_strict_raises_on_the_unknown_field_before_other_validation(self) -> None:
        self.write(BASE + "strict: true\nprovide:\n  fiel: a.yaml\n")
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(ConfigError) as ctx:
                Sanshain(self.conanfile)
        self.assertEqual(
            str(ctx.exception), "sanshain.yaml: unknown field 'provide.fiel' - rejected (strict)"
        )
        self.assertEqual(self.warnings(), puzzled_cat(["provide.fiel"], True))

    def test_legacy_field_still_errors_without_a_cat(self) -> None:
        self.write(BASE + "releaseBranches: [main]\ncatalogInf: c.yaml\n")
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ConfigError, "'releaseBranches' is no longer supported"):
                Sanshain(self.conanfile)
        self.conanfile.output.warning.assert_not_called()

    def test_known_fields_give_no_cat(self) -> None:
        self.write(BASE + "insecure: true\ncatalogInfo: catalog-info.yaml\n")
        with mock.patch.dict(os.environ, {}, clear=True):
            config = load_config(os.path.join(self.folder, "sanshain.yaml"))
            Sanshain(self.conanfile)
        self.assertEqual(config.unknown_fields, [])
        self.conanfile.output.warning.assert_not_called()


if __name__ == "__main__":
    unittest.main()
