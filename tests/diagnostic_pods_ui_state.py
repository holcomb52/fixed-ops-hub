"""Shared stand-in for the Diagnostic Pods AppTest. The harness reads this object."""

from __future__ import annotations


class _Harness:
    def __init__(self) -> None:
        self.store = None
        self.payroll_names = []
        self.advisor_names = []


HARNESS = _Harness()
