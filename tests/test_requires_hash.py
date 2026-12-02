"""The require-set hash: its canonical form, and how every require sends it."""

import contextlib
import hashlib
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
from sanshainconan.client import SanshainClient, SanshainError
from sanshainconan.config import SanshainConfig, load_config
from sanshainconan.integration import Sanshain

# The test vector every Sanshain client holds.
VECTOR = "9ec074b7c58fcb5bf4dae1e12d285a617adf3310785b31d33ac4e0820afa35ca"
HASH_REFUSED = "Sanshain Service before 2.18.0 does not take the require-set hash; requiring without it\n"


def require(service: str, version: Any, *endpoints: tuple[str, str], **extra: Any) -> dict[str, Any]:
    return {
        "serviceName": service,
        "version": version,
        "outputDirectory": "gen",
        "endpoints": [{"method": m, "path": p} for m, p in endpoints],
        **extra,
    }


def hash_of(*requires: dict[str, Any]) -> str | None:
    return SanshainConfig({"sanshainUrl": "http://x", "requires": list(requires)}).requires_hash()


class TestRequiresHash(unittest.TestCase):
    def test_the_vector(self) -> None:
        orders = require("orders", "2.5.0", ("GET", "/orders"))
        billing = require("billing", "1.0.0", ("POST", "/invoices"))
        self.assertEqual(hash_of(orders, billing), VECTOR)
        lines = b"billing\topenapi\t1.0.0\tPOST\t/invoices\norders\topenapi\t2.5.0\tGET\t/orders\n"
        self.assertEqual(hashlib.sha256(lines).hexdigest(), VECTOR)

    def test_order_repeats_and_left_out_fields_do_not_count(self) -> None:
        orders = require("orders", "2.5.0", ("get", "/orders"), ("GET", "/orders"))
        billing = require("billing", "1.0.0", ("POST", "/invoices"), apiType="openapi")
        self.assertEqual(hash_of(billing, orders), VECTOR)
        self.assertEqual(
            hash_of(require("orders", "2.5.0", ("GET", "/orders"), outputDirectory="o"), billing), VECTOR
        )

    def test_api_type_and_method(self) -> None:
        self.assertEqual(
            hash_of(require("p", "1.0.0", ("Svc", "Get"), apiType="grpc")),
            hash_of(require("p", "1.0.0", ("Svc", "Get"), apiType="proto")),
        )
        line = "p\tasyncapi\t1.0.0\tsubscribe\torders.created\n"
        self.assertEqual(
            hash_of(require("p", "1.0.0", ("subscribe", "orders.created"), apiType="asyncapi")),
            hashlib.sha256(line.encode("utf-8")).hexdigest(),
        )
        self.assertNotEqual(
            hash_of(require("p", "1.0.0", ("subscribe", "c"), apiType="asyncapi")),
            hash_of(require("p", "1.0.0", ("SUBSCRIBE", "c"), apiType="asyncapi")),
        )

    def test_the_version_as_written(self) -> None:
        self.assertNotEqual(
            hash_of(require("p", "v2", ("GET", "/a"))), hash_of(require("p", "2.0.0", ("GET", "/a")))
        )

    def test_the_fields_as_written_in_the_file(self) -> None:
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder)

        def loaded(version: str) -> str | None:
            path = os.path.join(folder, "sanshain.yaml")
            with open(path, "w", encoding="utf-8") as f:
                f.write(
                    "sanshainUrl: http://x\nrequires:\n  - serviceName: orders\n"
                    f"    version: {version}\n    outputDirectory: gen\n"
                    "    endpoints:\n      - method: GET\n        path: /orders\n"
                )
            return load_config(path).requires_hash()

        line = "orders\topenapi\t1.10\tGET\t/orders\n"
        self.assertEqual(loaded("1.10"), hashlib.sha256(line.encode("utf-8")).hexdigest())
        self.assertEqual(loaded("1.10"), loaded('"1.10"'))
        self.assertNotEqual(loaded("1.10"), loaded("1.1"))

    def test_a_section_that_refers_to_itself_is_hashed_from_the_loaded_values(self) -> None:
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder)
        path = os.path.join(folder, "sanshain.yaml")
        with open(path, "w", encoding="utf-8") as f:
            f.write(
                "sanshainUrl: http://x\nrequires:\n  - serviceName: orders\n    version: 1.0.0\n"
                "    outputDirectory: gen\n    endpoints: &e\n      - method: GET\n        path: *e\n"
            )
        config = load_config(path)
        self.assertIsNone(config.requires_as_written)
        self.assertIsNotNone(config.requires_hash())

    def test_sorted_by_utf8_bytes(self) -> None:
        # U+FFFD sorts before U+10000 in UTF-16 units but after it in UTF-8 bytes.
        high, low = require("\U00010000", "1", ("GET", "/")), require("�", "1", ("GET", "/"))
        lines = sorted(f"{n}\topenapi\t1\tGET\t/\n".encode() for n in ("\U00010000", "�"))
        self.assertEqual(lines[0].decode()[0], "�")
        self.assertEqual(hash_of(high, low), hashlib.sha256(b"".join(lines)).hexdigest())

    def test_no_endpoint_no_hash(self) -> None:
        self.assertIsNone(hash_of())
        self.assertIsNone(hash_of(require("p", "1.0.0")))
        config = SanshainConfig({"sanshainUrl": "http://x"})
        config.requires = [{"serviceName": "p", "endpoints": ["not an endpoint"]}, "not an entry"]
        self.assertIsNone(config.requires_hash())


def response(status: int, text: str = "") -> mock.Mock:
    resp = mock.Mock(status_code=status, text=text, content=text.encode(), headers={})
    return resp


class TestRequireSendsTheHash(unittest.TestCase):
    @mock.patch("requests.get")
    def test_single_require_sends_it_as_query_parameter(self, mock_get: mock.MagicMock) -> None:
        mock_get.return_value = response(200, "openapi: 3.0.0")
        SanshainClient("http://h").require("c", "p", "1.0.0", "/a", "GET", requires_hash=VECTOR)
        self.assertEqual(mock_get.call_args[1]["params"]["requires_hash"], VECTOR)
        SanshainClient("http://h").require("c", "p", "1.0.0", "/a", "GET")
        self.assertNotIn("requires_hash", mock_get.call_args[1]["params"])

    @mock.patch("requests.post")
    def test_bundle_sends_it_in_the_body(self, mock_post: mock.MagicMock) -> None:
        mock_post.return_value = response(200, "openapi: 3.0.0")
        SanshainClient("http://h").require_bundle("c", "p", "1.0.0", [], requires_hash=VECTOR)
        self.assertEqual(mock_post.call_args[1]["json"]["requires_hash"], VECTOR)

    @mock.patch("requests.get")
    def test_an_older_service_gets_the_require_again_and_no_hash_after(
        self, mock_get: mock.MagicMock
    ) -> None:
        refused = response(400, "Failed to deserialize query string: unknown field `requires_hash`")
        mock_get.side_effect = [refused, response(200, "a"), response(200, "b")]
        client = SanshainClient("http://h")
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self.assertEqual(client.require("c", "p", "1", "/a", "GET", requires_hash=VECTOR)["content"], "a")
            client.require("c", "p", "1", "/b", "GET", requires_hash=VECTOR)
        sent = [call[1]["params"] for call in mock_get.call_args_list]
        self.assertEqual(sent[0]["requires_hash"], VECTOR)
        self.assertNotIn("requires_hash", sent[1])
        self.assertNotIn("requires_hash", sent[2])
        self.assertEqual(stderr.getvalue(), f"⚠ {HASH_REFUSED}")

    @mock.patch("requests.get")
    def test_annotations_and_hash_refused_one_after_the_other(self, mock_get: mock.MagicMock) -> None:
        mock_get.side_effect = [
            response(400, "unknown field `annotations`"),
            response(400, "unknown field `requires_hash`"),
            response(200, "a"),
        ]
        annotations = [{"scope": "system", "name": "team", "value": "x"}]
        with mock.patch("sys.stderr"):
            SanshainClient("http://h").require(
                "c", "p", "1", "/a", "GET", annotations=annotations, requires_hash=VECTOR
            )
        last = mock_get.call_args_list[2][1]["params"]
        self.assertNotIn("annotations", last)
        self.assertNotIn("requires_hash", last)

    @mock.patch("requests.post")
    def test_an_older_service_gets_the_bundle_again(self, mock_post: mock.MagicMock) -> None:
        refused = response(422, "unknown field `requires_hash`, expected one of `consumername`")
        mock_post.side_effect = [refused, response(200, "a"), response(200, "b")]
        client = SanshainClient("http://h")
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            client.require_bundle("c", "p", "1", [], requires_hash=VECTOR)
            client.require_bundle("c", "p", "1", [], requires_hash=VECTOR)
        sent = [call[1]["json"] for call in mock_post.call_args_list]
        self.assertEqual(sent[0]["requires_hash"], VECTOR)
        self.assertNotIn("requires_hash", sent[1])
        self.assertNotIn("requires_hash", sent[2])
        self.assertEqual(stderr.getvalue(), f"⚠ {HASH_REFUSED}")

    @mock.patch("requests.get")
    def test_another_400_is_no_refusal_of_the_hash(self, mock_get: mock.MagicMock) -> None:
        mock_get.return_value = response(400, "unknown field `format`")
        client = SanshainClient("http://h")
        with (
            mock.patch.object(client, "get_server_version", return_value="2.17.0"),
            self.assertRaises(SanshainError),
        ):
            client.require("c", "p", "1", "/a", "GET", requires_hash=VECTOR)
        self.assertEqual(mock_get.call_count, 1)
        self.assertFalse(client.requires_hash_refused)


class TestCommandAndHelperSendTheHash(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder)
        cwd = os.getcwd()
        os.chdir(self.folder)  # the state file stays in the temp folder
        self.addCleanup(os.chdir, cwd)
        self.config_file = os.path.join(self.folder, "sanshain.yaml")
        with open(self.config_file, "w", encoding="utf-8") as f:
            yaml.dump(
                {
                    "sanshainUrl": "http://localhost:8080",
                    "serviceName": "shop",
                    "requires": [
                        require("orders", "2.5.0", ("GET", "/orders")),
                        require("billing", "1.0.0", ("POST", "/invoices"), ("GET", "/invoices")),
                    ],
                },
                f,
            )
        self.expected = hash_of(
            require("orders", "2.5.0", ("GET", "/orders")),
            require("billing", "1.0.0", ("POST", "/invoices"), ("GET", "/invoices")),
        )
        self.result = {"not_modified": False, "content": "x", "body": b"x", "etag": None}

    def test_the_command(self) -> None:
        client = mock.Mock(**{"take_upgrades.return_value": []})
        client.require.return_value = client.require_bundle.return_value = self.result
        with mock.patch.dict(os.environ, {}, clear=True):
            with mock.patch("sanshainconan.cli.SanshainClient", return_value=client):
                with mock.patch("sys.argv", ["sanshain-conan", "--config", self.config_file, "require"]):
                    with contextlib.redirect_stdout(io.StringIO()):
                        main()
        self.assertEqual(client.require.call_args[1]["requires_hash"], self.expected)
        self.assertEqual(client.require_bundle.call_args[1]["requires_hash"], self.expected)

    def test_the_helper(self) -> None:
        conanfile = SimpleNamespace(
            export_sources_folder=self.folder,
            recipe_folder=self.folder,
            source_folder=self.folder,
            output=mock.Mock(),
        )
        with mock.patch.dict(os.environ, {}, clear=True):
            helper = Sanshain(conanfile)
        helper.client = mock.Mock(**{"take_upgrades.return_value": []})
        helper.client.require.return_value = helper.client.require_bundle.return_value = self.result
        helper.require()
        self.assertEqual(helper.client.require.call_args[1]["requires_hash"], self.expected)
        self.assertEqual(helper.client.require_bundle.call_args[1]["requires_hash"], self.expected)


if __name__ == "__main__":
    unittest.main()
