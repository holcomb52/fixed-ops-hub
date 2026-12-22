"""VIN Documents technician names, shared with the Diagnostic Pods roster.

The upload dropdown lists ``diagnostic_pod_techs`` rows whose role is
technician. Names added on the VIN Documents Admin tab are inserted there
as technicians, so a person added in either place appears in both. Payroll
teams, rates, and pay plans are not written.

``vin_document_technicians`` is leftover from the previous add form. If it
still has names, they stay on the dropdown so nothing already added
disappears. New names are not written there.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable, Sequence

from lib.diagnostic_pod_store import (
    TECHS_TABLE,
    is_missing_role_column_error,
    is_missing_table_error,
    is_permission_error,
    redact_cloud_error,
)
from lib.diagnostic_pods import ROLE_ADVISOR, ROLE_TECHNICIAN
from lib.vin_documents import (
    VinDocumentError,
    alphabetical_technician_names,
    assert_can_add_vin_document_technician,
    prepare_vin_document_technician_name,
)

TABLE_NAME = "vin_document_technicians"
SQL_FILE = Path(__file__).resolve().parent.parent / "supabase" / "vin_document_technicians.sql"
PODS_SQL_FILE = Path(__file__).resolve().parent.parent / "supabase" / "diagnostic_pods.sql"
MISSING_PODS_MESSAGE = (
    "VIN Documents cannot load the Diagnostic Pods technician list. "
    "Open the SQL Editor, run supabase/diagnostic_pods.sql, then refresh this page."
)
PODS_PERMISSION_MESSAGE = (
    "VIN Documents cannot read the Diagnostic Pods technician list. "
    "Open the SQL Editor, run supabase/diagnostic_pods.sql so the service role "
    "can use the tables, then refresh this page."
)
MISSING_TABLE_MESSAGE = MISSING_PODS_MESSAGE


def vin_document_technicians_sql() -> str:
    if SQL_FILE.exists():
        return SQL_FILE.read_text().strip()
    return ""


def diagnostic_pods_sql() -> str:
    if PODS_SQL_FILE.exists():
        return PODS_SQL_FILE.read_text().strip()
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


def pods_roster_error_message(exc: BaseException) -> str:
    """Clear VIN Documents message when the Diagnostic Pods roster cannot be read."""
    if isinstance(exc, VinDocumentError):
        return str(exc)
    if is_missing_table_error(exc) or is_missing_vin_technician_table_error(exc):
        text = str(exc or "").lower()
        if TECHS_TABLE in text or "diagnostic_pod" in text or "pgrst205" in text:
            return MISSING_PODS_MESSAGE
    if is_permission_error(exc):
        return PODS_PERMISSION_MESSAGE
    detail = redact_cloud_error(exc)
    if detail:
        return f"Could not load Diagnostic Pods technicians. {detail}"
    return "Could not load Diagnostic Pods technicians."


def _person_role(row: dict) -> str:
    role = str(row.get("role") or "").strip() or ROLE_TECHNICIAN
    return role


def technician_names_from_pod_rows(rows: Iterable[object]) -> list[str]:
    """Technician names from diagnostic_pod_techs rows. Advisors are left out."""
    names: list[str] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if _person_role(row) != ROLE_TECHNICIAN:
            continue
        names.append(str(row.get("name") or ""))
    return alphabetical_technician_names(names)


def advisor_names_from_pod_rows(rows: Iterable[object]) -> list[str]:
    names: list[str] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if _person_role(row) != ROLE_ADVISOR:
            continue
        names.append(str(row.get("name") or ""))
    return alphabetical_technician_names(names)


def _select_pod_people(client) -> list[dict]:
    try:
        result = client.table(TECHS_TABLE).select("name,role").execute()
    except Exception as exc:
        if not is_missing_role_column_error(exc):
            raise
        result = client.table(TECHS_TABLE).select("name").execute()
    rows = getattr(result, "data", None) or []
    return [row for row in rows if isinstance(row, dict)]


def load_diagnostic_pod_technician_names(client=None) -> list[str]:
    """Diagnostic Pods technicians for the VIN Documents dropdown.

    Raises VinDocumentError when the pods table cannot be read. An empty
    roster is a successful read and returns an empty list.
    """
    if client is None:
        from lib.supabase_client import get_supabase

        client = get_supabase()
    if client is None:
        raise VinDocumentError(MISSING_PODS_MESSAGE)
    try:
        rows = _select_pod_people(client)
    except VinDocumentError:
        raise
    except Exception as exc:
        raise VinDocumentError(pods_roster_error_message(exc)) from exc
    return technician_names_from_pod_rows(rows)


def load_extra_vin_technician_names(store: object | None = None) -> list[str]:
    """Leftover names from vin_document_technicians. A missing table returns []."""
    if store is None:
        from lib.supabase_client import get_supabase

        client = get_supabase()
        if client is None:
            return []
        store = SupabaseVinDocumentTechnicianStore(client)
    loader = getattr(store, "list_extra_names", None)
    try:
        if loader is not None:
            return list(loader())
        return list(store.list_names())
    except Exception:
        return []


class MemoryVinDocumentTechnicianStore:
    """In-memory Diagnostic Pods technicians used by tests."""

    def __init__(
        self,
        names: Iterable[str] | None = None,
        *,
        extra_names: Iterable[str] | None = None,
        advisor_names: Iterable[str] | None = None,
        ready: bool = True,
    ) -> None:
        self._names = alphabetical_technician_names(names or [])
        self._extra_names = alphabetical_technician_names(extra_names or [])
        self._advisor_names = alphabetical_technician_names(advisor_names or [])
        self._ready = bool(ready)

    def table_ready(self) -> bool:
        return self._ready

    def list_pod_technician_names(self) -> list[str]:
        if not self._ready:
            raise VinDocumentError(MISSING_PODS_MESSAGE)
        return list(self._names)

    def list_extra_names(self) -> list[str]:
        return list(self._extra_names)

    def list_names(self) -> list[str]:
        if not self._ready:
            raise VinDocumentError(MISSING_PODS_MESSAGE)
        return alphabetical_technician_names([*self._names, *self._extra_names])

    def add(
        self,
        name: str | None,
        *,
        role: str,
        existing_names: Sequence[str] | None = None,
    ) -> str:
        assert_can_add_vin_document_technician(role)
        if not self._ready:
            raise VinDocumentError(MISSING_PODS_MESSAGE)
        cleaned = prepare_vin_document_technician_name(
            name,
            [*(existing_names or []), *self._names, *self._extra_names],
        )
        for advisor in self._advisor_names:
            if advisor.casefold() == cleaned.casefold():
                raise VinDocumentError(f"{advisor} is already on the Diagnostic Pods list.")
        self._names = alphabetical_technician_names([*self._names, cleaned])
        return cleaned


class SupabaseVinDocumentTechnicianStore:
    def __init__(self, client) -> None:
        self.client = client
        self._ready: bool | None = None

    def table_ready(self) -> bool:
        """True when diagnostic_pod_techs can be read."""
        if self._ready is None:
            try:
                self.list_pod_technician_names()
            except VinDocumentError:
                self._ready = False
        return self._ready is not False

    def list_pod_people(self) -> list[dict]:
        try:
            rows = _select_pod_people(self.client)
        except Exception as exc:
            self._ready = False
            raise VinDocumentError(pods_roster_error_message(exc)) from exc
        self._ready = True
        return rows

    def list_pod_technician_names(self) -> list[str]:
        return technician_names_from_pod_rows(self.list_pod_people())

    def list_extra_names(self) -> list[str]:
        try:
            result = self.client.table(TABLE_NAME).select("name").execute()
        except Exception as exc:
            if is_missing_vin_technician_table_error(exc):
                return []
            raise
        rows = result.data or []
        return alphabetical_technician_names(row.get("name") for row in rows)

    def list_names(self) -> list[str]:
        return alphabetical_technician_names(
            [*self.list_pod_technician_names(), *self.list_extra_names()]
        )

    def add(
        self,
        name: str | None,
        *,
        role: str,
        existing_names: Sequence[str] | None = None,
    ) -> str:
        assert_can_add_vin_document_technician(role)
        people = self.list_pod_people()
        technicians = technician_names_from_pod_rows(people)
        advisors = advisor_names_from_pod_rows(people)
        extras = self.list_extra_names()
        cleaned = prepare_vin_document_technician_name(
            name,
            [*(existing_names or []), *technicians, *extras],
        )
        for advisor in advisors:
            if advisor.casefold() == cleaned.casefold():
                raise VinDocumentError(f"{advisor} is already on the Diagnostic Pods list.")
        try:
            self.client.table(TECHS_TABLE).insert(
                {"name": cleaned, "role": ROLE_TECHNICIAN}
            ).execute()
        except Exception as exc:
            if is_duplicate_vin_technician_error(exc):
                raise VinDocumentError(f"{cleaned} is already on the technician list.") from exc
            raise VinDocumentError(pods_roster_error_message(exc)) from exc
        self._ready = True
        return cleaned
