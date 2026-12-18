"""Save diagnostic pods locally and, when Supabase is configured, in Postgres.

Local JSON is the copy this process can read when the tables are not created
yet. Cloud saves use the service_role client, same as the other Fixed Ops Hub
archives. This module never writes the payroll roster.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import List, Optional

from lib.diagnostic_pods import PodBoard

DEFAULT_PATH = Path(__file__).resolve().parent.parent / "data" / "diagnostic_pods.json"
SQL_PATH = Path(__file__).resolve().parent.parent / "supabase" / "diagnostic_pods.sql"

PODS_TABLE = "diagnostic_pods"
TECHS_TABLE = "diagnostic_pod_techs"
ASSIGNMENTS_TABLE = "diagnostic_pod_assignments"

MISSING_TABLE_MESSAGE = (
    "Diagnostic pods are saved on this computer only. Supabase does not have the "
    "diagnostic pod tables yet. Open Supabase → SQL Editor, run the SQL below "
    "(supabase/diagnostic_pods.sql), then open this page again."
)
PERMISSION_MESSAGE = (
    "Supabase refused the diagnostic pod save. Open Supabase → SQL Editor and run "
    "supabase/diagnostic_pods.sql so the service role can use the tables, then try again."
)
ROLE_COLUMN_MESSAGE = (
    "Service advisors are saved on this computer only. Supabase does not have the "
    "diagnostic pod role column yet, so existing technicians and pods were left as they are. "
    "Open Supabase → SQL Editor and run supabase/diagnostic_pod_techs_role.sql "
    "(or re-run supabase/diagnostic_pods.sql), then open this page again."
)

_SECRET_RE = re.compile(
    r"(sk-[A-Za-z0-9_\-]{8,}"
    r"|sb_secret_[A-Za-z0-9_\-]+"
    r"|sb_publishable_[A-Za-z0-9_\-]+"
    r"|Bearer\s+\S+"
    r"|eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]+)",
    re.IGNORECASE,
)


class LoadedPods:
    def __init__(self, board: PodBoard, warning: str = "", source: str = "local") -> None:
        self.board = board
        self.warning = warning
        self.source = source


def diagnostic_pods_sql() -> str:
    if SQL_PATH.exists():
        return SQL_PATH.read_text().strip()
    return ""


def redact_cloud_error(text: object) -> str:
    cleaned = _SECRET_RE.sub("[redacted]", "" if text is None else str(text))
    return cleaned[:400]


def is_missing_table_error(exc: BaseException) -> bool:
    text = str(exc or "")
    return any(
        token in text
        for token in ("PGRST205", "Could not find the table", "schema cache", "42P01", "does not exist")
    )


def is_missing_role_column_error(exc: BaseException) -> bool:
    text = str(exc or "").lower()
    if "role" not in text:
        return False
    return any(token in text for token in ("pgrst204", "schema cache", "could not find", "42703", "column"))


def is_permission_error(exc: BaseException) -> bool:
    text = str(exc or "").lower()
    return "42501" in text or "permission denied" in text


def cloud_warning(exc: BaseException) -> str:
    if is_missing_table_error(exc):
        return MISSING_TABLE_MESSAGE
    if is_permission_error(exc):
        return PERMISSION_MESSAGE
    detail = redact_cloud_error(exc)
    if detail:
        return f"Saved on this computer. Cloud sync failed: {detail}"
    return "Saved on this computer. Cloud sync failed."


def load_payroll_technician_names(
    *,
    path: Optional[Path] = None,
    remote_data: object = None,
    remote_loader=None,
) -> List[str]:
    """Names already stored on the payroll technician roster.

    Pass remote_data or remote_loader in tests. The default loader only reads
    the roster. It does not write payroll teams or pay plans.
    """
    from lib.diagnostic_pods import names_from_payroll_roster

    data = remote_data
    if data is None and remote_loader is not None:
        data = remote_loader()
    elif data is None:
        data = _read_remote_roster()
    if isinstance(data, dict) and data:
        return names_from_payroll_roster(data)

    roster_path = path or (Path(__file__).resolve().parent.parent / "data" / "tech_roster.json")
    if not roster_path.exists():
        return []
    try:
        saved = json.loads(roster_path.read_text())
    except (OSError, json.JSONDecodeError):
        return []
    return names_from_payroll_roster(saved)


def _read_remote_roster():
    from lib.roster_supabase_sync import ROSTER_KEY_TECHNICIANS, load_roster_data

    return load_roster_data(ROSTER_KEY_TECHNICIANS)


def load_payroll_advisor_names(
    *,
    path: Optional[Path] = None,
    remote_data: object = None,
    remote_loader=None,
) -> List[str]:
    """Names already stored on the service advisor payroll roster.

    This only reads names. It does not write the advisor roster.
    """
    from lib.diagnostic_pods import names_from_payroll_roster

    data = remote_data
    if data is None and remote_loader is not None:
        data = remote_loader()
    elif data is None:
        data = _read_remote_advisor_roster()
    if isinstance(data, dict) and data:
        return names_from_payroll_roster(data)

    roster_path = path or (Path(__file__).resolve().parent.parent / "data" / "advisor_roster.json")
    if not roster_path.exists():
        return []
    try:
        saved = json.loads(roster_path.read_text())
    except (OSError, json.JSONDecodeError):
        return []
    return names_from_payroll_roster(saved)


def _read_remote_advisor_roster():
    from lib.roster_supabase_sync import ROSTER_KEY_ADVISORS, load_roster_data

    return load_roster_data(ROSTER_KEY_ADVISORS)


class DiagnosticPodStore:
    def __init__(self, path: Path = DEFAULT_PATH, client=None) -> None:
        self.path = Path(path)
        self.client = client

    def load(self) -> LoadedPods:
        local, local_warning = self._read_local()
        if self.client is None:
            return LoadedPods(local, local_warning, "local")
        try:
            remote, role_ready = self._read_remote()
        except Exception as exc:
            return LoadedPods(local, cloud_warning(exc), "local")
        if not role_ready:
            remote.adopt_local_advisors(local)
            self._write_local_quietly(remote)
            return LoadedPods(remote, ROLE_COLUMN_MESSAGE, "local")
        if remote.is_empty() and not local.is_empty():
            try:
                self._write_remote(local)
            except Exception as exc:
                if not is_missing_role_column_error(exc):
                    return LoadedPods(local, cloud_warning(exc), "local")
                try:
                    self._write_remote(local, include_role=False)
                except Exception as retry_exc:
                    return LoadedPods(local, cloud_warning(retry_exc), "local")
                self._write_local_quietly(local)
                return LoadedPods(local, ROLE_COLUMN_MESSAGE, "local")
            self._write_local_quietly(local)
            return LoadedPods(local, "", "supabase")
        self._write_local_quietly(remote)
        return LoadedPods(remote, "", "supabase")

    def save(self, board: PodBoard) -> str:
        """Persist the board. Returns a warning when the cloud copy did not update."""
        local_error = ""
        try:
            self._write_local(board)
        except OSError:
            local_error = "The local diagnostic pod file could not be written."
        if self.client is None:
            if local_error:
                from lib.diagnostic_pods import DiagnosticPodError

                raise DiagnosticPodError(local_error)
            return ""
        try:
            self._write_remote(board)
        except Exception as exc:
            if is_missing_role_column_error(exc):
                try:
                    self._write_remote(board, include_role=False)
                except Exception as retry_exc:
                    exc = retry_exc
                else:
                    if local_error:
                        from lib.diagnostic_pods import DiagnosticPodError

                        raise DiagnosticPodError(f"{local_error} {ROLE_COLUMN_MESSAGE}")
                    return ROLE_COLUMN_MESSAGE
            warning = cloud_warning(exc)
            if local_error:
                from lib.diagnostic_pods import DiagnosticPodError

                raise DiagnosticPodError(f"{local_error} {warning}")
            return warning
        return ""

    def _read_local(self) -> tuple[PodBoard, str]:
        if not self.path.exists():
            return PodBoard(), ""
        try:
            data = json.loads(self.path.read_text())
        except (OSError, json.JSONDecodeError):
            return PodBoard(), "The local diagnostic pod file could not be read."
        if not isinstance(data, dict):
            return PodBoard(), "The local diagnostic pod file could not be read."
        return PodBoard.from_dict(data), ""

    def _write_local(self, board: PodBoard) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(board.to_dict(), indent=2)
        temporary = self.path.with_suffix(".json.tmp")
        temporary.write_text(payload)
        temporary.replace(self.path)

    def _write_local_quietly(self, board: PodBoard) -> None:
        try:
            self._write_local(board)
        except OSError:
            return

    def _select_all(self, table: str) -> List[dict]:
        result = self.client.table(table).select("*").execute()
        rows = getattr(result, "data", None) or []
        return [row for row in rows if isinstance(row, dict)]

    def _select_techs(self) -> tuple[List[dict], bool]:
        """People rows, and whether the role column is present.

        Selecting role on a database that has not been migrated raises. The
        retry reads the original columns so existing technicians still load.
        """
        try:
            result = self.client.table(TECHS_TABLE).select("id,name,created_at,updated_at,role").execute()
        except Exception as exc:
            if not is_missing_role_column_error(exc):
                raise
            result = self.client.table(TECHS_TABLE).select("id,name,created_at,updated_at").execute()
            rows = getattr(result, "data", None) or []
            return [row for row in rows if isinstance(row, dict)], False
        rows = getattr(result, "data", None) or []
        return [row for row in rows if isinstance(row, dict)], True

    def _read_remote(self) -> tuple[PodBoard, bool]:
        techs, role_ready = self._select_techs()
        board = PodBoard.from_dict(
            {
                "pods": self._select_all(PODS_TABLE),
                "techs": techs,
                "assignments": self._select_all(ASSIGNMENTS_TABLE),
            }
        )
        return board, role_ready

    def _write_remote(self, board: PodBoard, include_role: bool = True) -> None:
        payload = board.to_dict()
        tech_rows = [_tech_row(row, include_role=include_role) for row in payload["techs"]]
        assignments = list(payload["assignments"])
        if not include_role:
            # Uploading an advisor before the role column exists would store
            # them as a technician. Keep advisors local, and do not delete
            # cloud technicians from this partial save.
            technician_ids = {
                str(row.get("id") or "")
                for row in payload["techs"]
                if str(row.get("role") or "") != "advisor"
            }
            tech_rows = [row for row in tech_rows if row["id"] in technician_ids]
            assignments = [
                row for row in assignments if str(row.get("tech_id") or "") in technician_ids
            ]
        self._upsert_rows(TECHS_TABLE, tech_rows)
        self._upsert_rows(PODS_TABLE, [_pod_row(row) for row in payload["pods"]])
        self._sync_assignments(assignments)
        self._delete_missing(PODS_TABLE, [row["id"] for row in payload["pods"]])
        if include_role:
            self._delete_missing(TECHS_TABLE, [row["id"] for row in payload["techs"]])

    def _upsert_rows(self, table: str, rows: List[dict]) -> None:
        if not rows:
            return
        self.client.table(table).upsert(rows, on_conflict="id").execute()

    def _sync_assignments(self, desired_rows: List[dict]) -> None:
        desired = {}
        payload = []
        for row in desired_rows:
            pod_id = str(row.get("pod_id") or "")
            tech_id = str(row.get("tech_id") or "")
            if not pod_id or not tech_id or (pod_id, tech_id) in desired:
                continue
            try:
                position = int(row.get("position") or 0)
            except (TypeError, ValueError):
                position = 0
            desired[(pod_id, tech_id)] = position
            payload.append({"pod_id": pod_id, "tech_id": tech_id, "position": position})
        current = {
            (str(row.get("pod_id") or ""), str(row.get("tech_id") or ""))
            for row in self._select_all(ASSIGNMENTS_TABLE)
        }
        current.discard(("", ""))
        for pod_id, tech_id in sorted(current - set(desired)):
            (
                self.client.table(ASSIGNMENTS_TABLE)
                .delete()
                .eq("pod_id", pod_id)
                .eq("tech_id", tech_id)
                .execute()
            )
        if payload:
            self.client.table(ASSIGNMENTS_TABLE).upsert(payload, on_conflict="pod_id,tech_id").execute()

    def _delete_missing(self, table: str, keep_ids: List[str]) -> None:
        keep = {str(item) for item in keep_ids}
        for row in self._select_all(table):
            row_id = str(row.get("id") or "")
            if row_id and row_id not in keep:
                self.client.table(table).delete().eq("id", row_id).execute()


def _timestamp(value: object) -> str:
    text = str(value or "").strip()
    if text:
        return text
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _pod_row(row: dict) -> dict:
    serial = " ".join(str(row.get("serial_number") or "").split())
    return {
        "id": row["id"],
        "name": row["name"],
        "serial_number": serial or None,
        "notes": row.get("notes") or "",
        "status": row.get("status") or "in_service",
        "created_at": _timestamp(row.get("created_at")),
        "updated_at": _timestamp(row.get("updated_at")),
    }


def _tech_row(row: dict, include_role: bool = True) -> dict:
    payload = {
        "id": row["id"],
        "name": row["name"],
        "created_at": _timestamp(row.get("created_at")),
        "updated_at": _timestamp(row.get("updated_at")),
    }
    if include_role:
        role = str(row.get("role") or "").strip() or "technician"
        payload["role"] = role
    return payload
