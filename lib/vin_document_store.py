"""Supabase Storage plus the vin_documents table.

Bytes live in the private `vin-documents` bucket. Metadata lives in Postgres.
There is no uploader column: any signed-in user who can open this page can
read every file. The service_role key bypasses row level security.
"""

from __future__ import annotations

import inspect
from datetime import date

from lib.vin_documents import (
    BUCKET_NAME,
    TABLE_NAME,
    FolderSearchResult,
    VinDocument,
    assert_can_delete_vin_document,
    document_sort_key,
    document_to_row,
    is_missing_technician_column_error,
    library_sort_key,
    is_eligible_for_removal,
    normalize_vin,
    parse_stored_date,
    prepare_new_document,
    resolve_folder_search,
    row_to_document,
)

_PAGE_SIZE = 1000
SIGNED_URL_SECONDS = 300
# storage3's default HTTP timeout is 20 seconds, which is too short for a large file.
UPLOAD_TIMEOUT_SECONDS = 300
_COLUMNS = (
    "id,vin,repair_order_date,repair_order_number,document_type,original_filename,"
    "content_type,storage_path,byte_size,uploaded_at"
)
_COLUMNS_WITH_TECHNICIAN = _COLUMNS + ",technician_name"


class SupabaseVinDocumentStore:
    def __init__(self, client) -> None:
        self.client = client
        self._technician_column_ready: bool | None = None

    def technician_column_ready(self) -> bool:
        """True when Postgres already has technician_name. Unknown counts as ready until a read fails."""
        return self._technician_column_ready is not False

    def upload(
        self,
        *,
        vin: str,
        filename: str,
        data: bytes,
        repair_order_date: date | None,
        repair_order_number: str | None = None,
        document_type: str | None = None,
        technician_name: str | None = None,
        uploaded_at=None,
    ) -> VinDocument:
        """Save one file. Invalid metadata is refused before any bytes are stored.

        If technician_name is not on the table yet, the file is still saved
        without that name so existing uploads keep working.
        """
        payload = data if isinstance(data, bytes) else bytes(data or b"")
        document = prepare_new_document(
            vin=vin,
            filename=filename,
            data=payload,
            repair_order_date=repair_order_date,
            repair_order_number=repair_order_number,
            document_type=document_type,
            technician_name=technician_name,
            uploaded_at=uploaded_at,
        )
        bucket = self.client.storage.from_(BUCKET_NAME)
        _invoke_storage(
            bucket,
            "upload",
            document.storage_path,
            payload,
            file_options={"content-type": document.content_type},
        )
        try:
            self._insert_row(document)
        except Exception:
            try:
                bucket.remove([document.storage_path])
            except Exception:
                pass
            raise
        return document

    def _insert_row(self, document: VinDocument) -> None:
        row = document_to_row(document)
        if self._technician_column_ready is False:
            row.pop("technician_name", None)
            self.client.table(TABLE_NAME).insert(row).execute()
            return
        try:
            self.client.table(TABLE_NAME).insert(row).execute()
        except Exception as exc:
            if not is_missing_technician_column_error(exc):
                raise
            self._technician_column_ready = False
            row.pop("technician_name", None)
            self.client.table(TABLE_NAME).insert(row).execute()
        else:
            self._technician_column_ready = True

    def list_vins(self) -> list[str]:
        rows = self._select_all("vin")
        return sorted({normalize_vin(str(row.get("vin") or "")) for row in rows if row.get("vin")})

    def list_for_vin(self, vin: str) -> list[VinDocument]:
        key = normalize_vin(vin)
        rows = self._select_documents(vin=key)
        documents = [row_to_document(row) for row in rows]
        return sorted(documents, key=document_sort_key)

    def list_all(self) -> list[VinDocument]:
        """Every file in the vault, newest upload first."""
        rows = self._select_documents()
        documents = [row_to_document(row) for row in rows]
        return sorted(documents, key=library_sort_key)

    def _select_documents(self, **filters: str) -> list[dict]:
        columns = _COLUMNS if self._technician_column_ready is False else _COLUMNS_WITH_TECHNICIAN
        try:
            rows = self._select_all(columns, **filters)
        except Exception as exc:
            if columns == _COLUMNS or not is_missing_technician_column_error(exc):
                raise
            self._technician_column_ready = False
            return self._select_all(_COLUMNS, **filters)
        if columns == _COLUMNS_WITH_TECHNICIAN:
            self._technician_column_ready = True
        return rows

    def list_vin_repair_orders(self) -> list[tuple[str, str | None]]:
        """Read vin and repair order number from Postgres. Bytes stay in storage."""
        rows = self._select_all("vin,repair_order_number")
        pairs: list[tuple[str, str | None]] = []
        for row in rows:
            vin = normalize_vin(str(row.get("vin") or ""))
            if not vin:
                continue
            number = row.get("repair_order_number")
            pairs.append((vin, str(number).strip() if number else None))
        return pairs

    def search_folders(self, query: str) -> FolderSearchResult:
        """Find folders by VIN or by repair order number."""
        pairs = self.list_vin_repair_orders()
        vins = sorted({vin for vin, _number in pairs if vin})
        return resolve_folder_search(query, vins, pairs)

    def delete(self, document: VinDocument, *, role: str) -> None:
        """Remove the storage object and the table row.

        The role is checked before either call. A storage failure leaves the
        row in place so the delete can be tried again. Parts manager,
        technician, advisor, and warranty admin roles raise and touch nothing.
        """
        assert_can_delete_vin_document(role)
        if document.storage_path:
            self._remove_objects([document.storage_path])
        self.client.table(TABLE_NAME).delete().eq("id", document.id).execute()

    def download(self, storage_path: str) -> bytes:
        bucket = self.client.storage.from_(BUCKET_NAME)
        payload = _invoke_storage(bucket, "download", storage_path)
        if isinstance(payload, str):
            return payload.encode("utf-8")
        return bytes(payload)

    def signed_download_url(
        self,
        storage_path: str,
        expires_in: int = SIGNED_URL_SECONDS,
    ) -> str | None:
        """Short-lived absolute URL for a new browser tab.

        This is not embedded. Chrome blocks a PDF placed in an iframe, including
        many cross-origin signed URLs. A normal link the person clicks is fine.
        """
        result = self.client.storage.from_(BUCKET_NAME).create_signed_url(
            storage_path,
            expires_in,
        )
        return _absolute_signed_url(result)

    def purge_expired(self, as_of: date) -> list[str]:
        """Delete storage objects and rows whose repair order date is 24 months old.

        Upload time is ignored. A storage failure leaves the rows in place so
        the next run can try again. This is the cleanup Streamlit Cloud can
        run: the VIN Documents page calls it once per signed-in session.
        """
        rows = self._select_all("id,storage_path,repair_order_date")
        expired = []
        for row in rows:
            repair_order_date = parse_stored_date(row.get("repair_order_date"))
            if is_eligible_for_removal(repair_order_date, as_of):
                expired.append(row)
        if not expired:
            return []
        paths = [str(row["storage_path"]) for row in expired if row.get("storage_path")]
        removed_ids = [str(row["id"]) for row in expired if row.get("id")]
        self._remove_objects(paths)
        for start in range(0, len(removed_ids), 100):
            (
                self.client.table(TABLE_NAME)
                .delete()
                .in_("id", removed_ids[start : start + 100])
                .execute()
            )
        return removed_ids

    def _remove_objects(self, paths: list[str]) -> None:
        bucket = self.client.storage.from_(BUCKET_NAME)
        for start in range(0, len(paths), 100):
            chunk = paths[start : start + 100]
            try:
                bucket.remove(chunk)
            except Exception as exc:
                message = str(exc).lower()
                if "not found" in message or "404" in message:
                    continue
                raise

    def _select_all(self, columns: str, **filters: str) -> list[dict]:
        rows: list[dict] = []
        start = 0
        while True:
            query = self.client.table(TABLE_NAME).select(columns)
            for key, value in filters.items():
                query = query.eq(key, value)
            result = query.range(start, start + _PAGE_SIZE - 1).execute()
            batch = list(result.data or [])
            rows.extend(batch)
            if len(batch) < _PAGE_SIZE:
                return rows
            start += _PAGE_SIZE


def _invoke_storage(bucket, method_name: str, *args, **kwargs):
    """Call a storage method with a long timeout when the client allows it.

    ``upload`` on the current storage3 client does not take a timeout argument.
    The timeout lives on the httpx client (``bucket._client.timeout``). A client
    that does accept ``timeout=`` gets that keyword instead.
    """
    method = getattr(bucket, method_name)
    try:
        parameters = inspect.signature(method).parameters
    except (TypeError, ValueError):
        parameters = {}
    if "timeout" in parameters:
        return method(*args, timeout=UPLOAD_TIMEOUT_SECONDS, **kwargs)
    http = getattr(bucket, "_client", None)
    previous = getattr(http, "timeout", None) if http is not None else None
    if http is not None and previous is not None:
        http.timeout = UPLOAD_TIMEOUT_SECONDS
    try:
        return method(*args, **kwargs)
    finally:
        if http is not None and previous is not None:
            http.timeout = previous


def _absolute_signed_url(result: object) -> str | None:
    """Pull an http(s) URL out of the storage client's signed-url response."""
    if isinstance(result, dict) and isinstance(result.get("data"), dict):
        nested = result.get("data")
        if not any(key in result for key in ("signedURL", "signedUrl", "signed_url")):
            result = nested
    url = ""
    if isinstance(result, str):
        url = result.strip()
    elif isinstance(result, dict):
        for key in ("signedURL", "signedUrl", "signed_url"):
            value = result.get(key)
            if value:
                url = str(value).strip()
                break
    else:
        for key in ("signedURL", "signedUrl", "signed_url"):
            value = getattr(result, key, None)
            if value:
                url = str(value).strip()
                break
    if url.startswith("https://") or url.startswith("http://"):
        return url
    return None
