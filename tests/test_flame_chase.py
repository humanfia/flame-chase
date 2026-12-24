"""Unified `flame_chase` and `flame_chase:parallel` contract, dispatch, and validation tests."""

from __future__ import annotations

import datetime
from pathlib import Path
from typing import Any

import pydantic
import pytest
from hmz.flows import (
    Budget,
    CostExceeded,
    DurationExceeded,
    FlowException,
    HarnessRefused,
    Outworlder,
    Permission,
)
from hmz.runtime.flowing.fakes import FakeAgentDriver, FakeEnvDriver, run_fake

from tests import doubles
from tests.kit import loaded

ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------------
# Entry 1: `flame_chase` standard alternation & quotas
# ---------------------------------------------------------------------------


@pytest.fixture
def chase(engine: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    return doubles.load(monkeypatch, "__init__")


def test_flame_chase_contract_and_param_sections() -> None:
    flow = loaded("flame_chase")
    declared = flow.describe()
    assert declared.name == "flame_chase"
    assert declared.resumable is True
    assert not declared.hidden

    roles = {role.name: role for role in declared.agents}
    assert list(roles) == [
        "first_chaser",
        "second_chaser",
        "third_chaser",
        "fourth_chaser",
        "fifth_chaser",
        "cleaner",
        "human",
    ]
    assert roles["first_chaser"].required is True
    assert roles["first_chaser"].capabilities == frozenset()
    for optional_role in (
        "second_chaser",
        "third_chaser",
        "fourth_chaser",
        "fifth_chaser",
    ):
        assert roles[optional_role].required is False
        assert roles[optional_role].capabilities == frozenset()
    assert roles["cleaner"].required is False
    assert roles["human"].auto is True
    assert roles["human"].declared is Outworlder

    sections = {
        name: (field.json_schema_extra or {}).get("section")
        for name, field in declared.params.model_fields.items()
    }
    assert sections["first_chaser_cost"] == "Quotas"
    assert sections["third_chaser_cost"] == "Quotas"
    assert sections["fourth_chaser_duration"] == "Quotas"
    assert sections["fifth_chaser_output_tokens"] == "Quotas"
    assert sections["cleanup_turns"] == "Cleanup"
    assert sections["work_paths"] == "Cleanup"
    assert sections["interrupt_mode"] == "Fixed Interrupt"
    assert sections["gate_config"] == "Fixed Interrupt"


def test_params_validation_and_mutual_exclusion() -> None:
    params_cls = loaded("flame_chase").describe().params

    # Defaults are valid
    default = params_cls()
    assert default.cleanup_turns == 0
    assert default.interrupt_mode == "none"

    # Mutual exclusion: fixed_k + cleanup_turns > 0
    with pytest.raises(pydantic.ValidationError, match="cannot be combined"):
        params_cls(
            interrupt_mode="fixed_k",
            cleanup_turns=3,
            work_paths=("src",),
        )

    # cleanup_turns > 0 requires work_paths
    with pytest.raises(pydantic.ValidationError, match="work_paths is required"):
        params_cls(cleanup_turns=3)

    # work_paths accepts comma-separated string and JSON list
    assert params_cls(cleanup_turns=2, work_paths="src, lib").work_paths == (
        "src",
        "lib",
    )
    assert params_cls(cleanup_turns=2, work_paths='["src", "lib"]').work_paths == (
        "src",
        "lib",
    )

    # fixed_k validates reserves
    with pytest.raises(pydantic.ValidationError, match="review reserve must exceed"):
        params_cls(
            interrupt_mode="fixed_k",
            review_reserve_seconds=100,
            review_turn_seconds=80,
            finalize_reserve_seconds=20,
            cleanup_reserve_seconds=10,
        )
    with pytest.raises(pydantic.ValidationError, match="no exploration time"):
        params_cls(
            interrupt_mode="fixed_k",
            active_time_limit_seconds=900,
            review_reserve_seconds=900,
        )


async def test_the_chasers_take_turns_each_in_a_fresh_session(chase: Any) -> None:
    first = doubles.agent("a", "b")
    second = doubles.agent("c", CostExceeded("spent"))
    state: dict[str, Any] = {}

    with pytest.raises(CostExceeded):
        await doubles.call(
            chase.flame_chase,
            "the task",
            ctx=doubles.context(state),
            first_chaser=first,
            second_chaser=second,
        )

    assert doubles.prompts(first) == ["the task"] * 2
    assert doubles.prompts(second) == ["the task"] * 2
    assert len(set(map(id, doubles.sessions(first) + doubles.sessions(second)))) == 4
    assert state == {"turn": 1}


async def test_single_chaser_loops_when_second_chaser_omitted(chase: Any) -> None:
    first = doubles.agent("a", "b", CostExceeded("spent"))
    state: dict[str, Any] = {}

    with pytest.raises(CostExceeded):
        await doubles.call(
            chase.flame_chase,
            "solo task",
            ctx=doubles.context(state),
            first_chaser=first,
        )

    assert doubles.prompts(first) == ["solo task"] * 3
    assert len(set(map(id, doubles.sessions(first)))) == 3
    assert state == {"turn": 0}


async def test_a_failed_turn_ends_the_run(chase: Any) -> None:
    first = doubles.agent(HarnessRefused("signed out"))
    second = doubles.agent()

    with pytest.raises(HarnessRefused, match="signed out"):
        await doubles.call(
            chase.flame_chase,
            "t",
            ctx=doubles.context({}),
            first_chaser=first,
            second_chaser=second,
        )

    second.run.assert_not_awaited()


async def test_a_resumed_run_picks_up_with_whoever_was_next(chase: Any) -> None:
    first = doubles.agent()
    second = doubles.agent(CostExceeded("spent"))

    with pytest.raises(CostExceeded):
        await doubles.call(
            chase.flame_chase,
            "t",
            ctx=doubles.context({"turn": 1}),
            first_chaser=first,
            second_chaser=second,
        )

    first.run.assert_not_awaited()
    second.run.assert_awaited_once()


async def test_each_chaser_turn_is_held_to_its_own_quota(chase: Any) -> None:
    first = doubles.agent("a")
    second = doubles.agent(CostExceeded("spent"))

    with pytest.raises(CostExceeded):
        await doubles.call(
            chase.flame_chase,
            "t",
            ctx=doubles.context({}),
            params={"first_chaser_cost": "1.5", "first_chaser_duration": "600"},
            first_chaser=first,
            second_chaser=second,
        )

    assert first.run.await_args.kwargs["budget"] == Budget(
        cost=1.5, duration=datetime.timedelta(seconds=600), graceful=False
    )
    assert second.run.await_args.kwargs["budget"] is None


async def test_a_turn_out_of_its_quota_hands_over_to_the_other_chaser(
    chase: Any,
) -> None:
    quota = DurationExceeded("the turn ran past its deadline")
    quota.own = True
    first = doubles.agent(quota)
    second = doubles.agent(CostExceeded("spent"))
    state: dict[str, Any] = {}

    with pytest.raises(CostExceeded):
        await doubles.call(
            chase.flame_chase,
            "t",
            ctx=doubles.context(state),
            params={"first_chaser_duration": "60"},
            first_chaser=first,
            second_chaser=second,
        )

    first.run.assert_awaited_once()
    second.run.assert_awaited_once()
    assert state == {"turn": 1}


async def test_cleanup_mode_requires_cleaner_agent() -> None:
    with pytest.raises(FlowException, match="requires a cleaner"):
        await run_fake(
            loaded("flame_chase"),
            "task",
            agents={"first_chaser": FakeAgentDriver(reply="ok")},
            envs={"workspace": FakeEnvDriver()},
            params={"cleanup_turns": 2, "work_paths": "src"},
        )


async def test_five_chasers_rotate_in_declaration_order(chase: Any) -> None:
    first = doubles.agent("a", "f")
    second = doubles.agent("b", CostExceeded("spent"))
    third = doubles.agent("c")
    fourth = doubles.agent("d")
    fifth = doubles.agent("e")
    state: dict[str, Any] = {}

    with pytest.raises(CostExceeded):
        await doubles.call(
            chase.flame_chase,
            "the task",
            ctx=doubles.context(state),
            first_chaser=first,
            second_chaser=second,
            third_chaser=third,
            fourth_chaser=fourth,
            fifth_chaser=fifth,
        )

    assert doubles.prompts(first) == ["the task"] * 2
    assert doubles.prompts(second) == ["the task"] * 2
    assert doubles.prompts(third) == ["the task"]
    assert doubles.prompts(fourth) == ["the task"]
    assert doubles.prompts(fifth) == ["the task"]
    all_sessions = (
        doubles.sessions(first)
        + doubles.sessions(second)
        + doubles.sessions(third)
        + doubles.sessions(fourth)
        + doubles.sessions(fifth)
    )
    assert len(set(map(id, all_sessions))) == 7
    assert state == {"turn": 1}


async def test_sparse_chaser_slots_rotate_with_per_role_quotas_and_resume(
    chase: Any,
) -> None:
    first = doubles.agent("a")
    third = doubles.agent("c")
    fifth = doubles.agent(CostExceeded("spent"))
    state: dict[str, Any] = {"turn": 1}

    with pytest.raises(CostExceeded):
        await doubles.call(
            chase.flame_chase,
            "t",
            ctx=doubles.context(state),
            params={
                "third_chaser_cost": "2.5",
                "fifth_chaser_output_tokens": "4096",
            },
            first_chaser=first,
            third_chaser=third,
            fifth_chaser=fifth,
        )

    first.run.assert_not_awaited()
    assert third.run.await_args.kwargs["budget"] == Budget(cost=2.5, graceful=False)
    assert fifth.run.await_args.kwargs["budget"] == Budget(
        output_tokens=4096, graceful=False
    )
    assert state == {"turn": 2}


async def test_fixed_k_mode_requires_second_chaser() -> None:
    with pytest.raises(FlowException, match="requires at least two chasers"):
        await run_fake(
            loaded("flame_chase"),
            "task",
            agents={"first_chaser": FakeAgentDriver(reply="ok")},
            envs={"workspace": FakeEnvDriver()},
            params={"interrupt_mode": "fixed_k"},
        )


async def test_fixed_k_mode_rejects_resume(chase: Any) -> None:
    first = doubles.agent()
    second = doubles.agent()

    with pytest.raises(FlowException, match="not resumable"):
        await doubles.call(
            chase.flame_chase,
            "t",
            ctx=doubles.context({"fixed_interrupt_started": True}),
            params={"interrupt_mode": "fixed_k"},
            first_chaser=first,
            second_chaser=second,
        )

    with pytest.raises(FlowException, match="not resumable"):
        await doubles.call(
            chase.flame_chase,
            "t",
            ctx=doubles.context({}, resumed=True),
            params={"interrupt_mode": "fixed_k"},
            first_chaser=first,
            second_chaser=second,
        )


# ---------------------------------------------------------------------------
# Entry 2: `flame_chase:parallel` contract
# ---------------------------------------------------------------------------


def test_parallel_entry_contract() -> None:
    flow = loaded("parallel")
    declared = flow.describe()

    assert declared.name == "parallel"
    assert declared.resumable is True
    assert not declared.hidden

    expected_roles = (
        "coordinator",
        "lane_1_actor_a",
        "lane_1_actor_b",
        "lane_2_actor_a",
        "lane_2_actor_b",
        "lane_3_actor_a",
        "lane_3_actor_b",
        "human",
    )
    assert tuple(role.name for role in declared.agents) == expected_roles

    full = Permission(preset="danger-full-access")
    for role in declared.agents[:-1]:
        assert role.required is True
        assert not role.auto
        assert role.capabilities == frozenset()
        assert role.permission == full
        assert role.skills == ("parallel-flame-chase-git-pr", "parallel-flame-chase")

    human = declared.agent("human")
    assert human is not None
    assert human.auto is True
    assert human.declared is Outworlder

    (workspace,) = declared.envs
    assert workspace.name == "workspace"
    assert workspace.auto is True
    assert {one.__name__ for one in workspace.capabilities} >= {
        "ShellEnvMixin",
        "FilesEnvMixin",
        "TemporaryClonedDirEnvMixin",
        "ScratchDirEnvMixin",
    }

    params = declared.params
    assert set(params.model_fields) == {
        "integration",
        "rest_seconds",
        "resume_mode",
        "confirm_large_workspace_copies",
        "workspace_file_warning_threshold",
        "workspace_copy_warning_threshold_bytes",
    }
    assert params().model_dump() == {
        "integration": "git_pr",
        "rest_seconds": 1.0,
        "resume_mode": "auto",
        "confirm_large_workspace_copies": False,
        "workspace_file_warning_threshold": 5_000,
        "workspace_copy_warning_threshold_bytes": 1024**3,
    }
    assert params(integration="report").integration == "report"
    assert (ROOT / "skills" / "parallel-flame-chase" / "SKILL.md").is_file()
    assert (ROOT / "skills" / "parallel-flame-chase-git-pr" / "SKILL.md").is_file()
