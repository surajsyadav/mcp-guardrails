"""Check that the numbers and citations in an answer are backed by tool results.

The check is deliberately strict: every figure in the answer must match a number the tools
returned, allowing only for rounding to the precision written in the answer. Citations look like
``[source:sales:2026-03]`` and must name a ``source_id`` the tools returned.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

_CITATION = re.compile(r"\[source:\s*([^\]\s]+)\s*\]")
_ISO_DATE = re.compile(r"\b\d{4}-\d{2}(?:-\d{2})?\b")
_NUMBER = re.compile(r"(?<![\w.])[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?")


@dataclass(frozen=True)
class Figure:
    """A number as written in text."""

    text: str
    value: float
    percent: bool
    decimals: int


def extract_figures(text: str) -> list[Figure]:
    """Numbers in ``text``, ignoring ISO dates and citation markers."""
    cleaned = _ISO_DATE.sub(" ", _CITATION.sub(" ", text))
    figures = []
    for match in _NUMBER.finditer(cleaned):
        raw = match.group(0)
        body = raw.rstrip("%").replace(",", "")
        decimals = len(body.split(".")[1]) if "." in body else 0
        figures.append(Figure(text=raw, value=float(body), percent=raw.endswith("%"), decimals=decimals))
    return figures


def collect_numbers(obj: Any) -> list[float]:
    """Every number in a tool result: numeric values, and numbers written inside strings."""
    found: list[float] = []

    def walk(value: Any) -> None:
        if isinstance(value, bool):
            return
        if isinstance(value, (int, float)):
            found.append(float(value))
        elif isinstance(value, str):
            found.extend(f.value for f in extract_figures(value))
        elif isinstance(value, dict):
            for item in value.values():
                walk(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                walk(item)

    walk(obj)
    return found


def collect_sources(obj: Any) -> set[str]:
    """Every ``source_id`` in a tool result."""
    found: set[str] = set()

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            source = value.get("source_id")
            if isinstance(source, str):
                found.add(source)
            for item in value.values():
                walk(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                walk(item)

    walk(obj)
    return found


def _close(a: float, b: float, decimals: int) -> bool:
    return abs(a - b) < 10 ** -(decimals + 6)


def is_supported(figure: Figure, known: list[float]) -> bool:
    """True if a known number matches the figure, exactly or rounded to the figure's precision.

    A percentage also matches its fraction form, so ``12.5%`` matches ``0.125``.
    """
    candidates = [(figure.value, figure.decimals)]
    if figure.percent:
        candidates.append((figure.value / 100, figure.decimals + 2))
    for value, decimals in candidates:
        for number in known:
            if _close(number, value, decimals) or _close(round(number, decimals), value, decimals):
                return True
    return False


@dataclass
class GroundingReport:
    supported: list[str] = field(default_factory=list)
    unsupported: list[str] = field(default_factory=list)
    cited: list[str] = field(default_factory=list)
    unknown_citations: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.unsupported and not self.unknown_citations

    def as_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, **asdict(self)}


def check_answer(answer: str, results: list[Any], *, small_int_max: int = 10) -> GroundingReport:
    """Compare an answer with the tool results it was written from.

    Whole numbers from 0 to ``small_int_max`` written without decimals ("the top 3 products") are
    treated as counting words and not checked.
    """
    known: list[float] = []
    sources: set[str] = set()
    for result in results:
        known.extend(collect_numbers(result))
        sources |= collect_sources(result)

    report = GroundingReport()
    for figure in extract_figures(answer):
        if not figure.percent and figure.decimals == 0 and 0 <= figure.value <= small_int_max and "," not in figure.text:
            continue
        (report.supported if is_supported(figure, known) else report.unsupported).append(figure.text)

    for source in _CITATION.findall(answer):
        (report.cited if source in sources else report.unknown_citations).append(source)
    return report
