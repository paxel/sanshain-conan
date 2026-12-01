# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).


## [2.6.0]

### Added
- A provide sends the git branch it was built from (`--branch`, `SANSHAIN_BRANCH`, else the CI runner or the repository's git `HEAD`) and the target branch of its pull or merge request ([sancon-1010](https://github.com/paxel/sanshain-conan/issues/24)).
- Every require sends the hash of the `requires` section, so Sanshain Service 2.18.0 numbers the Consumer's require-set versions ([sancon-1010](https://github.com/paxel/sanshain-conan/issues/24)).
- A service before 2.18.0 that refuses the branch or the hash gets the call again without it, with a warning ([sancon-1010](https://github.com/paxel/sanshain-conan/issues/24)).

### Internal
- pyyaml 6.0.3 → 6.0.4, certifi 2026.10.23 → 2026.11.20, charset-normalizer 3.5.2 → 3.5.3 in the lockfile; the declared ranges stay ([sancon-1009](https://github.com/paxel/sanshain-conan/issues/22)).
- ruff 0.17.3 → 0.17.6, types-requests and types-PyYAML to their November stubs, coverage 7.17.2 → 7.17.5 ([sancon-1009](https://github.com/paxel/sanshain-conan/issues/22)).
- Workflow actions: paxel/gates v1.2.0 → v1.4.1, astral-sh/setup-uv v10.3.3 → v10.4.0, ossf/scorecard-action v2.5.0 → v2.6.0, github/codeql-action v4.39.3 → v4.39.5 ([sancon-1009](https://github.com/paxel/sanshain-conan/issues/22)).

---

Historical changes have been moved to [OLDER_CHANGES.md](OLDER_CHANGES.md).
