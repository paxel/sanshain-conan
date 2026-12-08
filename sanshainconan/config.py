import hashlib
import os
import posixpath
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import yaml


class ConfigError(Exception):
    """sanshain.yaml is unusable. Carries the unknown fields found before the
    failure, so the caller can show the cat ahead of the error."""

    def __init__(self, message: str, unknown_fields: list[str] | None = None, strict: bool = False) -> None:
        super().__init__(message)
        self.unknown_fields = unknown_fields or []
        self.strict = strict


def env_flag(name: str) -> bool:
    """A SANSHAIN_* boolean switch: trimmed, case-insensitive `true` or `1` is on, anything else off."""
    return (os.environ.get(name) or "").strip().lower() in ("true", "1")


def env_url() -> str | None:
    """SANSHAIN_URL, or None when unset or blank."""
    return (os.environ.get("SANSHAIN_URL") or "").strip() or None


_BRANCH_HINT_REQUIRE = (
    "'branch' is no longer supported — the branch model was removed in Sanshain 2.0; "
    "replace with an exact 'version' pin"
)
_BRANCH_HINT_PROVIDE = (
    "'branch' is no longer supported — the branch model was removed in Sanshain 2.0; "
    "the version is read from the spec file itself (info.version, or a "
    "// sanshain-version: comment for proto)"
)
_TIMEOUT_HINT = (
    "'timeout' is no longer supported — Sanshain 2.0 resolves immediately (no long-polling); remove it"
)
_BASE_VERSION_HINT = (
    "'baseVersion' is no longer supported — GA immutability replaced optimistic "
    "concurrency in Sanshain 2.0; remove it"
)
_RELEASE_BRANCHES_HINT = (
    "'releaseBranches' is no longer supported — stability is decided by the ga switch "
    "(SANSHAIN_GA=true or --ga) in Sanshain 2.0, or by autoGa: true on a trunk or tag build; remove it"
)


# Every field any Sanshain client knows, per level. A field known here but not
# supported by this client is accepted silently; anything else is unknown.
_KNOWN_TOP = {
    "sanshainUrl",
    "serviceName",
    "clientName",
    "compression",
    "bestEffort",
    "strict",
    "force",
    "insecure",
    "combine",
    "catalogInfo",
    "autoGa",
    "annotations",
    "provide",
    "provides",
    "requires",
}
_KNOWN_PROVIDE = {"file", "apiType", "retired", "openApiFile", "asyncApiFile", "protoFile", "combine"}
_KNOWN_REQUIRE = {"serviceName", "apiType", "version", "outputDirectory", "outputFile", "endpoints", "format"}
_KNOWN_ENDPOINT = {"method", "path"}
_KNOWN_ANNOTATION = {"scope", "name", "value"}
_ANNOTATION_SCOPES = ("version", "system")
# The apiType spellings provides and requires take; grpc means proto.
_API_TYPES = ("openapi", "asyncapi", "proto", "grpc")


# What reads one value of sanshain.yaml at the path it stands at.
_Walk = Callable[[Any, str], None]


def _unsupported_api_type(api_type: object) -> str:
    return f"unsupported apiType {api_type!r} — use openapi, asyncapi or proto (grpc means proto)"


def require_file_name(req: Mapping[str, Any]) -> str:
    """The name of the file a require writes inside its outputDirectory: its
    `outputFile` as written (sancon-1013), or `<serviceName>.proto` for proto
    and `<serviceName>.yaml` otherwise. `outputFile:` with no value counts as absent."""
    if req.get("outputFile") is not None:
        return str(req["outputFile"])
    ext = "proto" if req.get("apiType") in ("proto", "grpc") else "yaml"
    return f"{req['serviceName']}.{ext}"


def find_unknown_fields(data: Any) -> list[str]:
    """Paths of the unknown fields in a parsed sanshain.yaml, in file order."""
    found: list[str] = []

    def check(entry: Any, known: set[str], prefix: str, nested: Mapping[str, _Walk]) -> None:
        # Depth-first in key order, so the paths come out as they appear in the file.
        if not isinstance(entry, dict):
            return
        for key, value in entry.items():
            if key not in known:
                found.append(f"{prefix}{key}")
            elif key in nested:
                nested[key](value, f"{prefix}{key}")

    def each(known: set[str], nested: Mapping[str, _Walk] | None = None) -> _Walk:
        def walk(entries: Any, path: str) -> None:
            if isinstance(entries, list):
                for i, entry in enumerate(entries):
                    check(entry, known, f"{path}[{i}].", nested or {})

        return walk

    check(
        data,
        _KNOWN_TOP,
        "",
        {
            "provide": lambda entry, path: check(entry, _KNOWN_PROVIDE, f"{path}.", {}),
            "annotations": each(_KNOWN_ANNOTATION),
            "provides": each(_KNOWN_PROVIDE),
            "requires": each(_KNOWN_REQUIRE, {"endpoints": each(_KNOWN_ENDPOINT)}),
        },
    )
    return found


def unknown_fields_message(fields: Sequence[str], strict: bool) -> str:
    noun = "field" if len(fields) == 1 else "fields"
    names = ", ".join(f"'{f}'" for f in fields)
    verdict = "rejected (strict)" if strict else "ignored"
    return f"sanshain.yaml: unknown {noun} {names} - {verdict}"


def puzzled_cat(fields: Sequence[str], strict: bool) -> list[str]:
    """The three lines that report unknown fields, ending in `ignored` or `rejected (strict)`."""
    return [
        "   /\\_/\\  ?",
        f"  ( O_o )   {unknown_fields_message(fields, strict)}",
        " ---U-U---",
    ]


class SanshainConfig:
    def __init__(self, data: dict[str, Any], best_effort: bool = False) -> None:
        """`best_effort` is best effort from outside the file (--best-effort or
        SANSHAIN_BEST_EFFORT): under it a file that does not validate is
        broken and its own strict does not count, so its unknown fields are
        only reported and the validation error is raised."""
        # The values are typed as sanshain.yaml holds them: whatever the user wrote.
        # SANSHAIN_URL beats the yaml's sanshainUrl: the service address is
        # an environment concern and moves without a commit.
        self.sanshain_url: Any = env_url() or data.get("sanshainUrl")
        self.service_name: Any = data.get("serviceName", data.get("clientName"))
        self.client_name = self.service_name  # alias
        self.compression = data.get("compression", False)
        self.best_effort = data.get("bestEffort", False)
        self.strict = data.get("strict", False)
        self.catalog_info: Any = data.get("catalogInfo")
        # A provide is GA whenever the build declares a stream (trunk or a
        # tag), unless the ga flag or SANSHAIN_GA says otherwise.
        self.auto_ga = False if data.get("autoGa") is None else data["autoGa"]
        # As written: the {{NAME}} placeholders are filled per command (annotations.fill_annotations).
        self.annotations: Any = data.get("annotations")

        self.provide: Any = data.get("provide")
        self.provides: Any = data.get("provides", [])
        self.requires: Any = data.get("requires", [])
        # The `requires` section with every scalar as the text written in the
        # file (load_config sets it): what requires_hash reads, so that an
        # unquoted `version: 1.10` hashes as 1.10, as in every Sanshain client.
        self.requires_as_written: Any = None

        # Order: legacy-field rejections, then unknown fields (the cat; under
        # strict they fail here), then the remaining validation error — so a
        # typo that replaces a required field is named before the error it causes.
        self._reject_legacy(data)
        self.unknown_fields = find_unknown_fields(data)
        invalid: ConfigError | None = None
        try:
            self._validate(data)
        except ConfigError as e:
            invalid = e
        strict = self.strict and not (best_effort and invalid is not None)
        if self.unknown_fields and strict:
            raise ConfigError(
                unknown_fields_message(self.unknown_fields, True), self.unknown_fields, strict=True
            )
        if invalid is not None:
            invalid.unknown_fields = self.unknown_fields
            raise invalid

    @staticmethod
    def _reject_legacy(data: dict[str, Any]) -> None:
        def reject_branch_era(entry: Any, context: str, branch_hint: str) -> None:
            if not isinstance(entry, dict):
                return
            if "branch" in entry:
                raise ConfigError(f"{context}: {branch_hint}")
            if "timeout" in entry:
                raise ConfigError(f"{context}: {_TIMEOUT_HINT}")
            if "baseVersion" in entry:
                raise ConfigError(f"{context}: {_BASE_VERSION_HINT}")
            if "releaseBranches" in entry:
                raise ConfigError(f"{context}: {_RELEASE_BRANCHES_HINT}")

        reject_branch_era(data, "sanshain.yaml", _BRANCH_HINT_REQUIRE)
        if data.get("provide"):
            reject_branch_era(data["provide"], "provide", _BRANCH_HINT_PROVIDE)

        def entries(value: Any) -> list[Any]:
            # Anything but a list is refused by name in _validate.
            return value if isinstance(value, list) else []

        for i, p in enumerate(entries(data.get("provides"))):
            reject_branch_era(p, f"provides[{i}]", _BRANCH_HINT_PROVIDE)
        for i, req in enumerate(entries(data.get("requires"))):
            name = req.get("serviceName") if isinstance(req, dict) else None
            context = f"requires[{i}] ({name})" if name else f"requires[{i}]"
            reject_branch_era(req, context, _BRANCH_HINT_REQUIRE)

    def _validate(self, data: dict[str, Any]) -> None:
        if not self.sanshain_url:
            raise ConfigError("Missing required field: sanshainUrl")
        if not isinstance(self.auto_ga, bool):
            raise ConfigError(f"autoGa must be true or false, not {self.auto_ga!r}")
        self._validate_annotations()

        # An empty `provides:` or `requires:` holds no entry; anything but a list is an error.
        if self.provides is None:
            self.provides = []
        if self.requires is None:
            self.requires = []
        for field, value in (("provides", self.provides), ("requires", self.requires)):
            if not isinstance(value, list):
                raise ConfigError(f"{field} must be a list of entries")

        def validate_provide(p: Any, context: str) -> None:
            if not isinstance(p, dict):
                raise ConfigError(f"{context}: must be an entry with a file")
            if "apiType" in p and p["apiType"] not in _API_TYPES:
                raise ConfigError(f"{context}: {_unsupported_api_type(p['apiType'])}")
            # A retired entry names its family via apiType alone: the project
            # no longer provides it, so demanding a spec file would force a
            # dead file to stay on disk forever.
            if p.get("retired"):
                return
            if not any(k in p for k in ["file", "openApiFile", "asyncApiFile", "protoFile"]):
                raise ConfigError(
                    "At least one of file, openApiFile, asyncApiFile, or protoFile must be specified "
                    f"in {context}"
                )

        if self.provide:
            validate_provide(self.provide, "provide")

        for i, p in enumerate(self.provides):
            validate_provide(p, f"provides[{i}]")

        written_by: dict[str, str] = {}
        for i, req in enumerate(self.requires):
            if not isinstance(req, dict):
                raise ConfigError(
                    f"requires[{i}]: must be an entry with serviceName, version, outputDirectory "
                    "and endpoints"
                )
            if "serviceName" not in req:
                raise ConfigError("Missing required field in require entry: serviceName")
            name = req["serviceName"]
            context = f"requires[{i}] ({name})"
            if "apiType" in req and req["apiType"] not in _API_TYPES:
                raise ConfigError(f"{context}: {_unsupported_api_type(req['apiType'])}")
            if "version" not in req:
                raise ConfigError(
                    f"{context}: missing 'version' — Sanshain 2.0 pins exact versions; "
                    f"add version: MAJOR.MINOR.PATCH "
                    f"(list available: GET /producers/{name}/versions)"
                )
            if "outputDirectory" not in req:
                raise ConfigError("Missing required field in require entry: outputDirectory")
            if "endpoints" not in req:
                raise ConfigError("Missing required field in require entry: endpoints")
            if "format" in req and (req["format"] != "openapi" or req.get("apiType") != "asyncapi"):
                raise ConfigError(
                    f"{context}: format {req['format']!r} with apiType {req.get('apiType') or 'openapi'!r} "
                    "is not supported; the only combination is apiType: asyncapi with format: openapi"
                )
            if req.get("outputFile") is not None:
                _validate_output_file(req["outputFile"], context)
            # Two entries writing one file would overwrite each other (sancon-1013). The
            # directory as written, with forward slashes and normalized, as the
            # require cache keys it: every entry resolves it against one folder.
            directory = posixpath.normpath(str(req["outputDirectory"]).replace("\\", "/"))
            target = posixpath.join(directory, require_file_name(req))
            if target in written_by:
                raise ConfigError(
                    f"{written_by[target]} and {context} both write {target} — "
                    "give one of them another outputFile"
                )
            written_by[target] = context

    def requires_hash(self) -> str | None:
        """The hash of the `requires` section, sent with every require so that
        Sanshain Service 2.18.0 numbers this Consumer's require-set versions.

        One line per endpoint: serviceName, apiType (lower case, grpc written
        proto, openapi when unset), version as written, method (upper case for
        openapi, as written otherwise) and path, joined by a tab and ended by a
        newline. The lines are sorted by their UTF-8 bytes, a repeated line
        counts once, and the hash is the SHA-256 of them as 64 lower-case hex
        digits. None when the section has no endpoint. The fields are taken as
        written in sanshain.yaml (requires_as_written) when the config was
        loaded from a file.
        """

        def text(value: object) -> str:
            return "" if value is None else str(value)

        lines: set[bytes] = set()
        written = self.requires_as_written
        for req in written if isinstance(written, list) else self.requires or []:
            if not isinstance(req, dict) or not isinstance(req.get("endpoints"), list):
                continue
            api_type = text(req.get("apiType") or "openapi").lower()
            api_type = "proto" if api_type == "grpc" else api_type
            for endpoint in req["endpoints"]:
                if not isinstance(endpoint, dict):
                    continue
                method = text(endpoint.get("method"))
                if api_type == "openapi":
                    method = method.upper()
                fields = (text(req.get("serviceName")), api_type, text(req.get("version")), method)
                line = "\t".join((*fields, text(endpoint.get("path")))) + "\n"
                lines.add(line.encode("utf-8"))
        if not lines:
            return None
        return hashlib.sha256(b"".join(sorted(lines))).hexdigest()

    def _validate_annotations(self) -> None:
        """Every entry has the strings scope (version or system), name and
        value; a violation names its entry. Wrong types are errors, never
        converted. The size limits are the service's to check, and an extra
        key is an unknown field, not an error."""
        if self.annotations is None:
            self.annotations = []
            return
        if not isinstance(self.annotations, list):
            raise ConfigError("annotations must be a list of entries with scope, name and value")
        for i, entry in enumerate(self.annotations):
            if not isinstance(entry, dict):
                raise ConfigError(f"annotations[{i}]: must be an entry with scope, name and value")
            name = entry.get("name")
            context = f"annotations[{i}] ({name})" if isinstance(name, str) else f"annotations[{i}]"
            for field in ("scope", "name", "value"):
                if entry.get(field) is None:
                    raise ConfigError(f"{context}: missing '{field}'")
                if not isinstance(entry[field], str):
                    raise ConfigError(f"{context}: '{field}' must be a string, not {entry[field]!r}")
            if entry["scope"] not in _ANNOTATION_SCOPES:
                raise ConfigError(
                    f"{context}: scope '{entry['scope']}' is not supported — use version or system"
                )


def _validate_output_file(value: Any, context: str) -> None:
    """A plain file name inside outputDirectory: no folder, not `.` or `..`, not blank.
    Not called for no value (YAML null): that counts as absent."""
    if not isinstance(value, str):
        raise ConfigError(f"{context}: 'outputFile' must be a string, not {value!r}")
    if not value.strip():
        raise ConfigError(f"{context}: 'outputFile' must not be blank")
    if "/" in value or "\\" in value or value in (".", ".."):
        raise ConfigError(
            f"{context}: 'outputFile' {value!r} must be a plain file name inside outputDirectory, "
            "without / or \\ and not . or .."
        )


def load_config(path: str | os.PathLike[str], best_effort: bool = False) -> SanshainConfig:
    """Load and validate sanshain.yaml; every reason it cannot be used is a
    ConfigError. `best_effort` is best effort from outside the file (see
    SanshainConfig); the conanfile helper has none."""
    if not os.path.exists(path):
        raise ConfigError(f"Config file not found: {path}")

    try:
        with open(path, encoding="utf-8-sig") as f:  # UTF-8, BOM stripped
            text = f.read()
        data = yaml.safe_load(text)
        # The node tree, whose scalars keep the text written in the file: the
        # require-set hash reads the `requires` section from it.
        root = yaml.compose(text, Loader=yaml.SafeLoader)
    except yaml.YAMLError as e:
        raise ConfigError(f"Failed to parse YAML: {e}") from e
    except OSError as e:
        raise ConfigError(f"Cannot read config file {path}: {e.strerror or e}") from e
    except UnicodeDecodeError as e:
        raise ConfigError(f"Cannot read config file {path}: {e}") from e
    except (ValueError, RecursionError) as e:
        # PyYAML raises these itself for a value it cannot build, such as the date
        # 2001-99-99, and for a file nested deeper than Python follows.
        raise ConfigError(f"Failed to parse YAML: {e}") from e
    if data is None:
        raise ConfigError(f"Config file is empty: {path}")
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must be a mapping of settings, such as sanshainUrl: <url>")
    config = SanshainConfig(data, best_effort)
    config.requires_as_written = _requires_as_written(root)
    return config


def _as_written(node: yaml.Node) -> Any:
    """A node as plain data, every scalar as the text written in the file.
    Merge keys (`<<`) are not applied here."""
    if isinstance(node, yaml.MappingNode):
        return {_as_written(key): _as_written(value) for key, value in node.value}
    if isinstance(node, yaml.SequenceNode):
        return [_as_written(item) for item in node.value]
    return node.value


def _requires_as_written(root: yaml.Node | None) -> Any:
    """The `requires` section of the file with its scalars as written; None
    when there is none or it refers to itself."""
    for key, value in root.value if isinstance(root, yaml.MappingNode) else []:
        if isinstance(key, yaml.ScalarNode) and key.value == "requires":
            try:
                return _as_written(value)
            except RecursionError:
                return None
    return None
