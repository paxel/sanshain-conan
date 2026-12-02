"""The upgrade command and the upgrade notice (sancon-1012)."""

import io
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from typing import Any
from unittest import mock

from sanshainconan.cli import run_upgrade
from sanshainconan.client import SanshainClient
from sanshainconan.upgrade import ALERT_CAT, UpgradeProposal, YamlMove, apply_yaml_moves, yaml_moves

PINS = (
    "# the pins\nserviceName: shop\nrequires:\n  - serviceName: orders   # the order API\n"
    '    version: "1.0.0"\n    outputDirectory: gen\n    endpoints:\n      - method: GET\n'
    '        path: /v1/orders\n      - { method: GET, path: "/v1/orders/{id}" }\n'
    "  - serviceName: billing\n    version: 2.0.0\n    outputDirectory: gen\n"
    "    endpoints: [{ method: POST, path: /invoices }]\n"
)


def replacement(method: str, path: str, to_method: str, to_path: str) -> dict[str, Any]:
    return {"method": method, "path": path, "replaced_by": {"method": to_method, "path": to_path}}


def response(status: int, body: Any = None, headers: dict[str, str] | None = None) -> mock.Mock:
    r = mock.Mock()
    r.status_code = status
    r.json.return_value = body
    r.text = ""
    r.headers = headers or {}
    return r


class TestYamlMoves(unittest.TestCase):
    def test_only_the_values_change_and_comments_and_quotes_stay(self) -> None:
        moved = apply_yaml_moves(
            PINS, [YamlMove(0, "1.4.0", [replacement("GET", "/v1/orders/{id}", "POST", "/v2/orders/lookup")])]
        )
        self.assertEqual(
            moved,
            PINS.replace('version: "1.0.0"', 'version: "1.4.0"').replace(
                '{ method: GET, path: "/v1/orders/{id}" }', '{ method: POST, path: "/v2/orders/lookup" }'
            ),
        )
        block = apply_yaml_moves(
            PINS, [YamlMove(0, "1.4.0", [replacement("GET", "/v1/orders", "POST", "/v2/orders")])]
        )
        self.assertIn("      - method: POST\n        path: /v2/orders\n", block)
        self.assertIn("    version: 2.1.0\n", apply_yaml_moves(PINS, [YamlMove(1, "2.1.0")]))

    def test_crlf_stays_and_what_the_file_lacks_is_refused(self) -> None:
        crlf = "requires:\r\n  - serviceName: a\r\n    version: 1.0.0\r\n"
        self.assertEqual(
            apply_yaml_moves(crlf, [YamlMove(0, "1.1.0")]),
            "requires:\r\n  - serviceName: a\r\n    version: 1.1.0\r\n",
        )
        with self.assertRaisesRegex(ValueError, "require 3"):
            apply_yaml_moves(crlf, [YamlMove(2, "1.1.0")])
        with self.assertRaisesRegex(ValueError, "path /nope"):
            apply_yaml_moves(crlf, [YamlMove(0, "1.1.0", [replacement("GET", "/nope", "GET", "/new")])])

    def test_pins_that_stay_are_skipped_and_the_notice_names_the_command(self) -> None:
        moves = yaml_moves([{"upgrade": None}, {"upgrade": "1.2.0", "replaced": []}])
        self.assertEqual(moves, [YamlMove(1, "1.2.0", [])])
        self.assertEqual(
            UpgradeProposal("b", "1.0.0", "1.2.0").notice(),
            "Sanshain: b 1.0.0 -> 1.2.0 breaks none of your endpoints. "
            "Run 'sanshain-conan upgrade' to move sanshain.yaml.",
        )


class TestUpgradeCommand(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "sanshain.yaml")
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(PINS)
        self.requires: list[dict[str, Any]] = [
            {
                "serviceName": "orders",
                "version": "1.0.0",
                "endpoints": [{"method": "GET", "path": "/v1/orders"}],
            },
            {"serviceName": "billing", "apiType": "grpc", "version": "2.0.0", "endpoints": []},
        ]

    def tearDown(self) -> None:
        self.dir.cleanup()

    @mock.patch("requests.post")
    def test_moves_sanshain_yaml_and_sends_every_require(self, mock_post: mock.MagicMock) -> None:
        mock_post.return_value = response(
            200,
            {
                "plan": [
                    {"producername": "orders", "version": "1.0.0", "upgrade": "1.3.0", "replaced": []},
                    {},
                ]
            },
        )
        out = io.StringIO()
        with redirect_stdout(out):
            run_upgrade(SanshainClient("http://x"), self.requires, self.path)
        with open(self.path, encoding="utf-8") as f:
            self.assertEqual(f.read(), PINS.replace('version: "1.0.0"', 'version: "1.3.0"'))
        sent = mock_post.call_args[1]["json"]["requires"]
        self.assertEqual(sent[0]["endpoints"], [{"method": "GET", "path": "/v1/orders"}])
        self.assertEqual(sent[1]["api_type"], "proto")
        self.assertIn(ALERT_CAT, out.getvalue())
        self.assertIn("orders 1.0.0 -> 1.3.0", out.getvalue())

    @mock.patch("requests.post")
    def test_an_older_service_leaves_the_file(self, mock_post: mock.MagicMock) -> None:
        mock_post.return_value = response(404)
        err = io.StringIO()
        with redirect_stderr(err):
            run_upgrade(SanshainClient("http://x"), self.requires, self.path)
        with open(self.path, encoding="utf-8") as f:
            self.assertEqual(f.read(), PINS)
        self.assertIn("has no upgrade plan (needs 2.20.0)", err.getvalue())


class TestRequireNotesUpgrades(unittest.TestCase):
    @mock.patch("requests.get")
    def test_a_require_keeps_the_proposal_and_no_warning(self, mock_get: mock.MagicMock) -> None:
        answer = response(200, headers={"X-Sanshain-Upgrade": "1.5.0"})
        answer.content = b"openapi: 3.0.3\n"
        answer.text = "openapi: 3.0.3\n"
        mock_get.return_value = answer
        warnings: list[str] = []
        client = SanshainClient("http://x", on_warning=warnings.append, strict=True)
        client.require("shop", "orders", "1.0.0", "/orders", "GET")
        self.assertEqual(client.take_upgrades(), [UpgradeProposal("orders", "1.0.0", "1.5.0")])
        self.assertEqual(client.take_upgrades(), [])
        self.assertEqual(warnings, [])
