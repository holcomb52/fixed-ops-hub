"""Streamlit entry for Diagnostic Pods UI tests. Not a page in the app."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.diagnostic_pods_ui_state import HARNESS
from views.diagnostic_pods import render

render(
    store=HARNESS.store,
    payroll_names=HARNESS.payroll_names,
    advisor_names=HARNESS.advisor_names,
)
