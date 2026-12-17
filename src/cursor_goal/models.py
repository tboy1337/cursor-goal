"""Evaluator model resolution for Cursor Task spawn config."""

from __future__ import annotations

import os
from collections.abc import Sequence

from cursor_goal.logging_config import get_logger

logger = get_logger("cursor_goal.models")

# Task accepts these plain slugs for Grok 4.7 at standard speed (no "-fast"
# suffix). Low is the default. Medium, high, and xhigh are the other efforts
# a session picker may expose. Fast slugs are only a last-resort fallback.
# https://cursor.com/docs/subagents.md#model-configuration
GROK_47_EVAL_MODELS: tuple[str, ...] = (
    "grok-4.7-low",
    "grok-4.7-medium",
    "grok-4.7-high",
    "grok-4.7-xhigh",
)
GROK_47_FAST_EVAL_MODELS: tuple[str, ...] = (
    "grok-4.7-low-fast",
    "grok-4.7-medium-fast",
    "grok-4.7-high-fast",
    "grok-4.7-xhigh-fast",
)
DEFAULT_EVAL_MODEL = GROK_47_EVAL_MODELS[0]
EVAL_MODEL_ENV = "CURSOR_GOAL_EVAL_MODEL"
EVAL_SUBAGENT_TYPE = "goal-evaluator"
AUDIT_SUBAGENT_TYPE = "goal-auditor"
AUDIT_MODEL = "inherit"

# Legacy/invalid values that look like a model but are not honored by Cursor's
# subagent `model` field today. "fast" in particular is only a bracket option
# on a real model ID (e.g. "composer-2.5[fast=false]"), never a model ID by
# itself, so setting model="fast" silently falls back to a different model.
KNOWN_INVALID_EVAL_MODELS = frozenset({"fast", "slow", "default", "auto"})


def eval_model_is_known_invalid(model: str) -> bool:
    """True when *model* is a known-invalid Cursor subagent ``model`` value.

    Bracket parameters are frontmatter syntax. Task rejects them, so a value
    containing ``[`` or ``]`` is invalid for spawn-config.
    """
    stripped = model.strip()
    if "[" in stripped or "]" in stripped:
        return True
    return stripped.lower() in KNOWN_INVALID_EVAL_MODELS


def resolve_eval_model() -> str:
    """Return the evaluator model slug for Task spawn.

    Reads ``CURSOR_GOAL_EVAL_MODEL``. Empty/whitespace values, known-invalid
    legacy values (e.g. ``fast``), and bracket parameters (Task rejects them)
    fall back to :data:`DEFAULT_EVAL_MODEL`.
    """
    raw = os.environ.get(EVAL_MODEL_ENV)
    if raw is None:
        logger.debug("eval model default=%s (env unset)", DEFAULT_EVAL_MODEL)
        return DEFAULT_EVAL_MODEL
    model = raw.strip()
    if not model:
        logger.warning(
            "Invalid %s=%r (empty); using default %s",
            EVAL_MODEL_ENV,
            raw,
            DEFAULT_EVAL_MODEL,
        )
        return DEFAULT_EVAL_MODEL
    if eval_model_is_known_invalid(model):
        logger.warning(
            '%s=%r is not a valid Cursor subagent model (only "inherit" or a '
            "real model ID is honored); using default %s instead. "
            "See https://cursor.com/docs/subagents.md#model-configuration",
            EVAL_MODEL_ENV,
            raw,
            DEFAULT_EVAL_MODEL,
        )
        return DEFAULT_EVAL_MODEL
    logger.info("eval model resolved=%s from %s", model, EVAL_MODEL_ENV)
    return model


def _is_grok_eval_slug(model: str) -> bool:
    return model in GROK_47_EVAL_MODELS or model in GROK_47_FAST_EVAL_MODELS


def select_eval_task_model(requested: str, allowed: Sequence[str]) -> str | None:
    """Pick a Task ``model`` slug that this session can launch.

    An empty *allowed* list means the caller has not seen a rejection yet, so
    *requested* is returned unchanged. A requested slug that is allowed is
    kept. ``inherit`` is kept even when the rejection list omits it, because
    Task accepts that value. A rejected Grok request walks standard efforts
    from low through extra high, then the Fast slugs, then ``inherit``.
    A rejected non-Grok override returns ``None`` so the caller does not
    substitute another family.
    """
    if not allowed:
        logger.info("eval task model unrestricted requested=%s", requested)
        return requested
    allowed_set = {slug.strip() for slug in allowed if slug.strip()}
    if requested in allowed_set or requested == "inherit":
        _log_selected_task_model(requested, requested, allowed_set)
        return requested
    if not _is_grok_eval_slug(requested):
        logger.warning(
            "eval task model requested=%s is not in allowed=%s; refusing family change",
            requested,
            sorted(allowed_set),
        )
        return None
    for candidate in (*GROK_47_EVAL_MODELS, *GROK_47_FAST_EVAL_MODELS):
        if candidate in allowed_set:
            _log_selected_task_model(requested, candidate, allowed_set)
            return candidate
    logger.warning(
        "eval task model requested=%s matched no Grok slug in allowed=%s; "
        "using inherit",
        requested,
        sorted(allowed_set),
    )
    return "inherit"


def _log_selected_task_model(requested: str, selected: str, allowed: set[str]) -> None:
    if selected == requested:
        logger.info("eval task model selected=%s", selected)
        return
    logger.warning(
        "eval task model requested=%s unavailable; selected=%s allowed=%s",
        requested,
        selected,
        sorted(allowed),
    )


def spawn_config_dict() -> dict[str, str | bool | list[str]]:
    """Build Task parameters for the readonly goal evaluator."""
    model = resolve_eval_model()
    return {
        "subagent_type": EVAL_SUBAGENT_TYPE,
        "model": model,
        "model_fallbacks": list(GROK_47_EVAL_MODELS),
        "readonly": True,
    }


def audit_spawn_config_dict() -> dict[str, str | bool]:
    """Build Task parameters for the readonly remaining-work auditor."""
    return {
        "subagent_type": AUDIT_SUBAGENT_TYPE,
        "model": AUDIT_MODEL,
        "readonly": True,
    }


__all__ = [
    "AUDIT_MODEL",
    "AUDIT_SUBAGENT_TYPE",
    "DEFAULT_EVAL_MODEL",
    "EVAL_MODEL_ENV",
    "EVAL_SUBAGENT_TYPE",
    "GROK_47_EVAL_MODELS",
    "GROK_47_FAST_EVAL_MODELS",
    "KNOWN_INVALID_EVAL_MODELS",
    "audit_spawn_config_dict",
    "eval_model_is_known_invalid",
    "resolve_eval_model",
    "select_eval_task_model",
    "spawn_config_dict",
]
