"""Every cost lever is a switch, so each one can be ablated on its own."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, fields


@dataclass(frozen=True)
class Config:
    model: str = "gpt-5.4-nano-2026-03-17"
    effort: str = "none"            # sent explicitly: a reasoning model bills hidden output tokens
    fallback_model: str = ""        # second opinion when the first reading fails validation
    fallback_effort: str = ""
    interpreter: str = "llm"        # "llm" | "full_plan" (P8, model decides) | "rules" (no model)
    output: str = "strict"          # "strict" (fixed form) | "free_form" (the earlier prompt, no form)
    prompt: str = "compact"         # "compact" | "full_policy"
    tripwires: bool = True          # hand obvious must-be-human cases over before spending
    precheck: bool = True           # read limits/state before calling a tool that would refuse
    grounding: bool = True          # drop any extracted value the customer did not write
    cache_path: str = ""            # SQLite file for the interpretation cache; empty = off
    max_output_tokens: int = 600    # a cap, not a cost; a form with several requests is longer
    fallback_max_output_tokens: int = 2000  # room for the second reading to reason

    def __post_init__(self) -> None:
        if self.output not in ("strict", "free_form"):
            raise ValueError(f"unknown output: {self.output}")
        if self.interpreter == "full_plan" and self.output != "strict":
            raise ValueError("full_plan has only the strict form")

    @classmethod
    def load(cls) -> "Config":
        """Read LEAN_CONFIG (a JSON object). Unknown keys are an error, not a shrug."""
        raw = json.loads(os.environ.get("LEAN_CONFIG") or "{}")
        unknown = set(raw) - {f.name for f in fields(cls)}
        if unknown:
            raise ValueError(f"unknown LEAN_CONFIG keys: {sorted(unknown)}")
        return cls(**raw)
