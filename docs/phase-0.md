# Phase 0: Hermes Temper

## Charter and requirements

Temper provides profile-local evidence to the operator who wants to investigate recurring friction and, later, check whether a specific change is associated with improvement. The first useful workflow is to enable Temper in a disposable stock Hermes installation, perform ordinary supported tool work, then run `hermes temper report --days 7 --json` to identify recurrent outcomes with a trustworthy denominator and explicit coverage limits. `hermes temper status` distinguishes no evidence, collecting, and unavailable or partial data. This document is the historical design charter; the repository now contains the v0.1 implementation and hosted verifier, while executed runtime proof remains a CI gate.

Hermes remains the owner of execution, native memory, procedural learning and curation. A memory provider owns experiential memory. Temper owns only the operational evidence and its interpretation limits. Work coordination, mission knowledge, retrospectives and remediation remain external consumers or owners. No model calls, network requests, transcript reads, prompt changes, tool transformations, lesson generation, intervention, score, dashboard, provider API, automatic work creation or fleet reads. Do not add a dependency on a team project or model provider.

## What Hermes already does

| Native capability | Owner and Temper decision |
| --- | --- |
| Persistent memory, historical retrieval, skill authoring/refinement and background reviews | Hermes. Leave native capture, approval and review behavior unchanged; no backfill or second learner.[1][2] |
| Learning Journey and Curator | Hermes already displays recorded learning and tracks usage/lifecycle, including curation. Observe only what is necessary to connect activity with later outcomes; do not clone their UI, accounting or scheduling.[1][2][7] |
| External providers | Hermes owns integration. Hindsight exposes retain/recall/reflect; Temper uses none of them and neither detects nor configures a provider.[3][17] |
| Shared metrics | Native relay already receives tool and skill facts and deduplicates tool lifecycles in its task scopes. Keep that upstream behavior; do not scrape its internal ledger or require its export. Temper adds local bounded recurrence evidence. Confirm this distinction if the upstream relay gains a stable local report contract.[20] |
| Mission collaboration | Waypoint holds purposely shared mission evidence; it is not a telemetry dependency and does not own implementation or independent review.[18] |

## Host contract and coverage

The initial source target is official Hermes `v0.23.6`, `a6d60eda2aa6d0bf59189a79647ca8e35600a141`. Later upstream main was spot-checked at `7a4345b01a7f1f1da777707a473d7fa46d6f15ee`; do not advertise either a broader version range or full main compatibility from these reads.[5][19] The shipped support claim follows executed release-specific validation, not the hook inventory.

| Surface | Source finding and initial disposition |
| --- | --- |
| `post_tool_call` | Supported observer. Standard dispatch and inline tool execution emit it with nullable IDs, status and duration; it also carries raw arguments/results/errors. Native `ok`/`error` can come from tool-specific result heuristics rather than task success; some refusals precede emission, and wrappers/alternate paths may change identity or coverage. Use a small explicitly tested allowlist, structured metadata and native identity only when present. Never count a missing or ambiguous attempt as success; fixture replay and out-of-order completion must not inflate counts.[4][5][6] |
| `on_skill_lifecycle` | Supported best-effort notice after native write, with action, label, optional session/task and native `reused`/`reuse_after_patch` on loads. No general event/revision ID. Observe coarse action facts only where useful and label them observer notices, not a deduplicated change audit or proof of behavior.[4][7] |
| `register_cli_command`, `ctx.state.data_dir` | Public registration and profile-scoped location; bind the registration to its actual owner home before asynchronous work and verify multiplexed use. No arbitrary path or profile selector.[4][8][9] |
| `post_llm_call`, `on_session_finalize` | Documented/registered; not needed. Turn content and finalization are not per-tool completion; native finalization can aggregate notification text from hook results. Temper registers neither.[4][21][27] |
| `post_curator_run`, `on_session_delete` | Curator provides run/path metadata; native retention emits deletion notices. No Curator log ingestion. Avoid assuming all session-delete routes emit or that hook delivery is a deletion guarantee.[22][23] |
| `kanban_task_completed`, `kanban_task_blocked` | In native task mutation paths; coordination state is not outcome success. Neither is an MVP producer.[24][27] |
| `agent_loop_stopped`, `on_human_input_request` | Gateway stop path and native approval telemetry respectively. Not a general task completion or intervention-count contract; no collection in v0.1.[25][26] |

Run the real registration/dispatch path under CLI first. Gateway, cron, Kanban and subagents are separate compatibility rows: shared dispatch source suggests feasibility, but profile admission, event identity and lifecycle behavior need direct exercise. Stock, Hindsight, one other feasible provider, and Waypoint co-loading are separate validation rows, all initially **not executed**. Provider-neutral architecture is not proof of live provider interoperability.

## Atlas assessment

- **Adapt the concept:** classify recurring failures under stable, intelligible keys, and pair the count with relevant exposure. Atlas's classifier derives signatures from tool/class/hint using structured status, arguments and error/output scanning with redaction. Temper uses code-authored tool and outcome classes only; it does not keep hashes or snippets of raw error text, infer intent from commands, or promise interpreter-specific failure fingerprints in v0.1.[10]
- **Simplify:** Atlas starts measurement at first lesson exposure, freezes its baseline, uses minimum expected counts and a one-sided Poisson comparison for lesson verdicts, and applies separate volume/delta floors to experiments. Adopt exposure and explicit insufficient evidence as concepts. Delay statistics to v0.2; do not transfer the verdict thresholds or assume independent attempts clustered in the same session.[11][12]
- **Simplify:** Atlas uses profile databases with WAL, coalescing, a shared observer connection, a bounded pending queue and lifecycle work. Temper needs smaller bounded persistence, not Atlas's storage schema, fleet scans or operational repair. Adapt finite work, dropped-event visibility and ownership; measure before adding machinery.[13][15]
- **Leave native or exclude:** Atlas registers broad hooks and may add lesson hints and prompt sections. Those belong outside Temper, as do guardians, proactive lessons, retro automation, fleets and aggregate indices.[14][15]
- **License:** Atlas's pinned `LICENSE` is MIT and requires preserving its notice for copies or substantial portions.[16] Borrow concepts only; do not copy or translate code. GPL-3.0-or-later is the project default preference; MIT is a viable permissive alternative and not a prerequisite for conceptual reuse. No third-party source is incorporated. Select and record the operative text as part of the reviewed source slice.

## Architecture and threat model

```
Hermes passive hooks -> bounded allowlisted facts -> profile-local SQLite
                                                -> bounded CLI JSON
```

- A normalized tool observation belongs to the owning profile and eligible tool class. Count code-authored `ok`, `error`, `blocked`, and `cancelled` where producer evidence supports them; keep unknown outcomes as exclusions outside classified denominators. Label any error “observed tool error,” never an “avoidable mistake.” A deterministic pattern key can be the versioned tuple `(tool_class, outcome_class)`; no hash of free text. Do not claim identical retries or cross-session recurrence from these outcomes.
- Use a separate schema-versioned Temper store under `ctx.state.data_dir`, no native database or memory reads. Start with the minimum necessary evidence tables and derive patterns on read. If deduplication needs stable pseudonymous IDs, bound their input lengths and derive them with a profile-local keyed digest from native IDs, never argument/output content. Do not display pseudonyms; metadata can still be sensitive. With incomplete identity, explicitly report missing coverage rather than guessing or merging distinct attempts. Skill facts are action counters without names in v0.1; fingerprinted revision-level attribution remains out of scope.
- Treat all hook values as untrusted. Never write input/output text, full paths, native IDs, skill titles, tokens, provider output or raw errors, including in logs and queued work. Verify private permissions and reject unexpected path redirection under the supported threat model. Profile isolation protects normal Hermes routing, not another process with the same Unix identity or arbitrary in-process code. No cross-profile queries, third-party access, or ambient fallback to the default home.
- No blocking database work on the observer path. Normalize a constant-sized input and use one bounded non-waiting admission path; choose the simplest flush lifecycle supported by Hermes and prove it under shutdown and forced process loss. Do not promise lossless capture on interruption, durable per-process counters after sudden exit, or a hard wall-clock guarantee provided only by Python timeout settings. Counts must disclose coverage and drops where known. On corruption/unavailability, preserve the affected file, report a safe diagnostic and let Hermes continue; no auto-delete or repair. Define operator stop, remove, and explicit Temper-data purge separately. Expiry on idle may require the documented cleanup action; do not imply native session deletion erases Temper data or that purge removes backups.

## Vertical delivery and acceptance

1. **Observe:** one integrated CLI slice with native manifest, observer hooks, normalized/deduplicated tool evidence, coarse skill activity, recurring tool/outcome patterns, bounded store and status/report JSON `schema_version: 1`. Document install/disable/uninstall and data retention/purge. Start with 30 days at most, a hard admission/capacity bound and truthful retention/capacity metadata. No feature requiring an unverified hook.
2. **Validate v0.1:** pinned unmodified stock Hermes in network-denied tests after image setup; native validate/Doctor, real stock registration and producer-to-CLI path; native provider installation tests only as supported. Use unchanged output and native skill write/lock positive controls, fail-open contrasts with unavailable/corrupt storage and a competing writer, duplicate/out-of-order/conflicting and ID-less events, secret canaries across all owned artifacts, two profile homes with conflicting identities/concurrent producers, interruption, finite cleanup and uninstallation. Label exactly which runtime contexts and providers were exercised. Use no live provider calls or live profile enablement for source acceptance.
3. **Only after observation value:** compare baseline/evaluation windows within a profile and comparable workload/tool cohort. Report numerator, denominator, pp delta and relative change only for a defined nonzero baseline, coverage, observed native reuse, and known confounders including clustering, workload/model/tool/provider changes and other interventions. Empty, small, unmatched, or low-coverage windows mean insufficient evidence. Do not claim causality or adoption merely because counts changed. Use simple uncertainty summaries after independent statistical review; no agent ranking. Structured opportunities/read-only agent tools follow this evidence, not the other way around.
4. **Later only if warranted:** externally applied experiments, explicit operator-selected exports and consumer adapters. No separate task tracker, daily dashboard or auto-remediation. A separately scoped live pilot should preserve existing learning/provider settings, measure real usefulness and carry a removal plan.

### Proposed initial budgets (not measured)

- Hook callback own-time p95 ≤ 1 ms and p99 ≤ 5 ms under a representative burst on a declared runner, including full/contended input. Measure native observer-enabled delta separately against the same workload without Temper: Hermes itself may parse results only when observation is enabled. No hook-path DB/network/model calls and no raw payload copies. Finite queue initially ≤ 256 small records per process; saturate safely and report drops.
- Target ≤ 16 MiB of profile-owned on-disk SQLite database plus journal/sidecars under sustained admitted/contended workload; require an enforced finite schema/row/page bound, finite report work and low bounded DB lock waits (target ≤ 50 ms per operation). Measure sidecars rather than equating `max_page_count` with total storage. File-backed store unavailability, saturation, clock changes, lock contention and forced process exit must not derail native work.
- Record workload, sample sizes, resource limits, native oversize-path behavior and failed/untested cases. Keep latency targets descriptive during development and defer pilot if material overhead remains unexplained. Independent exact-source review covers maintainability and evidence claims; targeted security review covers callback provenance, disclosure and isolation before pilot. Hosted jobs verify pinned stock Hermes plus the candidate, not live behavior.

### Reading the hosted observation benchmark

In the candidate's pinned stock verification log, look for `Temper observation` and the four `observation_pair` records. Each pair runs the same stock `read_file` inputs in fresh sequential processes with isolated homes and identical installed plugin bytes. Only the opt-in changes. Pair order is off/on, on/off, on/off, off/on. Each arm performs eight warmups before each workload: 120 alternating present/absent reads for ordinary use, then 512 back-to-back present reads under a held SQLite write lock. In the off arm, the lock is on an unrelated disposable database. Timing covers the call to native dispatch through its return, not setup, result checks, the wait for capture, or the final recovery read.

Compare the per-pair nearest-rank p50, p95 and p99 and signed **on minus off** differences in milliseconds. Report the spread across both orders, not a pooled speedup or upper bound. `capture_before_burst` includes warmups; `burst_capture` accounts for the measured enabled burst separately with retained observations, persisted drops and exclusions. The disabled arm collects nothing. Every returned measured dispatch contributes a sample even if Temper drops the observation. A missing arm or unexplained loss is insufficient evidence, not zero overhead. The held-lock workload demonstrates pressure and recovery; its loss rate does not estimate typical loss.

A complete hosted run measures synthetic dispatch overhead, including any native observer work, on that runner. It is **insufficient for pilot readiness on its own**: the comparison does not measure callback own-time against the 1 ms p95 / 5 ms p99 targets or SQLite lock-wait duration against the 50 ms target. The existing direct-callback pressure fixture is a separate synthetic diagnostic, not a decomposition of native dispatch. The database and per-sidecar byte counts under lock and after unload are snapshots, not evidence for the sustained 16 MiB target or for peak journal growth; zero means no bytes at that snapshot. A single shared runner and tiny warmed reads cannot bound cold start, larger results, other execution paths or live-profile overhead. Timing values do not pass or fail CI.

## Sources

[1] https://hermesagent.com/docs/user-guide/features/memory
[2] https://hermesagent.com/docs/user-guide/features/curator
[3] https://hermesagent.com/docs/developer-guide/memory-provider-plugin
[4] https://hermesagent.com/docs/developer-guide/plugins
[5] https://github.com/NousResearch/hermes-agent/blob/a6d60eda2aa6d0bf59189a79647ca8e35600a141/tools/calls.py
[6] https://github.com/NousResearch/hermes-agent/blob/a6d60eda2aa6d0bf59189a79647ca8e35600a141/agent/inline_tool_executors.py
[7] https://github.com/NousResearch/hermes-agent/blob/a6d60eda2aa6d0bf59189a79647ca8e35600a141/tools/skill_usage.py
[8] https://github.com/NousResearch/hermes-agent/blob/a6d60eda2aa6d0bf59189a79647ca8e35600a141/hermes_cli/plugins_context.py
[9] https://github.com/NousResearch/hermes-agent/blob/a6d60eda2aa6d0bf59189a79647ca8e35600a141/hermes_cli/plugins_state.py
[10] https://github.com/sesantanajr/hermes-atlas-evolution/blob/e10e1cbbbf0526b910500aea0f952bd427253302/hermes_atlas_evolution/signals.py
[11] https://github.com/sesantanajr/hermes-atlas-evolution/blob/e10e1cbbbf0526b910500aea0f952bd427253302/hermes_atlas_evolution/lessons.py
[12] https://github.com/sesantanajr/hermes-atlas-evolution/blob/e10e1cbbbf0526b910500aea0f952bd427253302/hermes_atlas_evolution/experiments.py
[13] https://github.com/sesantanajr/hermes-atlas-evolution/blob/e10e1cbbbf0526b910500aea0f952bd427253302/hermes_atlas_evolution/operations.py
[14] https://github.com/sesantanajr/hermes-atlas-evolution/blob/e10e1cbbbf0526b910500aea0f952bd427253302/hermes_atlas_evolution/integration.py
[15] https://github.com/sesantanajr/hermes-atlas-evolution/blob/e10e1cbbbf0526b910500aea0f952bd427253302/hermes_atlas_evolution/fleet.py
[16] https://github.com/sesantanajr/hermes-atlas-evolution/blob/e10e1cbbbf0526b910500aea0f952bd427253302/LICENSE
[17] https://github.com/hindsightai/hindsight/blob/9f3ab14b8b00155e848682b25dd7a0893cac8c6d/README.md
[18] https://github.com/vice-magus-faolan/hermes-waypoint/blob/bc73fe8bae8036c3ac1889771c2c868b0f0ee7bf/README.md
[19] https://github.com/NousResearch/hermes-agent/blob/7a4345b01a7f1f1da777707a473d7fa46d6f15ee/tools/calls.py
[20] https://github.com/NousResearch/hermes-agent/blob/a6d60eda2aa6d0bf59189a79647ca8e35600a141/hermes_cli/observability/relay_shared_metrics.py
[21] https://github.com/NousResearch/hermes-agent/blob/a6d60eda2aa6d0bf59189a79647ca8e35600a141/hermes_cli/lifecycle.py
[22] https://github.com/NousResearch/hermes-agent/blob/a6d60eda2aa6d0bf59189a79647ca8e35600a141/agent/curator.py
[23] https://github.com/NousResearch/hermes-agent/blob/a6d60eda2aa6d0bf59189a79647ca8e35600a141/session_retention.py
[24] https://github.com/NousResearch/hermes-agent/blob/a6d60eda2aa6d0bf59189a79647ca8e35600a141/hermes_cli/kanban_db.py
[25] https://github.com/NousResearch/hermes-agent/blob/a6d60eda2aa6d0bf59189a79647ca8e35600a141/gateway/run_agent_cache.py
[26] https://github.com/NousResearch/hermes-agent/blob/a6d60eda2aa6d0bf59189a79647ca8e35600a141/approval/human_input_hooks.py
[27] https://github.com/NousResearch/hermes-agent/blob/a6d60eda2aa6d0bf59189a79647ca8e35600a141/hermes_cli/plugins.py
