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
        with self.assertRaisesRegex(ValueError, "GET /nope is not in require"):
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


class TestYamlMoveEdges(unittest.TestCase):
    def test_a_file_without_requires_has_nothing_to_move(self) -> None:
        with self.assertRaisesRegex(ValueError, "require 1"):
            apply_yaml_moves("serviceName: shop\n", [YamlMove(0, "1.1.0")])

    def test_keys_after_requires_and_lookalike_keys_are_left_alone(self) -> None:
        text = (
            "requires:\n  - serviceName: a\n    apiversion: x\n    version 1\n    myversion: 9\n"
            "    version: 1.0.0\n    endpoints:\n      - { method: GET, path: /orders/old }\n"
            "      - { method: GET, path: /orders }\nstrict: true\n"
        )
        moved = apply_yaml_moves(text, [YamlMove(0, "1.1.0", [replacement("GET", "/orders", "PUT", "/v2")])])
        self.assertIn("    version: 1.1.0\n", moved)
        self.assertIn("myversion: 9", moved)
        self.assertIn("{ method: GET, path: /orders/old }", moved)
        self.assertIn("{ method: PUT, path: /v2 }", moved)
        self.assertTrue(moved.endswith("strict: true\n"))

    def test_a_replaced_method_far_from_its_path_is_refused(self) -> None:
        text = "requires:\n  - serviceName: a\n    version: 1.0.0\n    endpoints:\n      - path: /x\n"
        with self.assertRaisesRegex(ValueError, "GET /x is not in require"):
            apply_yaml_moves(text, [YamlMove(0, "1.1.0", [replacement("GET", "/x", "POST", "/y")])])


class TestUpgradePlanFailures(unittest.TestCase):
    @mock.patch("requests.post")
    def test_a_failed_or_unreadable_plan_is_an_error(self, mock_post: mock.MagicMock) -> None:
        from sanshainconan.client import SanshainError

        client = SanshainClient("http://x")
        mock_post.return_value = response(500)
        with self.assertRaisesRegex(SanshainError, "status 500"):
            client.upgrade_plan([])
        broken = response(200)
        broken.json.side_effect = ValueError("no json")
        mock_post.return_value = broken
        with self.assertRaisesRegex(SanshainError, "Could not read"):
            client.upgrade_plan([])
        mock_post.return_value = response(200, {"plan": "nope"})
        with self.assertRaisesRegex(SanshainError, "Could not read"):
            client.upgrade_plan([])


class TestUpgradeOutput(unittest.TestCase):
    def test_no_requires_and_nothing_to_move_change_nothing(self) -> None:
        client = mock.Mock(**{"upgrade_plan.return_value": [{"upgrade": None}]})
        out = io.StringIO()
        with redirect_stdout(out):
            run_upgrade(client, [], "unused.yaml")
            run_upgrade(client, [{"serviceName": "a", "version": "1.0.0"}], "unused.yaml")
        self.assertIn("has no requires to move", out.getvalue())
        self.assertIn("every require is on its newest compatible version", out.getvalue())

    def test_replaced_endpoints_are_listed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "sanshain.yaml")
            with open(path, "w", encoding="utf-8") as f:
                f.write(PINS)
            plan = [
                {
                    "producername": "orders",
                    "version": "1.0.0",
                    "upgrade": "1.4.0",
                    "replaced": [replacement("GET", "/v1/orders", "GET", "/v2/orders")],
                }
            ]
            out = io.StringIO()
            with redirect_stdout(out):
                run_upgrade(
                    mock.Mock(**{"upgrade_plan.return_value": plan}),
                    [{"serviceName": "orders", "version": "1.0.0"}],
                    path,
                )
            self.assertIn("  GET /v1/orders -> GET /v2/orders", out.getvalue())


class TestCommandLine(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.TemporaryDirectory()
        self.config = os.path.join(self.dir.name, "sanshain.yaml")
        with open(self.config, "w", encoding="utf-8") as f:
            f.write(
                "sanshainUrl: http://x\nserviceName: shop\nrequires:\n  - serviceName: orders\n"
                "    version: 1.0.0\n    outputDirectory: gen\n"
                "    endpoints: [{ method: GET, path: /orders }]\n"
            )

    def tearDown(self) -> None:
        self.dir.cleanup()

    def run_main(self, command: str, client: mock.Mock) -> str:
        from sanshainconan.cli import main

        out = io.StringIO()
        with mock.patch.dict(os.environ, {}, clear=True):
            with mock.patch("sanshainconan.cli.SanshainClient", return_value=client):
                with mock.patch("sys.argv", ["sanshain-conan", "--config", self.config, command]):
                    with redirect_stdout(out):
                        main()
        return out.getvalue()

    def test_require_prints_the_notice_under_the_cat(self) -> None:
        client = mock.Mock(
            **{
                "require.return_value": {"not_modified": True},
                "take_upgrades.return_value": [UpgradeProposal("orders", "1.0.0", "1.5.0")],
            }
        )
        out = self.run_main("require", client)
        self.assertIn(ALERT_CAT, out)
        self.assertIn("orders 1.0.0 -> 1.5.0 breaks none of your endpoints", out)

    def test_upgrade_runs_the_plan(self) -> None:
        client = mock.Mock(**{"upgrade_plan.return_value": [{"upgrade": None}]})
        out = self.run_main("upgrade", client)
        self.assertIn("every require is on its newest compatible version", out)
        self.assertEqual(client.upgrade_plan.call_args[0][0][0]["producername"], "orders")

    def test_upgrade_leaves_the_file_alone_when_the_moves_cannot_be_applied(self) -> None:
        with open(self.config, encoding="utf-8") as f:
            before = f.read()
        client = mock.Mock(**{"upgrade_plan.return_value": [{"upgrade": None}]})
        requires = [{"serviceName": "orders", "version": "1.0.0", "endpoints": []}]
        with mock.patch("sanshainconan.cli.yaml_moves", return_value=[YamlMove(5, "1.1.0", [])]):
            with self.assertRaisesRegex(ValueError, "require 6 is not in sanshain.yaml"):
                run_upgrade(client, requires, self.config)
        with open(self.config, encoding="utf-8") as f:
            self.assertEqual(f.read(), before)


class TestEndpointMatching(unittest.TestCase):
    def test_the_endpoint_is_picked_by_method_and_path_and_comments_are_skipped(self) -> None:
        text = (
            "requires:\n  - serviceName: a\n    # version: 0.0.1\n    version: 1.0.0\n    endpoints:\n"
            "      - method: GET\n        path: /orders\n      - method: POST\n        # path: /orders\n"
            "        path: /orders\n      - { method: GET, path: /x }\n      - { path: /x, method: PUT }\n"
        )
        moved = apply_yaml_moves(
            text,
            [
                YamlMove(
                    0,
                    "1.1.0",
                    [
                        replacement("POST", "/orders", "PUT", "/v2/orders"),
                        replacement("PUT", "/x", "PATCH", "/y"),
                    ],
                )
            ],
        )
        self.assertEqual(
            moved,
            text.replace("    version: 1.0.0", "    version: 1.1.0")
            .replace(
                "      - method: POST\n        # path: /orders\n        path: /orders\n",
                "      - method: PUT\n        # path: /orders\n        path: /v2/orders\n",
            )
            .replace("{ path: /x, method: PUT }", "{ path: /y, method: PATCH }"),
        )
        with self.assertRaisesRegex(ValueError, "DELETE /orders is not in require"):
            apply_yaml_moves(text, [YamlMove(0, "1.1.0", [replacement("DELETE", "/orders", "GET", "/z")])])
        for opened in ("    endpoints: [{ path: /x }]\n", "    endpoints: [{ path: /x\n"):
            flow = "requires:\n  - serviceName: a\n    version: 1.0.0\n" + opened
            with self.assertRaises(ValueError):
                apply_yaml_moves(flow, [YamlMove(0, "1.1.0", [replacement("GET", "/x", "GET", "/y")])])


class TestHelper(unittest.TestCase):
    def test_the_helper_sends_the_tag_and_prints_the_notice(self) -> None:
        from sanshainconan.integration import Sanshain

        with tempfile.TemporaryDirectory() as directory:
            with open(os.path.join(directory, "sanshain.yaml"), "w", encoding="utf-8") as f:
                f.write(
                    "sanshainUrl: http://x\nserviceName: shop\ncatalogInfo: catalog-info.yaml\nrequires:\n"
                    "  - serviceName: orders\n    version: 1.0.0\n    outputDirectory: gen\n"
                    "    endpoints: [{ method: GET, path: /orders }]\n"
                )
            with open(os.path.join(directory, "catalog-info.yaml"), "w", encoding="utf-8") as f:
                f.write("kind: Component\nmetadata:\n  name: shop\n")
            conanfile = mock.Mock()
            conanfile.recipe_folder = directory
            conanfile.source_folder = directory
            conanfile.export_sources_folder = directory
            with mock.patch.dict(os.environ, {"SANSHAIN_TAG": "release-1"}, clear=True):
                helper = Sanshain(conanfile)
                helper.client = mock.Mock(
                    **{
                        "require.return_value": {"not_modified": False, "body": b"x"},
                        "push_catalog.return_value": {"recorded": True},
                        "take_upgrades.return_value": [UpgradeProposal("orders", "1.0.0", "1.5.0")],
                    }
                )
                helper.require()
                helper.catalog()
            self.assertEqual(helper.client.push_catalog.call_args[1]["tag"], "release-1")
            printed = [str(c.args[0]) for c in conanfile.output.info.call_args_list]
            self.assertIn("( o.o )  !  upgrade available", printed)
            self.assertTrue(any("orders 1.0.0 -> 1.5.0" in line for line in printed), printed)


class TestRewriterLeftovers(unittest.TestCase):
    def test_an_item_without_a_version_and_empty_values_are_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, "version is not in require"):
            apply_yaml_moves("requires:\n  - serviceName: a\n    version:\n", [YamlMove(0, "1.1.0")])

    def test_a_commented_method_in_an_entry_is_not_the_method(self) -> None:
        text = (
            "requires:\n  - serviceName: a\n    version: 1.0.0\n    endpoints:\n"
            "      - path: /x\n        # method: POST\n        method: GET\n"
        )
        moved = apply_yaml_moves(text, [YamlMove(0, "1.1.0", [replacement("GET", "/x", "PUT", "/y")])])
        self.assertIn("      - path: /y\n        # method: POST\n        method: PUT\n", moved)
