import argparse
import os
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

import requests

from .annotations import fill_annotations, parse_set
from .cache import SanshainCache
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
from .compatibility import explain_refusal, no_report_warning, report_lines
from .config import ConfigError, SanshainConfig, env_flag, load_config, puzzled_cat, require_file_name
from .upgrade import ALERT_CAT, apply_yaml_moves, yaml_moves


def format_version_conflict(error: VersionConflictError, spec_file: str, api_type: str | None) -> str:
    if api_type in ("proto", "grpc"):
        slot = "the // sanshain-version: marker"
    else:
        slot = "info.version"
    return (
        f"✗ Version conflict: {error.server_message}\n"
        f"  Publish as {error.proposed_version} — update {slot} in {spec_file}"
    )


def etag_for(cache: SanshainCache, key: str, output_file: str) -> str | None:
    """The ETag to send as If-None-Match: none when the output file is gone,
    so the answer is a 200 that writes it again instead of a 304 that leaves it
    missing. None as well when the state file holds something else than an
    ETag for the require: it is fetched again."""
    entry = cache.get_require_entry(key) if os.path.exists(output_file) else None
    etag = entry.get("etag") if isinstance(entry, dict) else None
    return etag if isinstance(etag, str) else None


def warn(text: str) -> None:
    print(f"⚠ {text}")


def set_argument(arg: str) -> tuple[str, str]:
    """argparse type of `--set NAME=value`."""
    try:
        return parse_set(arg)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from e


def resolve_annotations(
    config: SanshainConfig, sets: Iterable[tuple[str, str]] | None, strict: bool
) -> list[dict[str, str]]:
    """The annotations of sanshain.yaml with their placeholders filled from
    --set and SANSHAIN_SET_*. Every entry left out is a warning; under strict
    the first fails the command before any request, also with best effort."""
    annotations, warnings = fill_annotations(config.annotations, dict(sets or []))
    for text in warnings:
        warn(text)
    if strict and warnings:
        raise StrictError(f"strict: {warnings[0]}")
    return annotations


def main() -> None:
    parser = argparse.ArgumentParser(description="Sanshain Conan CLI")
    parser.add_argument("--config", default="sanshain.yaml", help="Path to sanshain.yaml")
    parser.add_argument("--insecure", action="store_true", help="Allow insecure SSL connections")
    parser.add_argument(
        "--ga",
        action="store_true",
        help="Provide as ga (immutable release); default is snapshot, "
        "or ga on a trunk or tag build with autoGa",
    )
    parser.add_argument(
        "--trunk",
        action="store_true",
        help="this build is trunk's: it maintains the main graph (also SANSHAIN_TRUNK=true)",
    )
    parser.add_argument(
        "--tag",
        default=None,
        help="this build belongs to a sanshain-branch — release/hotfix pipelines (also SANSHAIN_TAG)",
    )
    parser.add_argument(
        "--best-effort",
        action="store_true",
        help="turn failed calls, and a missing or broken sanshain.yaml, into warnings and exit 0 "
        "(also SANSHAIN_BEST_EFFORT=true or 1; "
        "bestEffort: true in sanshain.yaml counts for failed calls only)",
    )
    parser.add_argument(
        "--build-url",
        default=None,
        help="where this build ran (also SANSHAIN_BUILD_URL; default: the runner's own variable)",
    )
    parser.add_argument(
        "--change-url",
        default=None,
        help="the pull or merge request behind this build "
        "(SANSHAIN_CHANGE_URL; default: the runner's variable)",
    )
    parser.add_argument(
        "--tickets", default=None, help="ticket ids this build closes, comma-separated (SANSHAIN_TICKETS)"
    )
    parser.add_argument(
        "--note", default=None, help="one line of intent for this provide (also SANSHAIN_NOTE)"
    )
    parser.add_argument(
        "--branch",
        default=None,
        help="the git branch this build was built from (also SANSHAIN_BRANCH; default: the runner's "
        "variable, else the repository's git HEAD)",
    )
    parser.add_argument(
        "--set",
        action="append",
        type=set_argument,
        metavar="NAME=value",
        help="fill the {{NAME}} placeholders of the annotations in sanshain.yaml; "
        "repeatable (also SANSHAIN_SET_NAME)",
    )

    subparsers = parser.add_subparsers(dest="command")

    subparsers.add_parser("provide", help="Upload local spec to Sanshain")
    subparsers.add_parser("require", help="Download required specs from Sanshain")
    subparsers.add_parser(
        "upgrade",
        help="Move the pinned versions in sanshain.yaml to the newest compatible ones; "
        "never commits (needs Service 2.20.0)",
    )
    subparsers.add_parser(
        "compatibility",
        help="Print the compatibility report of the provided specs without providing them "
        "(needs Service 2.22.0)",
    )
    subparsers.add_parser(
        "catalog",
        help="Push the catalogInfo file (Backstage catalog-info.yaml) to Sanshain (needs Service 2.4.0)",
    )

    args = parser.parse_args()

    if not args.command:
        parser.print_help()
        sys.exit(1)

    try:
        # The loaded configuration, for the handler at the end; None until sanshain.yaml is read.
        loaded: SanshainConfig | None = None
        # A missing or broken sanshain.yaml cannot be trusted to say bestEffort,
        # so only the flag and SANSHAIN_BEST_EFFORT decide for it: best effort
        # prints the error, calls nothing and exits 0. Strict is read from the
        # file only, so it never applies here; unknown fields rejected by the
        # strict of a file that otherwise loads always fail.
        outside_best_effort = args.best_effort or env_flag("SANSHAIN_BEST_EFFORT")
        try:
            config = loaded = load_config(args.config, best_effort=outside_best_effort)
        except Exception as e:
            # The cat comes first, also when the config then fails.
            if isinstance(e, ConfigError) and e.unknown_fields:
                for line in puzzled_cat(e.unknown_fields, e.strict):
                    print(line, file=sys.stderr)
                if e.strict:
                    sys.exit(1)
            if not outside_best_effort:
                raise
            print(f"Error: {e}")
            print("Continuing (best effort)")
            return

        if config.unknown_fields:
            for line in puzzled_cat(config.unknown_fields, False):
                print(line, file=sys.stderr)

        if args.best_effort:
            config.best_effort = True
        elif env_flag("SANSHAIN_BEST_EFFORT"):
            config.best_effort = True

        strict = config.strict
        # Every Sanshain-Warning header is printed; under strict it fails the command.
        client = SanshainClient(config.sanshain_url, insecure=args.insecure, on_warning=warn, strict=strict)
        trunk, tag = resolve_stream(args.trunk, args.tag, strict=strict, warn=warn)
        # The git HEAD, the branch's last resort, is read where the command runs: the build's
        # checkout. A path given on the command line never reaches a file read.
        origin = resolve_origin(
            args.build_url,
            args.change_url,
            args.tickets,
            args.note,
            branch=args.branch,
            directory=os.getcwd(),
        )
        # Every entry is filled on every command; the client sends what each call may carry.
        annotations = resolve_annotations(config, args.set, strict)

        if args.command == "catalog":
            config_dir = os.path.dirname(os.path.abspath(args.config))
            try:
                run_catalog(config, client, config_dir, trunk, print, print, annotations=annotations, tag=tag)
            except ConfigError as e:
                print(e)
                sys.exit(1)
            except SanshainError as e:
                if not config.best_effort:
                    print(f"✗ {e}")
                    sys.exit(1)
                print(f"⚠ {e}")
                print("Continuing (best effort)")
            return

        if args.command == "compatibility":
            if not config.service_name:
                if strict:
                    print("serviceName is required (in sanshain.yaml or via environment)")
                    sys.exit(1)
                print(
                    "⚠ No serviceName configured. Skipping compatibility. "
                    "Set strict: true to fail in this case."
                )
                return
            config_dir = os.path.dirname(os.path.abspath(args.config))
            stability = resolve_stability(args.ga, config.auto_ga, stream_declared(args.trunk, args.tag))
            if not run_compatibility(client, config, config_dir, stability):
                sys.exit(1)
            return

        if args.command == "provide":
            if not config.service_name:
                if strict:
                    print("serviceName is required (in sanshain.yaml or via environment)")
                    sys.exit(1)
                print("⚠ No serviceName configured. Skipping provide. Set strict: true to fail in this case.")
                return

            provides = []
            if config.provide:
                provides.append(config.provide)
            provides.extend(config.provides)

            if not provides:
                if strict:
                    print("No 'provide' section in config")
                    sys.exit(1)
                print(
                    "⚠ No provide configuration found in sanshain.yaml. "
                    "Skipping. Set strict: true to fail in this case."
                )
                return

            config_dir = os.path.dirname(os.path.abspath(args.config))
            # The stream is resolved above: autoGa makes a provide GA on a build that declares one.
            stability = resolve_stability(args.ga, config.auto_ga, stream_declared(args.trunk, args.tag))
            provided = False

            def each(step: Callable[..., bool], *step_args: Any) -> bool:
                # One provide or retire. Under best effort its failure is a
                # warning and the next entry still runs, as require does per entry.
                try:
                    return step(*step_args)
                except StrictError:
                    raise
                except Exception as e:
                    if not config.best_effort:
                        raise
                    print(f"Error: {e}")
                    print("Continuing (best effort)")
                    return False

            def do_provide_file(file_path: str, api_type: str | None) -> bool:
                full_path = os.path.join(config_dir, file_path)
                if not os.path.exists(full_path):
                    print(f"File not found: {full_path}")
                    if not config.best_effort:
                        raise SanshainError(f"File not found: {full_path}")
                    return False

                with open(full_path, encoding="utf-8-sig") as f:  # UTF-8, BOM stripped
                    content = f.read()
                effective_type = api_type or "openapi"

                print(f"Providing {effective_type} {config.service_name} (stability: {stability})...")
                try:
                    if effective_type == "openapi":
                        response = client.provide(
                            config.service_name,
                            content,
                            stability,
                            trunk=trunk,
                            tag=tag,
                            origin=origin,
                            annotations=annotations,
                        )
                    elif effective_type == "asyncapi":
                        response = client.provide_asyncapi(
                            config.service_name,
                            content,
                            stability,
                            trunk=trunk,
                            tag=tag,
                            origin=origin,
                            annotations=annotations,
                        )
                    elif effective_type == "proto" or effective_type == "grpc":
                        response = client.provide_proto(
                            config.service_name,
                            content,
                            stability,
                            trunk=trunk,
                            tag=tag,
                            origin=origin,
                            annotations=annotations,
                        )
                    else:
                        raise SanshainError(f"Unknown apiType: {effective_type}")
                except VersionConflictError as e:
                    # Flushed: the report follows on stderr and must not overtake it.
                    print(format_version_conflict(e, full_path, effective_type), flush=True)
                    explain_refusal(
                        client,
                        e,
                        config.service_name,
                        content,
                        effective_type,
                        stability,
                        lambda line: print(line, file=sys.stderr),
                        lambda text: print(f"⚠ {text}", file=sys.stderr),
                    )
                    if not config.best_effort:
                        sys.exit(1)
                    print("Continuing (best effort)")
                    return False

                if response and isinstance(response, dict):
                    changes = response.get("changes", {})
                    version = response.get("version", "?")
                    resp_stability = response.get("stability", stability)
                    inserts = changes.get("inserts", 0)
                    updates = changes.get("updates", 0)
                    deletes = changes.get("deletes", 0)
                    print(
                        f"✓ Provided {version} ({resp_stability}): {inserts} new, "
                        f"{updates} updated, {deletes} deleted endpoints"
                    )
                    # Surface the harvest, or the feature is invisible: a
                    # subscription expecting a field no contract guarantees
                    # would only be discovered later, on the GA provide the
                    # server refuses. Advisories never fail the build — that
                    # 409 is the server's job.
                    for sub in response.get("harvested_subscriptions") or []:
                        line = f"{sub.get('channel', '?')} / {sub.get('message_name', '?')}"
                        owner = sub.get("owner")
                        line += f" <- {owner}" if owner else " <- (no publisher yet)"
                        drift = sub.get("drift")
                        if drift:
                            line += f" — {drift}"
                        marker = "⚠" if drift or not owner else " "
                        print(f"{marker} subscription {line}")
                return True

            def do_retire(api_type: str | None) -> bool:
                family = api_type or "openapi"
                print(f"Retiring {family} for {config.service_name}...")
                try:
                    shed = client.retire(config.service_name, family)
                except SanshainError as e:
                    print(f"✗ {e}")
                    if not config.best_effort:
                        sys.exit(1)
                    print("Continuing (best effort)")
                    return False
                shed = shed or {}
                cleared = shed.get("tag_cleared")
                capability = f": cleared the '{cleared}' capability" if cleared else ""
                print(
                    f"✓ Retired{capability}, closed {shed.get('trunk_pins_closed', 0)} trunk pin(s), "
                    f"released {shed.get('contracts_released', 0)} contract(s). "
                    "History and existing pins are untouched."
                )
                return True

            for p in provides:
                if p.get("retired"):
                    if each(do_retire, p.get("apiType")):
                        provided = True
                    continue
                if "file" in p:
                    if each(do_provide_file, p["file"], p.get("apiType")):
                        provided = True

                # Backward compatibility
                if "openApiFile" in p:
                    if each(do_provide_file, p["openApiFile"], "openapi"):
                        provided = True
                if "asyncApiFile" in p:
                    if each(do_provide_file, p["asyncApiFile"], "asyncapi"):
                        provided = True
                if "protoFile" in p:
                    if each(do_provide_file, p["protoFile"], "proto"):
                        provided = True

            if not provided:
                if strict:
                    print("No specification files found to provide.")
                    sys.exit(1)
                print(
                    "⚠ No specification files found to provide. Skipping. "
                    "Set strict: true to fail in this case."
                )
            else:
                print("Successfully provided.")

        elif args.command == "require":
            if not config.service_name:
                if strict:
                    print("serviceName is required (in sanshain.yaml or via environment)")
                    sys.exit(1)
                print("⚠ No serviceName configured. Skipping require. Set strict: true to fail in this case.")
                return

            if not config.requires:
                if strict:
                    print("No requires configured in sanshain.yaml")
                    sys.exit(1)
                print(
                    "⚠ No requires configured in sanshain.yaml. Skipping. "
                    "Set strict: true to fail in this case."
                )
                return

            cache = SanshainCache()
            requires_hash = config.requires_hash()

            for req in config.requires:
                service_name = req["serviceName"]
                output_dir = req["outputDirectory"]
                endpoints = req["endpoints"]
                version = req["version"]
                api_type = req.get("apiType")
                fmt = req.get("format")
                named_file = req.get("outputFile")

                # Resolve relative to config file location
                config_dir = os.path.dirname(os.path.abspath(args.config))
                output_path = os.path.join(config_dir, output_dir)

                print(
                    f"Requiring {len(endpoints)} endpoints from {service_name} "
                    f"(version: {version}, type: {api_type or 'openapi'})..."
                )
                os.makedirs(output_path, exist_ok=True)

                output_file = os.path.join(output_path, require_file_name(req))

                try:
                    if len(endpoints) > 1:
                        cache_key = SanshainCache.require_bundle_key(
                            service_name, version, fmt, output_dir, named_file
                        )
                        cached_etag = etag_for(cache, cache_key, output_file)

                        result = client.require_bundle(
                            config.service_name,
                            service_name,
                            version,
                            endpoints,
                            api_type,
                            cached_etag,
                            trunk=trunk,
                            tag=tag,
                            fmt=fmt,
                            annotations=annotations,
                            requires_hash=requires_hash,
                        )
                    else:
                        ep = endpoints[0]
                        cache_key = SanshainCache.require_key(
                            service_name, version, ep["method"], ep["path"], fmt, output_dir, named_file
                        )
                        cached_etag = etag_for(cache, cache_key, output_file)

                        result = client.require(
                            config.service_name,
                            service_name,
                            version,
                            ep["path"],
                            ep["method"],
                            api_type,
                            cached_etag,
                            trunk=trunk,
                            tag=tag,
                            fmt=fmt,
                            annotations=annotations,
                            requires_hash=requires_hash,
                        )

                    if result.get("not_modified"):
                        print(f"⏭ {service_name} spec unchanged (304), skipping code generation.")
                        continue

                    # Binary: the server's bytes as they are, no newline translation.
                    with open(output_file, "wb") as f:
                        f.write(result["body"])
                    print(f"Saved to {output_file}")

                    if result.get("etag"):
                        cache.update_require_entry(cache_key, result["etag"])
                        cache.save()

                except StrictError:
                    raise
                except Exception as e:
                    print(f"Error requiring {service_name}: {e}")
                    if not config.best_effort:
                        sys.exit(1)
                    print("Continuing (best effort)")

            # Information, not a warning: a strict build does not fail on it.
            upgrades = client.take_upgrades()
            if upgrades:
                print(ALERT_CAT)
                for upgrade in upgrades:
                    print(upgrade.notice())

        elif args.command == "upgrade":
            run_upgrade(client, config.requires or [], args.config)

    except StrictError as e:
        # Strict beats best-effort: the failed call first, then the strict failure.
        if e.error is not None:
            print(f"✗ {e.error}")
        print(f"✗ {e}")
        sys.exit(1)
    except Exception as e:
        print(f"Error: {e}")
        if loaded is None or not loaded.best_effort:
            sys.exit(1)
        print("Continuing (best effort)")


def spec_files(entry: Mapping[str, Any]) -> list[tuple[str, str | None]]:
    """The spec files of a provide entry with their apiType; none for a retired one."""
    if entry.get("retired"):
        return []
    files: list[tuple[str, str | None]] = []
    if "file" in entry:
        files.append((entry["file"], entry.get("apiType")))
    for key, api_type in (("openApiFile", "openapi"), ("asyncApiFile", "asyncapi"), ("protoFile", "proto")):
        if key in entry:
            files.append((entry[key], api_type))
    return files


def run_compatibility(
    client: SanshainClient, config: SanshainConfig, config_dir: str, stability: str
) -> bool:
    """Print the compatibility report of every provided spec without providing it
    (sancon-1015). False when one would be refused or failed, unless best effort."""
    entries = ([config.provide] if config.provide else []) + list(config.provides)
    ok = True
    for entry in entries:
        for file_path, api_type in spec_files(entry):
            effective_type = api_type or "openapi"
            try:
                full_path = os.path.join(config_dir, file_path)
                if not os.path.exists(full_path):
                    raise SanshainError(f"File not found: {full_path}")
                with open(full_path, encoding="utf-8-sig") as f:  # UTF-8, BOM stripped
                    content = f.read()
                print(f"Compatibility of {effective_type} {config.service_name} (stability: {stability})...")
                report = client.compatibility_report(config.service_name, content, effective_type, stability)
            except StrictError:
                raise
            except (SanshainError, OSError, requests.RequestException) as e:
                print(f"✗ {e}")
                if not config.best_effort:
                    return False
                print("Continuing (best effort)")
                continue
            if report is None:
                # An older service has no report for any spec: one warning, and the command goes on.
                warn(no_report_warning(client.url))
                return ok
            for line in report_lines(report):
                print(line)
            if report.get("accepted") is True:
                version = report.get("version", "?")
                print(f"✓ Would be accepted as {version} ({report.get('stability', stability)})")
                continue
            reason = report.get("message") or report.get("rule") or "refused"
            proposed = report.get("proposed_version")
            print(f"✗ Would be refused: {reason}" + (f" (proposed_version: {proposed})" if proposed else ""))
            if config.best_effort:
                print("Continuing (best effort)")
            else:
                ok = False
    return ok


def run_upgrade(client: SanshainClient, requires: Sequence[Mapping[str, Any]], config_path: str) -> None:
    """Ask the upgrade plan for every require and move sanshain.yaml as text (sancon-1012).
    Never commits."""
    if not requires:
        print("Sanshain: sanshain.yaml has no requires to move.")
        return
    plan = client.upgrade_plan(
        [
            {
                "producername": req["serviceName"],
                "api_type": "proto" if req.get("apiType") == "grpc" else (req.get("apiType") or "openapi"),
                "version": req["version"],
                "endpoints": [{"method": e["method"], "path": e["path"]} for e in req.get("endpoints") or []],
            }
            for req in requires
        ]
    )
    if plan is None:
        print("⚠ Sanshain has no upgrade plan (needs 2.20.0); sanshain.yaml unchanged", file=sys.stderr)
        return
    moves = yaml_moves(plan)
    if not moves:
        print("Sanshain: every require is on its newest compatible version.")
        return
    with open(config_path, encoding="utf-8", newline="") as f:
        text = f.read()
    moved = apply_yaml_moves(text, moves)
    with open(config_path, "w", encoding="utf-8", newline="") as f:
        f.write(moved)
    print(ALERT_CAT)
    for move in moves:
        planned = plan[move.index]
        print(f"{planned.get('producername')} {planned.get('version')} -> {move.version}")
        for e in move.endpoints:
            to = e["replaced_by"]
            print(f"  {e['method']} {e['path']} -> {to['method']} {to['path']}")
    print(f"Sanshain: {config_path} changed; review the diff and commit it.")


if __name__ == "__main__":
    main()
