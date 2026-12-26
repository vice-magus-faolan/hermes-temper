# Hermes Temper

Temper records bounded, profile-local evidence about recurring tool outcomes. Hermes still owns execution, skill learning and memory. Temper does not read transcripts, contact a provider, change prompts or tool results, or decide what caused an improvement.

## Try Observe

Temper v0.2 is verified on exactly these stock Hermes Agent releases, on Linux with in-process plugins:

| Release | Upstream commit |
| --- | --- |
| `v0.23.6` | `a6d60eda2aa6d0bf59189a79647ca8e35600a141` |
| `v1.0.7` | `364f6582025d4c9c85690e1030924699f175b02d` |
| `v1.0.8` | `a6a705983d77be85fa50121eb5f7768f4f6c321d` |

Releases between or beyond these are untested. Use a **new, disposable** profile home and one of those Hermes CLIs. From this checkout:

```sh
export HERMES_HOME=/absolute/path/to/disposable-hermes-home
install -d -m 700 "$HERMES_HOME/plugins"
test ! -e "$HERMES_HOME/plugins/temper" && test ! -L "$HERMES_HOME/plugins/temper" &&
  cp -R temper "$HERMES_HOME/plugins/temper"
hermes plugins validate "$HERMES_HOME/plugins/temper"
hermes plugins doctor "$HERMES_HOME/plugins/temper" --ci
hermes plugins enable temper
```

Start a fresh Hermes process for that profile and perform ordinary `read_file`, `search_files`, or `terminal` work. Then ask what Temper observed:

```sh
hermes temper status
hermes temper status --json
hermes temper report --days 7
hermes temper report --days 7 --json
```

`status` distinguishes no retained evidence, retained evidence (`collecting`, not a liveness check), known partial coverage, and unavailable storage. Reports cover 1–30 inclusive UTC calendar days and show their date boundaries. For each tool class, the denominator is distinct classified hook outcomes in the selected window, not all execution attempts. `coverage.total_native_attempts` is `null` because no complete native census is available. An observed failure count can help pick what to investigate; it does not identify identical retries or prove that failures were avoidable.

For `terminal`, `ok` and `nonzero` mean a foreground reply reported zero or a nonzero exit. `nonzero` says nothing about cause or intent: a false test condition, an expected failed check, and a command failure can all report nonzero. Only explicit structured blocks and cancellations get those labels. Background starts (even with a reported zero), pending approval, error replies without a usable foreground exit, and missing or unrecognized results are unknown. Temper does not follow background processes or infer child outcomes from `execute_code` replies.

## Diagnose recurring blocks

`hermes temper report --days N` answers three questions: what keeps getting blocked, on how many distinct UTC days, and what could not be classified. For example:

```text
Temper report: partial
2026-12-02 to 2026-12-08 UTC, inclusive; the last day is still in progress

Blocked calls, out of classified calls for each tool:
  terminal: 9 of 60 (15.0%), across 3 distinct UTC days (busiest day: 6); classified calls on 5 UTC day(s)
    plugin_block: 6 across 3 distinct UTC days (busiest day: 4)
    terminal_result: 3 on one UTC day only
    other outcomes: nonzero 11, ok 40

Could not be classified, and not in the totals above:
  terminal: background_process: 4 across 2 distinct UTC days (busiest day: 3)
  no reliable tool or reason: none recorded

Lost observations: none recorded
```

A high count on one day is a burst, not a recurring block. Look first at a source that returns on several days. Days are UTC calendar dates, so two blocks a few minutes apart across midnight UTC count as two days.

A **source** names the step that refused the call. Temper recognizes only these exact values of the native `post_tool_call` `error_type`, and only when the hook status is `blocked`:

| Source | What refused the call |
| --- | --- |
| `plugin_block` | A plugin's `pre_tool_call` hook, including an approval it asked for that was not granted |
| `guardrail_block` | Hermes tool guardrails |
| `tool_scope_block`, `hosted_tool_refused` | The session's tool scope, or a hosted allowlist |
| `suspected_pruned_tool_arguments` | Hermes found a compression marker in the arguments |
| `tool_dispatch_unrecorded`, `tool_dispatch_interrupted` | Hermes v1.0.8 could not record the dispatch, or it was interrupted first |
| `terminal_result` | The hook was not blocked, but the terminal tool's structured reply says `status: blocked` |

A source does not identify the plugin, rule, command or motive, or say whether the block was right. `terminal_result` covers every refusal the terminal tool makes itself, such as a denied approval or a rejected working directory; Temper cannot tell them apart. A block without a supported source is still counted, as an unknown source: `missing` (no `error_type`), `unsupported` (any other value, which is discarded), `conflicting` (replays of one call disagree) or `not_recorded` (retained by v0.1).

Unclassified calls have no usable outcome and stay outside the denominators. Their reasons are:

- Any tool: `tool_timeout`, `conflicting`, `not_recorded`.
- File tools: `missing_status`, `unsupported_status`.
- `terminal`: `background_process`, `pending_approval`, `error_reply` (an error without a foreground exit), `missing_reply`, `oversized_reply`, `unstructured_reply`, `unsupported_reply`.

Calls with a missing or conflicting identity have no reliable tool or reason, so they are counted for the whole window. "Lost observations" counts only the losses Temper recorded.

`--json` keeps `schema_version` 1 and all v0.1 fields, and adds `diagnosis`:

- `blocks`: for each tool with classified calls, `count`, `distinct_days`, `busiest_day_count`, `classified_unique_denominator` and `classified_days`.
- `block_sources`: the same counts by `source`. For an unknown source, `source` is `null` and `unknown_reason` is set.
- `unclassified`: the same counts by tool and `reason`. They add up to `exclusions.unknown_outcome`.

`diagnosis` is `null` when the store cannot be read. That means unknown, not zero.

## Compare two windows

In the same profile, choose two nonoverlapping ranges of UTC calendar dates, replacing these example dates with recent ones. Both endpoints are inclusive. Compare `file_read` or `file_search` for `ok`, `error`, `blocked`, or `cancelled`; compare `terminal` for `ok`, `nonzero`, `blocked`, or `cancelled`.

```sh
hermes temper compare --tool file_read --outcome error \
  --baseline 2026-12-01 2026-12-02 --comparison 2026-12-03 2026-12-04 --json
```

Each window shows the selected outcome count, the distinct classified attempts for that tool, and their ratio (`rate`, from 0 to 1). The changes are comparison minus baseline: `percentage_point_change` is in percentage points, and `relative_change` is a fraction (for example `0.5` means a 50% increase). Relative change is omitted if the baseline rate is zero or the comparison is insufficient. An unread window has null counts, not zero counts.

Temper reads both windows from one snapshot without creating or repairing its store. It withholds changes when either window has fewer than five classified attempts, contains the current unfinished UTC day, lies outside the 30-day retention range, has known evidence gaps, or cannot be read. Five is a small-sample floor, not a statistical test or a guarantee of comparable workloads. Unknown outcomes are shown for the selected tool. Conflicts, missing identities and persisted drops can affect either tool, so the comparison treats those window-wide counts conservatively. Compare does not sample any writer's pending counters; those are unknown, not zero or added to the persisted drops.

This is a descriptive comparison of retained observations, not all native attempts. Dates alone cannot establish comparable workloads, model or environment, the effect of an intervention, or whether a skill was applied effectively. Even with no recorded gaps, Temper cannot establish completeness or causality.

## What is retained

- Temper listens to `post_tool_call` and `on_skill_lifecycle`. File tools use native `ok` and `error` hook heuristics; terminal uses the structured pre-transform reply as described above. Some refusals and agent-loop exits emit no post hook. Empty, missing or oversized native IDs, conflicting observations, and unknown outcomes are excluded from classified denominators. A conflict attaches to the original retained observation, not a new attempt.
- Skill counts are best-effort notices for successful native create, patch, edit and active load events. A load can be a prompt-path reference, not evidence of effective application. Reuse and reuse after patch are native flags, not causal judgments. Views without a lifecycle notice are not counted, and notices have no skill identity or revision audit trail.
- Only enumerated observations and reasons, UTC dates, counts, and profile-keyed digests of bounded native tool identities enter the store. A reason is always one of the fixed labels listed above; Temper never stores, hashes or prints the producer's own text for it. The public report emits neither the digests nor arguments, results, error text, paths, names or native IDs. The owning profile is fixed at plugin registration. Temper rejects unexpected symlinks, hard links, ownership, permissions, sizes and journal modes in its namespace. It does not repair a corrupt store. This is not protection against a hostile process running under the same Unix account or in the same Hermes process.
- A registration has a 256-entry queue; its observer performs no database or network I/O. One background writer applies a 20,000-call cap and 30-day retention. The database is capped at 4 MiB and its rollback journal has a separate size budget. SQLite waits up to 40 ms per busy operation, not a hard deadline on the operating system. Collection prunes expired evidence on write, not while idle; reads still exclude expired dates. Native unload and normal process exit attempt a short drain. Startup, queue pressure, lock contention, and interruption can lose evidence. Drops persisted by the writer are attributed to the UTC day they were recorded. Pending counters describe only the reporting process and can overlap the persisted view; do not add them. Zero recorded drops is not proof of completeness.

## Upgrade from v0.1

The first Hermes process that loads v0.2 with Temper enabled, including `temper status` or `temper report`, adds one column to the existing store in a single transaction. All retained observations, their dates, the identity key and the 30-day retention stay the same. v0.1 did not record reasons, so its blocks and unknown outcomes appear as `not_recorded`; a later replay of the same call does not fill them in. `compare` never upgrades the store and gives the same result before and after. If the upgrade cannot finish, the store is left as it was.

Going back is not automatic. v0.1 does not recognize an upgraded store: it reports `unavailable` and records nothing, but leaves the data intact for v0.2. If you may need to go back, stop this profile's Hermes processes and copy the Temper data directory (named below) before you upgrade. A v0.1 process that is still running during the upgrade keeps recording, without reasons.

## Disable, uninstall or purge

1. Run `hermes plugins disable temper`. A fresh process no longer registers Temper. Stop existing Hermes processes for this profile to end any in-flight collection.
2. Run `hermes plugins remove temper`. It removes the plugin, not the observation data.
3. To also erase the retained data, inspect and delete only `$HERMES_HOME/plugin-data/agent-plugin-temper-ca98e822` for the exact `plugins/temper` installation above. Keep the enclosing `plugin-data` directory and other plugin data. Purge does not remove backups; native session deletion does not purge Temper.

## Verify

See the [pinned stock verification workflow](.github/workflows/verify.yml) on the candidate. For each tested release it runs a separate `stock Hermes vX.Y.Z` job, and the required `verify` check passes only when every one of them succeeded. Each job clones the release tag, requires its full upstream commit, bakes that release's committed Hermes lock, then exercises native validation, Doctor, stock direct dispatch, an `AIAgent.run_conversation` turn and a native Kanban card as an unprivileged user in a network-denied container. The two turns use the pinned Hermes test provider on loopback, not a live model. The log reports paired dispatch timings, capture and storage snapshots; see [how to read the observation benchmark](docs/phase-0.md#reading-the-hosted-observation-benchmark). To verify a committed checkout on a Docker host with available space, run every tested release, or one:

```sh
TMPDIR=/absolute/path/to/owned/scratch bash scripts/verify-docker.sh
TMPDIR=/absolute/path/to/owned/scratch bash scripts/verify-docker.sh --hermes 1.0.7
```

Each release builds its own `hermes-temper-verifier:stock-vX.Y.Z` image (about 2 GB). The verifier passes the expected version and commit into the network-denied container separately from the image build; before any test, `native_verify.py --check-target` must refuse every other tested release and a dummy one (exit 3), then accept the installed Hermes only if its native version, commit, distance from the tag and checkout HEAD all match. The log ends with one `hermes_outcome vX.Y.Z exit=N` line per release; any failure fails the run after the remaining releases have been tried.

To add a release, append its version and the full commit of its `v`-tag to `pins` in `scripts/verify-docker.sh` (the hosted matrix reads it through `--list`), run the full verifier for it, fix only real compatibility differences, and add it to the table above. Do not describe a range: list only releases that passed.

For feedback before committing, run just the unit suite on your working files. `--unit` never builds or pulls an image. It reuses the local `v0.23.6` image left by the full verifier, or you can supply the full `sha256:…` image ID of an already-present, trusted verifier image with Python 3.14, Git, the pinned stock Hermes source at `/opt/hermes` and its runtime dependencies, and no declared volumes:

```sh
TMPDIR=/absolute/path/to/owned/scratch bash scripts/verify-docker.sh --unit
TMPDIR=/absolute/path/to/owned/scratch TEMPER_UNIT_IMAGE="$image_id" \
  bash scripts/verify-docker.sh --unit test_compare_cli_accepts_explicit_windows
```

Run from the checkout root with a local Linux Docker daemon and host Python 3 for staging. If no compatible image is present, obtain a trusted one or run the full verifier once to build it. The optional selector is a `unittest -k` name substring or quoted glob; no match fails. The container sees only a read-only snapshot of Git-indexed `temper/`, `tests/` and the two Python verifier helpers, using current working bytes. Stage new files to include them; deleted files stay absent. The snapshot excludes untracked files (including ignored files), refuses links, and does not change the index. The verifier prints the base HEAD and actual image ID. A unit pass skips native version, validation, Doctor, dispatch, model-turn and Kanban checks. The no-argument command and hosted `verify` still run those checks against committed HEAD and ignore `TEMPER_UNIT_IMAGE`.

In the full verification log, `native_model_turn` compares the real tool replies with Temper off and on, then shows the enabled arm's `temper report --json` read by a separate process after the agent exits. The provider verifies one present-file reply and one missing-file reply with distinct call IDs. Its counts describe this fixture only. They do not count duplicate hook callbacks or account for work Temper cannot see. The direct-dispatch terminal fixture separately checks replay.

`native_kanban_worker` uses a fresh board and profile. The stock dispatcher submits the card to the profile owner, and a separate managed worker performs the two file reads and completes the card. The verifier matches the provider's tool replies by call ID to that completed attempt, then runs `temper report --json` after the worker and its submitter have exited. The admission records a Kanban source and a CLI policy platform; this is not an interactive CLI turn. The completion call is outside Temper's tool allowlist, not a dropped observation. Missing retained facts do not invalidate the native replies or task completion. Neither duplicate hook callbacks nor total native work are measured.

If the dispatch or worker fails, `native_kanban_failure` shows the failed stage, recognized native exit or refusal codes, and separate counts from the board and the loopback provider. An owner admission does not mean the provider received a request; a recorded provider POST can still be rejected before a scripted reply is selected. An unreadable board ledger is reported as unknown, not empty. The failure line contains no logs, credentials, task identifiers, or tool payloads.

The `v0.23.6` Kanban admission does not accept a safe-mode setting, and the verifier submits none on any release. It therefore has no safe Kanban tool replies, worker exit, or retained counts to compare. The `v0.23.6` safe-worker policy suppresses plugin hooks on the ordinary synchronous tool path; an empty report would not mean no tool ran. These fixtures do not cover fault-dependent drain, interactive CLI or messaging gateway turns, cron, subagents, paid/live models, Hindsight, Waypoint, or Hermes releases outside the table above. See the [Phase 0 charter](docs/phase-0.md) for the design and deferred work.

## License and credit

Maintainer: `jabez007`. Temper is `GPL-3.0-or-later`; [LICENSE](LICENSE) contains the GPL v3 text. Inspired by [Atlas Evolution](https://github.com/sesantanajr/hermes-atlas-evolution)'s use of stable recurrence categories and exposure; Temper uses its own implementation and does not depend on Atlas or Waypoint.
