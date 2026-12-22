"""Streamlit entry for VIN folder UI tests. Not a page in the app."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import streamlit as st

from lib.vin_documents import VinDocumentError
from tests.vin_ui_state import HARNESS
from views import vin_documents as view

view.get_supabase = lambda: object()
view.SupabaseVinDocumentStore = lambda _client: HARNESS.store
view.get_vin_technician_store = lambda: HARNESS.extra_technician_store


def _load_upload_technician_names():
    store = HARNESS.extra_technician_store
    if store is None:
        raise VinDocumentError(
            "VIN Documents cannot load the Diagnostic Pods technician list. "
            "Open the SQL Editor, run supabase/diagnostic_pods.sql, then refresh this page."
        )
    return store.list_names()


view.load_upload_technician_names = _load_upload_technician_names
st.session_state["fixed_ops_role"] = HARNESS.role
st.session_state["vin_documents_retention_checked"] = True
if HARNESS.open_folder and "vin_open_vin" not in st.session_state:
    st.session_state["vin_open_vin"] = HARNESS.vin
if "vin_ro_filter" not in st.session_state:
    st.session_state["vin_ro_filter"] = HARNESS.ro_filter or ""
view.render()
