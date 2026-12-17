"""Tests for evaluator model / Task spawn config."""

from __future__ import annotations

import json

import pytest

from cursor_goal.models import (
    DEFAULT_EVAL_MODEL,
    GROK_47_EVAL_MODELS,
    KNOWN_INVALID_EVAL_MODELS,
    audit_spawn_config_dict,
    eval_model_is_known_invalid,
    resolve_eval_model,
    select_eval_task_model,
    spawn_config_dict,
)
from tests.conftest import run_cli


def test_default_eval_model_is_a_real_cursor_model() -> None:
    """`fast` is only a bracket parameter, not a valid `model` value.

    See https://cursor.com/docs/subagents.md#model-configuration -- the
    default must be a real model ID (or "inherit") so the checker actually
    runs on a different model than the worker.
    """
    assert DEFAULT_EVAL_MODEL == "grok-4.7-low"
    assert not eval_model_is_known_invalid(DEFAULT_EVAL_MODEL)


def test_known_invalid_eval_models_include_legacy_fast() -> None:
    assert "fast" in KNOWN_INVALID_EVAL_MODELS
    assert eval_model_is_known_invalid("fast") is True
    assert eval_model_is_known_invalid("FAST") is True
    assert eval_model_is_known_invalid("composer-2.5") is False
    assert eval_model_is_known_invalid("inherit") is False
    assert eval_model_is_known_invalid("composer-2.5[fast=false]") is True
    assert (
        eval_model_is_known_invalid("grok-4.7[reasoning_effort=low,fast=false]") is True
    )


def test_resolve_eval_model_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CURSOR_GOAL_EVAL_MODEL", raising=False)
    assert resolve_eval_model() == DEFAULT_EVAL_MODEL


def test_resolve_eval_model_empty_falls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CURSOR_GOAL_EVAL_MODEL", "   ")
    assert resolve_eval_model() == DEFAULT_EVAL_MODEL


def test_resolve_eval_model_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CURSOR_GOAL_EVAL_MODEL", "gpt-5.3-codex")
    assert resolve_eval_model() == "gpt-5.3-codex"


def test_resolve_eval_model_bracket_params_fall_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bracket parameters are frontmatter syntax; Task spawn uses a plain slug."""
    monkeypatch.setenv("CURSOR_GOAL_EVAL_MODEL", "composer-2.5[fast=false]")
    assert resolve_eval_model() == DEFAULT_EVAL_MODEL


def test_resolve_eval_model_legacy_fast_falls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A legacy `fast` override is invalid; resolve falls back to the default."""
    monkeypatch.setenv("CURSOR_GOAL_EVAL_MODEL", "fast")
    assert resolve_eval_model() == DEFAULT_EVAL_MODEL


def test_spawn_config_dict_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CURSOR_GOAL_EVAL_MODEL", "gpt-5.3-codex")
    cfg = spawn_config_dict()
    assert cfg == {
        "subagent_type": "goal-evaluator",
        "model": "gpt-5.3-codex",
        "model_fallbacks": list(GROK_47_EVAL_MODELS),
        "readonly": True,
    }


def test_spawn_config_dict_legacy_fast_falls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CURSOR_GOAL_EVAL_MODEL", "fast")
    cfg = spawn_config_dict()
    assert cfg["model"] == DEFAULT_EVAL_MODEL


def test_eval_spawn_config_cli(
    goal_home: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CURSOR_GOAL_EVAL_MODEL", "gpt-5.3-codex")
    code, out, _err = run_cli("eval", "spawn-config")
    assert code == 0
    data = json.loads(out)
    assert data["subagent_type"] == "goal-evaluator"
    assert data["readonly"] is True


def test_grok_47_efforts_resolve(monkeypatch: pytest.MonkeyPatch) -> None:
    assert GROK_47_EVAL_MODELS == (
        "grok-4.7-low",
        "grok-4.7-medium",
        "grok-4.7-high",
        "grok-4.7-xhigh",
    )
    for slug in GROK_47_EVAL_MODELS:
        assert eval_model_is_known_invalid(slug) is False
        monkeypatch.setenv("CURSOR_GOAL_EVAL_MODEL", slug)
        assert resolve_eval_model() == slug


def test_select_eval_task_model_prefers_requested_then_any_grok_effort() -> None:
    assert select_eval_task_model("grok-4.7-high", ()) == "grok-4.7-high"
    assert (
        select_eval_task_model("grok-4.7-low", ["grok-4.7-high", "inherit"])
        == "grok-4.7-high"
    )
    assert (
        select_eval_task_model("grok-4.7-xhigh", ["grok-4.7-xhigh"]) == "grok-4.7-xhigh"
    )
    assert (
        select_eval_task_model("grok-4.7-low", ["grok-4.7-medium-fast"])
        == "grok-4.7-medium-fast"
    )
    assert select_eval_task_model("grok-4.7-low", ["composer-2.5"]) == "inherit"
    assert select_eval_task_model("inherit", ["composer-2.5"]) == "inherit"
    assert (
        select_eval_task_model("gpt-5.3-codex", ["gpt-5.3-codex", "grok-4.7-high"])
        == "gpt-5.3-codex"
    )
    assert select_eval_task_model("gpt-5.3-codex", ["grok-4.7-high", "inherit"]) is None


def test_audit_spawn_config_dict_shape() -> None:
    cfg = audit_spawn_config_dict()
    assert cfg == {
        "subagent_type": "goal-auditor",
        "model": "inherit",
        "readonly": True,
    }
