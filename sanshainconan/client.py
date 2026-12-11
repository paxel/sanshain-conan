import json
import os
import string
import sys
from collections.abc import Callable, Mapping, Sequence
from typing import Any, NoReturn, TypeVar
from urllib.parse import quote

import requests
import yaml

from .config import env_flag
from .upgrade import UpgradeProposal

HTTP_TIMEOUT = 30
WARNING_HEADER = "Sanshain-Warning"

_T = TypeVar("_T")
# Annotations as they are sent: entries with scope, name and value.
_Annotations = Sequence[Mapping[str, Any]]


def sanitize(text: str | None) -> str:
    if not text:
        return ""
    if len(text) > 1000:
        text = text[:1000] + "... (truncated)"

    printable = set(string.printable)
    return "".join(c if c in printable else "?" for c in text)


def _parse_version(version_str: object) -> tuple[int, ...] | None:
    try:
        parts = [int(p) for p in str(version_str).strip().split(".")[:3]]
    except ValueError:
        return None
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def _is_pre_2(version_str: object) -> bool:
    parts = _parse_version(version_str)
    return parts is not None and parts < (2, 0, 0)


def normalize_line_endings(content: str | None) -> str | None:
    """Rewrite CRLF (and stray CR) to LF before upload.

    Sanshain compares provided content byte for byte, so a Windows checkout of
    an otherwise identical file would hash differently and provoke a spurious
    409 version conflict.
    """
    if content is None or "\r" not in content:
        return content
    return content.replace("\r\n", "\n").replace("\r", "\n")


BOTH_STREAMS = "trunk and tag are mutually exclusive - this build is recorded in neither"


ORIGIN_FIELDS = ("build_url", "change_url", "tickets", "note")
ORIGIN_DROPPED_WARNING = (
    "Sanshain Service before 2.9.0 does not take the build's origin; providing without it"
)
# The branches of the origin, which a service before 2.18.0 refuses on their own.
GIT_BRANCH_FIELDS = ("git_branch", "git_target_branch")
GIT_BRANCH_DROPPED_WARNING = (
    "Sanshain Service before 2.18.0 does not take the git branch; providing without it"
)
REQUIRES_HASH_DROPPED_WARNING = (
    "Sanshain Service before 2.18.0 does not take the require-set hash; requiring without it"
)
REQUIRES_HASH_REFUSED = "unknown field `requires_hash`"
ANNOTATIONS_DROPPED_WARNING = "Sanshain Service before 2.13.0 does not take annotations; sending without them"
# Matched exactly: the refusal of a 2.9-2.12 service lists every field it
# knows after "expected one of", so a bare field name is not enough.
ANNOTATIONS_REFUSED = "unknown field `annotations`"
CATALOG_TAG_DROPPED_WARNING = (
    "Sanshain Service before 2.20.0 does not take the catalog tag; pushed without it"
)
# A service before 2.20.0 names the catalog push's Sanshain tag as an unknown field.
CATALOG_TAG_REFUSED = "unknown field `tag`"
# The text of the service's 403 when the caller lacks the releaser role.
RELEASER_REFUSAL = "requires the 'releaser' role"


def _first(*values: object) -> str | None:
    """The first value that is not blank, stripped; None when there is none."""
    for value in values:
        if value is not None and str(value).strip():
            return str(value).strip()
    return None


def _runner_build_url(env: Mapping[str, str]) -> str | None:
    server, repo = _first(env.get("GITHUB_SERVER_URL")), _first(env.get("GITHUB_REPOSITORY"))
    run = _first(env.get("GITHUB_RUN_ID"))
    if server and repo and run:
        return f"{server}/{repo}/actions/runs/{run}"
    return _first(env.get("CI_JOB_URL"), env.get("BUILD_URL"))


def _runner_change_url(env: Mapping[str, str]) -> str | None:
    server, repo = _first(env.get("GITHUB_SERVER_URL")), _first(env.get("GITHUB_REPOSITORY"))
    ref = (env.get("GITHUB_REF") or "").strip()
    if server and repo and ref.startswith("refs/pull/"):
        parts = ref.split("/")
        if len(parts) >= 3 and parts[2]:
            return f"{server}/{repo}/pull/{parts[2]}"
    project, iid = _first(env.get("CI_MERGE_REQUEST_PROJECT_URL")), _first(env.get("CI_MERGE_REQUEST_IID"))
    if project and iid:
        return f"{project}/-/merge_requests/{iid}"
    return _first(env.get("CHANGE_URL"))


def _runner_branch(env: Mapping[str, str]) -> str | None:
    """The source branch the runner names: GitHub's GITHUB_HEAD_REF on a pull
    request, else GITHUB_REF_NAME; GitLab's CI_MERGE_REQUEST_SOURCE_BRANCH_NAME,
    else CI_COMMIT_REF_NAME; Jenkins' CHANGE_BRANCH, else BRANCH_NAME."""
    return _first(
        env.get("GITHUB_HEAD_REF"),
        env.get("GITHUB_REF_NAME"),
        env.get("CI_MERGE_REQUEST_SOURCE_BRANCH_NAME"),
        env.get("CI_COMMIT_REF_NAME"),
        env.get("CHANGE_BRANCH"),
        env.get("BRANCH_NAME"),
    )


def _first_line(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.readline().strip()


def git_head(directory: str | os.PathLike[str]) -> str | None:
    """The branch git has checked out for a directory, read from the `HEAD`
    file of its repository: the last resort for the source branch of a provide.

    The directory or its closest parent that holds `.git` is the work tree; a
    `.git` file (a linked work tree, a submodule) names the git directory in
    its `gitdir:` line, relative to the work tree. No git process runs. A
    detached HEAD, a directory outside a repository or a file that cannot be
    read give None, without a warning.
    """
    try:
        current = os.path.abspath(directory)
        while True:
            dot_git = os.path.join(current, ".git")
            if os.path.isdir(dot_git):
                git_dir = dot_git
                break
            if os.path.isfile(dot_git):
                line = _first_line(dot_git)
                if not line.startswith("gitdir:"):
                    return None
                git_dir = os.path.join(current, line[len("gitdir:") :].strip())
                break
            parent = os.path.dirname(current)
            if parent == current:
                return None
            current = parent
        head = _first_line(os.path.join(git_dir, "HEAD"))
    except (OSError, ValueError):
        # Unreadable, not UTF-8 (a ValueError), or a path the system refuses.
        return None
    prefix = "ref: refs/heads/"
    return _first(head[len(prefix) :]) if head.startswith(prefix) else None


def resolve_origin(
    build_url: str | None = None,
    change_url: str | None = None,
    tickets: str | None = None,
    note: str | None = None,
    env: Mapping[str, str] | None = None,
    branch: str | None = None,
    directory: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """What the pipeline knows about why a provide runs, as payload fields.

    An explicit value first, then SANSHAIN_BUILD_URL / SANSHAIN_CHANGE_URL /
    SANSHAIN_TICKETS / SANSHAIN_NOTE / SANSHAIN_BRANCH, and for the build and
    change URL and the branch the runner's own variables on GitHub Actions,
    GitLab CI and Jenkins. Tickets and the note are human intent and never
    come from the runner. Git is read only for the source branch, as the last
    resort, from the `HEAD` file of the repository `directory` belongs to
    (none is read without a `directory`); the target branch of a pull or
    merge request comes from the runner alone. Only known fields are present:
    the server refuses nulls.
    """
    env = os.environ if env is None else env
    origin: dict[str, Any] = {}
    build = _first(build_url, env.get("SANSHAIN_BUILD_URL"), _runner_build_url(env))
    change = _first(change_url, env.get("SANSHAIN_CHANGE_URL"), _runner_change_url(env))
    text = _first(note, env.get("SANSHAIN_NOTE"))
    source = _first(branch, env.get("SANSHAIN_BRANCH"), _runner_branch(env))
    if source is None and directory is not None:
        source = git_head(directory)
    target = _first(
        env.get("GITHUB_BASE_REF"), env.get("CI_MERGE_REQUEST_TARGET_BRANCH_NAME"), env.get("CHANGE_TARGET")
    )
    ids: list[str] = []
    for raw in (_first(tickets, env.get("SANSHAIN_TICKETS")) or "").split(","):
        ticket = raw.strip()
        if ticket and ticket not in ids:
            ids.append(ticket)
    if build:
        origin["build_url"] = build
    if change:
        origin["change_url"] = change
    if ids:
        origin["tickets"] = ids
    if text:
        origin["note"] = text
    if source:
        origin["git_branch"] = source
    if target:
        origin["git_target_branch"] = target
    return origin


def _declared_stream(trunk_flag: bool = False, tag: str | None = None) -> tuple[bool, str | None]:
    """Trunk and the tag as this build declares them, the flags before SANSHAIN_TRUNK / SANSHAIN_TAG."""
    trunk = bool(trunk_flag) or env_flag("SANSHAIN_TRUNK")
    resolved_tag = (tag or os.environ.get("SANSHAIN_TAG") or "").strip() or None
    return trunk, resolved_tag


def stream_declared(trunk_flag: bool = False, tag: str | None = None) -> bool:
    """Whether the build declares a stream: trunk, a tag, or both — which
    sends neither (with a warning) but still declared one. This is what makes
    a provide GA under `autoGa: true`."""
    trunk, resolved_tag = _declared_stream(trunk_flag, tag)
    return trunk or resolved_tag is not None


def resolve_stability(ga_flag: bool = False, auto_ga: bool = False, declared: bool = False) -> str:
    """The stability of a provide; the first of these that is set decides:

    1. the --ga flag (it can only say ga);
    2. SANSHAIN_GA when not blank, read like every switch, so an explicit
       `false` keeps a snapshot;
    3. `autoGa: true` in sanshain.yaml on a build that declares a stream
       (`declared`, see stream_declared);
    4. snapshot.

    There is no git or branch detection: CI declares trunk and tag on its
    protected pipelines, so only those builds become GA through autoGa.
    """
    if ga_flag:
        return "ga"
    if (os.environ.get("SANSHAIN_GA") or "").strip():
        return "ga" if env_flag("SANSHAIN_GA") else "snapshot"
    return "ga" if auto_ga and declared else "snapshot"


def resolve_stream(
    trunk_flag: bool = False,
    tag: str | None = None,
    strict: bool = False,
    warn: Callable[[str], object] | None = None,
) -> tuple[bool, str | None]:
    """Resolve which dependency graph this build's calls belong to.

    The stream is a property of the invocation, never of sanshain.yaml: the
    same checkout is built by trunk CI and on a developer's laptop, and the
    trunk pin store is last-writer-wins — inferring it would let a local build
    overwrite what CI recorded. Reads SANSHAIN_TRUNK / SANSHAIN_TAG when the
    flags are unset.

    Returns a (trunk, tag) pair. Declaring both is a warning, never a failed
    build: the graph is informational, so the build sends neither and is
    recorded in no stream. Under strict it raises StrictError before any
    request.
    """
    trunk, resolved_tag = _declared_stream(trunk_flag, tag)
    if trunk and resolved_tag:
        if strict:
            raise StrictError(f"strict: {BOTH_STREAMS}")
        if warn:
            warn(BOTH_STREAMS)
        return False, None
    return trunk, resolved_tag


def warning_lines(response: object) -> list[str]:
    """Every Sanshain-Warning header line of a response, one entry per line.

    requests joins repeated headers with commas in `response.headers`, and a
    warning may itself contain a comma, so the separate lines are read from
    the underlying urllib3 headers; the merged value is only the fallback.
    """
    raw_headers = getattr(getattr(response, "raw", None), "headers", None)
    getlist = getattr(raw_headers, "getlist", None)
    lines = None
    if callable(getlist):
        try:
            lines = getlist(WARNING_HEADER)
        except (TypeError, AttributeError):
            lines = None
    if not isinstance(lines, list):
        headers = getattr(response, "headers", None)
        merged = headers.get(WARNING_HEADER) if headers is not None else None
        lines = [merged] if isinstance(merged, str) else []
    return [line.strip() for line in lines if isinstance(line, str) and line.strip()]


class StrictError(Exception):
    """Strict mode turned a warning into a failure; best-effort does not soften it.

    `error` is the failure of the same call, if it failed too: callers print
    it before the strict failure.
    """

    def __init__(self, message: str, error: Exception | None = None) -> None:
        self.error = error
        super().__init__(message)


class SanshainError(Exception):
    """A Sanshain request failed or was rejected by the server."""


class VersionConflictError(SanshainError):
    """The server rejected a provide by the version rules (409).

    Carries the server's message, the `proposed_version` — the next free
    version to publish as instead — and the `rule` that refused it, None
    from a service before 2.22.0, which names none.
    """

    def __init__(self, server_message: str, proposed_version: str, rule: str | None = None) -> None:
        self.server_message = server_message
        self.proposed_version = proposed_version
        self.rule = rule
        super().__init__(f"{server_message} (proposed_version: {proposed_version})")


class SanshainClient:
    def __init__(
        self,
        url: str,
        token: str | None = None,
        insecure: bool = False,
        on_warning: Callable[[str], object] | None = None,
        strict: bool = False,
    ) -> None:
        """`on_warning` receives every Sanshain-Warning header line as
        received; with `strict` a call that carried one raises StrictError
        after it."""
        self.url = url.rstrip("/")
        self.on_warning = on_warning
        self.strict = strict
        self.token = token or os.environ.get("SANSHAIN_TOKEN")
        self.headers: dict[str, str] = {}
        if self.token:
            self.headers["Authorization"] = f"Bearer {self.token}"
        self.verify = not insecure
        # Set once the service refused annotations: later calls send none.
        self.annotations_refused = False
        # Set once the service refused the require-set hash: later requires send none.
        self.requires_hash_refused = False
        # X-Sanshain-Upgrade proposals of requires since the last take_upgrades (sancon-1012).
        self.upgrades: list[UpgradeProposal] = []

    def _note_upgrade(self, response: requests.Response, producer: str, version: str) -> None:
        """Keep a require answer's X-Sanshain-Upgrade. Information, never a warning."""
        upgrade = (response.headers.get("X-Sanshain-Upgrade") or "").strip()
        if upgrade:
            self.upgrades.append(UpgradeProposal(producer, version, upgrade))

    def take_upgrades(self) -> list[UpgradeProposal]:
        """The upgrade proposals received since the last call."""
        taken, self.upgrades = self.upgrades, []
        return taken

    def upgrade_plan(self, requires: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]] | None:
        """Sanshain Service 2.20.0's upgrade plan: per require the newest version none of its
        endpoints breaks in, and the replacements to follow. Records nothing. None when the
        service has no upgrade plan."""
        response = requests.post(
            f"{self.url}/upgrade-plan",
            json={"requires": list(requires)},
            headers=self.headers,
            verify=self.verify,
            timeout=HTTP_TIMEOUT,
        )
        if response.status_code == 404:
            return None
        self._report_warnings(response)
        if response.status_code != 200:
            raise SanshainError(f"Upgrade plan failed with status {response.status_code}: {response.text}")
        try:
            body = response.json()
        except (ValueError, RecursionError) as e:
            raise SanshainError(f"Could not read the upgrade plan: {e}") from e
        plan = body.get("plan") if isinstance(body, dict) else None
        if not isinstance(plan, list):
            raise SanshainError("Could not read the upgrade plan")
        return [p for p in plan if isinstance(p, dict)]

    def compatibility_report(
        self, producer_name: str, content: str, api_type: str | None, stability: str
    ) -> dict[str, Any] | None:
        """Sanshain Service 2.22.0's compatibility report of a spec: whether a provide of it
        would be accepted, what breaks and how to keep the old version. Records nothing.
        None when the service has no compatibility report (before 2.22.0)."""
        payload = {
            "producername": producer_name,
            "api_type": "proto" if api_type in ("proto", "grpc") else (api_type or "openapi"),
            "content": normalize_line_endings(content),
            "stability": stability,
        }
        response = requests.post(
            f"{self.url}/compatibility-report",
            json=payload,
            headers=self.headers,
            verify=self.verify,
            timeout=HTTP_TIMEOUT,
        )
        if response.status_code == 404:
            return None

        def finish(response: requests.Response) -> dict[str, Any]:
            if response.status_code == 400:
                raise SanshainError(f"Unreadable spec (400): {sanitize(response.text)}")
            if response.status_code != 200:
                raise SanshainError(
                    f"Compatibility report failed with status {response.status_code}: "
                    f"{sanitize(response.text)}"
                )
            try:
                body = response.json()
            except (ValueError, RecursionError) as e:
                raise SanshainError(f"Could not read the compatibility report: {e}") from e
            if not isinstance(body, dict):
                raise SanshainError("Could not read the compatibility report")
            return body

        return self._warned_call(response, finish)

    def get_server_version(self) -> str | None:
        """Return the server's own build version string, or None if unreachable."""
        try:
            response = requests.get(
                f"{self.url}/version", headers=self.headers, verify=self.verify, timeout=HTTP_TIMEOUT
            )
            if response.status_code != 200:
                return None
            version: str | None = response.json().get("version")
            return version
        except (requests.RequestException, ValueError, AttributeError, RecursionError):
            return None

    def _diagnose_wrong_server(self) -> str | None:
        version = self.get_server_version()
        if version and _is_pre_2(version):
            return (
                f"Sanshain server at {self.url} is {version}; "
                "this client requires Sanshain 2.x — upgrade the server."
            )
        return None

    def _report_warnings(self, response: requests.Response) -> list[str]:
        lines = warning_lines(response)
        if self.on_warning:
            for line in lines:
                self.on_warning(line)
        return lines

    def _check_strict(self, warnings: list[str], error: Exception | None = None) -> None:
        if self.strict and warnings:
            raise StrictError(f"strict: Sanshain warned: {warnings[0]}", error)

    def _warned_call(self, response: requests.Response, finish: Callable[[requests.Response], _T]) -> _T:
        """Print the response's warnings, then `finish(response)`. Under
        strict a warning fails the call afterwards, also when it failed."""
        warnings = self._report_warnings(response)
        try:
            result = finish(response)
        except SanshainError as e:
            self._check_strict(warnings, e)
            raise
        self._check_strict(warnings)
        return result

    def _handle_response(
        self, response: requests.Response, producer_name: str | None = None
    ) -> requests.Response:
        if 200 <= response.status_code < 300:
            return response

        status = response.status_code
        try:
            body = response.text
        except Exception:
            body = str(response.content)

        error_json = None
        try:
            error_json = response.json()
        except (ValueError, RecursionError):
            # No JSON, or JSON nested deeper than Python follows: the body is shown as text.
            pass

        if status == 409 and isinstance(error_json, dict) and error_json.get("proposed_version"):
            rule = error_json.get("rule")
            raise VersionConflictError(
                error_json.get("error", body),
                error_json["proposed_version"],
                rule if isinstance(rule, str) else None,
            )

        # A confusing failure may just be a pre-2.0 server; check once, lazily.
        wrong_server = self._diagnose_wrong_server()
        if wrong_server:
            raise SanshainError(wrong_server)

        sanitized_body = sanitize(body)
        producer = producer_name or "<producer>"

        if status == 404:
            raise SanshainError(
                f"Unknown (404): the producer or the pinned version does not exist on the server "
                f"(in either stability). Fix the 'version' pin — list available versions: "
                f"GET /producers/{producer}/versions. Server said: {sanitized_body}"
            )
        if status == 410:
            raise SanshainError(
                f"Absent (410): the pinned version exists but deliberately does not include the "
                f"requested endpoint(s). Server said: {sanitized_body}"
            )
        if status == 422:
            raise SanshainError(f"Invalid request shape (422): {sanitized_body}")
        # Only the refusal for want of the role gets the hint: both service
        # messages (GA provide, retire) contain this text. Any other 403, such
        # as a read-only token's, already says what to do.
        if status == 403 and RELEASER_REFUSAL not in body:
            raise SanshainError(f"Refused (403): {sanitized_body}")
        if status == 403:
            # The remedy is a role grant — nothing the Producer can change in
            # its own repository — so the message has to name it.
            raise SanshainError(
                f"Refused (403): {sanitized_body}\n"
                "  Publishing GA requires the 'releaser' role; retiring requires it too, or a "
                f"maintainer grant on '{producer}'. Grant the role to the user or token this "
                "build authenticates as (administrators and root always hold it), or publish "
                "as a snapshot by leaving --ga / SANSHAIN_GA unset and autoGa off (or setting "
                "SANSHAIN_GA=false)."
            )

        raise SanshainError(f"Request failed with status {status}: {sanitized_body}")

    def _annotations_to_send(
        self, annotations: _Annotations | None, provide: bool
    ) -> list[Mapping[str, Any]]:
        """What a call may send of the annotations: all of them on a provide,
        only the system ones on any other call (the service refuses a version
        one there), and none once the service refused them."""
        if self.annotations_refused or not annotations:
            return []
        if provide:
            return list(annotations)
        return [a for a in annotations if a.get("scope") == "system"]

    def _with_annotations(
        self, payload: dict[str, Any], annotations: _Annotations | None, provide: bool
    ) -> dict[str, Any]:
        send = self._annotations_to_send(annotations, provide)
        if send:
            payload["annotations"] = send
        return payload

    def _refused_annotations(self, response: requests.Response, sent: object, status: int) -> bool:
        """Whether a call that sent annotations was refused by an older
        service naming them, with the given status. From then on this client
        sends none; the first refusal prints the warning, a plain log line
        strict mode does not fail on (like the origin fallback)."""
        if not sent or response.status_code != status or ANNOTATIONS_REFUSED not in (response.text or ""):
            return False
        if not self.annotations_refused:
            self.annotations_refused = True
            print(f"⚠ {ANNOTATIONS_DROPPED_WARNING}", file=sys.stderr)
        return True

    def _refused_requires_hash(self, response: requests.Response, sent: object, status: int) -> bool:
        """Whether a require that sent the require-set hash was refused by a
        service before 2.18.0 naming it, with the given status. From then on
        this client sends none; the first refusal prints the warning."""
        if not sent or response.status_code != status or REQUIRES_HASH_REFUSED not in (response.text or ""):
            return False
        if not self.requires_hash_refused:
            self.requires_hash_refused = True
            print(f"⚠ {REQUIRES_HASH_DROPPED_WARNING}", file=sys.stderr)
        return True

    @staticmethod
    def _apply_stream(payload: dict[str, Any], trunk: bool, tag: str | None) -> dict[str, Any]:
        # Absent fields rather than false/null: the server defaults them and
        # rejects unknown shapes.
        if trunk:
            payload["trunk"] = True
        elif tag:
            payload["tag"] = tag
        return payload

    def provide(
        self,
        producer_name: str,
        openapi_yaml: str,
        stability: str,
        trunk: bool = False,
        tag: str | None = None,
        origin: Mapping[str, Any] | None = None,
        annotations: _Annotations | None = None,
    ) -> Any:
        payload = self._apply_stream(
            {
                "producername": producer_name,
                "openapi_yaml": normalize_line_endings(openapi_yaml),
                "stability": stability,
            },
            trunk,
            tag,
        )
        payload.update(origin or {})
        self._with_annotations(payload, annotations, provide=True)
        return self._post_provide("/provide", payload, producer_name)

    def provide_asyncapi(
        self,
        producer_name: str,
        asyncapi_yaml: str,
        stability: str,
        trunk: bool = False,
        tag: str | None = None,
        origin: Mapping[str, Any] | None = None,
        annotations: _Annotations | None = None,
    ) -> Any:
        payload = self._apply_stream(
            {
                "producername": producer_name,
                "asyncapi_yaml": normalize_line_endings(asyncapi_yaml),
                "stability": stability,
            },
            trunk,
            tag,
        )
        payload.update(origin or {})
        self._with_annotations(payload, annotations, provide=True)
        return self._post_provide("/provide/asyncapi", payload, producer_name)

    def provide_proto(
        self,
        producer_name: str,
        proto_content: str,
        stability: str,
        trunk: bool = False,
        tag: str | None = None,
        origin: Mapping[str, Any] | None = None,
        annotations: _Annotations | None = None,
    ) -> Any:
        payload = self._apply_stream(
            {
                "producername": producer_name,
                "proto_content": normalize_line_endings(proto_content),
                "stability": stability,
            },
            trunk,
            tag,
        )
        payload.update(origin or {})
        self._with_annotations(payload, annotations, provide=True)
        return self._post_provide("/provide/grpc", payload, producer_name)

    def retire(self, producer_name: str, api_type: str | None = None, dry_run: bool = False) -> Any:
        """Declare that this Producer no longer provides an API family.

        An ordinary provide call for that family carrying `retired: true` and
        no document — it deliberately has no way to carry a body, a stability,
        a stream or annotations, which the server refuses alongside `retired`
        with 400.
        Gated like releasing: the caller needs the 'releaser' role or a
        maintainer grant on this Producer, or the server answers 403.
        """
        path = "/provide"
        if api_type == "asyncapi":
            path = "/provide/asyncapi"
        elif api_type in ("proto", "grpc"):
            path = "/provide/grpc"
        payload: dict[str, Any] = {"producername": producer_name, "retired": True}
        if dry_run:
            payload["dry_run"] = True
        return self._post_provide(path, payload, producer_name)

    def _post_provide(self, path: str, payload: dict[str, Any], producer_name: str) -> Any:
        def post(body: dict[str, Any]) -> requests.Response:
            return requests.post(
                f"{self.url}{path}", json=body, headers=self.headers, verify=self.verify, timeout=HTTP_TIMEOUT
            )

        response = post(payload)
        # An older service refuses a field it does not know by name, one field
        # per answer: annotations before 2.13.0, the origin before 2.9.0, the
        # git branches before 2.18.0. The provide must not fail for a fact the
        # service cannot store, so it is repeated without that field; an older
        # service refuses several, in any order. Annotations first: the
        # refusal of a 2.9-2.12 service lists the origin fields among those it
        # expects. The branches are part of the origin and go with it.
        for _ in range(3):
            if response.status_code != 422:
                break
            refusal = response.text or ""
            if self._refused_annotations(response, payload.get("annotations"), 422):
                payload = {k: v for k, v in payload.items() if k != "annotations"}
            elif any(f in payload for f in GIT_BRANCH_FIELDS) and any(
                f"unknown field `{f}`" in refusal for f in GIT_BRANCH_FIELDS
            ):
                print(f"⚠ {GIT_BRANCH_DROPPED_WARNING}", file=sys.stderr)
                payload = {k: v for k, v in payload.items() if k not in GIT_BRANCH_FIELDS}
            elif any(f in payload for f in ORIGIN_FIELDS) and any(
                f"unknown field `{f}`" in refusal for f in ORIGIN_FIELDS
            ):
                print(f"⚠ {ORIGIN_DROPPED_WARNING}", file=sys.stderr)
                dropped = ORIGIN_FIELDS + GIT_BRANCH_FIELDS
                payload = {k: v for k, v in payload.items() if k not in dropped}
            else:
                break
            response = post(payload)

        def finish(response: requests.Response) -> Any:
            self._handle_response(response, producer_name)
            try:
                return response.json()
            except (ValueError, RecursionError):
                return None

        return self._warned_call(response, finish)

    def _check_format(self, response: requests.Response, fmt: str | None) -> None:
        """With format: openapi the answer must be an OpenAPI document; an
        older service ignores the parameter and answers AsyncAPI."""
        if not fmt:
            return
        try:
            doc = yaml.safe_load(response.text)
        except (yaml.YAMLError, ValueError, RecursionError):
            # No YAML, or YAML PyYAML cannot build a value from: no OpenAPI document either way.
            doc = None
        if isinstance(doc, dict) and "openapi" in doc:
            return
        self._raise_format_needs_2_4(fmt, self.get_server_version())

    @staticmethod
    def _raise_format_needs_2_4(fmt: str, version: str | None) -> NoReturn:
        server = f"server is {version}" if version else "server version unknown"
        raise SanshainError(f"format: {fmt} needs Sanshain Service 2.4.0 or later ({server})")

    def _check_format_rejected(self, response: requests.Response, fmt: str | None) -> None:
        """A service older than 2.4.0 rejects the unknown `format` query
        parameter with 400; name that instead of the raw 400. A 2.4.0+
        service's own 400 passes through unchanged."""
        if not fmt or response.status_code != 400 or "format" not in (response.text or "").lower():
            return
        version = self.get_server_version()
        parsed = _parse_version(version) if version else None
        if parsed is None or parsed < (2, 4, 0):
            self._raise_format_needs_2_4(fmt, version)

    def _finish_require(
        self, response: requests.Response, producer_name: str, fmt: str | None
    ) -> dict[str, Any]:
        if response.status_code == 304:
            return {"not_modified": True, "content": None, "etag": None}
        self._check_format_rejected(response, fmt)
        self._handle_response(response, producer_name)
        self._check_format(response, fmt)
        response_etag = response.headers.get("ETag")
        # `body` is the answer byte for byte; it is what gets written to disk.
        return {
            "not_modified": False,
            "content": response.text,
            "body": response.content,
            "etag": response_etag,
        }

    def require_bundle(
        self,
        consumer_name: str,
        producer_name: str,
        version: str,
        endpoints: Sequence[Mapping[str, Any]],
        api_type: str | None = None,
        etag: str | None = None,
        trunk: bool = False,
        tag: str | None = None,
        fmt: str | None = None,
        annotations: _Annotations | None = None,
        requires_hash: str | None = None,
    ) -> dict[str, Any]:
        """`requires_hash` is the hash of the Consumer's `requires` section
        (SanshainConfig.requires_hash); None, or a service that refused it
        before, sends none."""
        # The bundle endpoint reads the stream from the body — its handler has
        # no query extractor, so query parameters would be silently dropped and
        # a trunk build would record no trunk pins.
        payload = self._apply_stream(
            {
                "consumername": consumer_name,
                "producername": producer_name,
                "version": version,
                "endpoints": endpoints,
                # grpc, which a provide takes too, is proto in the contract's enum.
                "api_type": "proto" if api_type == "grpc" else (api_type or "openapi"),
            },
            trunk,
            tag,
        )
        # The requiring Consumer's annotations, system scope only.
        self._with_annotations(payload, annotations, provide=False)
        if requires_hash and not self.requires_hash_refused:
            payload["requires_hash"] = requires_hash
        headers = self.headers.copy()
        headers["Accept-Encoding"] = "gzip"
        if etag:
            headers["If-None-Match"] = etag

        def post(body: dict[str, Any]) -> requests.Response:
            return requests.post(
                f"{self.url}/require-bundle",
                json=body,
                params={"format": fmt} if fmt else None,
                headers=headers,
                verify=self.verify,
                timeout=HTTP_TIMEOUT,
            )

        response = post(payload)
        # A service before 2.13.0 refuses the annotations field by name (422),
        # one before 2.18.0 the require-set hash; one field per answer.
        for _ in range(2):
            if self._refused_annotations(response, payload.get("annotations"), 422):
                payload = {k: v for k, v in payload.items() if k != "annotations"}
            elif self._refused_requires_hash(response, payload.get("requires_hash"), 422):
                payload = {k: v for k, v in payload.items() if k != "requires_hash"}
            else:
                break
            response = post(payload)
        self._note_upgrade(response, producer_name, version)
        return self._warned_call(response, lambda r: self._finish_require(r, producer_name, fmt))

    def require(
        self,
        consumer_name: str,
        producer_name: str,
        version: str,
        path: str,
        method: str,
        api_type: str | None = None,
        etag: str | None = None,
        trunk: bool = False,
        tag: str | None = None,
        fmt: str | None = None,
        annotations: _Annotations | None = None,
        requires_hash: str | None = None,
    ) -> dict[str, Any]:
        """`requires_hash` is the hash of the Consumer's `requires` section
        (SanshainConfig.requires_hash); None, or a service that refused it
        before, sends none."""
        # Unlike the bundle, the single-endpoint require reads its stream from
        # the query string — and its annotations, as a JSON array.
        params = self._apply_stream(
            {
                "consumername": consumer_name,
                "producername": producer_name,
                "version": version,
                "path": path,
                "method": method,
            },
            trunk,
            tag,
        )
        if fmt:
            params["format"] = fmt
        sent = self._annotations_to_send(annotations, provide=False)
        if sent:
            params["annotations"] = json.dumps(sent, separators=(",", ":"), ensure_ascii=False)
        if requires_hash and not self.requires_hash_refused:
            params["requires_hash"] = requires_hash
        headers = self.headers.copy()
        headers["Accept-Encoding"] = "gzip"
        if etag:
            headers["If-None-Match"] = etag
        url = f"{self.url}/require"
        if api_type == "asyncapi":
            url = f"{self.url}/require/asyncapi"
        elif api_type == "proto" or api_type == "grpc":
            url = f"{self.url}/require/grpc"

        def get(query: dict[str, Any]) -> requests.Response:
            return requests.get(url, params=query, headers=headers, verify=self.verify, timeout=HTTP_TIMEOUT)

        response = get(params)
        # A service before 2.13.0 refuses the unknown annotations parameter
        # with 400, one before 2.18.0 the require-set hash, one per answer —
        # checked before the format refusal, since they list format among the
        # fields they expect.
        for _ in range(2):
            if self._refused_annotations(response, params.get("annotations"), 400):
                params = {k: v for k, v in params.items() if k != "annotations"}
            elif self._refused_requires_hash(response, params.get("requires_hash"), 400):
                params = {k: v for k, v in params.items() if k != "requires_hash"}
            else:
                break
            response = get(params)
        self._note_upgrade(response, producer_name, version)
        return self._warned_call(response, lambda r: self._finish_require(r, producer_name, fmt))

    def push_catalog(
        self,
        system_name: str,
        catalog_info_yaml: str,
        trunk: bool = False,
        file_label: str = "catalogInfo",
        annotations: _Annotations | None = None,
        tag: str | None = None,
    ) -> dict[str, Any]:
        """Record the system's periphery from its Backstage catalog-info.yaml (PUT /catalog/<system>).

        Carries `trunk: true` only for a trunk build, and the build's Sanshain
        tag for a tagged one (Sanshain Service 2.20.0 keeps the push in that
        sanshain-branch; an older service answers 422 to the field, and gets
        the push again without it, with a warning). Needs Sanshain Service 2.4.0;
        the system's annotations (system scope only) need 2.13.0, and an older
        service gets the push without them.

        A file Sanshain cannot read is no failure: the answer is a 200 with
        `recorded: false` and the reason in a Sanshain-Warning header.
        """
        payload: dict[str, Any] = {"catalog_info_yaml": catalog_info_yaml}
        if trunk:
            payload["trunk"] = True
        elif tag:
            payload["tag"] = tag
        self._with_annotations(payload, annotations, provide=False)

        def put(body: dict[str, Any]) -> requests.Response:
            return requests.put(
                f"{self.url}/catalog/{quote(system_name, safe='')}",
                json=body,
                headers=self.headers,
                verify=self.verify,
                timeout=HTTP_TIMEOUT,
            )

        response = put(payload)
        # One refused field per answer: the tag (before 2.20.0), the annotations (before 2.13.0).
        for _ in range(2):
            if self._refused_annotations(response, payload.get("annotations"), 422):
                payload = {k: v for k, v in payload.items() if k != "annotations"}
            elif (
                "tag" in payload
                and response.status_code == 422
                and CATALOG_TAG_REFUSED in (response.text or "")
            ):
                # A plain log line, as for annotations: strict mode does not fail on it.
                print(f"⚠ {CATALOG_TAG_DROPPED_WARNING}", file=sys.stderr)
                payload = {k: v for k, v in payload.items() if k != "tag"}
            else:
                break
            response = put(payload)
        warnings = self._report_warnings(response)
        try:
            if response.status_code == 404:
                version = self.get_server_version()
                server = f"server is {version}" if version else "server version unknown"
                raise SanshainError(f"sanshain catalog needs Sanshain Service 2.4.0 or later ({server})")
            self._handle_response(response, system_name)
        except SanshainError as e:
            self._check_strict(warnings, e)
            raise
        try:
            body = response.json()
        except (ValueError, RecursionError):
            body = None
        if not isinstance(body, dict):
            body = {}
        # Missing `recorded` counts as true (a 2.4.0 pre-release service).
        if body.get("recorded", True) is False and not warnings:
            # The service names the reason in a header; without one, say so.
            text = f"Sanshain did not record {file_label}"
            if self.on_warning:
                self.on_warning(text)
            if self.strict:
                raise StrictError(f"strict: {text}")
        self._check_strict(warnings)
        return body
