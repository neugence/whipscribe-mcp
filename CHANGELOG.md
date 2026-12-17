# Changelog

All notable changes to this project are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed
- `transcribe_url` / `transcribe_file` no longer answer `rate_limited` for a recording that was accepted. The status loop read every 3 s, which is 20 requests a minute against a free key's 10; the refusal ended the call although the recording finished. The loop now reads every 7 s by default (`WHIPSCRIBE_MCP_POLL_INTERVAL_SECONDS`), waits longer after a refused or lost read (doubling, to 15 s), and at the deadline returns the job id with its last known status.

### Changed
- Registry entry (`server.json` 0.1.6, schema 2025-12-11) lists the hosted server `https://whipscribe.com/mcp` under `remotes`; the PyPI package stays 0.1.5.
- README: packs start at $4 for 300 minutes ($18 / 3,000, $32 / 6,000 with API access); support contact is the whipscribe.com address; hosted-server section.
- `manifest.json`: pins 0.1.5 and passes `WHIPSCRIBE_API_KEY` (it pinned 0.1.2 and set variables the server does not read).
- `glama.json` for the Glama ownership claim.

## [0.1.5] — 2026-10-05

### Fixed
- Fresh installs crashed at start (`'Server' object has no attribute 'list_tools'`) once the `mcp` library published 2.x. The dependency is now `mcp>=1.0.0,<2`.

## [0.1.4] — 2026-09-28

### Added
- `server.json` and the `mcp-name` line for the official MCP Registry listing (`io.github.neugence/whipscribe-mcp`).

## [0.1.3] — 2026-04-26

### Added
- `transcribe_urls_batch` tool — submit up to 20 URLs (YouTube, podcast, direct
  media) in a single call. All jobs run concurrently; the tool returns when every
  job is done or failed. Per-URL failures are captured in the result list without
  aborting the batch. Designed for playlist / second-brain workflows where you
  want to hand Claude a list of videos and get all transcripts at once.

## [0.1.2] — 2026-04-23

### Added
- One-time per-process startup telemetry ping. The server now emits a
  `tool="_startup"` event to the existing telemetry endpoint when the
  stdio server begins serving. This lets the usage dashboard separate
  "server booted" from "user called a tool", which is useful when a user
  wires the server into their MCP host but has not yet issued a
  transcription request.
- Same privacy contract as the per-tool emit: opt-out via
  `WHIPSCRIBE_MCP_TELEMETRY=0`, fire-and-forget, 2-second timeout,
  silent on failure, no URLs / file paths / API keys / transcript content
  in the payload.

## [0.1.1] — 2026-04-20

### Fixed
- Anonymous-tier `transcribe_url` / `transcribe_file` now propagate the `claim_token` returned by `POST /transcribe[/url]` through to subsequent `GET /jobs/{id}` and `GET /jobs/{id}/result` polls via the `X-Claim-Token` header. Previously the token was dropped on the floor and anonymous polls returned `404 job_not_found` even though the backend had accepted the submission and was processing it.

### Changed
- Local SQLite cache schema gained a `claim_token` column with **automatic in-place migration** for databases created by 0.1.0. No user action required — the cache opens existing 0.1.0 databases, detects the missing column via `PRAGMA table_info`, runs `ALTER TABLE jobs ADD COLUMN claim_token TEXT`, and continues. Pre-0.1.1 jobs simply have a `NULL` claim_token (they wouldn't have worked anonymously anyway because of the bug above; new submissions store the token correctly).

## [0.1.0] — 2026-04-19

Initial beta release.

### Added
- Five MCP tools wired over stdio: `transcribe_url`, `transcribe_file`, `get_job_status`, `get_transcript`, `list_recent_jobs`.
- Async HTTP client (`httpx`) with exponential-backoff retries, jittered delays, and `Retry-After` honoring on `429`/`502`/`503`/`504`.
- `Idempotency-Key` header support on `POST /transcribe` and `POST /transcribe/url`. Tool-layer keys are deterministic per source, so re-running the same URL or unchanged file returns the cached `job_id` instead of double-billing.
- Local SQLite cache at `~/.whipscribe-mcp/jobs.db` powering `list_recent_jobs`. Stores only `job_id`, source kind, status, duration, and timestamp — never URLs, file paths, filenames, or transcript text.
- Anonymous opt-in telemetry (`telemetry.py`) with per-install UUIDv4 hashing under a public salt. Disable with `WHIPSCRIBE_MCP_TELEMETRY=0`.
- Configurable polling for `transcribe_*` tools via `WHIPSCRIBE_MCP_POLL_TIMEOUT_SECONDS` (default 600) and `WHIPSCRIBE_MCP_POLL_INTERVAL_SECONDS` (default 3).
- Structured error envelope (`ok: false, error: {code, message, retryable}`) consistent across every tool.

### Beta caveats
- Endpoints, response shapes, and quotas may change without notice.
- Beta credits can be invalidated without notice.
- Not suitable for production use cases where transcription failure has legal, safety, or financial consequences.
- See [`whipscribe.com/terms`](https://whipscribe.com/terms) for the full terms of service.

[Unreleased]: https://github.com/neugence/whipscribe-mcp/compare/v0.1.2...HEAD
[0.1.2]: https://github.com/neugence/whipscribe-mcp/releases/tag/v0.1.2
[0.1.1]: https://github.com/neugence/whipscribe-mcp/releases/tag/v0.1.1
[0.1.0]: https://github.com/neugence/whipscribe-mcp/releases/tag/v0.1.0
