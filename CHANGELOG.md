# Changelog

All notable changes to OpenRelik are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/),
and this project adheres to [Semantic Versioning](https://semver.org/).

## [worker-common-v0.18.1] - 2026-12-28

Patch release for `openrelik-worker-common` fixing NBD device handling, unformatted image detection, and password-cracking session isolation.

### Libraries
- Check `/sys/block/nbd*` kernel state before selecting an NBD device, poll sysfs readiness on attach and cleanup on disconnect, and fail over across remaining `/dev/nbd*` slots when `qemu-nbd` or `fdisk` fails on a broken device (`openrelik-worker-common`, #239).
- Renew NBD Redis locks in a background daemon thread during long mounts and warn instead of raising on `RedisError` during lock release (`openrelik-worker-common`, #112).
- Return `""` from `BlockDevice._get_fstype()` when `blkid` exits with code 2 on an existing device path so unformatted images and partitions warn instead of raising `RuntimeError` (`openrelik-worker-common`, #201).
- Isolate per-call temp directories, hashcat potfiles and sessions, and `~/.john/john.pot` locking in `bruteforce_password_hashes()` (`openrelik-worker-common`, #230).
- Avoid hardcoding `/dev/loop0` and isolate per-test device teardown in `mount_utils` tests (`openrelik-worker-common`, #208).

## [0.18.0] - 2026-11-08

Initial release consolidating OpenRelik into a unified monorepo.

### Server
- Added case folders with cursor-based pagination and sorting.
- Switched file hashing to Celery background task processing with configurable size limits.
- Added OIDC provider support (Keycloak, Okta, Auth0) and Google Cloud IAP integration.
- Added markdown rendering in file previews.
- Migrated server build and dependency management from Poetry to uv.

### Web UI
- Added automatic redirection to login when unauthenticated.
- Updated package and Vite build configurations.

### Workers
- Standardized all first-party workers to 0.18.0.
- Raised minimum Python version requirement to Python 3.12 across all workers.

### Libraries
- Published `openrelik-common`, `openrelik-ai-common`, `openrelik-worker-common`, and `openrelik-python-client` to PyPI with trusted publishing.
