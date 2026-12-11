"""The Conan integration: the `Sanshain` helper a consumer's conanfile drives.

Installed from PyPI (`pip install sanshain-conan`) and imported directly —
this replaced the 1.x/2.0 `python_requires` pattern, which resolved from a
Conan remote that was never stood up:

    from sanshainconan import Sanshain

    class MyPackage(ConanFile):
        def generate(self):
            sanshain = Sanshain(self)
            sanshain.provide()
            sanshain.require()

Stability and stream are read from the environment, because a `conan install`
carries no plugin flags: `SANSHAIN_GA=true` publishes GA, `SANSHAIN_TRUNK=true`
declares the trunk stream and `SANSHAIN_TAG=<branch>` a sanshain-branch. All
three are pipeline concerns and never live in `sanshain.yaml`; only `autoGa:
true` there may make a provide GA on a build that declares a stream, unless
`SANSHAIN_GA` is set (`false` keeps a snapshot).
"""

import os
from collections.abc import Callable
from typing import Any, TypeVar

from .annotations import fill_annotations
from .catalog import run_catalog
from .client import (
    SanshainClient,
    SanshainError,
    StrictError,
    VersionConflictError,
    resolve_origin,
    resolve_stability,
    resolve_stream,
    stream_declared,
)
from .compatibility import explain_refusal
from .config import ConfigError, load_config, puzzled_cat, require_file_name
from .upgrade import ALERT_CAT

_T = TypeVar("_T")


class Sanshain:
    def __init__(self, conanfile: Any, config_path: str | os.PathLike[str] | None = None) -> None:
        self.conanfile = conanfile
        # Without an explicit config_path, sanshain.yaml is expected in the
        # project root: the export-sources folder, else the recipe folder, else
        # the source folder. Conan 2's ConanFile has no base_folder.
        if not config_path:
            root = conanfile.export_sources_folder or conanfile.recipe_folder or conanfile.source_folder
            config_path = os.path.join(root, "sanshain.yaml")

        # Every relative path in sanshain.yaml (file, outputDirectory, ...)
        # resolves against the folder the config was loaded from — one base
        # for config, provide and require, never the working directory.
        self.base_path = os.path.dirname(os.path.abspath(config_path))
        try:
            self.config = load_config(config_path)
        except ConfigError as e:
            # The cat comes first, also when the config then fails (under
            # strict, the unknown fields are the failure).
            if e.unknown_fields:
                for line in puzzled_cat(e.unknown_fields, e.strict):
                    conanfile.output.warning(line)
            raise
        if self.config.unknown_fields:
            for line in puzzled_cat(self.config.unknown_fields, False):
                conanfile.output.warning(line)
        # Every Sanshain-Warning header is a warning; under strict it fails the call.
        self.client = SanshainClient(
            self.config.sanshain_url, on_warning=self._warn, strict=self.config.strict
        )
        # Why this build provides: build and change URL and the branches from
        # the runner, tickets and note from SANSHAIN_TICKETS / SANSHAIN_NOTE;
        # the branch from SANSHAIN_BRANCH, else the runner, else the git HEAD
        # of the repository the config's folder belongs to.
        self.origin = resolve_origin(directory=self.base_path)
        try:
            self.trunk, self.tag = resolve_stream(strict=self.config.strict, warn=self._warn)
        except StrictError as e:
            conanfile.output.error(f"Sanshain: {e}")
            raise
        # After the stream: SANSHAIN_GA decides when set, else autoGa makes a
        # provide GA on a build that declares trunk or a tag; else snapshot.
        self.stability = resolve_stability(auto_ga=self.config.auto_ga, declared=stream_declared())
        # The annotations' {{NAME}} placeholders come from SANSHAIN_SET_NAME
        # alone (a `conan install` carries no flags). Every entry left out is
        # a warning; under strict the first raises here, before any request.
        self.annotations, left_out = fill_annotations(self.config.annotations, flag_hint=False)
        for text in left_out:
            self._warn(text)
        if self.config.strict and left_out:
            error = StrictError(f"strict: {left_out[0]}")
            conanfile.output.error(f"Sanshain: {error}")
            raise error

    def _warn(self, text: str) -> None:
        self.conanfile.output.warning(f"Sanshain: {text}")

    def _call(self, fn: Callable[..., _T], *args: Any, **kwargs: Any) -> _T:
        """A client call; a strict failure is logged (after the call's own
        error, if it failed too) before it propagates, since Conan shows only
        the exception text."""
        try:
            return fn(*args, **kwargs)
        except StrictError as e:
            if e.error is not None:
                self.conanfile.output.error(f"Sanshain: {e.error}")
            self.conanfile.output.error(f"Sanshain: {e}")
            raise

    def provide(self) -> None:
        provides = []
        if self.config.provide:
            provides.append(self.config.provide)
        provides.extend(self.config.provides)

        if not provides:
            self.conanfile.output.info("Sanshain: No 'provide' configuration found")
            return

        provided = False

        def do_provide(file_path: str, api_type: str | None) -> bool:
            full_path = os.path.join(self.base_path, file_path)
            if not os.path.exists(full_path):
                if not self.config.best_effort:
                    # Logged once, by each(), before it propagates.
                    raise Exception(f"File not found: {full_path}")
                self.conanfile.output.error(f"Sanshain: File not found at {full_path}")
                return False

            with open(full_path, encoding="utf-8-sig") as f:  # UTF-8, BOM stripped
                content = f.read()

            effective_type = api_type or "openapi"
            self.conanfile.output.info(
                f"Sanshain: Providing {effective_type} {self.config.service_name} "
                f"(stability: {self.stability})"
            )

            try:
                if effective_type == "openapi":
                    response = self._call(
                        self.client.provide,
                        self.config.service_name,
                        content,
                        self.stability,
                        trunk=self.trunk,
                        tag=self.tag,
                        origin=self.origin,
                        annotations=self.annotations,
                    )
                elif effective_type == "asyncapi":
                    response = self._call(
                        self.client.provide_asyncapi,
                        self.config.service_name,
                        content,
                        self.stability,
                        trunk=self.trunk,
                        tag=self.tag,
                        origin=self.origin,
                        annotations=self.annotations,
                    )
                elif effective_type == "proto" or effective_type == "grpc":
                    response = self._call(
                        self.client.provide_proto,
                        self.config.service_name,
                        content,
                        self.stability,
                        trunk=self.trunk,
                        tag=self.tag,
                        origin=self.origin,
                        annotations=self.annotations,
                    )
                else:
                    return False
            except VersionConflictError as e:
                # The report goes out before the refusal does, which stays the failure.
                explain_refusal(
                    self.client,
                    e,
                    self.config.service_name,
                    content,
                    effective_type,
                    self.stability,
                    lambda line: self.conanfile.output.info(f"Sanshain: {line}"),
                    self._warn,
                )
                raise
            self._report_harvest(response)
            return True

        def do_retire(api_type: str | None) -> bool:
            family = api_type or "openapi"
            self.conanfile.output.info(f"Sanshain: Retiring {family} for {self.config.service_name}")
            shed = self._call(self.client.retire, self.config.service_name, family) or {}
            self.conanfile.output.info(
                f"Sanshain: Retired — closed {shed.get('trunk_pins_closed', 0)} trunk pin(s), "
                f"released {shed.get('contracts_released', 0)} contract(s); "
                "history and existing pins are untouched"
            )
            return True

        def each(step: Callable[..., bool], *step_args: Any) -> bool:
            # One provide or retire. Under bestEffort its failure is a warning
            # and the next entry still runs, as require() does per entry.
            try:
                return step(*step_args)
            except StrictError:
                raise
            except Exception as e:
                if not self.config.best_effort:
                    self.conanfile.output.error(f"Sanshain: {e}")
                    raise
                self.conanfile.output.warning(f"Sanshain: {e}")
                self.conanfile.output.warning("Sanshain: Continuing (best effort)")
                return False

        for p in provides:
            if p.get("retired"):
                if each(do_retire, p.get("apiType")):
                    provided = True
                continue
            if "file" in p:
                if each(do_provide, p["file"], p.get("apiType")):
                    provided = True

            # Backward compatibility
            if "openApiFile" in p:
                if each(do_provide, p["openApiFile"], "openapi"):
                    provided = True
            if "asyncApiFile" in p:
                if each(do_provide, p["asyncApiFile"], "asyncapi"):
                    provided = True
            if "protoFile" in p:
                if each(do_provide, p["protoFile"], "proto"):
                    provided = True

        if provided:
            self.conanfile.output.info("Sanshain: Successfully provided spec(s)")

    def catalog(self) -> None:
        """Push the `catalogInfo` file (Backstage catalog-info.yaml) to Sanshain; needs Service 2.4.0.

        Without catalogInfo it warns and skips (strict: raises). A failed push
        raises, or only warns under bestEffort; a push Sanshain did not record
        warns, or raises StrictError under strict.
        """
        output = self.conanfile.output
        try:
            self._call(
                run_catalog,
                self.config,
                self.client,
                self.base_path,
                self.trunk,
                output.info,
                output.warning,
                annotations=self.annotations,
                tag=self.tag,
            )
        except SanshainError as e:
            if not self.config.best_effort:
                output.error(f"Sanshain: {e}")
                raise
            output.warning(f"Sanshain: {e}")
            output.warning("Sanshain: Continuing (best effort)")

    def _report_harvest(self, response: object) -> None:
        # Surface the harvested AsyncAPI subscriptions, or the feature is
        # invisible: a subscription expecting a field no contract guarantees
        # would only be discovered later, on the GA provide the server
        # refuses. Advisories never fail the build — that 409 is the
        # server's job.
        if not isinstance(response, dict):
            return
        for sub in response.get("harvested_subscriptions") or []:
            line = f"{sub.get('channel', '?')} / {sub.get('message_name', '?')}"
            owner = sub.get("owner")
            line += f" <- {owner}" if owner else " <- (no publisher yet)"
            drift = sub.get("drift")
            if drift:
                line += f" — {drift}"
            if drift or not owner:
                self.conanfile.output.warning(f"Sanshain: subscription {line}")
            else:
                self.conanfile.output.info(f"Sanshain: subscription {line}")

    def require(self) -> None:
        requires_hash = self.config.requires_hash()
        for req in self.config.requires:
            service_name = req["serviceName"]
            output_dir = req["outputDirectory"]
            endpoints = req["endpoints"]
            version = req["version"]
            api_type = req.get("apiType")
            fmt = req.get("format")

            base_output = os.path.join(self.base_path, output_dir)
            os.makedirs(base_output, exist_ok=True)

            self.conanfile.output.info(
                f"Sanshain: Requiring {len(endpoints)} endpoints from {service_name} "
                f"(version: {version}, type: {api_type or 'openapi'})"
            )

            try:
                if len(endpoints) > 1:
                    result = self._call(
                        self.client.require_bundle,
                        self.config.service_name,
                        service_name,
                        version,
                        endpoints,
                        api_type,
                        trunk=self.trunk,
                        tag=self.tag,
                        fmt=fmt,
                        annotations=self.annotations,
                        requires_hash=requires_hash,
                    )
                else:
                    ep = endpoints[0]
                    result = self._call(
                        self.client.require,
                        self.config.service_name,
                        service_name,
                        version,
                        ep["path"],
                        ep["method"],
                        api_type,
                        trunk=self.trunk,
                        tag=self.tag,
                        fmt=fmt,
                        annotations=self.annotations,
                        requires_hash=requires_hash,
                    )

                output_file = os.path.join(base_output, require_file_name(req))
                # Binary: the server's bytes as they are, no newline translation.
                with open(output_file, "wb") as f:
                    f.write(result["body"])
                self.conanfile.output.info(f"Sanshain: Saved to {output_file}")
            except StrictError:
                raise
            except Exception as e:
                self.conanfile.output.error(f"Sanshain: Error requiring {service_name}: {e}")
                if not self.config.best_effort:
                    raise
                self.conanfile.output.warning("Sanshain: Continuing (best effort)")
        # Information, not a warning: a strict build does not fail on it (sancon-1012).
        upgrades = self.client.take_upgrades()
        if upgrades:
            for line in ALERT_CAT.splitlines():
                self.conanfile.output.info(line)
            for upgrade in upgrades:
                self.conanfile.output.info(upgrade.notice())
