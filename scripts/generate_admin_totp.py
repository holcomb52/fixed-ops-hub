#!/usr/bin/env python3
"""Generate a TOTP secret for the Fixed Ops Hub main admin login.

Prints a new ADMIN_TOTP_SECRET and the otpauth URI. Does not write files,
does not change Streamlit secrets, and does not talk to the database.
Paste the secret into Streamlit secrets yourself, then add it to your
authenticator app.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.admin_totp import (  # noqa: E402
    ADMIN_TOTP_SECRET_KEY,
    generate_totp_secret,
    totp_provisioning_uri,
    totp_qr_png_bytes,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate ADMIN_TOTP_SECRET for Fixed Ops Hub admin 2FA."
    )
    parser.add_argument(
        "--qr",
        metavar="PNG_PATH",
        help="Optional path to write a QR code PNG. The file is not committed.",
    )
    args = parser.parse_args(argv)

    secret = generate_totp_secret()
    uri = totp_provisioning_uri(secret)

    print("Add this account to Google Authenticator or Microsoft Authenticator.")
    print("Then paste the secret into Streamlit secrets and reboot the app.")
    print()
    print(f'{ADMIN_TOTP_SECRET_KEY} = "{secret}"')
    print()
    print(uri)
    print()
    print("Keep this secret private. Do not commit it to git.")

    if args.qr:
        path = Path(args.qr)
        path.write_bytes(totp_qr_png_bytes(uri))
        print(f"Wrote QR code to {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
