"""Extra VIN Documents technician names, stored apart from payroll.

The upload dropdown still reads the payroll technician roster. Names added
on the VIN Documents Admin tab live in ``vin_document_technicians`` so a new
upload name cannot change payroll teams, rates, or pay plans.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable, Sequence

from lib.vin_documents import (
    VinDocumentError,
    alphabetical_technician_names,
    assert_can_add_vin_document_technician,
    prepare_vin_document_technician_name,
)

TABLE_NAME = "vin_document_technicians"
SQL_FILE = Path(__file__).resolve().parent.parent / "supabase" / "vin_document_technicians.sql"
MISSING_TABLE_MESSAGE = (
    "VIN Documents cannot save a new technician until "
    "supabase/vin_document_technicians.sql is run in the Supabase SQL Editor. "
    "The upload dropdown still lists the payroll technician roster."
)


def vin_document_technicians_sql() -> str:
    if SQL_FILE.exists():
        return SQL_FILE.read_text().strip()
    return ""


def is_missing_vin_technician_table_error(exc: BaseException) -> bool:
    text = str(exc or "")
    lowered = text.lower()
    if TABLE_NAME not in lowered and "pgrst205" not in lowered and "42p01" not in lowered:
        return False
    return any(
        token in lowered
        for token in (
            "pgrst205",
            "could not find the table",
            "schema cache",
            "42p01",
            "does not exist",
        )
    )


def is_duplicate_vin_technician_error(exc: BaseException) -> bool:
    text = str(exc or "").lower()
    return "23505" in text or "duplicate key" in text or "unique constraint" in text


def load_extra_vin_technician_names(store: object | None = None) -> list[str]:
    """Names added for VIN Documents. A missing table returns an empty list."""
    if store is None:
        from lib.supabase_client import get_supabase

        client = get_supabase()
        if client is None:
            return []
        store = SupabaseVinDocumentTechnicianStore(client)
    try:
        return list(store.list_names())
    except Exception:
        return []


class MemoryVinDocumentTechnicianStore:
    """In-memory extra names used by tests. Same rules as the Supabase store."""

    def __init__(self, names: Iterable[str] | None = None, *, ready: bool = True) -> None:
        self._names = alphabetical_technician_names(names or [])
        self._ready = bool(ready)

    def table_ready(self) -> bool:
        return self._ready

    def list_names(self) -> list[str]:
        if not self._ready:
            return []
        return list(self._names)

    def add(
        self,
        name: str | None,
        *,
        role: str,
        existing_names: Sequence[str] | None = None,
    ) -> str:
        assert_can_add_vin_document_technician(role)
        if not self._ready:
            raise VinDocumentError(MISSING_TABLE_MESSAGE)
        cleaned = prepare_vin_document_technician_name(
            name,
            [*(existing_names or []), *self._names],
        )
        self._names = alphabetical_technician_names([*self._names, cleaned])
        return cleaned


class SupabaseVinDocumentTechnicianStore:
    def __init__(self, client) -> None:
        self.client = client
        self._ready: bool | None = None

    def table_ready(self) -> bool:
        """True when the extra-name table can be read. Unknown counts as ready until a read fails."""
        if self._ready is None:
            self.list_names()
        return self._ready is not False

    def list_names(self) -> list[str]:
        try:
            result = self.client.table(TABLE_NAME).select("name").execute()
        except Exception as exc:
            if is_missing_vin_technician_table_error(exc):
                self._ready = False
                return []
            raise
        self._ready = True
        rows = result.data or []
        return alphabetical_technician_names(row.get("name") for row in rows)

    def add(
        self,
        name: str | None,
        *,
        role: str,
        existing_names: Sequence[str] | None = None,
    ) -> str:
        assert_can_add_vin_document_technician(role)
        if not self.table_ready():
            raise VinDocumentError(MISSING_TABLE_MESSAGE)
        cleaned = prepare_vin_document_technician_name(name, existing_names or [])
        try:
            self.client.table(TABLE_NAME).insert({"name": cleaned}).execute()
        except Exception as exc:
            if is_missing_vin_technician_table_error(exc):
                self._ready = False
                raise VinDocumentError(MISSING_TABLE_MESSAGE) from exc
            if is_duplicate_vin_technician_error(exc):
                raise VinDocumentError(f"{cleaned} is already on the technician list.") from exc
            raise
        self._ready = True
        return cleaned
