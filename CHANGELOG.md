# Changelog

## Unreleased

- Added an isolated installer for a pinned RevEngine fork. Existing checkouts
  and default engine selection stay unchanged.
- Added opt-in API profiles, global and per-endpoint limits, cache-aware
  scheduling, explicit same-model request fallback and incremental review
  with a forced full-review override.
- Added `--swarm-fallback-profile` for Claude-first reviews. After Claude
  credentials run out, it runs one profiled swarm without preflight. Only
  `--api-fallback same-model` enables per-request provider changes.
- Matching concurrent incremental invocations can share a running review.
  Completed runs never satisfy a new invocation.
- Isolated review outputs and PR worktrees per attempt or invocation.
  Failed attempts contribute to JSON and CSV usage reports. Only successful
  review artifacts appear at the existing output paths.
- Restricted access to new run data and kept credentials, endpoint paths and
  custom request bodies out of run metadata.
- Added offline tests covering failure handling, coverage, concurrency,
  credential changes, reports, installation and rollback.
- Added optional integration tests for the pinned engine with local chat
  fixtures and a disposable Git branch. Preserved provider breakdowns and
  allowance usage for single attempts, plus request latency in the combined CSV.
- Removed duplicate swarm credentials from Claude and API environments,
  including aliases from private settings.
- Kept provider usage from failed preflights and preserved measured totals
  across login failures that made no calls. Legacy cache reports now leave
  ambiguous counts unknown and show zero misses for fully cached input.
- Applied `--full-review` before checking incremental prerequisites and
  recognized swarm settings from the environment and private config.
- Fixed same-model failover for a single reviewer with an `@focus` suffix.
  The reviewer keeps its focus and alternatives match the underlying model.
- Restored `RB_TRANSCRIPT_OUT` for successful reviews. Failed attempts stay
  isolated and only validated output replaces the private transcript.
- Rejected active `RB_CONFIG_FALLBACK` settings with `--swarm-fallback-profile`
  and removed unused engine fallback credentials from both attempts.
- Prevented transcripts from changing the pinned engine checkout.
