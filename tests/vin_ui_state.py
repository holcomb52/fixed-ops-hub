"""Shared stand-in for the VIN folder AppTest. The harness reads this object."""

from __future__ import annotations

from lib.vin_document_technician_store import MemoryVinDocumentTechnicianStore

POD_TECHNICIAN_NAMES = ["Carson Linker", "Derrick Opp", "Olan Halcomb"]
POD_ADVISOR_NAMES = ["Joey Maldonado"]


class _Harness:
    def __init__(self) -> None:
        self.store = None
        self.role = "admin"
        self.vin = ""
        self.open_folder = False
        self.ro_filter = ""
        self.technician_names = list(POD_TECHNICIAN_NAMES)
        self.advisor_names = list(POD_ADVISOR_NAMES)
        self.extra_technician_names: list[str] = []
        self.extra_technician_store = MemoryVinDocumentTechnicianStore(
            self.technician_names,
            extra_names=self.extra_technician_names,
            advisor_names=self.advisor_names,
        )

    def reset_technician_store(self, *, ready: bool = True) -> None:
        self.extra_technician_store = MemoryVinDocumentTechnicianStore(
            self.technician_names,
            extra_names=self.extra_technician_names,
            advisor_names=self.advisor_names,
            ready=ready,
        )


HARNESS = _Harness()
