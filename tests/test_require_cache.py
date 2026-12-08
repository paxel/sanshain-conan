"""The require ETag is kept per output directory, and a lost output file is fetched again."""

import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from typing import Any
from unittest import mock

import yaml

from sanshainconan.cache import SanshainCache
from sanshainconan.cli import main


class TestKeys(unittest.TestCase):
    def test_the_output_directory_is_part_of_the_key(self) -> None:
        self.assertEqual(SanshainCache.require_key("u", "1.0.0", "GET", "/x"), "u|1.0.0|GET|/x")
        self.assertEqual(
            SanshainCache.require_key("u", "1.0.0", "GET", "/x", "openapi", "gen/a"),
            "u|1.0.0|GET|/x|format=openapi|out=gen/a",
        )
        self.assertEqual(
            SanshainCache.require_bundle_key("u", "1.0.0", None, "gen/b"), "u|1.0.0|bundle|out=gen/b"
        )

    def test_two_spellings_of_one_directory_share_a_key_two_directories_do_not(self) -> None:
        def key(directory: str) -> str:
            return SanshainCache.require_key("u", "1.0.0", "GET", "/x", None, directory)

        self.assertEqual(key("./gen//a/"), key("gen/a"))
        self.assertEqual(key("gen\\a"), key("gen/a"))
        self.assertNotEqual(key("gen/a"), key("gen/b"))

    def test_a_set_output_file_is_part_of_the_key_and_no_value_leaves_it_as_it_was(self) -> None:
        self.assertEqual(
            SanshainCache.require_key("u", "1.0.0", "GET", "/x", None, "gen", "a.yaml"),
            "u|1.0.0|GET|/x|out=gen|file=a.yaml",
        )
        self.assertEqual(
            SanshainCache.require_bundle_key("u", "1.0.0", "openapi", "gen", "b.yaml"),
            "u|1.0.0|bundle|format=openapi|out=gen|file=b.yaml",
        )
        self.assertEqual(
            SanshainCache.require_key("u", "1.0.0", "GET", "/x", None, "gen", None), "u|1.0.0|GET|/x|out=gen"
        )
        self.assertEqual(
            SanshainCache.require_bundle_key("u", "1.0.0", None, "gen", None), "u|1.0.0|bundle|out=gen"
        )


class TestCliRequireCache(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder)
        self.cwd = os.getcwd()
        os.chdir(self.folder)  # keep the .sanshain-cache inside the temp dir
        self.addCleanup(os.chdir, self.cwd)
        self.config_file = os.path.join(self.folder, "sanshain.yaml")

    def write(self, *directories: str, output_file: str | None = None) -> None:
        named: dict[str, str] = {} if output_file is None else {"outputFile": output_file}
        entries = [
            {
                "serviceName": "users",
                "version": "1.0.0",
                "outputDirectory": directory,
                "endpoints": [{"method": "GET", "path": "/users"}],
                **named,
            }
            for directory in directories
        ]
        with open(self.config_file, "w") as f:
            yaml.dump({"sanshainUrl": "http://localhost:3000", "serviceName": "svc", "requires": entries}, f)

    def run_cli(self, spec_of: dict[str, bytes] | None = None) -> tuple[mock.Mock, str]:
        # A 304 whenever an ETag is sent, as the service answers an unchanged spec. The spec is
        # that of the service in `spec_of`, else `paths: {}`.
        def require(*args: Any, **kwargs: Any) -> dict[str, Any]:
            if args[6]:
                return {"not_modified": True, "content": None, "etag": None}
            body = (spec_of or {}).get(args[1], b"paths: {}")
            return {"not_modified": False, "content": body.decode("utf-8"), "body": body, "etag": '"e1"'}

        client = mock.Mock(**{"take_upgrades.return_value": []})
        client.require.side_effect = require
        out = io.StringIO()
        with mock.patch.dict(os.environ, {}, clear=True):
            with mock.patch("sanshainconan.cli.SanshainClient", return_value=client):
                with mock.patch("sys.argv", ["sanshainconan", "--config", self.config_file, "require"]):
                    with contextlib.redirect_stdout(out):
                        main()
        return client, out.getvalue()

    def read(self, *parts: str) -> bytes:
        with open(os.path.join(self.folder, *parts), "rb") as f:
            return f.read()

    def test_the_same_endpoint_required_into_two_directories_is_written_to_both(self) -> None:
        self.write("gen/a", "gen/b")
        self.run_cli()
        self.assertEqual(self.read("gen", "a", "users.yaml"), b"paths: {}")
        self.assertEqual(self.read("gen", "b", "users.yaml"), b"paths: {}")
        with open(os.path.join(self.folder, ".sanshain-cache", "state.json")) as f:
            self.assertEqual(
                list(json.load(f)["requires"]),
                ["users|1.0.0|GET|/users|out=gen/a", "users|1.0.0|GET|/users|out=gen/b"],
            )

    def test_a_deleted_output_file_is_fetched_again(self) -> None:
        self.write("gen")
        self.run_cli()
        os.remove(os.path.join(self.folder, "gen", "users.yaml"))
        client, _ = self.run_cli()
        self.assertIsNone(client.require.call_args.args[6])
        self.assertEqual(self.read("gen", "users.yaml"), b"paths: {}")

    def test_a_changed_output_file_is_fetched_again_and_the_old_file_stays(self) -> None:
        self.write("gen", output_file="users-a.yaml")
        self.run_cli()
        self.write("gen", output_file="users-b.yaml")
        client, out = self.run_cli()
        self.assertIsNone(client.require.call_args.args[6])
        self.assertIn("Saved to", out)
        self.assertEqual(self.read("gen", "users-b.yaml"), b"paths: {}")
        self.assertEqual(self.read("gen", "users-a.yaml"), b"paths: {}")

    def test_a_present_named_output_file_still_sends_the_stored_etag(self) -> None:
        self.write("gen", output_file="users-a.yaml")
        self.run_cli()
        client, out = self.run_cli()
        self.assertEqual(client.require.call_args.args[6], '"e1"')
        self.assertIn("unchanged (304)", out)

    def test_two_entries_that_swap_their_output_files_are_both_fetched_again(self) -> None:
        def write(users_file: str, orders_file: str) -> None:
            entries = [
                {
                    "serviceName": name,
                    "version": "1.0.0",
                    "outputDirectory": "gen",
                    "outputFile": file,
                    "endpoints": [{"method": "GET", "path": "/x"}],
                }
                for name, file in (("users", users_file), ("orders", orders_file))
            ]
            with open(self.config_file, "w") as f:
                config = {"sanshainUrl": "http://localhost:3000", "serviceName": "svc", "requires": entries}
                yaml.dump(config, f)

        specs = {"users": b"title: users", "orders": b"title: orders"}
        write("a.yaml", "b.yaml")
        self.run_cli(specs)
        write("b.yaml", "a.yaml")
        client, _ = self.run_cli(specs)
        self.assertEqual([call.args[6] for call in client.require.call_args_list], [None, None])
        self.assertEqual(self.read("gen", "b.yaml"), b"title: users")
        self.assertEqual(self.read("gen", "a.yaml"), b"title: orders")

    def test_a_state_entry_that_is_no_etag_record_is_fetched_again(self) -> None:
        self.write("gen")
        self.run_cli()
        state_file = os.path.join(self.folder, ".sanshain-cache", "state.json")
        key = "users|1.0.0|GET|/users|out=gen"
        for entry in (7, "text", [1], None, {"etag": 7}, {"etag": None}, {}):
            with self.subTest(entry=entry):
                with open(state_file, "w") as f:
                    json.dump({"requires": {key: entry}}, f)
                client, out = self.run_cli()
                self.assertIsNone(client.require.call_args.args[6])
                self.assertIn("Saved to", out)
                with open(state_file) as f:
                    self.assertEqual(json.load(f)["requires"][key]["etag"], '"e1"')

    def test_a_state_file_that_cannot_be_read_counts_as_empty(self) -> None:
        self.write("gen")
        self.run_cli()
        state_file = os.path.join(self.folder, ".sanshain-cache", "state.json")
        for content in (b"\xff\xfe", b"{", b'"text"', b'{"requires": 7}', b"", b"[" * 100000):
            with self.subTest(content=content[:20]):
                with open(state_file, "wb") as f:
                    f.write(content)
                client, out = self.run_cli()
                self.assertIsNone(client.require.call_args.args[6])
                self.assertIn("Saved to", out)

    def test_a_present_output_file_still_sends_the_stored_etag(self) -> None:
        self.write("gen")
        self.run_cli()
        client, out = self.run_cli()
        self.assertEqual(client.require.call_args.args[6], '"e1"')
        self.assertIn("unchanged (304)", out)


if __name__ == "__main__":
    unittest.main()
