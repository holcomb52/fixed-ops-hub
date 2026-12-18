"""Diagnostic pod assignments.

A pod can be held by several technicians at once, and a technician can be
listed on more than one pod. This list is separate from the payroll roster:
adding or removing a name here does not change pay plans, teams, or rates.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Iterable, List, Optional, Sequence


class DiagnosticPodError(Exception):
    """A pod or technician change the page can show to the manager."""


POD_STATUSES = ("in_service", "spare", "repair", "retired")

STATUS_LABELS = {
    "in_service": "In service",
    "spare": "Spare",
    "repair": "Out for repair",
    "retired": "Retired",
}

ROLE_TECHNICIAN = "technician"
ROLE_ADVISOR = "advisor"
PERSON_ROLES = (ROLE_TECHNICIAN, ROLE_ADVISOR)

ROLE_LABELS = {
    ROLE_TECHNICIAN: "Technician",
    ROLE_ADVISOR: "Service advisor",
}

BULK_LAYOUT_POD = "pod"
BULK_LAYOUT_TECH = "tech"
BULK_LAYOUTS = (BULK_LAYOUT_POD, BULK_LAYOUT_TECH)

NAME_LIMIT = 120
NOTES_LIMIT = 2000


def status_label(status: str) -> str:
    return STATUS_LABELS.get(status, status or "In service")


def role_label(role: str) -> str:
    return ROLE_LABELS.get(role, ROLE_LABELS[ROLE_TECHNICIAN])


def person_label(person: "DiagnosticTech") -> str:
    return f"{person.name} ({role_label(person.role)})"


def clean_role(value: object) -> str:
    role = str(value or "").strip() or ROLE_TECHNICIAN
    if role not in PERSON_ROLES:
        raise DiagnosticPodError("Choose technician or service advisor.")
    return role


def clean_name(value: object, *, label: str = "Name") -> str:
    name = " ".join(str(value or "").split())
    if not name:
        raise DiagnosticPodError(f"Enter a {label.lower()}.")
    if len(name) > NAME_LIMIT:
        raise DiagnosticPodError(f"{label} must be {NAME_LIMIT} characters or fewer.")
    return name


def clean_serial(value: object) -> str:
    serial = " ".join(str(value or "").split())
    if len(serial) > NAME_LIMIT:
        raise DiagnosticPodError(f"Serial / device ID must be {NAME_LIMIT} characters or fewer.")
    return serial


def clean_notes(value: object) -> str:
    notes = str(value or "").strip()
    if len(notes) > NOTES_LIMIT:
        raise DiagnosticPodError(f"Notes must be {NOTES_LIMIT} characters or fewer.")
    return notes


def clean_status(value: object) -> str:
    status = str(value or "").strip() or "in_service"
    if status not in POD_STATUSES:
        raise DiagnosticPodError("Choose a status: in service, spare, out for repair, or retired.")
    return status


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _new_id() -> str:
    return str(uuid.uuid4())


def names_from_payroll_roster(data: object) -> List[str]:
    """Read technician display names out of a payroll roster payload.

    The payload is the same shape stored in data/tech_roster.json and in the
    payroll_rosters table. This only reads names. It does not add pay-plan
    fields or write the roster back.
    """
    if not isinstance(data, dict):
        return []
    names: List[str] = []
    seen = set()
    for rows in data.values():
        if not isinstance(rows, list):
            continue
        ordered = sorted(
            (row for row in rows if isinstance(row, dict)),
            key=lambda row: row.get("index", 0) if isinstance(row.get("index", 0), (int, float)) else 0,
        )
        for row in ordered:
            name = " ".join(str(row.get("name") or "").split())
            key = name.casefold()
            if not name or key in seen:
                continue
            seen.add(key)
            names.append(name)
    return names


@dataclass
class DiagnosticPod:
    id: str
    name: str
    serial_number: str = ""
    notes: str = ""
    status: str = "in_service"
    created_at: str = ""
    updated_at: str = ""


@dataclass
class DiagnosticTech:
    id: str
    name: str
    role: str = ROLE_TECHNICIAN
    created_at: str = ""
    updated_at: str = ""


@dataclass
class BulkApplyResult:
    pods_added: List[str] = field(default_factory=list)
    techs_added: List[str] = field(default_factory=list)
    pods_touched: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


@dataclass
class PodOverviewRow:
    pod: DiagnosticPod
    tech_names: List[str]
    advisor_names: List[str] = field(default_factory=list)


@dataclass
class TechOverviewRow:
    tech: DiagnosticTech
    pod_names: List[str]


class PodBoard:
    """In-memory pods, technicians, and the many-to-many assignments between them."""

    def __init__(self) -> None:
        self.pods: dict[str, DiagnosticPod] = {}
        self.techs: dict[str, DiagnosticTech] = {}
        self._assignments: dict[str, List[str]] = {}

    def is_empty(self) -> bool:
        return not self.pods and not self.techs

    def pods_sorted(self) -> List[DiagnosticPod]:
        return sorted(self.pods.values(), key=lambda pod: (pod.name.casefold(), pod.id))

    def people_sorted(self, role: Optional[str] = None) -> List[DiagnosticTech]:
        people = self.techs.values()
        if role is not None:
            people = [person for person in people if person.role == role]
        return sorted(people, key=lambda person: (person.name.casefold(), person.id))

    def techs_sorted(self) -> List[DiagnosticTech]:
        return self.people_sorted(ROLE_TECHNICIAN)

    def advisors_sorted(self) -> List[DiagnosticTech]:
        return self.people_sorted(ROLE_ADVISOR)

    def pod_by_name(self, name: str) -> Optional[DiagnosticPod]:
        key = " ".join(str(name or "").split()).casefold()
        if not key:
            return None
        for pod in self.pods.values():
            if pod.name.casefold() == key:
                return pod
        return None

    def tech_by_name(self, name: str) -> Optional[DiagnosticTech]:
        key = " ".join(str(name or "").split()).casefold()
        if not key:
            return None
        for tech in self.techs.values():
            if tech.name.casefold() == key:
                return tech
        return None

    def techs_for_pod(self, pod_id: str) -> List[DiagnosticTech]:
        found: List[DiagnosticTech] = []
        for tech_id in self._assignments.get(pod_id, []):
            tech = self.techs.get(tech_id)
            if tech is not None:
                found.append(tech)
        return sorted(found, key=lambda person: (person.name.casefold(), person.id))

    def people_for_pod(self, pod_id: str, role: str) -> List[DiagnosticTech]:
        return [person for person in self.techs_for_pod(pod_id) if person.role == role]

    def pods_for_tech(self, tech_id: str) -> List[DiagnosticPod]:
        found: List[DiagnosticPod] = []
        for pod in self.pods_sorted():
            if tech_id in self._assignments.get(pod.id, []):
                found.append(pod)
        return found

    def unassigned_pods(self) -> List[DiagnosticPod]:
        return [pod for pod in self.pods_sorted() if not self.techs_for_pod(pod.id)]

    def add_pod(
        self,
        name: str,
        *,
        serial_number: str = "",
        notes: str = "",
        status: str = "in_service",
        tech_ids: Optional[Sequence[str]] = None,
    ) -> DiagnosticPod:
        clean = clean_name(name, label="Pod name")
        if self.pod_by_name(clean) is not None:
            raise DiagnosticPodError(f"{clean} is already on the list.")
        serial = clean_serial(serial_number)
        self._assert_unique_serial(serial)
        now = _now()
        pod = DiagnosticPod(
            id=_new_id(),
            name=clean,
            serial_number=serial,
            notes=clean_notes(notes),
            status=clean_status(status),
            created_at=now,
            updated_at=now,
        )
        self.pods[pod.id] = pod
        self._assignments[pod.id] = []
        if tech_ids:
            self.set_pod_techs(pod.id, tech_ids)
        return pod

    def update_pod(
        self,
        pod_id: str,
        *,
        name: Optional[str] = None,
        serial_number: Optional[str] = None,
        notes: Optional[str] = None,
        status: Optional[str] = None,
    ) -> DiagnosticPod:
        pod = self._require_pod(pod_id)
        if name is not None:
            clean = clean_name(name, label="Pod name")
            other = self.pod_by_name(clean)
            if other is not None and other.id != pod.id:
                raise DiagnosticPodError(f"{clean} is already on the list.")
            pod.name = clean
        if serial_number is not None:
            serial = clean_serial(serial_number)
            self._assert_unique_serial(serial, exclude_pod_id=pod.id)
            pod.serial_number = serial
        if notes is not None:
            pod.notes = clean_notes(notes)
        if status is not None:
            pod.status = clean_status(status)
        pod.updated_at = _now()
        return pod

    def delete_pod(self, pod_id: str) -> DiagnosticPod:
        pod = self._require_pod(pod_id)
        self.pods.pop(pod_id, None)
        self._assignments.pop(pod_id, None)
        return pod

    def add_tech(self, name: str, role: str = ROLE_TECHNICIAN) -> DiagnosticTech:
        chosen = clean_role(role)
        label = "Service advisor name" if chosen == ROLE_ADVISOR else "Technician name"
        clean = clean_name(name, label=label)
        existing = self.tech_by_name(clean)
        if existing is not None:
            if existing.role != chosen:
                raise DiagnosticPodError(
                    f"{clean} is already on the {role_label(existing.role).lower()} list."
                )
            raise DiagnosticPodError(f"{clean} is already on the list.")
        now = _now()
        tech = DiagnosticTech(
            id=_new_id(),
            name=clean,
            role=chosen,
            created_at=now,
            updated_at=now,
        )
        self.techs[tech.id] = tech
        return tech

    def rename_tech(self, tech_id: str, name: str) -> DiagnosticTech:
        tech = self._require_tech(tech_id)
        clean = clean_name(name, label="Technician name")
        other = self.tech_by_name(clean)
        if other is not None and other.id != tech.id:
            raise DiagnosticPodError(f"{clean} is already on the list.")
        tech.name = clean
        tech.updated_at = _now()
        return tech

    def remove_tech(self, tech_id: str) -> DiagnosticTech:
        tech = self._require_tech(tech_id)
        self.techs.pop(tech_id, None)
        for pod_id, tech_ids in list(self._assignments.items()):
            if tech_id in tech_ids:
                self._assignments[pod_id] = [item for item in tech_ids if item != tech_id]
        return tech

    def import_tech_names(self, names: Iterable[object]) -> List[DiagnosticTech]:
        """Add technician names that are not already on this list."""
        return self.import_people(names, role=ROLE_TECHNICIAN)

    def import_people(self, names: Iterable[object], role: str = ROLE_TECHNICIAN) -> List[DiagnosticTech]:
        """Add names that are not already on this list. Existing names are left as-is."""
        chosen = clean_role(role)
        added: List[DiagnosticTech] = []
        for raw in names:
            name = " ".join(str(raw or "").split())
            if not name or self.tech_by_name(name) is not None:
                continue
            added.append(self.add_tech(name, role=chosen))
        return added

    def adopt_local_advisors(self, local: "PodBoard") -> "PodBoard":
        """Keep service advisors that exist only on the local copy.

        Supabase rows saved before the role column cannot store an advisor
        without turning that person into a technician. Those advisors stay
        in the local file and are put back after a cloud load.
        """
        for person in local.advisors_sorted():
            if self.tech_by_name(person.name) is not None:
                continue
            self.techs[person.id] = DiagnosticTech(
                id=person.id,
                name=person.name,
                role=ROLE_ADVISOR,
                created_at=person.created_at,
                updated_at=person.updated_at,
            )
            for pod in local.pods_for_tech(person.id):
                if pod.id not in self.pods:
                    continue
                current = list(self._assignments.get(pod.id, []))
                if person.id not in current:
                    self._assignments[pod.id] = current + [person.id]
        return self

    def set_pod_techs(self, pod_id: str, tech_ids: Sequence[str]) -> List[DiagnosticTech]:
        """Replace who has this pod. An empty list leaves the pod unassigned."""
        self._require_pod(pod_id)
        ordered: List[str] = []
        seen = set()
        for tech_id in tech_ids:
            key = str(tech_id or "").strip()
            if not key or key in seen:
                continue
            if key not in self.techs:
                raise DiagnosticPodError("That person is no longer on the list.")
            seen.add(key)
            ordered.append(key)
        self._assignments[pod_id] = ordered
        self.pods[pod_id].updated_at = _now()
        return self.techs_for_pod(pod_id)

    def unassign_pod(self, pod_id: str) -> DiagnosticPod:
        pod = self._require_pod(pod_id)
        self._assignments[pod_id] = []
        pod.updated_at = _now()
        return pod

    def set_tech_pods(self, tech_id: str, pod_ids: Sequence[str]) -> List[DiagnosticPod]:
        """Replace which pods this technician is on. Other technicians on those pods stay."""
        self._require_tech(tech_id)
        wanted: List[str] = []
        seen = set()
        for pod_id in pod_ids:
            key = str(pod_id or "").strip()
            if not key or key in seen:
                continue
            if key not in self.pods:
                raise DiagnosticPodError("That pod is no longer on the list.")
            seen.add(key)
            wanted.append(key)
        wanted_set = set(wanted)
        for pod_id in list(self.pods):
            current = list(self._assignments.get(pod_id, []))
            has = tech_id in current
            if pod_id in wanted_set and not has:
                self._assignments[pod_id] = current + [tech_id]
                self.pods[pod_id].updated_at = _now()
            elif pod_id not in wanted_set and has:
                self._assignments[pod_id] = [item for item in current if item != tech_id]
                self.pods[pod_id].updated_at = _now()
        return self.pods_for_tech(tech_id)

    def search_pods(self, query: str) -> List[DiagnosticPod]:
        needle = " ".join(str(query or "").split()).casefold()
        pods = self.pods_sorted()
        if not needle:
            return pods
        matched = []
        for pod in pods:
            tech_names = " ".join(tech.name for tech in self.techs_for_pod(pod.id))
            haystack = " ".join((pod.name, pod.serial_number, pod.notes, tech_names, status_label(pod.status))).casefold()
            if needle in haystack:
                matched.append(pod)
        return matched

    def search_techs(self, query: str, role: Optional[str] = None) -> List[DiagnosticTech]:
        needle = " ".join(str(query or "").split()).casefold()
        techs = self.people_sorted(role)
        if not needle:
            return techs
        matched = []
        for tech in techs:
            pod_bits = " ".join(
                f"{pod.name} {pod.serial_number}" for pod in self.pods_for_tech(tech.id)
            )
            if needle in f"{tech.name} {pod_bits}".casefold():
                matched.append(tech)
        return matched

    def overview(self, query: str, mode: str) -> tuple[List[PodOverviewRow], List[TechOverviewRow]]:
        """Rows for the overview. mode is all, assigned, by_tech, by_advisor, or unassigned."""
        chosen = mode if mode in ("all", "assigned", "by_tech", "by_advisor", "unassigned") else "all"
        if chosen in ("by_tech", "by_advisor"):
            role = ROLE_TECHNICIAN if chosen == "by_tech" else ROLE_ADVISOR
            rows = [
                TechOverviewRow(person, [pod.name for pod in self.pods_for_tech(person.id)])
                for person in self.search_techs(query, role=role)
            ]
            return [], rows
        pods = self.search_pods(query)
        if chosen == "assigned":
            pods = [pod for pod in pods if self.techs_for_pod(pod.id)]
        elif chosen == "unassigned":
            pods = [pod for pod in pods if not self.techs_for_pod(pod.id)]
        return [
            PodOverviewRow(
                pod,
                [person.name for person in self.people_for_pod(pod.id, ROLE_TECHNICIAN)],
                [person.name for person in self.people_for_pod(pod.id, ROLE_ADVISOR)],
            )
            for pod in pods
        ], []

    def apply_bulk(
        self,
        text: str,
        *,
        layout: str = BULK_LAYOUT_POD,
        replace_assignments: bool = True,
    ) -> BulkApplyResult:
        """Create pods and technicians from a pasted list.

        Pod layout, one pod per line:
            Pod name | Tech One, Tech Two
            Pod name | serial | Tech One, Tech Two
        A line with no | adds a technician.

        Technician layout, one person per line:
            Tech name | Pod name
            Tech name | Pod name | serial

        Valid lines are kept when another line has a problem. With replace on,
        a pod named in this paste gets exactly the technicians listed for it.
        Pods that are not in the paste are left alone.
        """
        if layout not in BULK_LAYOUTS:
            raise DiagnosticPodError("Choose a list format.")
        result = BulkApplyResult()
        cleared: set[str] = set()
        touched: List[str] = []

        for number, raw in enumerate(str(text or "").splitlines(), start=1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            try:
                if layout == BULK_LAYOUT_TECH:
                    self._apply_tech_line(
                        line,
                        replace_assignments=replace_assignments,
                        cleared=cleared,
                        result=result,
                        touched=touched,
                    )
                elif "|" not in line:
                    self._add_tech_from_bulk(line, result)
                else:
                    self._apply_pod_line(
                        line,
                        replace_assignments=replace_assignments,
                        result=result,
                        touched=touched,
                    )
            except DiagnosticPodError as exc:
                result.errors.append(f"Line {number}: {exc}")
        result.pods_touched = touched
        return result

    def to_dict(self) -> dict:
        return {
            "pods": [
                {
                    "id": pod.id,
                    "name": pod.name,
                    "serial_number": pod.serial_number,
                    "notes": pod.notes,
                    "status": pod.status,
                    "created_at": pod.created_at,
                    "updated_at": pod.updated_at,
                }
                for pod in self.pods.values()
            ],
            "techs": [
                {
                    "id": tech.id,
                    "name": tech.name,
                    "role": tech.role,
                    "created_at": tech.created_at,
                    "updated_at": tech.updated_at,
                }
                for tech in self.techs.values()
            ],
            "assignments": [
                {"pod_id": pod_id, "tech_id": tech_id, "position": index}
                for pod_id, tech_ids in self._assignments.items()
                for index, tech_id in enumerate(tech_ids)
                if pod_id in self.pods and tech_id in self.techs
            ],
        }

    @classmethod
    def from_dict(cls, data: object) -> "PodBoard":
        board = cls()
        if not isinstance(data, dict):
            return board
        for row in data.get("techs") or []:
            tech = _tech_from_mapping(row)
            if tech is not None and tech.id not in board.techs and board.tech_by_name(tech.name) is None:
                board.techs[tech.id] = tech
        for row in data.get("pods") or []:
            pod = _pod_from_mapping(row)
            if pod is not None and pod.id not in board.pods and board.pod_by_name(pod.name) is None:
                board.pods[pod.id] = pod
                board._assignments[pod.id] = []
        pending = []
        for index, row in enumerate(data.get("assignments") or []):
            if not isinstance(row, dict):
                continue
            pod_id = str(row.get("pod_id") or "").strip()
            tech_id = str(row.get("tech_id") or "").strip()
            if pod_id not in board.pods or tech_id not in board.techs:
                continue
            position = row.get("position", index)
            try:
                position = int(position)
            except (TypeError, ValueError):
                position = index
            pending.append((position, index, pod_id, tech_id))
        for _position, _index, pod_id, tech_id in sorted(pending):
            current = board._assignments.setdefault(pod_id, [])
            if tech_id not in current:
                current.append(tech_id)
        return board

    def _require_pod(self, pod_id: str) -> DiagnosticPod:
        pod = self.pods.get(str(pod_id or ""))
        if pod is None:
            raise DiagnosticPodError("That pod is no longer on the list.")
        return pod

    def _require_tech(self, tech_id: str) -> DiagnosticTech:
        tech = self.techs.get(str(tech_id or ""))
        if tech is None:
            raise DiagnosticPodError("That technician is no longer on the list.")
        return tech

    def _assert_unique_serial(self, serial: str, exclude_pod_id: str = "") -> None:
        if not serial:
            return
        key = serial.casefold()
        for pod in self.pods.values():
            if pod.id == exclude_pod_id:
                continue
            if pod.serial_number and pod.serial_number.casefold() == key:
                raise DiagnosticPodError(f"Serial {serial} is already on {pod.name}.")

    def _add_tech_from_bulk(self, name: str, result: BulkApplyResult) -> DiagnosticTech:
        existing = self.tech_by_name(name)
        if existing is not None:
            if existing.role != ROLE_TECHNICIAN:
                raise DiagnosticPodError(
                    f"{existing.name} is a service advisor. Add pod assignments for them on the Service Advisors tab."
                )
            return existing
        tech = self.add_tech(name)
        result.techs_added.append(tech.name)
        return tech

    def _ensure_pod(
        self,
        name: str,
        serial: str,
        result: BulkApplyResult,
    ) -> DiagnosticPod:
        existing = self.pod_by_name(name)
        if existing is None:
            pod = self.add_pod(name, serial_number=serial)
            result.pods_added.append(pod.name)
            return pod
        if serial and serial.casefold() != existing.serial_number.casefold():
            self.update_pod(existing.id, serial_number=serial)
        return existing

    def _remember_pod(self, name: str, touched: List[str]) -> None:
        if name not in touched:
            touched.append(name)

    def _apply_pod_line(
        self,
        line: str,
        *,
        replace_assignments: bool,
        result: BulkApplyResult,
        touched: List[str],
    ) -> None:
        parts = [part.strip() for part in line.split("|")]
        if len(parts) < 2:
            raise DiagnosticPodError("Use Pod name | Tech One, Tech Two.")
        pod_name = parts[0]
        if len(parts) == 2:
            serial = ""
            tech_text = parts[1]
        else:
            serial = parts[1]
            tech_text = "|".join(parts[2:])
        tech_names = [item.strip() for item in tech_text.split(",") if item.strip()]
        pod = self._ensure_pod(pod_name, serial, result)
        techs = [self._add_tech_from_bulk(name, result) for name in tech_names]
        if replace_assignments:
            self.set_pod_techs(pod.id, [tech.id for tech in techs])
        elif techs:
            current = [tech.id for tech in self.techs_for_pod(pod.id)]
            for tech in techs:
                if tech.id not in current:
                    current.append(tech.id)
            self.set_pod_techs(pod.id, current)
        self._remember_pod(pod.name, touched)

    def _apply_tech_line(
        self,
        line: str,
        *,
        replace_assignments: bool,
        cleared: set[str],
        result: BulkApplyResult,
        touched: List[str],
    ) -> None:
        if "|" not in line:
            self._add_tech_from_bulk(line, result)
            return
        parts = [part.strip() for part in line.split("|")]
        if len(parts) < 2 or not parts[0] or not parts[1]:
            raise DiagnosticPodError("Use Technician name | Pod name.")
        tech_name, pod_name = parts[0], parts[1]
        serial = parts[2] if len(parts) >= 3 else ""
        pod = self._ensure_pod(pod_name, serial, result)
        tech = self._add_tech_from_bulk(tech_name, result)
        if replace_assignments and pod.id not in cleared:
            self.unassign_pod(pod.id)
            cleared.add(pod.id)
        current = [item.id for item in self.techs_for_pod(pod.id)]
        if tech.id not in current:
            current.append(tech.id)
        self.set_pod_techs(pod.id, current)
        self._remember_pod(pod.name, touched)


def _text(value: object) -> str:
    return str(value or "").strip()


def _pod_from_mapping(row: object) -> Optional[DiagnosticPod]:
    if not isinstance(row, dict):
        return None
    pod_id = _text(row.get("id"))
    name = " ".join(str(row.get("name") or "").split())
    if not pod_id or not name:
        return None
    status = _text(row.get("status")) or "in_service"
    if status not in POD_STATUSES:
        status = "in_service"
    serial = " ".join(str(row.get("serial_number") or "").split())
    notes = str(row.get("notes") or "").strip()
    return DiagnosticPod(
        id=pod_id,
        name=name[:NAME_LIMIT],
        serial_number=serial[:NAME_LIMIT],
        notes=notes[:NOTES_LIMIT],
        status=status,
        created_at=_text(row.get("created_at")),
        updated_at=_text(row.get("updated_at")),
    )


def _tech_from_mapping(row: object) -> Optional[DiagnosticTech]:
    if not isinstance(row, dict):
        return None
    tech_id = _text(row.get("id"))
    name = " ".join(str(row.get("name") or "").split())
    if not tech_id or not name:
        return None
    role = str(row.get("role") or "").strip() or ROLE_TECHNICIAN
    if role not in PERSON_ROLES:
        role = ROLE_TECHNICIAN
    return DiagnosticTech(
        id=tech_id,
        name=name[:NAME_LIMIT],
        role=role,
        created_at=_text(row.get("created_at")),
        updated_at=_text(row.get("updated_at")),
    )
