# Flame-Chase

**Flame-Chase** (`flame_chase`) is an [hmz](https://github.com/humanfia/humanize) flow package where agents take turns on the same task in fresh sessions, sharing only the repository.

It consolidates Flame-Chase and all of its variants into **two parameterized entries**:

| Entry | Ref | What it does |
| --- | --- | --- |
| **Flame-Chase** (default) | `flame_chase` | Two agents (or one) alternate in fresh sessions, with optional per-chaser quotas, periodic `cleaner` epochs (`cleanup_turns > 0`), or fixed-*k* evaluator interruption (`interrupt_mode="fixed_k"`). |
| **Parallel Flame-Chase** | `flame_chase:parallel` | Three lanes of alternating agents planned once by a `coordinator`, integrating via receipt-backed Git PRs (`integration="git_pr"`) or report sharing (`integration="report"`). |

## Table of Contents

- [Background](#background)
- [Install](#install)
- [Entry 1: `flame_chase`](#entry-1-flame_chase)
  - [Roles](#roles)
  - [Quotas](#quotas)
  - [Cleanup (`cleanup_turns > 0`)](#cleanup-cleanup_turns--0)
  - [Fixed Interrupt (`interrupt_mode="fixed_k"`)](#fixed-interrupt-interrupt_modefixed_k)
- [Entry 2: `flame_chase:parallel`](#entry-2-flame_chaseparallel)
  - [Roles](#parallel-roles)
  - [Parameters](#parallel-parameters)
  - [Integration Modes](#integration-modes)
- [Development](#development)
- [License](#license)

## Background

The name comes from Amphoreus (翁法罗斯), a world in *Honkai: Star Rail*, where the Chrysos Heirs (黄金裔) set out on the Flame-Chase Journey (逐火之旅) across eternal recurrences. A flame chase keeps that shape: agents take up the task in turn, each turn starts afresh with no memory of the last, and what one leaves in the workspace is where the next begins. The run's budget ends the loop.

## Install

You need [hmz](https://github.com/humanfia/humanize) (`>= 0.4`). In `hmz`, open `/flows`, go to **Flowverses → official → Flame-Chase**, and install it; or run straight from GitHub:

```sh
hmz exec -f git+https://github.com/humanfia/flame-chase@v1.0.0 ...
```

---

## Entry 1: `flame_chase`

Standard two-agent alternation:

```sh
hmz exec -f flame_chase \
  -a first_chaser=claude/claude-opus-5:high \
  -a second_chaser=codex/gpt-5.6-sol:high \
  -p budget.cost=10 "the task"
```

Omit `second_chaser` to run a single-agent fresh-session loop (Ralph Loop shape). Whose turn is next is persisted in flow state, so `--resume` picks up with that chaser (except under `interrupt_mode="fixed_k"`, which refuses resume to preserve evaluator ledger integrity).

### Roles

| Role | Required | Notes |
| --- | --- | --- |
| `first_chaser` | Yes | Takes the first turn, and every other turn when `second_chaser` is set. Any harness works. |
| `second_chaser` | No | Alternates with `first_chaser`. Required when `interrupt_mode="fixed_k"`. |
| `cleaner` | No | Required when `cleanup_turns > 0`. Runs periodic workspace distillation epochs (supports mid-turn steering). |
| `human` | Auto | Injected by `hmz`. Asked only to confirm starting on an oversized workspace during cleanup. |

### Quotas

Optional per-turn caps in standard mode. A turn that hits its own quota is cut off immediately and hands over to the next chaser.

| Param | Default | Description |
| --- | --- | --- |
| `first_chaser_duration` | none | Seconds one turn of `first_chaser` may run for. |
| `first_chaser_cost` | none | USD one turn of `first_chaser` may spend. |
| `first_chaser_output_tokens` | none | Output tokens one turn of `first_chaser` may write. |
| `second_chaser_duration` | none | Seconds one turn of `second_chaser` may run for. |
| `second_chaser_cost` | none | USD one turn of `second_chaser` may spend. |
| `second_chaser_output_tokens` | none | Output tokens one turn of `second_chaser` may write. |

### Cleanup (`cleanup_turns > 0`)

Enable periodic workspace distillation by setting `cleanup_turns > 0`, `work_paths`, and providing a `cleaner` agent. Every `cleanup_turns` coding turns, `cleaner` keeps the work under `work_paths`, deletes strays, writes a concise `NEXT.md`, and collapses git history into a single distilled commit (archiving the replaced history outside the repo).

> [!WARNING]
> **Each cleaning rewrites your git history** into a single commit (`epoch N: distilled tree`), archiving the previous history outside the repository. See [`_agent_cleanup/README.md`](_agent_cleanup/README.md) for archive details. Run this on a clone you are willing to have rewritten.

```sh
hmz exec -f flame_chase \
  -a first_chaser=claude/claude-opus-5:high \
  -a second_chaser=codex/gpt-5.6-sol:high \
  -a cleaner=claude/claude-opus-5:high \
  -p cleanup_turns=3 -p work_paths=src \
  -p budget.duration=12h,budget.cost=100 "$(cat TASK.md)"
```

| Param | Default | Description |
| --- | --- | --- |
| `cleanup_turns` | `0` | Completed coding turns between cleaning epochs (`0` disables cleanup). |
| `work_paths` | `()` | Required when `cleanup_turns > 0`. Comma-separated or JSON list of relative, non-overlapping paths agents may create or revise. |
| `next_lines` | `10` | Maximum lines allowed in `NEXT.md`. |
| `comment_lines` | `30` | Cap on total comment lines across `work_paths` (reported, never mechanically stripped). |
| `repairs` | `2` | Repair turns given to `cleaner` before mechanical cuts. |
| `check_command` | `""` | Post-cleaning correctness command; if it fails, the cleaning is reverted. |
| `session_timeout_minutes` | `240` | Minutes before a turn is asked to wrap up (`0` disables). Non-steering harnesses fall back to the hard timeout budget. |
| `idle_timeout_minutes` | `20` | Minutes with no usage progress before an idle reminder (`0` disables). |
| `stop_grace_minutes` | `10` | Grace minutes after wrap-up before hard cutoff. |
| `max_tracked_file_mb` | `10` | Files larger than this are never committed. |
| `confirm_large_workspace_copies` | `true` | Ask `human` before copying an oversized workspace (> 5,000 files or 1 GiB). |

### Fixed Interrupt (`interrupt_mode="fixed_k"`)

Brings the [HMA](https://github.com/humanfia/hma) fixed-*k* alternation protocol to `flame_chase`: two agents alternate in fresh sessions while a trusted evaluator closes admission after *k* accepted experiments, followed by one blind final-selection review turn. Cannot be combined with `cleanup_turns > 0`, requires `second_chaser`, and is intentionally **not resumable**.

| Param | Default | Description |
| --- | --- | --- |
| `interrupt_mode` | `"none"` | Set to `"fixed_k"` to enable fixed-*k* interruption. |
| `gate_config` | none | Absolute path to native MLE evaluator connection JSON (see [`_fixed_interrupt/gate.example.json`](_fixed_interrupt/gate.example.json)); omit for FlowBench. |
| `run_dir` | none | New absolute controller output directory outside the workspace. |
| `evaluator_url` | `http://evaluator` | FlowBench evaluator URL used when `gate_config` is unset. |
| `max_valid_submissions_per_session` | `5` | *k*: accepted experiments before a session closes. |
| `active_time_limit_seconds` | none | Total wall clock including review (falls back to run budget duration, else 6 hours). |
| `review_reserve_seconds` | `900` | Wall time reserved at the end for review and finalization. |
| `review_turn_seconds` | `600` | Maximum reviewer execution time. |
| `finalize_reserve_seconds` | `60` | Reserve for finalization. |
| `cleanup_reserve_seconds` | `35` | Reserve for session cleanup. |
| `build_timeout_seconds` | `900` | Timeout for one FlowBench `submit.sh` build. |
| `poll_seconds` | `0.25` | Accepted-count polling interval (max `5`). |
| `rest_seconds` | `1` | Rest between turns (max `60`). |

#### Starting the trusted native MLE admission service

Keep evaluator and control files outside the agent workspace, create a random control key, and start `evaluator.py` from a clone of this repository:

```sh
mkdir -p /ABS/trusted
python3 -c 'import pathlib,secrets; p=pathlib.Path("/ABS/trusted/control.key"); p.write_text(secrets.token_urlsafe(32)); p.chmod(0o600)'

PYTHONPATH=/ABS/flame-chase python -m _fixed_interrupt.evaluator \
  --base /ABS/evaluator/workspace/.flowbench/mle-evaluator-server.py \
  --control /ABS/trusted/turns.json \
  --key-file /ABS/trusted/control.key \
  --host 127.0.0.1 --port 8765
```

Then run:

```sh
hmz exec -f flame_chase \
  -a first_chaser=claude/claude-opus-5:max \
  -a second_chaser=codex/gpt-5.6-sol:max \
  -p interrupt_mode=fixed_k \
  -p gate_config=/ABS/trusted/gate.json \
  -p run_dir=/ABS/results/new-task-run \
  -p budget.duration=6h \
  "$(cat TASK.md)"
```

---

## Entry 2: `flame_chase:parallel`

Chase three leads at once. A `coordinator` plans three lanes; in each lane two actors take turns in fresh sessions and exchange structured reports.

```sh
hmz exec -f flame_chase:parallel \
  -a coordinator=codex/gpt-5.6-sol:max \
  -a lane_1_actor_a=codex/gpt-5.6-sol:max,lane_1_actor_b=claude/claude-opus-5:max \
  -a lane_2_actor_a=claude/claude-opus-5:max,lane_2_actor_b=codex/gpt-5.6-sol:max \
  -a lane_3_actor_a=claude/claude-opus-5:max,lane_3_actor_b=codex/gpt-5.6-sol:max \
  -p integration=git_pr -p budget.duration=12h,budget.cost=500 "$(cat TASK.md)"
```

See [`examples/git-pr.sh`](examples/git-pr.sh) for a full script.

![AOPT ordinary run, all agents' aggregate output tokens](assets/aopt_all_agents.png)

![AOPT ordinary run, the most output tokens any one non-parallel path spent](assets/aopt_max_nonparallel.png)

### Parallel Roles

| Role | Required | Description |
| --- | --- | --- |
| `coordinator` | Yes | Plans the three lanes once. Narrowed automatically to the active integration mode's permissions and skill. |
| `lane_1_actor_a` · `lane_1_actor_b` | Yes | Lane 1 alternating actors. |
| `lane_2_actor_a` · `lane_2_actor_b` | Yes | Lane 2 alternating actors. |
| `lane_3_actor_a` · `lane_3_actor_b` | Yes | Lane 3 alternating actors. |
| `human` | Auto | Injected by `hmz`. Asked only to confirm copying an oversized workspace. |

### Parallel Parameters

| Param | Default | Description |
| --- | --- | --- |
| `integration` | `"git_pr"` | `"git_pr"` for deterministic receipt-backed PR merges into a shadow central repo; `"report"` for Lane 1 write-tree + report/artifact sharing. |
| `rest_seconds` | `1.0` | Scheduler rest between control passes (`0.05` to `60`). |
| `resume_mode` | `"auto"` | `"auto"` resumes a compatible earlier run; `"fresh"` starts a new run. |
| `confirm_large_workspace_copies` | `false` | Ask before copying an oversized workspace. |
| `workspace_file_warning_threshold` | `5000` | File-count warning threshold. |
| `workspace_copy_warning_threshold_bytes` | `1073741824` | Copy-size warning threshold (1 GiB). |

### Integration Modes

- **`integration="git_pr"`** (default): Each lane works in its own clone, evaluates candidates with `pfc evaluate -- <command>` to produce tamper-evident receipts, and opens pull requests. Only a receipt-backed candidate that strictly improves on `main` is merged. See [`_parallel_flame_chase_git_pr/README.md`](_parallel_flame_chase_git_pr/README.md).
- **`integration="report"`**: Only Lane 1 writes your workspace; Lanes 2 and 3 work on private copies and share structured reports and hashed artifacts through a cross-lane leaderboard. See [`_parallel_flame_chase/README.md`](_parallel_flame_chase/README.md).

## Development

With [uv](https://docs.astral.sh/uv/):

```sh
uv sync
uv run ruff check
uv run ruff format --check
uv run pytest
```

## License

[Apache-2.0](LICENSE) © Humanfia
