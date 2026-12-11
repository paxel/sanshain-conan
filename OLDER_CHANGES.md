# Older Changes

This file contains historical changelog entries for sanshain-conan.
For recent changes, see [CHANGELOG.md](CHANGELOG.md).

## [2.8.1] - 2026-12-09

### Fixed

- `upgrade` leaves `sanshain.yaml` as it was when it cannot apply the moves; before, the file was left empty ([sancon-1014](https://github.com/paxel/sanshain-conan/issues/31)).

## [2.8.0] - 2026-12-08

### Added

- A `requires` entry's `outputFile` names the file the require writes inside `outputDirectory` instead of `<serviceName>.yaml` ([sancon-1013](https://github.com/paxel/sanshain-conan/issues/29)).

### Changed

- Two `requires` entries that write the same file are refused when `sanshain.yaml` is read, naming both; before, the later one overwrote the earlier ([sancon-1013](https://github.com/paxel/sanshain-conan/issues/29)).

## [2.7.0] - 2026-12-03

### Added
- The catalog push sends the build's Sanshain tag (`--tag`, `SANSHAIN_TAG`): Sanshain Service 2.20.0 keeps the push in that sanshain-branch instead of the present day; an older service gets the push again without it, with a warning ([sancon-1011](https://github.com/paxel/sanshain-conan/issues/26)).
- A require that Sanshain Service answers with `X-Sanshain-Upgrade` prints the proposal under an alert cat; a strict build does not fail on it ([sancon-1012](https://github.com/paxel/sanshain-conan/issues/27)).
- `sanshain-conan upgrade` moves the pinned versions in `sanshain.yaml` to the newest ones none of the required endpoints breaks in, and a deprecated endpoint to its named replacement; it keeps comments and formatting and commits nothing. Needs Sanshain Service 2.20.0 ([sancon-1012](https://github.com/paxel/sanshain-conan/issues/27)).

## [2.6.0] - 2026-12-02

### Added
- A provide sends the git branch it was built from (`--branch`, `SANSHAIN_BRANCH`, else the CI runner or the repository's git `HEAD`) and the target branch of its pull or merge request ([sancon-1010](https://github.com/paxel/sanshain-conan/issues/24)).
- Every require sends the hash of the `requires` section, so Sanshain Service 2.18.0 numbers the Consumer's require-set versions ([sancon-1010](https://github.com/paxel/sanshain-conan/issues/24)).
- A service before 2.18.0 that refuses the branch or the hash gets the call again without it, with a warning ([sancon-1010](https://github.com/paxel/sanshain-conan/issues/24)).

### Internal
- pyyaml 6.0.3 → 6.0.4, certifi 2026.10.23 → 2026.11.20, charset-normalizer 3.5.2 → 3.5.3 in the lockfile; the declared ranges stay ([sancon-1009](https://github.com/paxel/sanshain-conan/issues/22)).
- ruff 0.17.3 → 0.17.6, types-requests and types-PyYAML to their November stubs, coverage 7.17.2 → 7.17.5 ([sancon-1009](https://github.com/paxel/sanshain-conan/issues/22)).
- Workflow actions: paxel/gates v1.2.0 → v1.4.1, astral-sh/setup-uv v10.3.3 → v10.4.0, ossf/scorecard-action v2.5.0 → v2.6.0, github/codeql-action v4.39.3 → v4.39.5 ([sancon-1009](https://github.com/paxel/sanshain-conan/issues/22)).

## [2.5.1] - 2026-11-20

### Added
- The release on GitHub carries the wheel and the source distribution, the files PyPI holds, with a CycloneDX SBOM of the source, a build provenance attestation and its Sigstore bundle; `gh attestation verify <file> -R paxel/sanshain-conan` checks a download. The files on PyPI carry PyPI's own attestations ([sancon-1005](https://github.com/paxel/sanshain-conan/issues/16)). Apart from the fixes below, the command and the `conanfile.py` helper behave as in 2.5.0.

### Fixed
- An entry of `provides` or `requires` in `sanshain.yaml` that is not a mapping, such as an empty `-`, a `provide` that is not a mapping, and a `provides` or `requires` that is not a list fail as a configuration error naming the place, for example `provides[0]: must be an entry with a file` or `requires must be a list of entries`. They ended in a Python error such as `argument of type 'NoneType' is not iterable`; `load_config` and the `conanfile.py` helper now raise `ConfigError` there. An empty `provides:` or `requires:` holds no entry; it failed the same way ([sancon-1003](https://github.com/paxel/sanshain-conan/issues/14)).
- A `sanshain.yaml` with a value YAML cannot build, such as the date `2001-99-99`, or nested deeper than Python follows, fails with `Failed to parse YAML: <reason>`, as a `ConfigError`; it failed with the bare reason, such as `month must be in 1..12`, as a `ValueError` or `RecursionError` in the helper. With `format: openapi`, such an answer of the service counts as no OpenAPI document and gets the message for that, and a JSON answer nested deeper than Python follows is read as text ([sancon-1003](https://github.com/paxel/sanshain-conan/issues/14)).
- A require state file (`.sanshain-cache/state.json`) that is not text or is nested too deeply counts as empty, and an entry in it that is not an ETag record, such as a number, counts as absent: the endpoint is fetched again and the entry rewritten. Before, every require of that endpoint failed until the file was deleted ([sancon-1003](https://github.com/paxel/sanshain-conan/issues/14)).

## [2.5.0] - 2026-11-10

### Added
- `autoGa: true` in `sanshain.yaml` makes a provide GA whenever the build declares trunk or a tag (CLI and Conan integration); `SANSHAIN_GA=false` keeps such a build a snapshot.
- `annotations` in `sanshain.yaml` travel with provide, require, bundle and catalog push, their `{{NAME}}` placeholders filled from `--set NAME=value` or `SANSHAIN_SET_NAME` (needs Sanshain Service 2.13.0 or later).

### Changed
- A missing or broken `sanshain.yaml` (unreadable, invalid YAML, 1.x fields, failed validation) under `--best-effort` or `SANSHAIN_BEST_EFFORT` prints `Error: <error>` and `Continuing (best effort)` and exits 0 without a call, now without the `Warning loading config:` line and the skip notices that followed it. Such a file's own `bestEffort` does not count, and under best effort a file that does not validate no longer fails over unknown fields because of its own `strict: true`. Without best effort a missing file fails, naming it, as before; the `conanfile.py` helper, which reads only the file's `bestEffort`, always fails on a missing or broken file. The `--best-effort` help says so.

### Fixed
- A failed `require()` in the `conanfile.py` helper with `bestEffort: true` now warns `Sanshain: Continuing (best effort)` and goes on; before, it stopped `conan install` with an `AttributeError` (`output.warn` does not exist in Conan 2).
- A require with `apiType: grpc` is saved as `.proto` (it was `.yaml`) by the CLI and the `conanfile.py` helper, and its bundle sends `api_type: proto`, the spelling the service's contract names.
- Best effort works the same in provide, require and catalog: a failed provide no longer stops the next `provides` entry, in the CLI and in the `conanfile.py` helper's `provide()`, which softened nothing before.
- A `403` on provide or retire names the releaser role only when the service refused for want of it; any other `403`, such as a read-only token's, shows the service's message alone.
- The require ETag cache in `.sanshain-cache/state.json` is kept per output directory: the same endpoint required into two directories is written to both instead of the second getting a `304` and staying empty, and a deleted output file is fetched again instead of being skipped.
- An unknown `requires[].apiType` fails as a configuration error when `sanshain.yaml` is loaded, before any call; it was sent to `/require` as OpenAPI.
- A `sanshain.yaml` that holds no mapping of settings (a plain string, a number, a list) fails naming the file, in the CLI and the `conanfile.py` helper; it failed with a Python `AttributeError` such as `'str' object has no attribute 'get'`.
- `Sanshain(self)` without `config_path` falls back to the recipe's `source_folder` when it has neither an export-sources nor a recipe folder; it named `base_folder`, which Conan 2's `ConanFile` lacks, and failed with an `AttributeError`.
- The build, release and security workflows pin every action to a full commit SHA; they referenced tags and a branch.

## [2.4.0] - 2026-10-25

### Added
- `provide` sends the origin of the build: `--build-url` and `--change-url` default to the runner's own variables on GitHub Actions, GitLab CI and Jenkins (overridden by `SANSHAIN_BUILD_URL` / `SANSHAIN_CHANGE_URL`), plus `--tickets` / `SANSHAIN_TICKETS` and `--note` / `SANSHAIN_NOTE`; the Conan integration reads the environment. Sanshain Service 2.9.0 and later stores it with the version and shows it as "why"; an older service gets the provide without it, with a warning.

## [2.3.0] - 2026-10-19

### Security
- The lock file pins `urllib3` 2.8.0 and `idna` 3.20, closing the advisories the weekly scan reported for the previous pins.

## [2.2.0] - 2026-10-16

### Added
- `catalog` command (`sanshain-conan catalog`, or `Sanshain(self).catalog()` in a conanfile) pushes the Backstage `catalog-info.yaml` named by the new `catalogInfo` field in `sanshain.yaml` to Sanshain. `catalog` requires Sanshain Service 2.4.0; all other commands work with any 2.x service.
- `SANSHAIN_URL` overrides `sanshainUrl` from `sanshain.yaml`, which may then be omitted.
- `format: openapi` on an `apiType: asyncapi` requires entry downloads the AsyncAPI channels as an OpenAPI document; needs Sanshain Service 2.4.0.
- Unknown fields in `sanshain.yaml` (usually typos) are reported by name and ignored; with `strict: true` they fail the command.

### Changed
- The Conan helper resolves relative paths in `sanshain.yaml` (spec files, `outputDirectory`) against the folder `sanshain.yaml` was loaded from, instead of the recipe or export-sources folder.
- Warnings from Sanshain (`Sanshain-Warning` response headers, e.g. for an unknown `--tag` / `SANSHAIN_TAG`) are printed on every call — CLI `⚠ <text>`, Conan helper `output.warning`; with `strict: true` they fail the command with `strict: Sanshain warned: <text>`, also under best-effort.
- Declaring both trunk and tag no longer fails: it warns `trunk and tag are mutually exclusive - this build is recorded in neither` and sends neither; with `strict: true` it fails before any request.
- `catalog`: a file Sanshain cannot read as this project's Component no longer fails the build — it is not recorded, the reason is printed as a warning and the command exits 0; with `strict: true` it fails.
- `SANSHAIN_GA`, `SANSHAIN_TRUNK` and `SANSHAIN_BEST_EFFORT` accept `true` or `1`, trimmed and case-insensitive (`TRUE`, ` true `); any other value is off.

### Fixed
- `require` writes the downloaded spec byte for byte: no newline translation on Windows, and non-ASCII characters are no longer garbled when the server names no charset.
- Spec, config (`sanshain.yaml`) and catalog files are read as UTF-8 regardless of the system locale, and a leading UTF-8 BOM is stripped.

## [2.1.0] - 2026-08-14

### Added
- Installable from PyPI (`pip install sanshain-conan`): import the helper with `from sanshainconan import Sanshain`, and run the CLI as `sanshain-conan`.
- Streams: `--trunk` / `SANSHAIN_TRUNK=true` marks a trunk build, `--tag` / `SANSHAIN_TAG=<branch>` a sanshain-branch build; declaring both fails before any request is sent.
- A `provides` entry with `retired: true` (and only an `apiType`) retires that API family on the next provide.
- Harvested AsyncAPI subscriptions are listed after each provide; those with drift or no publisher yet are warnings.
- A `403` names the `releaser` role or maintainer grant it needs and the snapshot fallback.

### Removed
- The `python_requires = "sanshain-conan/x.y.z"` integration; the package is no longer served from a Conan remote.

### Fixed
- Spec files with Windows (CRLF) line endings no longer cause spurious `409` version conflicts.

## [2.0.0] - 2026-08-03

### Added
- Every provide is a `snapshot` unless the ga switch is set (`--ga` or `SANSHAIN_GA=true`), which publishes it as immutable `ga`.
- A `409` version conflict shows the server's message and the next free version to publish as, naming the spec file to update.
- A failing call against a pre-2.0 server reports that the server must be upgraded.
- Distinct messages for `404` (unknown producer or version) and `410` (version lacks the requested endpoints).
- `--best-effort` and `SANSHAIN_BEST_EFFORT=true` turn failures, including an unreadable `sanshain.yaml`, into warnings.

### Changed
- Requires Sanshain Service 2.x.
- The provided version is read from the spec file (`info.version`, or a `// sanshain-version:` comment for proto).
- Each `requires` entry must pin an exact `version`.
- The provide summary shows the published version and stability.

### Removed
- Branch detection from git and CI variables, and `SANSHAIN_BRANCH`.
- The `branch`, `timeout` and `baseVersion` fields; they are rejected with a migration hint (as is `releaseBranches`).
- The CLI's skip of unchanged spec files on provide.

### Fixed
- The Conan helper's `require()` saves the downloaded specs again.

## [1.4.0] - 2026-04-26

### Changed
- Licensed under the Apache License 2.0 instead of AGPL-3.0; the Conan package includes the `LICENSE` file.

### Fixed
- Calls to the server time out (30 seconds for provides, the configured `timeout` for requires) instead of hanging indefinitely.

## [1.3.0] - 2026-04-25

### Added
- `baseVersion` on a provide entry detects concurrent modifications; the CLI remembers the last provided version and sends it automatically.
- The CLI prints a summary after each provide (version and new, updated and deleted endpoints).
- The CLI skips a provide whose spec file is unchanged since the last provide.
- The CLI skips downloading a required spec that is unchanged since the last run (ETag, `304 Not Modified`); the state is kept in `.sanshain-cache/state.json`.
- `strict: true` makes a missing `serviceName`, `provide` or `requires` configuration fail the command.

### Changed
- Without `strict`, the CLI warns and skips when `serviceName`, `provide` or `requires` is missing instead of failing; `serviceName` is no longer required in `sanshain.yaml`.

## [1.2.0] - 2026-04-23

### Added
- Branch detection for Bitbucket Pipelines, Azure DevOps, Travis CI, CircleCI and Jenkins `BRANCH_NAME`.
- On a detached HEAD the branch is resolved from the branches containing the commit.

### Changed
- Pull and merge request builds use the source branch (GitHub `GITHUB_HEAD_REF`, GitLab `CI_MERGE_REQUEST_SOURCE_BRANCH_NAME`); GitLab branch builds read `CI_COMMIT_BRANCH`.

### Fixed
- Jenkins branch names no longer carry the `origin/` prefix.

## [1.1.0] - 2026-04-22

### Added
- `--insecure` CLI flag allows connections to servers with untrusted TLS certificates.

### Changed
- A failed call reports the server's status and response body.

### Fixed
- Provides and requires always name their API type (`openapi` by default) instead of relying on the server's fallback.
- A provide no longer fails when the server answers with a non-JSON body.

## [1.0.0] - 2026-04-22

### Added
- AsyncAPI and proto support: `provides` list with `file` and `apiType` (`openapi`, `asyncapi`, `proto`), the `asyncApiFile` and `protoFile` shortcuts, and `apiType` on `requires` entries.
- `bestEffort: true` continues past failed provides and requires.

### Changed
- `serviceName` moves from the `provide` section to the top level of `sanshain.yaml`; `clientName` is still accepted.
- Required specs are saved as `<serviceName>.yaml` (`.proto` for proto) instead of `openapi.yaml`.
- The Conan helper's `provide()` fails on a missing spec file instead of only logging it.

## [0.1.1] - 2026-04-21

### Added
- Conan `python_requires` helper `Sanshain` with `provide()` and `require()`.
- CLI `python3 -m sanshainconan.cli provide|require`, reading `sanshain.yaml` (or `--config`).
- Provide uploads an OpenAPI spec; require downloads endpoint snippets, merged into one bundle for several endpoints.
- The branch is detected from `SANSHAIN_BRANCH`, CI variables or git.
- Bearer token authentication via `SANSHAIN_TOKEN`, and gzip-compressed downloads.
