---
slug: e2e-worker-test-workflow
issue: https://github.com/openrelik/openrelik/issues/232
created: 2026-12-15
by: rgayon (Romain Gayon)
---
# Research: End-to-end test workflow for all workers

Notes from auditing the server, mediator, Celery workflow canvas, all 23 workers (38 registered tasks), `devctl`, and test fixtures to design a reproducible local end-to-end test workflow.

## What I wanted to know

1. What workflow JSON format does OpenRelik already accept, and how does the server dispatch parallel, chained, and chord tasks?
2. How can a single workflow exercise 21 heterogeneous workers without sending incompatible input files to workers that lack `COMPATIBLE_INPUTS` filtering?
3. How do local authentication, CSRF protection, file upload, and workflow completion polling actually behave against the server API?
4. How can we build a small, deterministic disk image and container rootfs fixture without requiring `root` or committing large binaries to git?
5. How do we ensure containers affected by code, dependency, or Dockerfile changes are rebuilt before running an E2E check without slowing down daily development?
6. Which existing bugs block an all-worker E2E run?

## What I found

### 1. Workflow `spec_json`, Celery canvas, and polling semantics

- Workflow specs live in `spec_json` and are parsed by `create_workflow_signature()` (`server/src/lib/workflow_utils.py:150-276`):
  - Root structure is `{"workflow": {"type": "chain", "isRoot": true, "tasks": [...]}}`.
  - `"chain"` with multiple children becomes `celery_group` (parallel fan-out); with one child it becomes `celery_chain` (`workflow_utils.py:196-221`).
  - `"chord"` dispatches `"tasks"` in parallel and passes all their results to `"callback"` (`workflow_utils.py:223-239`).
  - `"task"` nodes validate `task_name` against `get_registered_tasks(celery_app)` (`workflow_utils.py:98-112`), convert `task_config` (`list[dict]`) into `{option["name"]: option.get("value")}` (`workflow_utils.py:118-121`), and mutate `task_data["uuid"]` in place with a fresh server-generated `uuid4().hex` (`workflow_utils.py:114-115, 428-434`).
  - Line 245 checks `if task_data["tasks"]:` directly (not `.get()`), so every `"task"` node must include `"tasks": []`.
- Workflows load cleanly through existing endpoints in `server/src/api/v1/workflows.py`:
  - `POST /api/v1/folders/{folder_id}/workflows/` (line 107) creates an empty workflow attached to `file_ids`.
  - `PATCH /api/v1/folders/{folder_id}/workflows/{workflow_id}` (line 219) accepts `UPDATABLE_WORKFLOW_FIELDS = {"display_name", "description", "spec_json"}` (line 56).
  - `POST /api/v1/workflows/templates/` (lines 474-510) creates a reusable `WorkflowTemplate` from an existing `workflow_id`, replacing UUIDs with `"PLACEHOLDER"`, so any loaded `spec_json` can also be saved for Runestone.
  - `POST /api/v1/folders/{folder_id}/workflows/{workflow_id}/run/` (line 358) accepts `{"workflow_spec": spec}` and starts execution.
- Polling pitfall found in `GET /api/v1/folders/{folder_id}/workflows/{workflow_id}/status` (`server/src/api/v1/workflows.py:394-433`):
  - That endpoint scans `workflow.tasks` as a flat list. If an upstream task in a chain or chord header fails, Celery never runs its downstream tasks, leaving their DB `status_short` as `"PENDING"` forever. Because `"PENDING"` is not in `TERMINAL_TASK_STATES`, `/status` reports `"RUNNING"` indefinitely.
  - `summarize_workflow_tasks()` (`server/src/lib/workflow_utils.py:458-676`, exposed via `GET /api/v1/workflows/active`) solves this by walking `spec_json` and marking tasks downstream of a failure as `"skipped"`. The E2E runner must do the same DAG-aware check against `GET /api/v1/folders/{folder_id}/workflows/{workflow_id}` (`spec_json` + `tasks`) so an upstream failure finishes promptly instead of hanging until timeout.

### 2. Authentication, CSRF, and file upload

- Local dev stacks seed user `dev` / `dev` (`compose.yml:126-141`).
- `POST /auth/local` (`server/src/auth/local.py:20-78`) accepts form-encoded `username` and `password` (`OAuth2PasswordRequestForm`) and sets three `httponly` cookies (`refresh_token`, `access_token`, `csrf_token`) with JWT audience `"browser-client"`.
- For `"browser-client"`, `verify_csrf()` (`server/src/auth/common.py:169-211`) requires an `X-CSRF-Token` header matching the `csrf_token` cookie on every non-GET request (`POST`, `PATCH`, `DELETE`). On `401`, `GET /auth/refresh` (`common.py:300-361`) rotates both `access_token` and `csrf_token` cookies.
- API key auth sends `x-openrelik-refresh-token` to `GET /auth/refresh` to obtain `new_access_token` (`aud="api-client"`), sent in `x-openrelik-access-token` with no CSRF header required. `get_current_user()` (`common.py:238-239`) rejects any request that includes both cookies and auth headers.
- `libs/python-client/openrelik_api_client/api_client.py:115-174` (`TokenRefreshSession`) only supports `x-openrelik-refresh-token` header auth, and `workflows.py:27-55` (`create_workflow`) does not take raw `spec_json`. A standalone runner in `e2e/run.py` using its own small HTTP client cleanly handles both local `dev`/`dev` (cookie + `X-CSRF-Token` + refresh) and `--api-key` without changing `libs/python-client`'s published API.
- File upload uses chunked multipart POST to `POST /api/v1/files/upload` (`server/src/api/v1/files.py:328`; reference client in `libs/python-client/openrelik_api_client/files.py:108-188`), and root folder creation uses `POST /api/v1/folders/` (`server/src/api/v1/folders.py:311`).
- Preflight worker availability check uses `GET /api/v1/taskqueue/tasks/registered` (`server/src/api/v1/taskqueue.py:35-37`), which returns every task currently registered by online workers.

### 3. Input routing and 23-worker / 38-task audit

- `run_workflow()` (`server/src/lib/workflow_utils.py:404-415`) passes all `workflow.files` to every top-level task. Chained child tasks receive only their parent's `output_files` via `get_input_files(pipe_result, ...)` (`libs/worker-common/openrelik_worker_common/task_utils.py:34-87`), and chord callbacks receive the concatenated `output_files` of all header tasks (`task_utils.py:77-82`).
- `COMPATIBLE_INPUTS` filtering happens inside workers (`task_utils.py:192-232`), not on the server, and several workers accept any input file without filtering. Uploading one archive (`e2e-evidence.zip`) and placing top-level `openrelik-worker-extraction.tasks.extract_archive` nodes (`workers/extraction/src/archives.py:31-79`) with targeted `file_filter` globs and `register_in_db: false` routes each fixture only to its matching downstream workers inside a single `spec_json` workflow.
- Full inventory across `workers/` (23 workers, 38 registered tasks):
  - **Phase 1 (offline, no external services): 21 workers, 35 tasks**
    1. `worker-analyzer-config` (5/6 tasks): `jenkins_config_analyser`, `jupyter_config_analyzer`, `redis_config_analyzer`, `sshd_config_analyzer`, `tomcat_config_analyzer` (each filters by `compatible_inputs.filenames`; `llm_analyzer` deferred to Phase 2).
    2. `worker-analyzer-logs` (2/2): `ssh_analyzer`, `log_discovery` (reuses `workers/analyzer-logs/test_data/secure.1`).
    3. `worker-bulkextractor` (1/1): `bulkextractor` (`options: "-x all -e email"` on synthetic `bulk_input.txt`).
    4. `worker-capa` (1/1): `capa` (reuses 16 KB ELF `workers/entropy/test_data/hello.bin`).
    5. `worker-chromecreds` (1/1): `analyse` (reuses `workers/chromecreds/test_data/test_login_data.sqlite`).
    6. `worker-cloud-logs` (1/1): `gcp` (reuses `workers/cloud-logs/test_data/sample_gcp_log.jsonl`, chains into `duckdb`).
    7. `worker-containers` (4/4): `container_list`, `container_drift`, `container_export` (`export_archive: true`), `container_file_extract` (`container_ids`, `file_paths: "/etc/hostname"`).
    8. `worker-dfindexeddb` (2/2): `indexeddb` (`browser_type: "firefox"`, `output_format: "JSONL"` on synthetic `firefox_idb.sqlite`), `leveldb` (`record_type: "records"`, `output_format: "JSONL"` on synthetic `000001.ldb`).
    9. `worker-duckdb` (1/1): `jsonl_to_parquet` (`compression: "zstd"`, chained from `cloud-logs`, `indx`, and `plaso.psort`).
    10. `worker-entropy` (1/1): `entropy` (`entropy-threshold: "7.0"`, `max-filesize: "100"`, reuses `hello-upx.bin`, `hello.bin`, `random.1k`).
    11. `worker-exif` (1/1): `extract_exif` (`json_output: true`, synthetic `sample.jpg` with EXIF IFD).
    12. `worker-extraction` (3/3): `extract_archive` (fan-out routers), `image_export` (`filenames: "sshd_config"`), `extract_files` (`extract_full_file_paths: "/etc/ssh/sshd_config"`).
    13. `worker-floss` (1/1): `floss` (reuses `hello.bin`, feeds chord callback into `grep`).
    14. `worker-grep` (2/2): `grep` (chord callback from `strings` + `floss`), `ugrep` (chained from `strings` UTF16LE).
    15. `worker-hasher` (1/1): `calculate_ssdeep_hash` (reuses `hello.bin`, >4 KB minimum ssdeep block threshold).
    16. `worker-indx` (1/1): `parse` (synthetic 4 KB NTFS `$I30` + slack modeled on `workers/indx/tests/test_parser.py`, chains into `duckdb`).
    17. `worker-os-creds` (2/2): `linux_analyzer` (synthetic fast-crack `shadow`), `windows_analyzer` (reuses `SAM` and `SYSTEM` from `workers/os-creds/test_data/`, extracted together so they share `output_path` and `dirname(original_path)`).
    18. `worker-photorec` (1/1): `photorec_carve` (`file_formats: "jpg,txt"`, `wholespace: true`, `max_files: "20"` on `e2e-disk.raw`).
    19. `worker-plaso` (2/2): `log2timeline` (`parsers: "syslog,filestat"` on `e2e-disk.raw`), `psort` (`output_format: "json_line"`, chains into `duckdb`).
    20. `worker-strings` (1/1): `strings` (ASCII inside chord with `floss`; UTF16LE chaining into `ugrep`).
    21. `worker-yara` (1/1): `yara-scan` (reuses `workers/yara/test_data/test_input.txt` with inline `Manual Yara rules`, `mount_disk_images: false`).
  - **Phase 2 (deferred, external services): 2 workers + 1 task (3 tasks total)**
    - `worker-llm`: `openrelik-worker-llm.tasks.prompt`
    - `worker-analyzer-config`: `openrelik-worker-analyzer-config.tasks.llm_analyzer`
    - `worker-timesketch`: `openrelik-worker-timesketch.tasks.upload`

### 4. Disk image and container rootfs fixture

- `BlockDevice.MIN_PARTITION_SIZE_BYTES` defaults to `100 * 1024 * 1024` (100 MiB) in `libs/worker-common/openrelik_worker_common/mount_utils.py:57`. While `workers/containers` passes `max_mountpath_size=11` (`container_list.py:128`, `container_drift.py:131`, `container_file_extract.py:190`), it keeps the default 100 MiB `min_partition_size`.
- Creating a 110 MiB sparse unpartitioned ext4 image (`e2e-disk.raw`) works in two ways:
  - `BlockDevice._select_partitions_to_mount()` (`mount_utils.py:653-656`) mounts an unpartitioned block device directly when `self.partitions` is empty and `blkid` reports `ext4`, and the 110 MiB size stays above the 100 MiB threshold even if partitioned later.
  - `mke2fs -t ext4 -d <staging_dir> <image> 110M` builds the ext4 image without `root` or loop mounting on the host, and compresses to under 1 MiB inside `e2e-evidence.zip`. On Debian/Ubuntu hosts, `mke2fs` lives at `/sbin/mke2fs` or `/usr/sbin/mke2fs` which may not be on a non-root `PATH`, so `build_fixtures.py` must search `PATH`, `/sbin`, and `/usr/sbin`.
- Container fixture requirements for `worker-containers`:
  - `container_root_exists()` (`workers/containers/src/utils.py:160-198`) requires `var/lib/docker` or `var/lib/containerd` (resolved safely inside the mountpoint) containing `containers` or `io.containerd.content.v1.content`.
  - `container-explorer` (`/opt/container-explorer/bin/ce`, built from `CE_REF=7189cf9eabc12fc2cc5509f803751652fba07be1` in `workers/containers/Dockerfile:4-11`) inspects Docker `overlay2` metadata (`containers/<id>/config.v2.json`, `image/overlay2/layerdb/`, `overlay2/<cache-id>/{diff,link,lower,merged}`, `image/overlay2/imagedb/`) or containerd BoltDB metadata (`io.containerd.metadata.v1.bolt/meta.db` + `io.containerd.snapshotter.v1.overlayfs/`).
  - Using Docker `overlay2` JSON/directory structure avoids needing a BoltDB binary writer in Python: pure JSON + small text files staged into `<staging_dir>/var/lib/docker/` with one deterministic container ID (fixed 64-hex string), one read-only base layer containing `/etc/hostname`, and one upper `diff` layer containing an added/modified file so `container_list`, `container_drift`, `container_export`, and `container_file_extract` all succeed and produce non-empty outputs. (Exact `ce` schema expectations should be verified directly against the built `worker-containers` container during implementation.)
- Dead end noted: an earlier local branch added `libgpgme11t64` to `workers/containers/Dockerfile` for an old prebuilt `ce` binary. Upstream commit `3144d43` (PR `#149`) switched to building `ce` from source with `-tags "exclude_graphdriver_btrfs containers_image_openpgp"`, removing the `gpgme` link dependency. No change to `workers/containers/Dockerfile` is needed on `main`.

### 5. Compose overlay and rebuilding affected containers

- `compose.yml` defines 9 workers: `worker-strings` always-on (`compose.yml:383`) and 8 behind profiles (`grep`, `exif`, `plaso`, `extraction`, `capa`, `duckdb`, `yara`, `analyzer-config` at lines 403-562), plus profiled `gcs-importer` and `mcp-server`.
- `compose-e2e.yml` overlays `compose.yml` (`docker compose -f compose.yml -f compose-e2e.yml up`): it clears `profiles: !reset []` on the 8 profiled workers and defines the remaining 14 workers without profiles, keeping `compose.yml` lightweight for daily dev and leaving `gcs-importer` and `mcp-server` profiled. `worker-containers` requires `privileged: true` and `/dev:/dev` for `BlockDevice` loop mounts and overlay mounts.
- Keeping containers in sync with code and library changes:
  - Source directories (`server/src`, `workers/<name>/src`) and `libs/*` are bind-mounted read-only (`compose.yml:20-30`) with `uvicorn --reload` and `dev/tools/reload/reload.py`, so pure Python edits take effect live.
  - However, every production `Dockerfile` (`server/Dockerfile`, `server/src/{mediator,metrics}/Dockerfile`, `workers/*/Dockerfile`) builds with `context: ./server` or `context: ./workers/<name>` and installs the published PyPI versions of `openrelik-common`, `openrelik-ai-common`, and `openrelik-worker-common` pinned in `uv.lock`. Docker's normal `compose build` never sees `libs/*`:
    - If a developer adds or upgrades a dependency in `libs/*/pyproject.toml` (or updates package metadata/packaging), the bind-mounted `.py` files fail with `ModuleNotFoundError` because the container's `.venv` still has the older PyPI release.
    - All 27 Python containers share a uniform virtualenv layout (`server`/`migrate` -> `/app/.venv`, `mediator` -> `/mediator/.venv`, `metrics` -> `/metrics/.venv`, all 23 `worker-*` -> `/openrelik/.venv`), and every image puts its `.venv/bin` first on `PATH` so `command -v python` resolves directly to that virtualenv's Python.
  - Dependency graph discovered from `pyproject.toml` files (matching `.github/workflows/python-tests.yml:70-78`):
    - `openrelik-common` (`libs/common`): `server` (`server`, `migrate`, `mediator`, `metrics`) and all 23 workers.
    - `openrelik-ai-common` (`libs/ai-common`): `server` (`server`, `migrate`, `mediator`, `metrics`), `worker-analyzer-config`, and `worker-llm`.
    - `openrelik-worker-common` (`libs/worker-common`): all 23 workers.
    - `openrelik-python-client` (`libs/python-client`): `mcp` (profiled, not part of default E2E).
  - Two-stage BuildKit build orchestrated by `./devctl e2e` (with zero edits to production Dockerfiles):
    1. Build base images from `compose.yml` + `compose-e2e.yml` (`<project>-<service>:e2e-base` for Python services that depend on `libs/*`): BuildKit cache-hits unchanged services in under a second and rebuilds any service whose own `Dockerfile`, `pyproject.toml`, `uv.lock`, `package.json`, or build context changed (handling branch switches and pulls reliably, unlike `git diff`).
    2. For each Python service whose `pyproject.toml` depends on one or more local `libs/*` (computed dynamically, including transitive `libs/*` dependencies), layer a thin overlay image onto `:e2e-base` using BuildKit `--build-context` for ONLY that service's required `libs/*` (`pyproject.toml`, `README.md`, `LICENSE`, and package directory), running `uv pip install --python "$(command -v python)" --no-cache` to install the local library version and its dependencies directly into the container's `.venv`, tagged as `<project>-<service>:latest`.
    3. Start/reconcile with `docker compose -f compose.yml -f compose-e2e.yml up --no-build --detach --wait --remove-orphans`, recreating only containers whose base image or local-library overlay image digest changed.
  - Because each service's overlay only receives its own required `libs/*` contexts, editing `libs/ai-common` rebuilds only the ~3s overlay layer for `server`, `migrate`, `mediator`, `metrics`, `worker-analyzer-config`, and `worker-llm` while the other 21 workers cache-hit; editing `libs/worker-common` rebuilds only the workers' overlay layer without re-running `apt-get`, `plaso`, `capa`, or Go `ce` builds.
  - Right now `dev/tools/devctl/src/devctl/stacks.py:45-131` only knows about `compose.yml` and makes `--build` opt-in (`-b`). Adding `./devctl e2e` (`up` and `run`, building by default with `--no-build` to skip) and letting `./devctl stack logs` / `restart` include `-f compose-e2e.yml` when present solves both service and library rebuilds cleanly while keeping `e2e/run.py` completely standalone.

### 6. Forensic and safety considerations

- Evidence integrity: `BlockDevice` mounts images read-only (`losetup --read-only` at `mount_utils.py:244`, `mount -o ro,noload` at `mount_utils.py:708`). The E2E suite uses only synthetic data and existing public repo `test_data/` fixtures, never case data, customer names, or real credentials.
- Provenance: every worker task runs through real Celery dispatch and `mediator.py`, exercising `source_file_id` linkage, output file hashing, and task/file report persistence in PostgreSQL.
- Reproducibility and footprint: generating `e2e-evidence.zip` and `e2e-disk.raw` on demand avoids bloating git history with binary disk images. Fixed file contents and deterministic container IDs make assertions repeatable across runs.
- Sensitive data: synthetic password hashes (`shadow`, `config.xml`, `SAM`/`SYSTEM` from `test_data/`) are weak test-only values so `os-creds` and `analyzer-config` crack them within seconds.

### 7. Upstream bugs surfaced during the audit

All 12 bugs uncovered while auditing the 23 workers were filed and merged upstream on 2026-12-14:

- `#42` / PR `#220` (`workers/extraction/src/extractfiles.py`): read `extract_full_file_paths` with `file_paths` fallback, guard `task_config=None`.
- `#209` / PR `#221` (`workers/chromecreds/src/tasks.py`): return `task_report` as a dict instead of a 1-element list.
- `#210` / PR `#222` (`workers/entropy/src/tasks.py`): cast string config numbers to `float`, fix `TASK_METADATA`, guard `task_config=None`.
- `#211` / PR `#223` (`workers/strings/src/tasks.py`): respect falsy encoding checkboxes, set default `value: True` on `UTF16LE`/`ASCII`, guard `task_config=None`.
- `#212` / PR `#224` (`workers/grep/src/task_ugrep.py`): read `invert_match` instead of `invert-match`.
- `#213` / PR `#225` (`workers/cloud-logs`): reset `self._log_record` per entry in `GoogleCloudLog.process_log_entry()`, guard `task_config=None`.
- `#214` / PR `#226` (`workers/analyzer-logs`): add missing `continue` after `.gz` parsing in `ssh_analyzer.py`, guard `task_config=None`.
- `#215` / PR `#227` (`workers/analyzer-config`): keep 300s default hashcat timeout and skip bruteforce when no credentials exist in `jenkins_analyzer.py`.
- `#216` / PR `#228` (`workers/os-creds`): set `report.priority` instead of local `priority` in `linux_analyzer.py`.
- `#217` / PR `#229` (`workers/os-creds`): per-call `TemporaryDirectory` for `secretsdump` outputs and fix `{cmd:s}` list format crash in `windows_analyzer.py`.
- `#218` / PR `#230` (`libs/worker-common`): per-call temp dir, unique hashcat sessions/potfile, and `fcntl.flock` + cleanup around `john` in `password_utils.py`.
- `#219` / PR `#231` (`workers/containers`): `try/finally` unmount with `os.path.ismount` guard in `container_file_extract.py`, guard `task_config=None` in `container_export.py`.

### 8. Runner placement trade-offs

- Standalone `e2e/run.py` (chosen for workflow loading): self-contained, supports both local `dev`/`dev` login and `--api-key`, works against any OpenRelik server URL, avoids changing the published `openrelik-python-client` package. Putting `e2e/pyproject.toml` + `e2e/uv.lock` (with `requests`, and `pytest` + `pytest-cov` in `[dependency-groups] dev`) lets `.github/workflows/python-tests.yml:54` automatically run `e2e/` unit tests on PRs without modifying `.github/scripts/check-versions.py` (which only checks `server/`, `web/*/`, `libs/*/`, `mcp/`, and `workers/*/`).
- Thin `./devctl e2e` wrapper (chosen for local stack lifecycle): handles `compose.yml` + `compose-e2e.yml` with `--build` by default so affected containers rebuild automatically, resolves `-w <worktree>` ports and credentials from `.env`, and delegates execution to `e2e/run.py`.
- Extending `libs/python-client` (`WorkflowsAPI.create_workflow_from_spec`, local password login): deferred to a separate idea if external users want programmatic `spec_json` loading.

## Open questions (resolved vs deferred)

- Resolved for this spec:
  - Scope is manual developer and release verification (no GitHub Actions workflow in this spec).
  - Workflow loading stays self-contained in `e2e/run.py`, paired with a thin `./devctl e2e` command to rebuild affected containers and target checkout/worktree stacks.
- Deferred to Phase 2:
  - Whether the 3 external-service tasks (`worker-llm`, `analyzer-config.llm_analyzer`, `worker-timesketch`) should run against lightweight local mock HTTP servers in `compose-e2e.yml` or only when real endpoints and credentials are configured.

## Sources

- `server/src/lib/workflow_utils.py:76-676` (`get_task_signature`, `create_workflow_signature`, `run_workflow`, `summarize_workflow_tasks`)
- `server/src/api/v1/workflows.py:56, 107-510, 687-752` (workflow CRUD, run, status, templates, active summary)
- `server/src/api/v1/taskqueue.py:35-37` (`GET /api/v1/taskqueue/tasks/registered`)
- `server/src/api/v1/folders.py:311`, `server/src/api/v1/files.py:328` (folder creation, chunked file upload)
- `server/src/auth/local.py:20-78`, `server/src/auth/common.py:169-362` (local cookie auth, `X-CSRF-Token`, refresh, header vs cookie mutual exclusion)
- `libs/python-client/openrelik_api_client/api_client.py:115-174`, `files.py:108-188`, `workflows.py:27-160`
- `libs/worker-common/openrelik_worker_common/task_utils.py:34-232`, `mount_utils.py:57, 238-246, 653-656, 707-708`
- `workers/extraction/src/archives.py:31-79`, `workers/photorec/src/tasks.py:34-69`, `workers/dfindexeddb/src/{indexeddb,leveldb}.py`
- `workers/containers/Dockerfile:1-37` (commit `3144d43`), `workers/containers/src/{utils,container_list,container_drift,container_export,container_file_extract}.py`
- `compose.yml:20-30, 383-562`, `dev/tools/devctl/src/devctl/{cli,stacks,checkout}.py`
- Merged upstream bugfix PRs: `#220`–`#231` (fixing `#42`, `#209`–`#219`)
