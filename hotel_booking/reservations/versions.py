# hotel_booking/reservations/versions.py
"""P12c Step 5: one counter per machine.

The front desk's tablet keeps its own copy of a booking when the Wi-Fi drops and counts its own
changes as B; this app is machine A. An edit says which version it was based on, and the app
compares counter by counter instead of letting a clock decide.
"""
from __future__ import annotations

from enum import Enum

MACHINE = "A"  # this app. The front desk's tablet is B.


class Comparison(Enum):
    SAME = "same"    # the edit saw exactly what is stored
    OLDER = "older"  # the edit missed a change that is stored: refuse it
    NEWER = "newer"  # the edit saw everything stored, and more
    CLASH = "clash"  # each side has a change the other never saw: keep both


def compare(based_on: dict[str, int], stored: dict[str, int]) -> Comparison:
    """Counter by counter; a machine missing from one side counts as 0 there."""
    machines = set(based_on) | set(stored)
    pairs = [(based_on.get(machine, 0), stored.get(machine, 0)) for machine in machines]
    if all(mine == theirs for mine, theirs in pairs):
        return Comparison.SAME
    if all(mine <= theirs for mine, theirs in pairs):
        return Comparison.OLDER
    if all(mine >= theirs for mine, theirs in pairs):
        return Comparison.NEWER
    return Comparison.CLASH


def advance(based_on: dict[str, int], stored: dict[str, int], machine: str = MACHINE) -> dict[str, int]:
    """The version after this machine accepts an edit: every change either side has seen, plus one."""
    merged = {name: max(based_on.get(name, 0), stored.get(name, 0)) for name in set(based_on) | set(stored)}
    merged[machine] = merged.get(machine, 0) + 1
    return dict(sorted(merged.items()))
