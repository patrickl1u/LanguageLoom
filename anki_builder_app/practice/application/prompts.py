"""Prompt helpers for practice LLM use cases."""

from __future__ import annotations


def practice_system_prompt(task_prompt: str, persona_prompt: str = "") -> str:
    """Return a task prompt optionally wrapped with a configured persona."""

    persona = persona_prompt.strip()
    if not persona:
        return task_prompt
    return persona + "\n\n" + task_prompt
