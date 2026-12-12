# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).


## [2.9.0]

### Added

- A provide the service refuses as a breaking change without a major version, or as a changed GA, prints the compatibility report of the spec: what breaks, and for OpenAPI how to keep v1 on a new endpoint version; command and Conan integration (needs Sanshain Service 2.22.0) ([sancon-1015](https://github.com/paxel/sanshain-conan/issues/33)).
- `sanshain-conan compatibility` prints the compatibility report of the provided specs without providing them, and exits 1 when one would be refused (needs Sanshain Service 2.22.0) ([sancon-1015](https://github.com/paxel/sanshain-conan/issues/33)).

---

Historical changes have been moved to [OLDER_CHANGES.md](OLDER_CHANGES.md).
