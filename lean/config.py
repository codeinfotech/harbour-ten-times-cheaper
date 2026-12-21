"""Every cost lever is a switch, so each one can be ablated on its own."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, fields


@dataclass(frozen=True)
class Config:
    model: str = "gpt-6-luna"
    effort: str = "none"            # gpt-6-luna reasons at `medium` unless told otherwise
    fallback_model: str = ""        # second opinion when the first reading fails validation
    fallback_effort: str = ""
    interpreter: str = "llm"        # "llm" | "rules" (no model at all)
    prompt: str = "compact"         # "compact" | "full_policy"
    tripwires: bool = True          # hand obvious must-be-human cases over before spending
    precheck: bool = True           # read limits/state before calling a tool that would refuse
    grounding: bool = True          # drop any extracted value the customer did not write
    cache_path: str = ""            # SQLite file for the interpretation cache; empty = off
    max_output_tokens: int = 300

    @classmethod
    def load(cls) -> "Config":
        """Read LEAN_CONFIG (a JSON object). Unknown keys are an error, not a shrug."""
        raw = json.loads(os.environ.get("LEAN_CONFIG") or "{}")
        unknown = set(raw) - {f.name for f in fields(cls)}
        if unknown:
            raise ValueError(f"unknown LEAN_CONFIG keys: {sorted(unknown)}")
        return cls(**raw)
