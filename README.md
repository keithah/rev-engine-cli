# rev-engine CLI

Run [RevEngine](https://github.com/laude-institute/rev-engine) locally, on a branch
or a pull request, as a third review pass beside Steward and CodeRabbit.

RevEngine ships as a ReviewBench agent container: it reads a pull request from a
fixed mount layout (`/work/repo`, `/work/pr`, `/work/out`) and writes a findings
file. This wrapper reproduces that contract on the local filesystem, so the
reviewer runs as a plain Node program — no Docker image, no GitHub Action.

## Install

For an isolated trial of inference profiles, follow [Try the pinned fork](#try-the-pinned-fork).
For a new installation using upstream defaults, use Git, Python 3.9 or later
and Node 24. These commands assume the destination paths are unused.

```sh
git clone https://github.com/keithah/rev-engine-cli.git ~/work/rev-engine-cli
git clone https://github.com/laude-institute/rev-engine.git ~/work/rev-engine
mkdir -p ~/.local/bin
ln -s ~/work/rev-engine-cli/bin/rev-engine ~/.local/bin/rev-engine
rev-engine doctor
```

Tested against upstream `laude-institute/rev-engine` `main` at `d0302b8` (the
`claude-code` engine and the swarm prototype are both upstream now). The wrapper
reads the supported `RB_CONFIG_*` settings from the checkout's own source, so
new upstream settings can be passed with `--set` before the wrapper learns them.

`doctor` checks Node >= 24, the engine checkout, the `claude` CLI and its login,
`gh`, and the model API used for `--engine api` and the cheap-model fallback.
Override locations with `REV_ENGINE_HOME`, `REV_ENGINE_CACHE` and `HERMES_HOME`.

### Try the pinned fork

Use Git, Python 3.9 or later and Node 24. The optional installer fetches
the exact commit in `ENGINE_PIN` from the [fork](https://github.com/keithah/rev-engine)
into `$REV_ENGINE_CACHE/engines/<commit>` (normally under `~/.cache/rev-engine`).
It checks out a detached revision and leaves your engine, credentials and shell
configuration alone. Each invocation with `--pinned-engine` checks that revision
and refuses a dirty checkout. The flag goes **before** the subcommand.

From the clean branch to review, use a fresh directory for the trial CLI.
The clone and installer fetch code from GitHub. The dry run checks the
inputs locally. Configure your model endpoint and key as described
[below](#credentials), and substitute the exact model name your provider accepts.

```sh
trial="$HOME/.local/share/rev-engine-cli-trial"
git clone --branch feature/inference-efficiency \
  https://github.com/keithah/rev-engine-cli.git "$trial"
review="$trial/bin/rev-engine"
"$review" install-engine
"$review" --pinned-engine branch --repo . --swarm --profile balanced \
  --model deepseek/deepseek-v4.1-flash --swarm-concurrency 5 --dry-run
```

**Migration.** Confirm the base, head, model and endpoint. Removing
`--dry-run` starts a billable review. Add `--token-report --cost-report`.
Compare the full balanced review to an existing review of the same commit
before trying economy or incremental mode. Use `"$review"` in place of
`rev-engine` in the examples below. For local engine development, omit
`--pinned-engine` and set `REV_ENGINE_HOME` for the command.

**Rollback.** Return to your previous CLI command and checkout. If keeping
this CLI, omit `--pinned-engine`, remove trial flags and environment overrides,
and restore any previous `REV_ENGINE_HOME`. To reuse an earlier pin, run
`install-engine` from its matching CLI revision. Each pin stays isolated.

**Updating the pin.** Follow the fork's
[upstream sync procedure](https://github.com/keithah/rev-engine/blob/feature/inference-efficiency/docs/efficiency.md#synchronize-upstream)
in a separate development checkout. After review and publication, update
`ENGINE_PIN` to the full 40-character commit, run the [offline tests](#reports-and-local-checks)
with that checkout, then rerun `install-engine` and the dry run.

### Credentials

Each review tries the saved setup token first, then falls back to the login the
installed `claude` CLI already holds. The token lives at
`~/.config/rev-engine/claude-oauth-token` (from `claude setup-token`), which is also
what an SSH session needs when the macOS keychain is locked — that keychain is
where the CLI keeps its login.

The fall back is deliberate rather than automatic for every failure: it happens
only when the attempt failed on *credentials* — an expired or invalid token, a
signed-out keychain, or an account out of usage credits. A review that failed on a
real error (a spent time budget, no findings submitted) is reported, not retried,
so a broken run is never quietly re-billed. In practice a dead token costs about
two seconds before the installed login takes over.

Pin one source with `--setup-token` (token only, what an SSH session may want) or
`--login-only` (installed login only). `REV_ENGINE_AUTH=token|login|auto` does the
same from the environment, and `REV_ENGINE_SETUP_TOKEN=1` still means `token`.
`doctor` prints the plan; `--dry-run` prints the `auth` line for the run. Each
attempt gets its own log (`logs/reviewer.log`, then
`logs/reviewer-installed-login.log`) and is recorded under `meta.attempts` in
`run.json` with its source, exit code and duration.

### When Claude is exhausted: swarm on a cheap model

When both Claude credentials fail on quota or auth — a weekly or 5-hour limit,
`out of usage credits`, an expired token, or a signed-out login — the wrapper
takes over with RevEngine's swarm prototype (`RB_CONFIG_SWARM=on`) on a cheap
OpenAI-compatible model. By default that is Hermes' configured model: it reads
`~/.hermes/config.yaml` and `~/.hermes/.env` and tries the default model first
(here `deepseek/deepseek-v4.1-flash` via Vercel AI Gateway), then Hermes'
`fallback_providers` in order. A non-quota failure (spent time budget, no
submission on a real error) is still reported and not retried.

The swarm uses `RB_CONFIG_ENGINE=api` with the same checkout, so the review
still goes through the updated engine; the fallback is recorded in
`run.json` under `meta.swarm_fallback` and as an attempt with
`source: "swarm"`, plus its own `logs/reviewer-swarm.log`. `meta.engine` becomes
`api-swarm` and `meta.model` names the cheap model when it produced the review.

- Disable with `--swarm-fallback off` or `REV_ENGINE_SWARM_FALLBACK=off`.
- Pick another cheap model with `--swarm-model <model>` or `REV_ENGINE_SWARM_MODEL`.
- Configure an endpoint without Hermes with `RB_MODEL_BASE_URL` and
  `MODEL_API_KEY` in the environment or `~/.config/rev-engine/env`, plus
  `OPENROUTER_API_KEY` for an OpenRouter alternate.
- By default, before starting a swarm on a candidate endpoint, the wrapper sends one
  one-token chat completion. An endpoint that answers 429/403/5xx or times out
  is skipped immediately and listed under `skipped` in `meta.swarm_fallback`,
  rather than burning minutes in the swarm's own retries. Set
  `REV_ENGINE_PREFLIGHT=off` to disable the check.

Other reviewer settings and keys go in `~/.config/rev-engine/env` as
`KEY=VALUE` lines. Shell values take precedence. The wrapper removes
`CLAUDE_CODE_OAUTH_TOKEN` unless the credential plan selects the saved
setup token. By default, exported endpoint settings (`RB_MODEL_*`,
`RB_FALLBACK_*`) pass through.

#### Run one profiled swarm after Claude credentials run out

With the optimized engine, choose `--swarm-fallback-profile balanced`, `economy`
or `maximum-quality` to keep Claude first and apply a [profile](#api-profiles-and-limits)
only to its fallback. Check the model and endpoint with a dry run.

```sh
rev-engine --pinned-engine branch --engine claude-code \
  --swarm-fallback-profile balanced --swarm-model deepseek/deepseek-v4.1-flash \
  --swarm-concurrency 5 --token-report --cost-report --dry-run
```

Remove `--dry-run` to review. The wrapper checks local configuration before
starting Claude. The first configured endpoint wins, in order of explicit
model API settings, Hermes model and fallback providers, then OpenRouter.
The wrapper keeps swarm credentials out of Claude's environment. Only when
the selected Claude credentials fail on auth or quota does the wrapper start
one swarm. It skips preflight even with `REV_ENGINE_PREFLIGHT=on`.

Use [`--api-fallback same-model`](#optional-same-model-failover) to authorize
the engine to retry individual chat requests on matching alternatives. By
default all requests stay on the first endpoint. The wrapper never starts
a second profiled swarm. Missing coverage, malformed output or a failed
swarm aborts the review. Reports include failed Claude and swarm attempts.

This flag requires Claude Code as the primary engine, enabled swarm fallback
and a configured API endpoint. If you configured the engine's own
`RB_CONFIG_FALLBACK`, pass `--set fallback=off` for this run. The wrapper
rejects an active engine fallback because it could bypass swarm coverage
checks. Omit `--swarm-fallback-profile` to retain the existing fallback
behavior. Use `--swarm` and `--profile` for a direct API swarm.

RevEngine itself is Apache-2.0, copyright Laude Institute. This repository is
only the local runner; it contains none of their code.

## Use

```sh
# pre-PR: the committed branch against its merge-base (where Steward runs)
rev-engine branch --repo .

# post-PR: the PR head, in a throwaway worktree (where CodeRabbit runs)
rev-engine pr 147 --repo ~/work/yarr

# machine-readable, and usable as a gate
rev-engine branch --json --fail-on high

# show the inputs and settings without spending a review
rev-engine pr 147 --dry-run

# run the cheap swarm directly on Hermes' default model
rev-engine branch --repo . --engine api --swarm

# keep the claude login but answer with the swarm when it is exhausted
rev-engine branch --repo . --swarm-fallback auto --swarm-model deepseek/deepseek-v4.1-flash
```

Exit codes: `0` review produced, `1` reviewer failed, `2` usage or setup error,
`3` findings reached `--fail-on`.

### API profiles and limits

Profiles are experimental. Use `--swarm` with the default engine selection, or
select `--engine api` explicitly. A profile cannot silently switch a Claude
review to an API. The swarm keeps its specialized reviewers, whole-change
analysis and verification. The wrapper treats a profiled swarm with missing or
incomplete coverage as a failed review.

| Profile | Swarm behavior |
|---|---|
| Omitted | Existing engine defaults |
| `balanced` | Shared prompt prefixes, structured completion checks and the usual second looks and hedges |
| `maximum-quality` | Keeps all independent passes and the same conservative defaults as balanced |
| `economy` | Uses conditional second looks and disables speculative duplicate calls by default |

For a provider limited to five requests, start with a global limit of five and
set any lower per-provider limits. Leave room for slow calls in the time budget.
Concurrency limits queue work. They do not request fewer reviewers.

```sh
rev-engine --pinned-engine branch --swarm --profile economy \
  --model deepseek/deepseek-v4.1-flash --swarm-concurrency 5 \
  --provider-concurrency 5 --cache-aware --swarm-hedge off \
  --token-report --cost-report
```

| Flag | Setting | Use |
|---|---|---|
| `--profile` | `RB_CONFIG_PROFILE` | Enable a profile |
| `--swarm-concurrency N` | `RB_CONFIG_SWARM_CONCURRENCY` | Global in-flight cap |
| `--provider-concurrency N` | `RB_CONFIG_PROVIDER_CONCURRENCY` | In-flight cap per endpoint |
| `--rpm N`, `--tpm N` | `RB_CONFIG_RPM`, `RB_CONFIG_TPM` | Per-endpoint minute limits |
| `--cache-aware` | `RB_CONFIG_CACHE_AWARE` | Group real calls by shared prefix |
| `--swarm-hedge on\|off` | `RB_CONFIG_SWARM_HEDGE` | Override speculative requests |
| `--scheduler-dir PATH` | `RB_SCHEDULER_DIR` | Share limits across invocations, defaults to the cache's `scheduler/` |
| `--incremental` | `RB_CONFIG_INCREMENTAL` | Opt in to experimental incremental swarm reviews, implies balanced unless another profile is selected |
| `--state-dir PATH` | `RB_STATE_DIR` | Private state root, defaults to the cache's `state/` |
| `--full-review` | `RB_CONFIG_FULL_REVIEW` | Override incremental reuse and always run separately |

Use positive integers for caps. Set `RB_CONFIG_PROVIDER_LIMITS` to a JSON object
such as `{"https://inference.example":{"concurrency":5,"rpm":60,"tpm":1000000}}`
for different limits by origin. Use the same scheduler directory and limits
across concurrent commands. State and scheduler directories must be private
(mode 0700), owned by you and outside the reviewed tree. The state root is
partitioned by local repository, mode and branch or PR.

Only concurrent, matching incremental API reviews with a clean engine checkout
can share a run. The wrapper checks the engine revision, effective environment
including credentials, PR text, prior decisions, diff and state fingerprint.
It uses a local POSIX file lock. A follower reads the same run and applies its
own output and `--fail-on` options. It reports `meta.coalesced` in JSON. A
subsequent invocation starts a new review even at the same head. Compare
`--incremental` against `--incremental --full-review` before relying on reuse.

#### Optional same-model failover

Only enable `--api-fallback same-model` when each alternative may receive the
review prompts, diff and source. For a single chat model, this passes at most
three distinct alternatives to the engine, which can retry an affected request
without restarting the swarm. It sends no test completions. The default is off.
Names must match exactly, including the model namespace. A short model alias
does not match a qualified name. For a focused seat such as `org/model@tests`,
configure alternatives for `org/model`. The reviewer keeps its focus.

The wrapper uses explicitly named models in Hermes' configured endpoints, or
you can supply a private `REV_ENGINE_API_FALLBACKS` JSON array of objects with
`base_url`, `api_key` and `model` in the environment or the wrapper's private
`env` file. Keep literal keys out of shell history. This list replaces discovery.
Use HTTPS and keep credentials out of URLs. The older `--swarm-fallback` option
still controls the separate Claude-exhaustion behavior.

#### Reports and local checks

`--token-report` and `--cost-report` work with either engine. `--json` always
produces a single JSON document, with totals under `meta.inference` and the
original `usage` field for the successful attempt. Each private run preserves
its attempt directories, including failures, and promotes only successful
review artifacts to `out/`. The combined `out/inference.json` and
`out/inference.csv` include requests from failed attempts and any legacy
preflight. Per-attempt paths and summaries are in `run.json` under `meta.attempts`.
For grouped usage, fallback costs and subscription allowances, read each
optimized engine's `inference.json` under its attempt's `output` directory.
With one attempt and no preflight these breakdowns also appear in the combined
JSON. Count a shared run directory once when comparing total spend.

To save model conversations for replay, set `RB_TRANSCRIPT_OUT` in the shell
or private `env` file. Use a dedicated file in an existing directory outside
the reviewed repository. Relative paths start at the engine checkout.
With `--pinned-engine`, the destination must resolve outside that checkout
so the next run still sees a clean tree. A successful review replaces the
file atomically with mode 0600. Failed attempts leave it alone. Transcripts
can contain source code, so keep them private.

For pricing, set `RB_CONFIG_PRICING` to a JSON object keyed by model or
`origin/model`. For example, the **illustrative** entry
`{"org/model":{"input":1,"cached":0.1,"output":2,"write":1,"allowance":1000000}}`
uses USD per million tokens and an allowance in tokens. Check rates with your
provider. Cache hit rates use total cached input divided by total input.
Cost per confirmed finding uses actual cost when available and otherwise
the estimate. Missing usage stays unknown. Older engines may supply only
aggregate usage. Avoid publishing the cache, which includes private diffs
and review artifacts.

From the CLI checkout, run the wrapper tests with Git and Python. Set
`REV_ENGINE_HOME` to an optimized checkout with Node 24 available to include
integration tests. These run the real engine on a temporary branch against two
loopback chat fixtures, with an isolated home and synthetic keys. The tests
exercise a failed request, same-model failover, independent verification,
coverage, the severity gate and combined accounting. When the local checkout
contains the pin, a file-only Git fetch tests installation and a pinned review.

```sh
env -u REV_ENGINE_HOME python3 -B -m unittest discover -s tests
REV_ENGINE_HOME=../rev-engine python3 -B -m unittest discover -s tests
```

### Modes

| Mode | Reviews | Tree |
|---|---|---|
| `branch` | `git diff <merge-base(base, HEAD)>..HEAD` | your working tree; must be clean |
| `pr <n>` | the PR diff at its head, via `gh` | a detached worktree under the cache; your checkout is untouched |

Both pass `RB_BASE` as the merge-base, so `read_base_file` sees what GitHub shows
as the base version and the diff is the same three-dot diff the PR page shows.

### Settings

| Flag | Container setting | Default |
|---|---|---|
| `--engine` | `RB_CONFIG_ENGINE` | `auto`: `claude-code` if `claude` is installed, else `api` |
| `--model` | `RB_CONFIG_MODEL` | `opus` (claude-code) / Hermes' default model (api) |
| `--verifier` | `RB_CONFIG_VERIFIER` | the reviewer model |
| `--verify` | `RB_CONFIG_VERIFY` | `lenient` |
| `--recheck` | `RB_CONFIG_RECHECK` | off |
| `--second-look` | `RB_CONFIG_SECOND_LOOK` | `on` |
| `--tests` | `RB_CONFIG_TESTS` | `thorough` |
| `--mode` | `RB_CONFIG_MODE` | `human` |
| `--min-severity` | `RB_CONFIG_MIN_SEVERITY` | `low` |
| `--max-findings` | `RB_CONFIG_MAX_FINDINGS` | 25 human / 80 agent |
| `--time-budget` | `RB_CONFIG_TIME_BUDGET` | 780s |
| `--max-turns` | `RB_CONFIG_MAX_TURNS` | 40 |
| `--effort` | `RB_CONFIG_EFFORT` | provider default |
| `--verifier-effort` | `RB_CONFIG_VERIFIER_EFFORT` | review effort |
| `--fit` | `RB_CONFIG_FIT` | off |
| `--follow-up` | `RB_CONFIG_FOLLOW_UP` | off |
| `--fixes` | `RB_CONFIG_FIXES` | off |
| `--merge-verdict` | `RB_CONFIG_MERGE_VERDICT` | off |
| `--retry-empty` | `RB_CONFIG_RETRY_EMPTY` | `on` |
| `--swarm` | `RB_CONFIG_SWARM` | off (implies `--engine api` with `--engine auto`) |
| `--set KEY=VALUE` | `RB_CONFIG_<KEY>` | — |

`--set` accepts any `RB_CONFIG_*` setting the engine checkout reads (including
the swarm's own `swarm_*` settings); unknown keys are refused.
`--swarm-fallback auto|off` (default auto), `--swarm-model <model>` and
`--swarm-fallback-profile <profile>` control the Claude fallback in the wrapper.

Two other flags are not container settings: `--setup-token` drives `claude` with only the
saved setup token, and `--login-only` with only the installed CLI's login. The
default tries the token, then falls back on a credential failure. See
[Credentials](#credentials).

`--engine claude-code` runs each pass through `claude -p` against your local
Claude Code login, serving the reviewer's read-only tools back over a loopback
MCP server. It has no API key and reports cost at API prices in the log, and it
takes its credential from the plan described under [Credentials](#credentials).
If its credentials are exhausted, the wrapper runs the swarm on the cheap model
described above. `--engine api` calls any OpenAI-compatible endpoint — Hermes'
configured model by default, or the explicit `RB_MODEL_BASE_URL`/`MODEL_API_KEY`
settings.

## Three passes

| Pass | Position | What it is good at |
|---|---|---|
| `steward` | pre-PR, local | policy/manifest form, repo rules, evidence that the branch is reviewable |
| `rev-engine branch` | pre-PR, local | independent Verify-then-Rank findings with line-accurate citations |
| CodeRabbit | post-PR, hosted | broad static analysis, walkthrough, per-line threads |
| `rev-engine pr <n>` | post-PR, local | a second opinion on the same diff, without touching your PR |

Both RevEngine modes are read-only and post nothing, so a third pass costs
nothing in PR noise. Run `branch` before opening the PR to fix what is cheap to
fix, and `pr` afterwards to catch what the other two missed — the interesting
comparison is findings neither Steward nor CodeRabbit raised.

The reviewer reads the project's rules from the base revision, so a branch cannot
rewrite the rules it is reviewed against. Findings, ranked details, the fit
verdict, what the reviewer read, and the reviewer's log are kept per run under
`~/.cache/rev-engine/runs/<timestamp>-<mode>-<repo>-<sha>-<unique>/`.

## Limits

- **Prior decisions cover RevEngine's own threads only.** `--prior auto` collects
  what a maintainer decided on reviews RevEngine itself posted (it keys off the
  Action bot's marker), so CodeRabbit threads and bare human comments are not
  consulted. Pass `--prior path/to/prior.json` to supply decisions by hand, or
  `--prior off` to skip collection.
- **Nothing is posted to GitHub.** Use the Action for that.
- **`claude-code` does not run the swarm itself**, by design upstream; the
  wrapper's claude-exhausted fallback runs the swarm through the api engine.
  `--swarm` therefore needs `--engine api` (or `--engine auto`).
- **No benchmark scoring.** `scripts/score.sh`, `replay.ts` and `coverage.ts` need
  a ReviewBench clone and are unchanged here.
- **`branch` mode needs a clean tree**, because the reviewer reads the working
  tree at head; uncommitted edits would be invisible to it.

## Observed timings

Small 30-line diff, `--model haiku`: 17–25s, 6–7 findings.
A 373-line dependabot PR, `--model haiku`: 62s. Opus runs are slower and
pricier; the container enforces `--time-budget` and hands in what it has.
