---
slug: latest-images-local-libs
issue: https://github.com/openrelik/openrelik/issues/249
created: 2027-01-01
by: berggren (Johan Berggren)
---
# Design: Build latest Docker images with local monorepo libraries

## Summary

Right now, if you fix a bug or add a feature in a shared library like `worker-common` on `main`, OpenRelik's `:latest` Docker images do not get the change. To run it, someone has to publish a PyPI release and update lockfiles across up to 23 workers just to trigger rebuilds, while upcoming library work for the next release sits unused in `:latest` deployments until release day.

With this change, merging a library update on `main` automatically rebuilds the affected `:latest` (and `latest-staging`) Python images with the new library code from the repository, so a `docker compose pull` picks it up right away:

- Fixes on `main` reach `:latest` automatically without manual PyPI releases or lockfile PRs across 23 workers.
- Deployments following `:latest` exercise upcoming library changes in real use, catching integration bugs before release day.
- Versioned releases (`0.18.x`, `0.19.0`) and standalone `docker build` commands stay strictly pinned to PyPI and `uv.lock`, so stable users and worker patch releases are unaffected.
- Each `:latest` container stamps the short git commit ID onto the installed library version (for example `0.19.0.dev0+g2f2fa08`) so debugging always shows which commit is running.

CI does this by building each component's existing `Dockerfile` untouched, then adding one small CI-only layer that installs the local `libs/` packages automatically discovered from each component's `pyproject.toml`.

## Background

OpenRelik's monorepo contains four internal Python libraries under `libs/` (`openrelik-common`, `openrelik-worker-common`, `openrelik-ai-common`, `openrelik-python-client`) and 28 published Python images across `server/` (4 images), `mcp/` (1 image), and `workers/` (23 workers, plus 2 `latest-staging` variants). Every component's `Dockerfile` builds with its own directory as the Docker build context and runs `uv sync --locked` (or `--frozen`) against PyPI.

Today, `.github/workflows/images.yml` only rebuilds `:latest` images whose own build context changed in a merged PR. Merging a fix in `libs/worker-common/` on `main` triggers zero image rebuilds, and even a subsequent rebuild installs the old PyPI version locked in `uv.lock`. Getting a library fix into `:latest` requires publishing a PyPI release and updating `uv.lock` across up to 23 workers, while next-minor library changes (`0.19.0.dev0`) never run in `:latest` deployments before release day.

Both the local dev stack (`compose.yml`, which bind-mounts `libs/` ahead of the virtualenv on `PYTHONPATH`) and unit tests (`.github/workflows/python-tests.yml`, which tests dependent projects with `--with-editable` on library PRs) already run components against local `libs/`. Published `:latest` images are the remaining gap. The full motivation is recorded in `idea.md` (#249).

## Proposal

For deployers following `:latest` from `main` (and `latest-staging` for `plaso` and `extraction`):

- Merging a PR that edits `libs/<name>/` automatically rebuilds and pushes `:latest` for every Python image that depends on that library.
- Merging a PR that edits a component (for example `workers/strings/src/tasks.py`) also builds its `:latest` image with `main`'s current local `libs/`, so component updates never regress a `:latest` image back to an older PyPI release.
- Inside any `:latest` Python container, `pip list`, `uv pip list`, and `importlib.metadata.version(...)` report `<dev-version>+g<short-sha>` (for example `0.19.0.dev0+g2f2fa08`). The Docker image continues to carry `org.opencontainers.image.revision=<full-sha>` and adds an `org.openrelik.local-libs` OCI label listing the overlaid packages and versions.
- Manual `workflow_dispatch` runs apply the local `libs/` overlay only when triggered on `main` (`github.ref == 'refs/heads/main'`), so maintainers can refresh `:latest` images on demand while manual runs on release branches (such as `release/0.18`) stay strictly PyPI-locked.

Nothing changes for:

- Tagged releases (`server-v*`, `mcp-v*`, `worker-*-v*`) or floating minor tags (`0.18`, `0.19`), which stay strictly pinned to `uv.lock` and PyPI.
- Standalone `docker build` inside `server/`, `mcp/`, or any `workers/<name>/` directory.
- Worker `pyproject.toml` dependency bounds on `main` (`~=0.18.0`), so `0.18.x` worker patch releases from `main` continue to work.
- Web UI images (`openrelik-ui`, `openrelik-web-sunstone`, `openrelik-web-runestone`), which are not Python projects.

There is no UI, server API, or database schema change.

## Technical design

All implementation changes live in CI and build tooling (`.github/workflows/images.yml`, `.github/scripts/images.py`, `.github/images.toml`, and a new CI-only `.github/docker/overlay-libs.Dockerfile`). No existing component `Dockerfile` needs to change.

### 1. Automatic dependency discovery and image selection

Extend `.github/scripts/images.py` to discover monorepo library dependencies directly from `pyproject.toml`:

- Scan `libs/*/pyproject.toml` to build a map from normalized distribution name to library directory (`openrelik-common` -> `libs/common`, `openrelik-worker-common` -> `libs/worker-common`, `openrelik-ai-common` -> `libs/ai-common`, `openrelik-python-client` -> `libs/python-client`).
- For each build entry in `.github/images.toml`, check whether `<context>/pyproject.toml` exists. If it does, parse `[project].dependencies` (using the same requirement-name parsing as `.github/scripts/check-versions.py`) and collect every matching `libs/<name>` directory, resolving transitive `libs/` dependencies if one library ever depends on another.
- In `matrix` mode on `push` to `main` (`--changed`): select an image when any changed file starts with `b["context"] + "/"` or starts with `f"{lib}/"` for any `lib` in that image's discovered dependencies.
- Include the image's full `libs` list and virtualenv path in every `:latest` / `latest-staging` matrix row (both `--changed`, `--all`, and `--only`), whether the triggering diff touched `libs/` or only the component itself.
- In `--tag` (release) mode, or on `workflow_dispatch` runs outside `refs/heads/main`, always emit an empty `libs` list so release and release-branch builds never run the overlay step.

### 2. Virtualenv paths across Python images

The 28 Python images use five virtualenv paths:

| Images | Build context | Virtualenv path | `uv` in final stage |
| --- | --- | --- | --- |
| `openrelik-server` | `server` | `/app/.venv` | No (multi-stage runtime) |
| `openrelik-mediator` | `server` | `/mediator/.venv` | No (multi-stage runtime) |
| `openrelik-metrics` | `server` | `/metrics/.venv` | No (multi-stage runtime) |
| `openrelik-gcp-importer` | `server` | `/importers/gcp/.venv` | No (multi-stage runtime) |
| `openrelik-mcp-server` | `mcp` | `/app/.venv` | Yes |
| All 23 `workers/*` (plus variants) | `workers/<name>` | `/openrelik/.venv` | Yes |

Record `venv` on the five platform and MCP Python entries in `.github/images.toml`, and default `[workers]` to `/openrelik/.venv`. Extend `images.py check` to verify that every image with a `<context>/pyproject.toml` has a resolved `venv` path and that `.github/docker/overlay-libs.Dockerfile` is listed under `[not-published]`.

### 3. Building commit-stamped wheels once per workflow run

Add a `build-libs` job in `.github/workflows/images.yml` that depends on `select` and runs only when at least one selected matrix row has non-empty `libs`:

- Determine the unique set of `libs/<name>` directories referenced by the matrix.
- For each library, copy `libs/<name>` to a temporary directory, append `+g<short-sha>` to `version` in the copied `pyproject.toml` (for example `0.19.0.dev0` -> `0.19.0.dev0+g2f2fa08`), and run `uv build --wheel`. All four libraries use `hatchling` and produce pure-Python `py3-none-any` wheels.
- Upload the built wheels and a small JSON manifest mapping library directory to package name and stamped version as a workflow artifact.

The git working tree is never modified. If a library's `pyproject.toml` already contains a `+` local segment, fail loudly rather than producing an invalid PEP 440 version.

### 4. CI-only overlay build and provenance attestation

In the `build` job of `.github/workflows/images.yml`:

- **Non-overlaid images** (web UI images and all release-tag builds, where `matrix.libs == ''`): run the existing single `docker/build-push-action` step with `push: true` unchanged.
- **Overlaid images** (`:latest` and `latest-staging` Python builds where `matrix.libs != ''`):
  1. Build the component's untouched `Dockerfile` with `docker/build-push-action` using `load: true` and `push: false` to a local tag (for example `openrelik-base:local`), passing `matrix.build_args` (such as `PPA_TRACK=staging`).
  2. Download the wheel artifact and assemble a minimal temporary overlay context containing only the wheels listed in `matrix.libs` plus a `constraints.txt` generated from `<context>/pyproject.toml` containing the component's runtime dependencies excluding the monorepo `libs/*` packages.
  3. Build and push `.github/docker/overlay-libs.Dockerfile` with `docker/build-push-action` (`push: true`, `tags: ${{ matrix.tags }}`, OCI labels including `org.openrelik.local-libs`, and `BASE_IMAGE=openrelik-base:local`).
  4. Run `actions/attest-build-provenance` against the pushed digest from whichever step pushed to GHCR, preserving Sigstore build provenance attestations.

Inside `.github/docker/overlay-libs.Dockerfile`:

- `FROM ${BASE_IMAGE}` preserves the base image's `WORKDIR`, `PATH`, `USER`, `CMD`, and `ENTRYPOINT`.
- Verify `${VENV_PATH}/bin/python` exists so a moved virtualenv in a future Dockerfile fails fast in CI.
- Mount `uv` read-only from a pinned `ghcr.io/astral-sh/uv:<version>` image (`RUN --mount=type=bind,from=...,source=/uv,target=/tmp/uv`) and mount the overlay context read-only (`--mount=type=bind,target=/tmp/overlay`). This avoids installing `uv` into the slim `server`, `mediator`, `metrics`, and `gcp-importer` runtime images and keeps wheel files out of the final image layers. Note that `images.py check` blocks `--mount=type=cache`, not `--mount=type=bind`, and this Dockerfile only runs under Buildx in CI.
- Run `/tmp/uv pip install --python "${VENV_PATH}/bin/python" --constraints /tmp/overlay/constraints.txt --reinstall-package <pkg> ... /tmp/overlay/wheels/*.whl`. Passing `--python` directly into the existing virtualenv preserves `workers/plaso/Dockerfile`'s `--system-site-packages` setup and `UV_PYTHON_DOWNLOADS=never` without downloading another Python.
- Set `ENV UV_NO_SYNC=1`. This is required for `openrelik-mcp-server`, whose `CMD` is `["uv", "run", "src/main.py", "--transport", "http"]`: without `UV_NO_SYNC=1`, `uv run` would re-sync `/app/.venv` against `mcp/uv.lock` at container startup and silently revert `openrelik-python-client` back to PyPI `0.18.0`.
- Run a build-time verification command with `${VENV_PATH}/bin/python` confirming that every overlaid package imports cleanly and `importlib.metadata.version(pkg)` equals its expected `<version>+g<short-sha>`.

### 5. Third-party dependency resolution and conflict checks

Installing the local wheels without `--no-deps` lets `uv pip install` pull in any new third-party package or compatible version bump added to `libs/<name>/pyproject.toml` on `main`. Passing the consumer's non-internal `pyproject.toml` dependencies via `--constraints` ensures that if a library's new dependency requirement conflicts with a consumer's version bounds, `uv pip install` fails the CI build immediately instead of shipping a broken `:latest` image.

After installation, verify installed third-party dependency constraints while excluding expected internal `openrelik-*` specifier mismatches (for example `openrelik-mcp-server` installs itself as a package declaring `openrelik-python-client~=0.18.0`, which intentionally differs from `0.19.0.dev0+g<sha>` on `main`).

### 6. Testing and validation

- Add unit tests for `.github/scripts/images.py` covering automatic dependency discovery from `pyproject.toml`, `--changed` selection on `libs/` edits, inclusion of `libs` on component-only `:latest` rebuilds, empty `libs` on `--tag` release builds, and `images.py check` validation of `venv` paths and `[not-published]`.
- Verify the overlay end-to-end against representative images covering every distinct layout: a slim multi-stage server image (`openrelik-server`), `openrelik-mcp-server` (confirming `uv run` startup keeps the overlaid package), a standard worker (`openrelik-worker-strings`), and `openrelik-worker-plaso` (confirming `--system-site-packages` stays intact).

### 7. No ADR required

This design stays inside `.github/` CI plumbing and imposes no new rules on component Dockerfiles, external workers, or the release process, so no standalone ADR is needed.

## Alternatives considered

- **Publish `.devN` packages to PyPI on every merge to `main`:** Rejected. PyPI filenames are immutable, so every library merge would need a new monotonically increasing version, polluting PyPI. Workers would still not pick them up automatically because Dockerfiles run `uv sync --locked`, and moving `workers/*/pyproject.toml` on `main` onto `0.19.0.devN` would break cutting `0.18.x` worker patch releases from `main`.
- **Edit every component `Dockerfile` to take `libs/` from the repo root:** Rejected. Touches 28 Dockerfiles, must be repeated for every new worker, complicates standalone `docker build` inside component directories, and increases the risk of accidentally leaking local `libs/` into tagged release images.
- **Automate `uv.lock` bump PRs when a library is released to PyPI:** Rejected as the primary solution because it only acts after a PyPI release; it does not deliver `main` fixes or `0.19.0.dev0` library changes to `:latest` before release. It remains an orthogonal option for keeping `uv.lock` fresh after patch releases.
- **Copy raw `libs/` source trees into images and prepend `PYTHONPATH` (like `compose.yml`):** Rejected because it skips any new or bumped third-party dependencies declared in `libs/*/pyproject.toml` and leaves Python package metadata (`importlib.metadata.version`, `pip list`) reporting the stale PyPI `0.18.0` version.

## Risks and open questions

- **CI fan-out on `libs/worker-common/` and `libs/common/` merges:** Changing `libs/worker-common/` triggers 25 worker builds (23 workers plus 2 `latest-staging` variants), and changing `libs/common/` triggers all 29 Python builds (server, mediator, metrics, gcp-importer, plus all workers and variants). Because jobs run in parallel with `fail-fast: false`, wall-clock time is bounded by the slowest worker (`plaso` / `extraction`). Libraries change infrequently, so this is acceptable; adding Buildx GHA caching later is straightforward if build times become noticeable.
- **Runner disk space with two-step `load: true` builds:** Loading a large base image (`plaso`, `capa`, `floss`) into the local Docker daemon on `ubuntu-24.04` runners before building the single overlay layer holds the image locally during that job. One worker builds per runner, so disk usage should fit comfortably, but the largest worker images should be verified during implementation. If disk pressure appears, switching to a Buildx `build-contexts` / local-export handoff avoids loading into the Docker daemon.
- **Multi-architecture images in the future:** `images.yml` currently builds `linux/amd64` only, where `load: true` works directly. If OpenRelik adds `linux/arm64` multi-arch builds later, `load: true` does not support multi-arch manifest lists and the overlay handoff will need to move to a Buildx Bake or ephemeral local registry setup.
- **Early exposure of regressions on `:latest`:** Untested regressions in `libs/` on `main` reach `:latest` deployers immediately. `python-tests.yml` already mitigates this by running every dependent project's unit tests against `libs/` from source on PRs before merge, and tagged releases remain unaffected.
