---
slug: e2e-worker-test-workflow
issue: https://github.com/openrelik/openrelik/issues/232
created: 2026-12-14
by: rgayon (Romain Gayon)
---
# End-to-end test workflow for all workers

## Problem

I just want to have a way to run some reproducible test on a local instance of OpenRelik, that will run a "complete" workflow, trying to use every worker & task possible.

## Proposal

Add a file-loadable end-to-end test workflow, fixture generator, Compose overlay, and runner that exercises the OpenRelik stack and its worker containers together:

- Add a `compose-e2e.yml` overlay on top of `compose.yml` that starts all worker containers without profiles while keeping the default `compose.yml` lightweight for daily development.
- Define the test workflow in OpenRelik's native `spec_json` JSON file format so it can be loaded straight into the API, optionally saved as a workflow template for Runestone, and run by a generic loader.
- Generate synthetic test inputs deterministically on demand (reusing existing repo `test_data/` fixtures where possible, plus a small raw disk image with a minimal container rootfs) instead of committing large binary images to git.
- Target an offline Phase 1 first, covering 21 of 23 worker containers and 35 of 38 registered tasks with no external credentials or services, exercising parallel fan-out, sequential piping, chords, file and task reports, archive extraction, disk mounting, and container inspection.
- Leave the 3 external-service tasks (`worker-llm`, `analyzer-config` LLM analyzer, and `worker-timesketch`) for an optional Phase 2.
- Provide a small CLI runner that checks all required tasks are registered, uploads the fixture bundle, loads any `spec_json` workflow file, polls to completion, and summarizes per-task results and outputs.

## Users

OpenRelik maintainers and contributors verifying releases, checking changes to `server/`, `libs/*`, or worker Dockerfiles against real containers, and developers who want to load and execute a workflow definition from a file against a local stack.

## Open questions

- Should the end-to-end run stay a manual developer and release check initially, or also run in GitHub Actions (for example nightly or on release branches)?
- Should loading a workflow from a `spec_json` file live only in the E2E runner, or also be exposed through `./devctl` or `libs/python-client`?
