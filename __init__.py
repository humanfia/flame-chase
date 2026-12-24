"""Flame-Chase and its parameterized variants as hmz flows.

Two public entries:

- `flame_chase` (default): one to five agents alternate in fresh sessions on the same
  task, with optional per-chaser quotas, periodic cleaner epochs (`cleanup_turns > 0`),
  or fixed-k evaluator interruption (`interrupt_mode="fixed_k"`).
- `flame_chase:parallel`: three lanes of alternating agents coordinated once,
  integrating via receipt-backed Git PRs (`integration="git_pr"`) or report sharing
  (`integration="report"`).
"""

from __future__ import annotations

import datetime
import json
import math
from typing import Any, Literal

import pydantic
from hmz.flows import (
    Agent,
    AgentCollection,
    Budget,
    BudgetExceeded,
    EnvCollection,
    FlowContext,
    FlowException,
    FlowParams,
    Outworlder,
    Permission,
    SteeringAgentMixin,
    allow,
    flow,
)
from pydantic import Field, field_validator, model_validator

from _agent_cleanup import Config as CleanupConfig
from _agent_cleanup import Workspace as CleanupWorkspace
from _agent_cleanup import drive as drive_cleanup
from _agent_cleanup.config import validate_work_paths
from _agent_cleanup.loop import epoch, turn
from _fixed_interrupt.api import Params as FixedInterruptParams
from _fixed_interrupt.flow import fixed_interrupt_turn
from _fixed_interrupt.runtime import execute as execute_fixed_interrupt
from _parallel_flame_chase.core.api import (
    DEFAULT_WORKSPACE_COPY_WARNING_THRESHOLD_BYTES,
    DEFAULT_WORKSPACE_FILE_WARNING_THRESHOLD,
)
from _parallel_flame_chase.core.api import SKILL as REPORT_SKILL
from _parallel_flame_chase.core.api import Params as ReportParallelParams
from _parallel_flame_chase.core.api import Workspace as ParallelWorkspace
from _parallel_flame_chase.flow import parallel_lane_turn, parallel_plan
from _parallel_flame_chase.runtime import execute as execute_report_parallel
from _parallel_flame_chase_git_pr.flow import Params as GitPRParams
from _parallel_flame_chase_git_pr.flow import (
    parallel_git_pr_lane_turn,
    parallel_git_pr_plan,
)
from _parallel_flame_chase_git_pr.runtime import SKILL as GIT_PR_SKILL
from _parallel_flame_chase_git_pr.runtime import GitPRRuntime

CHASER_ROLES = (
    "first_chaser",
    "second_chaser",
    "third_chaser",
    "fourth_chaser",
    "fifth_chaser",
)

LANE_ROLES = (
    "lane_1_actor_a",
    "lane_1_actor_b",
    "lane_2_actor_a",
    "lane_2_actor_b",
    "lane_3_actor_a",
    "lane_3_actor_b",
)


class Cleaner(Agent, SteeringAgentMixin):
    """Periodic workspace cleaner; supports mid-turn steering reminders."""


class Agents(AgentCollection):
    """Agents for `flame_chase`: one to five chasers, an optional cleaner, and human."""

    first_chaser: Agent
    second_chaser: Agent | None = None
    third_chaser: Agent | None = None
    fourth_chaser: Agent | None = None
    fifth_chaser: Agent | None = None
    cleaner: Cleaner | None = None
    human: Outworlder


class Envs(EnvCollection):
    """The workspace the run was started in."""

    workspace: CleanupWorkspace


class Params(FlowParams):
    """Parameters for `flame_chase`, grouped into Quotas, Cleanup, and Fixed Interrupt."""

    model_config = pydantic.ConfigDict(extra="forbid", allow_inf_nan=False)

    # --- Quotas ---
    first_chaser_duration: float | None = Field(
        default=None,
        ge=0,
        json_schema_extra={"section": "Quotas"},
        description="Seconds one turn of the first chaser may run for.",
    )
    first_chaser_cost: float | None = Field(
        default=None,
        ge=0,
        json_schema_extra={"section": "Quotas"},
        description="USD one turn of the first chaser may spend.",
    )
    first_chaser_output_tokens: int | None = Field(
        default=None,
        ge=0,
        json_schema_extra={"section": "Quotas"},
        description="Tokens one turn of the first chaser may write.",
    )
    second_chaser_duration: float | None = Field(
        default=None,
        ge=0,
        json_schema_extra={"section": "Quotas"},
        description="Seconds one turn of the second chaser may run for.",
    )
    second_chaser_cost: float | None = Field(
        default=None,
        ge=0,
        json_schema_extra={"section": "Quotas"},
        description="USD one turn of the second chaser may spend.",
    )
    second_chaser_output_tokens: int | None = Field(
        default=None,
        ge=0,
        json_schema_extra={"section": "Quotas"},
        description="Tokens one turn of the second chaser may write.",
    )
    third_chaser_duration: float | None = Field(
        default=None,
        ge=0,
        json_schema_extra={"section": "Quotas"},
        description="Seconds one turn of the third chaser may run for.",
    )
    third_chaser_cost: float | None = Field(
        default=None,
        ge=0,
        json_schema_extra={"section": "Quotas"},
        description="USD one turn of the third chaser may spend.",
    )
    third_chaser_output_tokens: int | None = Field(
        default=None,
        ge=0,
        json_schema_extra={"section": "Quotas"},
        description="Tokens one turn of the third chaser may write.",
    )
    fourth_chaser_duration: float | None = Field(
        default=None,
        ge=0,
        json_schema_extra={"section": "Quotas"},
        description="Seconds one turn of the fourth chaser may run for.",
    )
    fourth_chaser_cost: float | None = Field(
        default=None,
        ge=0,
        json_schema_extra={"section": "Quotas"},
        description="USD one turn of the fourth chaser may spend.",
    )
    fourth_chaser_output_tokens: int | None = Field(
        default=None,
        ge=0,
        json_schema_extra={"section": "Quotas"},
        description="Tokens one turn of the fourth chaser may write.",
    )
    fifth_chaser_duration: float | None = Field(
        default=None,
        ge=0,
        json_schema_extra={"section": "Quotas"},
        description="Seconds one turn of the fifth chaser may run for.",
    )
    fifth_chaser_cost: float | None = Field(
        default=None,
        ge=0,
        json_schema_extra={"section": "Quotas"},
        description="USD one turn of the fifth chaser may spend.",
    )
    fifth_chaser_output_tokens: int | None = Field(
        default=None,
        ge=0,
        json_schema_extra={"section": "Quotas"},
        description="Tokens one turn of the fifth chaser may write.",
    )

    # --- Cleanup ---
    cleanup_turns: int = Field(
        default=0,
        ge=0,
        json_schema_extra={"section": "Cleanup"},
        description="Completed coding turns between cleaning epochs; 0 disables cleanup.",
    )
    work_paths: tuple[str, ...] = Field(
        default=(),
        json_schema_extra={"section": "Cleanup"},
        description=(
            "Relative, non-overlapping files or directories where agents may create "
            "or revise task work when cleanup_turns > 0; e.g. `-p work_paths=src,lib`."
        ),
    )
    next_lines: int = Field(
        default=10,
        ge=1,
        json_schema_extra={"section": "Cleanup"},
        description="The most lines NEXT.md may hold.",
    )
    comment_lines: int = Field(
        default=30,
        ge=0,
        json_schema_extra={"section": "Cleanup"},
        description=(
            "Cap on total comment lines across supported sources under work_paths; "
            "an overage is printed, never mechanically stripped."
        ),
    )
    repairs: int = Field(
        default=2,
        ge=0,
        json_schema_extra={"section": "Cleanup"},
        description=(
            "Times an over-measure is handed back to the same cleaner session before "
            "the flow cuts mechanically."
        ),
    )
    check_command: str = Field(
        default="",
        json_schema_extra={"section": "Cleanup"},
        description=(
            "Correctness check run in the working directory after a cleaning, held to "
            "an hour; empty skips the check and the revert."
        ),
    )
    session_timeout_minutes: float = Field(
        default=240.0,
        ge=0,
        json_schema_extra={"section": "Cleanup"},
        description="Minutes per turn before a wrap-up request; 0 disables it.",
    )
    idle_timeout_minutes: float = Field(
        default=20.0,
        ge=0,
        json_schema_extra={"section": "Cleanup"},
        description="Minutes without token usage increasing before a reminder; 0 disables it.",
    )
    stop_grace_minutes: float = Field(
        default=10.0,
        ge=0,
        json_schema_extra={"section": "Cleanup"},
        description="Minutes after the wrap-up request before the turn is cut off.",
    )
    max_tracked_file_mb: float = Field(
        default=10.0,
        gt=0,
        json_schema_extra={"section": "Cleanup"},
        description=(
            "Files over this many MB are never committed: the flow leaves them out and "
            "the repository's pre-commit hook refuses them."
        ),
    )
    confirm_large_workspace_copies: bool = Field(
        default=True,
        json_schema_extra={"section": "Cleanup"},
        description=(
            "Ask before cleaning a workspace too large to copy aside every epoch; "
            "off only warns."
        ),
    )

    # --- Fixed Interrupt ---
    interrupt_mode: Literal["none", "fixed_k"] = Field(
        default="none",
        json_schema_extra={"section": "Fixed Interrupt"},
        description="Interruption mode: 'none' for standard alternation, 'fixed_k' for evaluator-gated fixed-k interruption.",
    )
    gate_config: str | None = Field(
        default=None,
        json_schema_extra={"section": "Fixed Interrupt"},
        description=(
            "Absolute path to the trusted native evaluator connection JSON; "
            "unset for a FlowBench task."
        ),
    )
    run_dir: str | None = Field(
        default=None,
        json_schema_extra={"section": "Fixed Interrupt"},
        description=(
            "New absolute controller output directory, outside the workspace; "
            "a fresh one under ~/.fixed_interrupt_flame_chase/ when unset."
        ),
    )
    evaluator_url: str = Field(
        default="http://evaluator",
        json_schema_extra={"section": "Fixed Interrupt"},
        description="The FlowBench evaluator, used when no gate_config is given.",
    )
    max_valid_submissions_per_session: int = Field(
        default=5,
        ge=1,
        strict=True,
        json_schema_extra={"section": "Fixed Interrupt"},
        description="k: accepted experiments before an option closes.",
    )
    active_time_limit_seconds: float | None = Field(
        default=None,
        gt=0,
        json_schema_extra={"section": "Fixed Interrupt"},
        description=(
            "The whole run's wall clock, review included; the run budget's "
            "duration when unset, else six hours."
        ),
    )
    review_reserve_seconds: float = Field(
        default=900,
        gt=0,
        json_schema_extra={"section": "Fixed Interrupt"},
        description="Wall time reserved at the end for review and finalization.",
    )
    review_turn_seconds: float = Field(
        default=600,
        gt=0,
        json_schema_extra={"section": "Fixed Interrupt"},
        description="The most the reviewer may execute.",
    )
    finalize_reserve_seconds: float = Field(
        default=60,
        gt=0,
        json_schema_extra={"section": "Fixed Interrupt"},
        description="Reserve for finalization.",
    )
    cleanup_reserve_seconds: float = Field(
        default=35,
        gt=0,
        json_schema_extra={"section": "Fixed Interrupt"},
        description="Reserve for session cleanup.",
    )
    build_timeout_seconds: float = Field(
        default=900,
        gt=0,
        json_schema_extra={"section": "Fixed Interrupt"},
        description="How long one FlowBench submit.sh may run.",
    )
    poll_seconds: float = Field(
        default=0.25,
        gt=0,
        le=5,
        json_schema_extra={"section": "Fixed Interrupt"},
        description="How often a running turn's accepted count is checked.",
    )
    rest_seconds: float = Field(
        default=1,
        ge=0,
        le=60,
        json_schema_extra={"section": "Fixed Interrupt"},
        description="Seconds to rest between one turn and the next.",
    )

    @field_validator("work_paths", mode="before")
    @classmethod
    def _read_work_paths(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        if value.lstrip().startswith("["):
            return json.loads(value)
        return tuple(part.strip() for part in value.split(",") if part.strip())

    @field_validator("work_paths")
    @classmethod
    def _validate_work_paths(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if not value:
            return value
        return validate_work_paths(value)

    @model_validator(mode="after")
    def _validate_modes(self) -> Params:
        if self.interrupt_mode == "fixed_k" and self.cleanup_turns > 0:
            raise ValueError(
                "interrupt_mode='fixed_k' cannot be combined with cleanup_turns > 0"
            )
        if self.cleanup_turns > 0 and not self.work_paths:
            raise ValueError("work_paths is required when cleanup_turns > 0")
        if self.interrupt_mode == "fixed_k":
            total = (
                self.active_time_limit_seconds
                if self.active_time_limit_seconds is not None
                else math.inf
            )
            owed = (
                self.review_turn_seconds
                + self.finalize_reserve_seconds
                + self.cleanup_reserve_seconds
            )
            if owed >= self.review_reserve_seconds:
                raise ValueError(
                    "review reserve must exceed reviewer, cleanup and finalization time"
                )
            if self.review_reserve_seconds >= total:
                raise ValueError("review reserve leaves no exploration time")
        return self


def _quota(params: Params, role: str) -> Budget | None:
    """The budget one turn of `role` is held to, cut off at once; None for no quota."""
    duration = getattr(params, f"{role}_duration")
    cost = getattr(params, f"{role}_cost")
    tokens = getattr(params, f"{role}_output_tokens")
    if duration is None and cost is None and tokens is None:
        return None
    return Budget(
        duration=None if duration is None else datetime.timedelta(seconds=duration),
        cost=cost,
        output_tokens=tokens,
        graceful=False,
    )


def _to_cleanup_config(params: Params) -> CleanupConfig:
    return CleanupConfig(
        work_paths=params.work_paths,
        cleanup_turns=params.cleanup_turns,
        next_lines=params.next_lines,
        comment_lines=params.comment_lines,
        repairs=params.repairs,
        check_command=params.check_command,
        session_timeout_minutes=params.session_timeout_minutes,
        idle_timeout_minutes=params.idle_timeout_minutes,
        stop_grace_minutes=params.stop_grace_minutes,
        max_tracked_file_mb=params.max_tracked_file_mb,
        confirm_large_workspace_copies=params.confirm_large_workspace_copies,
    )


def _to_fixed_interrupt_params(params: Params) -> FixedInterruptParams:
    return FixedInterruptParams(
        gate_config=params.gate_config,
        run_dir=params.run_dir,
        evaluator_url=params.evaluator_url,
        max_valid_submissions_per_session=params.max_valid_submissions_per_session,
        active_time_limit_seconds=params.active_time_limit_seconds,
        review_reserve_seconds=params.review_reserve_seconds,
        review_turn_seconds=params.review_turn_seconds,
        finalize_reserve_seconds=params.finalize_reserve_seconds,
        cleanup_reserve_seconds=params.cleanup_reserve_seconds,
        build_timeout_seconds=params.build_timeout_seconds,
        poll_seconds=params.poll_seconds,
        rest_seconds=params.rest_seconds,
    )


@flow(
    agents=Agents,
    envs=Envs,
    params=Params,
    name="flame_chase",
    resumable=True,
)
async def flame_chase(
    task: str, *, agents: Agents, envs: Envs, params: Params, ctx: FlowContext
) -> dict[str, Any] | None:
    """One to five agents alternate in fresh sessions, with optional cleanup or fixed-k interruption."""
    active_roles = tuple(role for role in CHASER_ROLES if agents.get(role) is not None)

    if params.interrupt_mode == "fixed_k":
        if len(active_roles) < 2:
            raise FlowException(
                "interrupt_mode='fixed_k' requires at least two chasers"
            )
        state = ctx.state
        if ctx.resumed or (state is not None and "fixed_interrupt_started" in state):
            raise FlowException("fixed_interrupt is not resumable")
        if state is not None:
            state["fixed_interrupt_started"] = True
        return await execute_fixed_interrupt(
            task,
            {role: agents[role] for role in active_roles},
            envs,
            _to_fixed_interrupt_params(params),
            ctx=ctx,
            turn=fixed_interrupt_turn,
        )

    if params.cleanup_turns > 0:
        cleaner = agents.get("cleaner")
        if cleaner is None:
            raise FlowException("cleanup_turns > 0 requires a cleaner agent")
        coders = tuple(agents[role] for role in active_roles)
        kept_under = (
            "flame_chase_agent_cleanup"
            if len(coders) > 1
            else "ralph_loop_agent_cleanup"
        )
        await drive_cleanup(
            "flame_chase",
            coders,
            cleaner,
            agents["human"],
            task,
            _to_cleanup_config(params),
            ctx,
            envs["workspace"],
            kept_under=kept_under,
        )
        return None

    state = ctx.state
    assert state is not None
    roles = active_roles
    quotas = {role: _quota(params, role) for role in roles}
    turn_index = (state["turn"] if "turn" in state else 0) % len(roles)
    while True:
        role = roles[turn_index]
        chaser = agents[role]
        session = await chaser.spawn()
        try:
            await chaser.run(
                task, session=session, env=envs["workspace"], budget=quotas[role]
            )
        except BudgetExceeded as error:
            if not error.own:
                raise
        state["turn"] = turn_index = (turn_index + 1) % len(roles)


# ---------------------------------------------------------------------------
# Entry 2: Parallel Flame-Chase (`flame_chase:parallel`)
# ---------------------------------------------------------------------------


class ParallelActor(Agent):
    """Coordinator or lane actor; narrowed per integration mode via `derive()`."""

    _permission = Permission(preset="danger-full-access")
    _skills = (GIT_PR_SKILL, REPORT_SKILL)


class ParallelAgents(AgentCollection):
    """Coordinator, three two-actor lanes, and human."""

    coordinator: ParallelActor
    lane_1_actor_a: ParallelActor
    lane_1_actor_b: ParallelActor
    lane_2_actor_a: ParallelActor
    lane_2_actor_b: ParallelActor
    lane_3_actor_a: ParallelActor
    lane_3_actor_b: ParallelActor
    human: Outworlder


class ParallelEnvs(EnvCollection):
    """The source workspace for parallel lanes."""

    workspace: ParallelWorkspace


class ParallelParams(FlowParams):
    """Parameters for `flame_chase:parallel`."""

    integration: Literal["git_pr", "report"] = Field(
        default="git_pr",
        description=(
            "How lanes integrate: 'git_pr' merges receipt-backed pull requests into a "
            "shadow central repo; 'report' lets lane 1 write the tree while lanes 2-3 "
            "share reports and artifacts."
        ),
    )
    rest_seconds: float = Field(
        default=1.0,
        ge=0.05,
        le=60.0,
        description="Seconds the single-writer scheduler rests between control passes.",
    )
    resume_mode: Literal["auto", "fresh"] = Field(
        default="auto",
        description="Resume compatible Humanize state, or deliberately start a fresh run.",
    )
    confirm_large_workspace_copies: bool = Field(
        default=False,
        description=(
            "Ask before materializing an oversized workspace; otherwise warn and continue."
        ),
    )
    workspace_file_warning_threshold: int = Field(
        default=DEFAULT_WORKSPACE_FILE_WARNING_THRESHOLD,
        ge=1,
        le=100_000_000,
        description="Regular-file count that marks a source workspace as oversized.",
    )
    workspace_copy_warning_threshold_bytes: int = Field(
        default=DEFAULT_WORKSPACE_COPY_WARNING_THRESHOLD_BYTES,
        ge=1,
        le=1_000_000_000_000_000,
        description=(
            "Estimated bytes across new workspace materializations that trigger a warning."
        ),
    )


@flow(
    agents=ParallelAgents,
    envs=ParallelEnvs,
    params=ParallelParams,
    name="parallel",
    resumable=True,
)
async def parallel(
    task: str,
    *,
    agents: ParallelAgents,
    envs: ParallelEnvs,
    params: ParallelParams,
    ctx: FlowContext,
) -> None:
    """Multiple lanes of alternating agents coordinated once, integrating via Git PRs or reports."""
    if params.integration == "git_pr":
        git_pr_agents = {
            "orchestrator": agents["coordinator"].derive(
                permission=Permission(),
                skills=(GIT_PR_SKILL,),
            ),
            "human": agents["human"],
            **{
                role: agents[role].derive(
                    permission=Permission(granular=(allow("~"),)),
                    skills=(GIT_PR_SKILL,),
                )
                for role in LANE_ROLES
            },
        }
        git_pr_params = GitPRParams(
            rest_seconds=params.rest_seconds,
            resume_mode=params.resume_mode,
            confirm_large_workspace_copies=params.confirm_large_workspace_copies,
            workspace_file_warning_threshold=params.workspace_file_warning_threshold,
            workspace_copy_warning_threshold_bytes=params.workspace_copy_warning_threshold_bytes,
        )
        await GitPRRuntime(
            task,
            agents=git_pr_agents,
            envs=envs,
            params=git_pr_params,
            ctx=ctx,
            plan=parallel_git_pr_plan,
            lane_turn=parallel_git_pr_lane_turn,
        ).run()
        return

    report_agents = {
        "coordinator": agents["coordinator"].derive(skills=(REPORT_SKILL,)),
        "human": agents["human"],
        **{role: agents[role].derive(skills=(REPORT_SKILL,)) for role in LANE_ROLES},
    }
    report_params = ReportParallelParams(
        rest_seconds=params.rest_seconds,
        resume_mode=params.resume_mode,
        confirm_large_workspace_copies=params.confirm_large_workspace_copies,
        workspace_file_warning_threshold=params.workspace_file_warning_threshold,
        workspace_copy_warning_threshold_bytes=params.workspace_copy_warning_threshold_bytes,
    )
    await execute_report_parallel(
        report_agents,
        envs,
        task,
        report_params,
        ctx,
        planner=parallel_plan,
        lane_turn=parallel_lane_turn,
    )


__all__ = [
    "Agents",
    "Cleaner",
    "Envs",
    "ParallelActor",
    "ParallelAgents",
    "ParallelEnvs",
    "ParallelParams",
    "Params",
    "epoch",
    "fixed_interrupt_turn",
    "flame_chase",
    "parallel",
    "parallel_git_pr_lane_turn",
    "parallel_git_pr_plan",
    "parallel_lane_turn",
    "parallel_plan",
    "turn",
]
