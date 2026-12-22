"""Shared stand-in for the VIN folder AppTest. The harness reads this object."""

from __future__ import annotations


class _Harness:
    def __init__(self) -> None:
        self.store = None
        self.role = "admin"
        self.vin = ""
        self.open_folder = False
        self.ro_filter = ""
        self.technician_names = ["Carson Linker", "Derrick Opp", "Olan Halcomb"]


HARNESS = _Harness()
