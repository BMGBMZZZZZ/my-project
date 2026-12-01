"""Diagnostics as data: what was found, where, on what evidence, and what to do.

A :class:`Diagnostic` points at a cell of a pandapower table the way a compiler
points at a span of source text. :class:`Report` renders a list of them as text
in the style of rustc, and as JSON for programs.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

#: error: the data cannot be right, or a second signal confirms the finding.
#: warning: unusual enough to be looked at. note: true, but weak as evidence.
SEVERITIES = ("error", "warning", "note")
#: Where a finding has no table cell to point at.
NETWORK = "network"
SCHEMA = "pudiag/0"


@dataclass(frozen=True)
class Location:
    """A table, a row of it and, where it applies, one column."""

    table: str
    index: int | None = None
    column: str | None = None

    def __str__(self) -> str:
        text = self.table if self.index is None else f"{self.table}[{self.index}]"
        return text if self.column is None else f"{text}.{self.column}"

    def to_dict(self) -> dict[str, Any]:
        return {"table": self.table, "index": None if self.index is None else int(self.index), "column": self.column}


@dataclass(frozen=True)
class Edit:
    """One assignment: ``net.<table>.at[index, column] = value``."""

    table: str
    index: int
    column: str
    value: Any

    def __str__(self) -> str:
        return f'net.{self.table}.at[{self.index}, "{self.column}"] = {self.value!r}'

    def to_dict(self) -> dict[str, Any]:
        return {"table": self.table, "index": int(self.index), "column": self.column, "value": _plain(self.value)}


@dataclass
class Fix:
    """A proposed change. ``verified`` says whether it was tried on a copy of
    the network: ``True`` if the power flow then converged to plausible
    voltages, ``False`` if it did not, ``None`` if it was not tried."""

    summary: str
    edits: list[Edit] = field(default_factory=list)
    verified: bool | None = None
    effect: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "summary": self.summary,
            "edits": [e.to_dict() for e in self.edits],
            "verified": self.verified,
            "effect": self.effect,
        }


@dataclass
class Diagnostic:
    code: str
    severity: str
    title: str
    location: Location
    value: Any = None
    unit: str | None = None
    context: str | None = None
    evidence: list[str] = field(default_factory=list)
    cause: str | None = None
    fixes: list[Fix] = field(default_factory=list)
    related: list[Location] = field(default_factory=list)
    #: 0..1, used to order diagnostics of equal severity. Not a probability.
    confidence: float = 0.5

    def __post_init__(self) -> None:
        if self.severity not in SEVERITIES:
            raise ValueError(f"unknown severity {self.severity!r}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity,
            "title": self.title,
            "location": self.location.to_dict(),
            "value": _plain(self.value),
            "unit": self.unit,
            "context": self.context,
            "evidence": list(self.evidence),
            "cause": self.cause,
            "fixes": [f.to_dict() for f in self.fixes],
            "related": [r.to_dict() for r in self.related],
            "confidence": round(float(self.confidence), 3),
        }

    def to_text(self) -> str:
        lines = [f"{self.severity}[{self.code}]: {self.title}"]
        where = f"  --> {self.location}"
        if self.value is not None:
            where += f" = {_show(self.value)}" + (f" {self.unit}" if self.unit else "")
        if self.context:
            where += f"   ({self.context})"
        lines.append(where)
        for related in self.related[:6]:
            lines.append(f"   :  see also {related}")
        if len(self.related) > 6:
            lines.append(f"   :  ... and {len(self.related) - 6} more")
        lines.append("   |")
        for fact in self.evidence:
            lines.append(f"   = evidence: {fact}")
        if self.cause:
            lines.append(f"   = likely cause: {self.cause}")
        for fix in self.fixes:
            mark = {True: "verified", False: "tried, did not help",
                    None: "tried, not conclusive" if fix.effect else "not tried"}[fix.verified]
            lines.append(f"   = help: {fix.summary}   [{mark}{': ' + fix.effect if fix.effect else ''}]")
            for edit in fix.edits[:4]:
                lines.append(f"           {edit}")
            if len(fix.edits) > 4:
                lines.append(f"           ... and {len(fix.edits) - 4} more assignments of the same kind")
        return "\n".join(lines)


@dataclass
class Report:
    diagnostics: list[Diagnostic] = field(default_factory=list)
    #: What happened when the power flow was attempted, in plain words.
    power_flow: dict[str, Any] = field(default_factory=dict)

    def add(self, diagnostic: Diagnostic) -> None:
        self.diagnostics.append(diagnostic)

    def sorted(self) -> list[Diagnostic]:
        rank = {s: i for i, s in enumerate(SEVERITIES)}
        return sorted(self.diagnostics, key=lambda d: (rank[d.severity], -d.confidence, d.code))

    def errors(self) -> list[Diagnostic]:
        return [d for d in self.sorted() if d.severity == "error"]

    def count(self, severity: str) -> int:
        return sum(d.severity == severity for d in self.diagnostics)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": SCHEMA,
            "power_flow": _plain(self.power_flow),
            "summary": {s: self.count(s) for s in SEVERITIES},
            "diagnostics": [d.to_dict() for d in self.sorted()],
        }

    def to_json(self, **kwargs: Any) -> str:
        return json.dumps(_plain(self.to_dict()), allow_nan=False, **kwargs)

    def to_text(self) -> str:
        parts = [d.to_text() for d in self.sorted()]
        counts = ", ".join(f"{self.count(s)} {s}{'s' if self.count(s) != 1 else ''}" for s in SEVERITIES)
        outcome = self.power_flow.get("summary")
        tail = f"{counts}" + (f"; power flow: {outcome}" if outcome else "")
        return "\n\n".join(parts + [tail])


def _show(value: Any) -> str:
    if isinstance(value, float):
        return f"{value:.6g}"
    return str(value)


def _plain(value: Any) -> Any:
    """Turn numpy scalars and the like into what JSON can carry."""
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_plain(v) for v in value]
    if hasattr(value, "item") and callable(value.item) and getattr(value, "shape", None) == ():
        value = value.item()
    if isinstance(value, float) and (value != value or value in (float("inf"), float("-inf"))):
        return None  # JSON has neither NaN nor infinity
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)
