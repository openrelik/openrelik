---
slug: latest-images-local-libs
issue: https://github.com/openrelik/openrelik/issues/249
created: 2027-01-01
by: berggren (Johan Berggren)
---
# Build latest Docker images with local monorepo libraries

## Problem

Right now, if you fix a bug or add a feature in a shared library under `libs/` (`common`, `worker-common`, `ai-common`, `python-client`) on `main`, the `:latest` Docker images do not pick up the change. Every Python image (server, MCP server, and all workers under `workers/`) installs these libraries from PyPI using the versions locked in `uv.lock`.

To get a library fix into `:latest` today, someone has to cut a PyPI release and then update `uv.lock` across up to 23 workers just to trigger rebuilds. Meanwhile, library changes targeting the next minor release (such as `0.19.0.dev0`) sit unused in `:latest` deployments until release day.

## Proposal

When CI builds `:latest` images from `main` (including the `latest-staging` worker variants), build each component's existing `Dockerfile` untouched and then add a small CI-only step that installs the local `libs/` packages from the repository into every Python image that uses them (server, mediator, metrics, gcp-importer, MCP server, and all workers).

- Detect which images depend on which library automatically from each component's `pyproject.toml`, and rebuild all affected `:latest` images whenever a library under `libs/` changes on `main`.
- Install each local library along with any new or updated third-party dependencies it declares, and fail the build if a dependency conflicts with a consumer.
- Stamp the short git commit ID onto both the Docker image metadata and the installed Python package version (for example `0.19.0.dev0+g2f2fa08`) so it is always clear which commit a running container has.
- Leave tagged releases (`server-v*`, `mcp-v*`, `worker-*-v*`) untouched so stable releases still build strictly from `uv.lock` and PyPI, standalone `docker build` inside any worker or server folder keeps working as-is, and worker patch releases from `main` keep working.

## Users

Anyone running OpenRelik `:latest` from `main` gets library bug fixes and new features as soon as PRs merge, just by pulling updated images, with no waiting for PyPI releases or lockfile PRs across 23 workers.

Maintainers get real-world testing of upcoming library changes before release day and avoid repetitive lockfile-bump PRs or throwaway `.dev` uploads to PyPI.

## Open questions

- None right now. Remaining build details will be settled during design.
