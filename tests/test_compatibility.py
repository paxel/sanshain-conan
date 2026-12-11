"""The compatibility report of Sanshain Service 2.22.0 (sancon-1015): printed after a refused
provide, by the command and the helper, and on request by `compatibility`. Tested against the
service's contract with a local HTTP server standing in for it."""

import contextlib
import io
import json
import os
import shutil
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import Any
from unittest import mock

import yaml

from sanshainconan.cli import main
from sanshainconan.client import SanshainClient, SanshainError, VersionConflictError
from sanshainconan.compatibility import header_lines, no_report_warning, report_lines, wants_report
from sanshainconan.integration import Sanshain

SPEC = "openapi: 3.0.0\ninfo:\n  title: svc\n  version: 1.0.0\npaths: {}\n"

REFUSED_REPORT: dict[str, Any] = {
    "producername": "svc",
    "api_type": "openapi",
    "version": "1.0.0",
    "stability": "snapshot",
    "accepted": False,
    "rule": "breaking_without_major",
    "message": "a breaking change needs a new major version",
    "proposed_version": "2.0.0",
    "baseline": {"version": "1.0.0", "stability": "ga"},
    "impact": "major",
    "explanation": "The spec removes an operation consumers use.",
    "breaks": [
        {
            "kind": "operation_removed",
            "location": "DELETE /users/{id}",
            "message": "the operation is gone",
            "operation": {"method": "DELETE", "path": "/users/{id}"},
        }
    ],
    "proposals": [
        {
            "method": "DELETE",
            "path": "/users/{id}",
            "new_path": "/v2/users/{id}",
            "text": "Keep v1 and add the change as /v2/users/{id}.",
            "yaml": "/v2/users/{id}:\n  delete: {}\n",
        }
    ],
}
ACCEPTED_REPORT: dict[str, Any] = {
    "producername": "svc",
    "api_type": "openapi",
    "version": "1.1.0",
    "stability": "snapshot",
    "accepted": True,
    "baseline": None,
    "explanation": "Nothing breaks.",
    "breaks": [],
}
REFUSED_LINES = [
    "Compatibility of svc 1.0.0 (openapi, snapshot) from openapi.yaml: refused (breaking_without_major)",
    "Compared with 1.0.0 (ga), impact major",
    "The spec removes an operation consumers use.",
    "operation_removed DELETE /users/{id}: the operation is gone",
    "Keep v1 and add the change as /v2/users/{id}.",
    "/v2/users/{id}:",
    "  delete: {}",
]


def conflict(rule: str | None) -> dict[str, Any]:
    body: dict[str, Any] = {"error": "version 1.0.0 is taken", "proposed_version": "2.0.0"}
    if rule:
        body["rule"] = rule
    return body


class FakeService:
    """A stand-in for the service: fixed answers per path, every request recorded."""

    def __init__(self) -> None:
        self.answers: dict[str, tuple[int, Any]] = {"/version": (200, {"version": "2.22.0"})}
        self.requests: list[tuple[str, Any]] = []
        service = self

        class Handler(BaseHTTPRequestHandler):
            def _answer(self, body: Any) -> None:
                service.requests.append((self.path, body))
                status, answer = service.answers.get(self.path, (404, {"error": "not found"}))
                data = json.dumps(answer).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:  # noqa: N802 - the name http.server calls
                self._answer(None)

            def do_POST(self) -> None:  # noqa: N802 - the name http.server calls
                length = int(self.headers.get("Content-Length") or 0)
                self._answer(json.loads(self.rfile.read(length) or b"null"))

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - the base's name
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def paths(self) -> list[str]:
        return [path for path, _ in self.requests if path != "/version"]

    def report_requests(self) -> list[Any]:
        return [body for path, body in self.requests if path == "/compatibility-report"]


class ServiceTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.service = FakeService()
        self.addCleanup(self.service.close)
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder)
        self.cwd = os.getcwd()
        os.chdir(self.folder)
        self.addCleanup(os.chdir, self.cwd)
        with open(os.path.join(self.folder, "openapi.yaml"), "w") as f:
            f.write(SPEC)
        self.write_config()

    def write_config(self, **extra: Any) -> None:
        config = {"sanshainUrl": self.service.url, "serviceName": "svc", "provide": {"file": "openapi.yaml"}}
        config.update(extra)
        with open(os.path.join(self.folder, "sanshain.yaml"), "w") as f:
            yaml.dump(config, f)

    def run_cli(self, *argv: str) -> tuple[int, str]:
        """The exit code and stdout and stderr together; each stream alone in
        self.stdout and self.stderr."""
        out, err = io.StringIO(), io.StringIO()
        code = 0
        config = os.path.join(self.folder, "sanshain.yaml")
        with mock.patch.dict(os.environ, {}, clear=True):
            with mock.patch("sys.argv", ["sanshain-conan", "--config", config, *argv]):
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    try:
                        main()
                    except SystemExit as e:
                        code = e.code if isinstance(e.code, int) else 1
        self.stdout, self.stderr = out.getvalue(), err.getvalue()
        return code, self.stdout + self.stderr


class TestClient(ServiceTestCase):
    def test_the_report_request_carries_the_contract_fields(self) -> None:
        self.service.answers["/compatibility-report"] = (200, ACCEPTED_REPORT)
        client = SanshainClient(self.service.url)
        report = client.compatibility_report("svc", "a\r\nb", "grpc", "ga")
        self.assertEqual(report, ACCEPTED_REPORT)
        self.assertEqual(
            self.service.report_requests(),
            [{"producername": "svc", "api_type": "proto", "content": "a\nb", "stability": "ga"}],
        )

    def test_no_api_type_is_openapi(self) -> None:
        self.service.answers["/compatibility-report"] = (200, ACCEPTED_REPORT)
        SanshainClient(self.service.url).compatibility_report("svc", SPEC, None, "snapshot")
        self.assertEqual(self.service.report_requests()[0]["api_type"], "openapi")

    def test_a_service_before_2_22_has_no_report(self) -> None:
        self.assertIsNone(
            SanshainClient(self.service.url).compatibility_report("svc", SPEC, None, "snapshot")
        )

    def test_an_unreadable_spec_is_an_error(self) -> None:
        self.service.answers["/compatibility-report"] = (400, {"error": "not yaml"})
        with self.assertRaisesRegex(SanshainError, r"Unreadable spec \(400\)"):
            SanshainClient(self.service.url).compatibility_report("svc", "{", None, "snapshot")

    def test_a_failed_report_is_an_error(self) -> None:
        self.service.answers["/compatibility-report"] = (503, {"error": "down"})
        with self.assertRaisesRegex(SanshainError, "status 503"):
            SanshainClient(self.service.url).compatibility_report("svc", SPEC, None, "snapshot")

    def test_an_answer_that_is_no_object_is_an_error(self) -> None:
        self.service.answers["/compatibility-report"] = (200, ["no", "object"])
        with self.assertRaisesRegex(SanshainError, "Could not read the compatibility report"):
            SanshainClient(self.service.url).compatibility_report("svc", SPEC, None, "snapshot")

    def test_the_conflict_carries_the_rule(self) -> None:
        self.service.answers["/provide"] = (409, conflict("immutable_ga"))
        with self.assertRaises(VersionConflictError) as caught:
            SanshainClient(self.service.url).provide("svc", SPEC, "ga")
        self.assertEqual(caught.exception.rule, "immutable_ga")
        self.assertEqual(caught.exception.proposed_version, "2.0.0")

    def test_a_conflict_of_an_older_service_has_no_rule(self) -> None:
        self.service.answers["/provide"] = (409, conflict(None))
        with self.assertRaises(VersionConflictError) as caught:
            SanshainClient(self.service.url).provide("svc", SPEC, "ga")
        self.assertIsNone(caught.exception.rule)


class TestReport(unittest.TestCase):
    def test_the_rules_the_report_explains(self) -> None:
        for rule in ("breaking_without_major", "immutable_ga"):
            self.assertTrue(wants_report(VersionConflictError("taken", "2.0.0", rule)), rule)
        for other in ("snapshot_on_ga", "snapshot_owned", None):
            self.assertFalse(wants_report(VersionConflictError("taken", "2.0.0", other)), other)

    def test_header_explanation_breaks_then_proposals(self) -> None:
        self.assertEqual(report_lines(REFUSED_REPORT, "openapi.yaml"), REFUSED_LINES)

    def test_omitted_fields_print_only_the_verdict(self) -> None:
        self.assertEqual(
            report_lines({**ACCEPTED_REPORT, "explanation": ""}, "api/openapi.yaml"),
            ["Compatibility of svc 1.1.0 (openapi, snapshot) from api/openapi.yaml: accepted"],
        )

    def test_a_refusal_without_rule_and_a_baseline_without_impact(self) -> None:
        report = {**ACCEPTED_REPORT, "accepted": False, "baseline": {"version": "1.0.0", "stability": "ga"}}
        self.assertEqual(
            header_lines(report, "openapi.yaml"),
            [
                "Compatibility of svc 1.1.0 (openapi, snapshot) from openapi.yaml: refused",
                "Compared with 1.0.0 (ga)",
            ],
        )

    def test_the_warning_names_the_service(self) -> None:
        self.assertEqual(
            no_report_warning("https://sanshain.example"),
            "Sanshain https://sanshain.example has no compatibility report (needs 2.22.0)",
        )


class TestRefusedProvide(ServiceTestCase):
    def test_a_breaking_change_prints_the_report_and_still_fails(self) -> None:
        self.service.answers["/provide"] = (409, conflict("breaking_without_major"))
        self.service.answers["/compatibility-report"] = (200, REFUSED_REPORT)
        code, out = self.run_cli("provide")
        self.assertEqual(code, 1)
        self.assertIn("✗ Version conflict: version 1.0.0 is taken", self.stdout)
        self.assertEqual(self.stderr, "\n".join(REFUSED_LINES) + "\n")
        self.assertEqual(
            self.service.report_requests(),
            [{"producername": "svc", "api_type": "openapi", "content": SPEC, "stability": "snapshot"}],
        )

    def test_an_immutable_ga_is_explained_too(self) -> None:
        self.service.answers["/provide"] = (409, conflict("immutable_ga"))
        self.service.answers["/compatibility-report"] = (200, REFUSED_REPORT)
        code, out = self.run_cli("--ga", "provide")
        self.assertEqual(code, 1)
        self.assertIn(REFUSED_LINES[3], out)
        self.assertEqual(self.service.report_requests()[0]["stability"], "ga")

    def test_a_stability_refusal_asks_for_no_report(self) -> None:
        for rule in ("snapshot_on_ga", "snapshot_owned"):
            self.service.requests.clear()
            self.service.answers["/provide"] = (409, conflict(rule))
            code, _ = self.run_cli("provide")
            self.assertEqual(code, 1)
            self.assertEqual(self.service.paths(), ["/provide"], rule)

    def test_a_conflict_without_a_rule_asks_for_no_report(self) -> None:
        self.service.answers["/provide"] = (409, conflict(None))
        code, out = self.run_cli("provide")
        self.assertEqual(code, 1)
        self.assertEqual(self.service.paths(), ["/provide"])
        self.assertNotIn("compatibility report", out)
        self.assertIn("Publish as 2.0.0", out)

    def test_a_service_without_the_report_warns_once(self) -> None:
        self.service.answers["/provide"] = (409, conflict("breaking_without_major"))
        code, out = self.run_cli("provide")
        self.assertEqual(code, 1)
        self.assertIn(f"⚠ Sanshain {self.service.url} has no compatibility report (needs 2.22.0)", out)
        self.assertIn("Publish as 2.0.0", out)

    def test_a_failed_report_is_one_warning(self) -> None:
        self.service.answers["/provide"] = (409, conflict("breaking_without_major"))
        self.service.answers["/compatibility-report"] = (500, {"error": "boom"})
        code, out = self.run_cli("provide")
        self.assertEqual(code, 1)
        self.assertIn("⚠ No compatibility report: Compatibility report failed with status 500", self.stderr)
        self.assertIn("✗ Version conflict", out)

    def test_best_effort_goes_on_after_the_report(self) -> None:
        self.service.answers["/provide"] = (409, conflict("breaking_without_major"))
        self.service.answers["/compatibility-report"] = (200, REFUSED_REPORT)
        code, out = self.run_cli("--best-effort", "provide")
        self.assertEqual(code, 0)
        self.assertIn(REFUSED_LINES[0], out)
        self.assertIn("Continuing (best effort)", out)


class TestCompatibilityCommand(ServiceTestCase):
    def test_an_accepted_spec_exits_0_without_a_provide(self) -> None:
        self.service.answers["/compatibility-report"] = (200, ACCEPTED_REPORT)
        code, out = self.run_cli("compatibility")
        self.assertEqual(code, 0)
        self.assertIn("Nothing breaks.", self.stdout)
        self.assertEqual(
            self.stdout,
            "Compatibility of svc 1.1.0 (openapi, snapshot) from openapi.yaml: accepted\nNothing breaks.\n",
        )
        self.assertEqual(self.service.paths(), ["/compatibility-report"])

    def test_a_refused_spec_prints_the_report_and_exits_1(self) -> None:
        self.service.answers["/compatibility-report"] = (200, REFUSED_REPORT)
        code, out = self.run_cli("compatibility")
        self.assertEqual(code, 1)
        self.assertEqual(self.stdout, "\n".join(REFUSED_LINES) + "\n")

    def test_best_effort_does_not_fail_on_a_refusal(self) -> None:
        self.service.answers["/compatibility-report"] = (200, REFUSED_REPORT)
        code, out = self.run_cli("--best-effort", "compatibility")
        self.assertEqual(code, 0)
        self.assertIn("Continuing (best effort)", out)

    def test_every_spec_gets_its_report(self) -> None:
        with open(os.path.join(self.folder, "asyncapi.yaml"), "w") as f:
            f.write("asyncapi: 3.0.0\n")
        self.write_config(
            provide=None,
            provides=[
                {"file": "openapi.yaml"},
                {"file": "asyncapi.yaml", "apiType": "asyncapi"},
                {"retired": True, "apiType": "proto"},
            ],
        )
        self.service.answers["/compatibility-report"] = (200, ACCEPTED_REPORT)
        code, _ = self.run_cli("--ga", "compatibility")
        self.assertEqual(code, 0)
        self.assertEqual(
            [(r["api_type"], r["stability"]) for r in self.service.report_requests()],
            [("openapi", "ga"), ("asyncapi", "ga")],
        )

    def test_an_older_service_warns_and_exits_0(self) -> None:
        code, out = self.run_cli("compatibility")
        self.assertEqual(code, 0)
        self.assertIn(f"⚠ Sanshain {self.service.url} has no compatibility report (needs 2.22.0)", out)

    def test_an_unreadable_spec_fails(self) -> None:
        self.service.answers["/compatibility-report"] = (400, {"error": "not yaml"})
        code, out = self.run_cli("compatibility")
        self.assertEqual(code, 1)
        self.assertIn("✗ Unreadable spec (400)", out)

    def test_a_missing_file_fails(self) -> None:
        self.write_config(provide={"file": "gone.yaml"})
        code, out = self.run_cli("compatibility")
        self.assertEqual(code, 1)
        self.assertIn("File not found", out)
        self.assertEqual(self.service.paths(), [])

    def test_no_service_name_skips(self) -> None:
        self.write_config(serviceName=None)
        code, out = self.run_cli("compatibility")
        self.assertEqual(code, 0)
        self.assertIn("Skipping compatibility", out)


class TestHelper(ServiceTestCase):
    def helper(self) -> Sanshain:
        conanfile = SimpleNamespace(
            export_sources_folder=self.folder,
            recipe_folder=self.folder,
            source_folder=self.folder,
            output=mock.Mock(spec=["info", "warning", "error", "success"]),
        )
        with mock.patch.dict(os.environ, {}, clear=True):
            return Sanshain(conanfile)

    def warning_lines(self, sanshain: Sanshain) -> list[str]:
        return [c.args[0] for c in sanshain.conanfile.output.warning.call_args_list]

    def test_the_report_goes_out_before_the_refusal(self) -> None:
        self.service.answers["/provide"] = (409, conflict("breaking_without_major"))
        self.service.answers["/compatibility-report"] = (200, REFUSED_REPORT)
        sanshain = self.helper()
        with self.assertRaises(VersionConflictError):
            sanshain.provide()
        self.assertEqual(self.warning_lines(sanshain), [f"Sanshain: {x}" for x in REFUSED_LINES])

    def test_a_conflict_without_a_rule_asks_for_no_report(self) -> None:
        self.service.answers["/provide"] = (409, conflict(None))
        sanshain = self.helper()
        with self.assertRaises(VersionConflictError):
            sanshain.provide()
        self.assertEqual(self.service.paths(), ["/provide"])
        sanshain.conanfile.output.warning.assert_not_called()

    def test_a_service_without_the_report_is_one_warning(self) -> None:
        self.service.answers["/provide"] = (409, conflict("immutable_ga"))
        sanshain = self.helper()
        with self.assertRaises(VersionConflictError):
            sanshain.provide()
        sanshain.conanfile.output.warning.assert_called_once_with(
            f"Sanshain: Sanshain {self.service.url} has no compatibility report (needs 2.22.0)"
        )


if __name__ == "__main__":
    unittest.main()
