"""Relative paths in sanshain.yaml resolve against the folder holding it, never the working directory."""

import contextlib
import io
import os
import shutil
import tempfile
import unittest
from types import SimpleNamespace
from typing import Any
from unittest import mock

import yaml

from sanshainconan.cli import main
from sanshainconan.integration import Sanshain


def write_config(folder: str, data: dict[str, Any]) -> str:
    path = os.path.join(folder, "sanshain.yaml")
    with open(path, "w") as f:
        yaml.dump(data, f)
    return path


def fake_conanfile(folder: str) -> SimpleNamespace:
    return SimpleNamespace(
        export_sources_folder=folder,
        recipe_folder=folder,
        source_folder=folder,
        output=mock.Mock(),
    )


class PathsTestCase(unittest.TestCase):
    def setUp(self) -> None:
        # Three unrelated folders: the config lives in one, the recipe in
        # another and the process runs in a third.
        self.config_dir = tempfile.mkdtemp()
        self.recipe_dir = tempfile.mkdtemp()
        self.work_dir = tempfile.mkdtemp()
        self.cwd = os.getcwd()
        os.chdir(self.work_dir)
        with open(os.path.join(self.config_dir, "api.yaml"), "w") as f:
            f.write("openapi: 3.0.0\ninfo:\n  version: 1.2.0\n")
        self.config_file = write_config(
            self.config_dir,
            {
                "sanshainUrl": "http://localhost:8080",
                "serviceName": "my-service",
                "provide": {"file": "api.yaml"},
                "requires": [
                    {
                        "serviceName": "other-service",
                        "version": "1.2.0",
                        "outputDirectory": "gen",
                        "endpoints": [{"path": "/foo", "method": "GET"}],
                    }
                ],
            },
        )

    def tearDown(self) -> None:
        os.chdir(self.cwd)
        for d in (self.config_dir, self.recipe_dir, self.work_dir):
            shutil.rmtree(d)

    def client(self) -> mock.Mock:
        client = mock.Mock(**{"take_upgrades.return_value": []})
        client.provide.return_value = {"version": "1.2.0", "stability": "snapshot", "changes": {}}
        client.require.return_value = {
            "not_modified": False,
            "content": "openapi: 3.0.0",
            "body": b"openapi: 3.0.0",
            "etag": None,
        }
        client.require_bundle.return_value = client.require.return_value
        return client

    def write_requires(self, *requires: dict[str, Any]) -> None:
        write_config(
            self.config_dir,
            {
                "sanshainUrl": "http://localhost:8080",
                "serviceName": "my-service",
                "requires": list(requires),
            },
        )

    def assert_written(self, *names: str) -> None:
        self.assertEqual(sorted(os.listdir(os.path.join(self.config_dir, "gen"))), sorted(names))


def require_entry(service: str, endpoints: int, **extra: Any) -> dict[str, Any]:
    """A require of `endpoints` endpoints into gen: two or more make a bundle."""
    return {
        "serviceName": service,
        "version": "1.2.0",
        "outputDirectory": "gen",
        "endpoints": [{"path": f"/foo/{i}", "method": "GET"} for i in range(endpoints)],
        **extra,
    }


# A single require and a bundle, each named by its outputFile.
NAMED = (
    require_entry("other-service", 1, outputFile="single.yml"),
    require_entry("billing", 2, outputFile="billing-api.yaml"),
)
# The same without outputFile: today's names.
UNNAMED = (require_entry("other-service", 1), require_entry("billing", 2))


class TestCliPaths(PathsTestCase):
    def _run(self, command: str, client: mock.Mock) -> None:
        argv = ["sanshain-conan", "--config", self.config_file, command]
        with mock.patch.dict(os.environ, {}, clear=True):
            with mock.patch("sanshainconan.cli.SanshainClient", return_value=client):
                with mock.patch("sys.argv", argv):
                    with contextlib.redirect_stdout(io.StringIO()):
                        main()

    def test_provide_reads_the_spec_next_to_the_config(self) -> None:
        client = self.client()
        self._run("provide", client)
        args, _ = client.provide.call_args
        self.assertIn("version: 1.2.0", args[1])

    def test_require_writes_next_to_the_config(self) -> None:
        self._run("require", self.client())
        self.assertTrue(os.path.exists(os.path.join(self.config_dir, "gen", "other-service.yaml")))
        self.assertFalse(os.path.exists(os.path.join(self.work_dir, "gen")))

    def test_absolute_paths_stay_absolute(self) -> None:
        elsewhere = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, elsewhere)
        with open(os.path.join(elsewhere, "abs.yaml"), "w") as f:
            f.write("openapi: 3.0.0\ninfo:\n  version: 9.9.9\n")
        out_dir = os.path.join(elsewhere, "out")
        write_config(
            self.config_dir,
            {
                "sanshainUrl": "http://localhost:8080",
                "serviceName": "my-service",
                "provide": {"file": os.path.join(elsewhere, "abs.yaml")},
                "requires": [
                    {
                        "serviceName": "other-service",
                        "version": "1.2.0",
                        "outputDirectory": out_dir,
                        "endpoints": [{"path": "/foo", "method": "GET"}],
                    }
                ],
            },
        )
        client = self.client()
        self._run("provide", client)
        self._run("require", client)
        self.assertIn("version: 9.9.9", client.provide.call_args[0][1])
        self.assertTrue(os.path.exists(os.path.join(out_dir, "other-service.yaml")))

    def test_output_file_names_the_file_of_a_single_require_and_of_a_bundle(self) -> None:
        self.write_requires(*NAMED)
        self._run("require", self.client())
        self.assert_written("single.yml", "billing-api.yaml")

    def test_without_output_file_the_names_stay(self) -> None:
        self.write_requires(*UNNAMED)
        self._run("require", self.client())
        self.assert_written("other-service.yaml", "billing.yaml")


class TestHelperPaths(PathsTestCase):
    def _helper(self) -> Any:  # the helper, its client replaced by a mock
        with mock.patch.dict(os.environ, {}, clear=True):
            sanshain = Sanshain(fake_conanfile(self.recipe_dir), config_path=self.config_file)
        sanshain.client = self.client()
        return sanshain

    def test_provide_reads_the_spec_next_to_the_config(self) -> None:
        sanshain = self._helper()
        sanshain.provide()
        args, _ = sanshain.client.provide.call_args
        self.assertIn("version: 1.2.0", args[1])

    def test_require_writes_next_to_the_config(self) -> None:
        sanshain = self._helper()
        sanshain.require()
        self.assertTrue(os.path.exists(os.path.join(self.config_dir, "gen", "other-service.yaml")))
        self.assertFalse(os.path.exists(os.path.join(self.recipe_dir, "gen")))
        self.assertFalse(os.path.exists(os.path.join(self.work_dir, "gen")))

    def test_output_file_names_the_file_of_a_single_require_and_of_a_bundle(self) -> None:
        self.write_requires(*NAMED)
        self._helper().require()
        self.assert_written("single.yml", "billing-api.yaml")

    def test_without_output_file_the_names_stay(self) -> None:
        self.write_requires(*UNNAMED)
        self._helper().require()
        self.assert_written("other-service.yaml", "billing.yaml")

    def test_default_config_is_found_in_the_project_root(self) -> None:
        # Without config_path the helper loads <export_sources_folder>/sanshain.yaml
        # and resolves against that same folder.
        with mock.patch.dict(os.environ, {}, clear=True):
            sanshain = Sanshain(fake_conanfile(self.config_dir))
        self.assertEqual(sanshain.base_path, os.path.abspath(self.config_dir))

    def test_without_export_sources_and_recipe_folder_the_source_folder_is_the_root(self) -> None:
        # The attributes of a Conan 2 ConanFile: there is no base_folder.
        conanfile = SimpleNamespace(
            export_sources_folder=None, recipe_folder=None, source_folder=self.config_dir, output=mock.Mock()
        )
        with mock.patch.dict(os.environ, {}, clear=True):
            sanshain = Sanshain(conanfile)
        self.assertEqual(sanshain.base_path, os.path.abspath(self.config_dir))
        self.assertEqual(sanshain.config.service_name, "my-service")


if __name__ == "__main__":
    unittest.main()
