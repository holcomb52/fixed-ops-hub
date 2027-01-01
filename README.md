# Fixed Ops Hub

Interactive dealership operations dashboard — **Streamlit** frontend, **Supabase** backend, deployable on **Streamlit Community Cloud**.

## Stack

| Layer | Tech |
|-------|------|
| UI | Streamlit |
| Database | Supabase (Postgres) |
| Cloud | Streamlit Community Cloud + GitHub |

## 1. Set up Supabase

1. Create a project at [supabase.com](https://supabase.com)
2. Open **SQL Editor** → paste contents of `supabase/schema.sql` → **Run**
3. Go to **Project Settings → API** and copy:
   - **Project URL**
   - **service_role** key *(server-side Streamlit app — keep in secrets, never commit)*

## 2. Run locally

```bash
cd ~/Projects/fixed-ops-hub
pip3 install -r requirements.txt
cp .env.example .env
# Edit .env with your Supabase URL and service_role key
streamlit run app.py --server.port 8510
```

Or use Streamlit secrets locally:

```bash
cp .streamlit/secrets.toml.example .streamlit/secrets.toml
# Edit secrets.toml with your credentials
streamlit run app.py --server.port 8510
```

Opens at [http://localhost:8510](http://localhost:8510). Desktop / autostart scripts already pass this port. A plain `streamlit run app.py` uses Streamlit’s default **8501**.

### Open from a bookmark (Mac or Windows)

In **Google Chrome**, bookmark:

**[http://localhost:8510](http://localhost:8510)**

Use the same bookmark on every computer where Fixed Ops Hub is installed.

#### Mac — one-time setup

```bash
./scripts/install-autostart.sh
```

Then double-click **Fixed Ops Hub** on your Desktop or in Applications anytime. It starts the server and opens Chrome.

Optional: add **Fixed Ops Hub.app** to **System Settings → General → Login Items** so the bookmark works right after login.

#### Windows — one-time setup

1. Copy or sync this project folder to the Windows PC (OneDrive, Git, or USB).
2. Install [Python 3](https://www.python.org/downloads/) and check **Add Python to PATH**.
3. Double-click **`SETUP-WINDOWS.bat`** in the project folder.

That installs packages, creates a **Fixed Ops Hub** Desktop shortcut, adds Windows startup, and opens Chrome.

**Important:** a Chrome bookmark alone does not start the app on Windows. Run setup once, then use the Desktop shortcut or startup entry. See **[SETUP-WINDOWS.md](SETUP-WINDOWS.md)** if the bookmark will not open.

## 3. Cloud (recommended for Windows / no installs)

**Best if you cannot install Python on Windows.** One URL works on Mac, Windows, and any browser.

See **[DEPLOY-CLOUD.md](DEPLOY-CLOUD.md)** for the full walkthrough.

Quick summary:

1. Run `supabase/schema.sql` in Supabase
2. Push this repo to GitHub
3. Deploy at [share.streamlit.io](https://share.streamlit.io) with secrets:

```toml
SUPABASE_URL = "https://YOUR_PROJECT.supabase.co"
SUPABASE_KEY = "your_service_role_key"
APP_PASSWORD = "choose-a-strong-password"
```

The app stays locked until `APP_PASSWORD` is set. Sign in with that password. Without it, payroll and the other pages do not open.

### Admin two-factor authentication (optional)

The main admin login can ask for a 6-digit code from Google Authenticator or Microsoft Authenticator after `APP_PASSWORD`. Other roles are unchanged. If `ADMIN_TOTP_SECRET` is not set, admin login still works as today, and the admin sees a setup screen. If the secret is set but invalid, or secrets cannot be read, admin sign-in is blocked until the secret is fixed or removed.

1. Deploy or reboot with the new code. Do **not** add `ADMIN_TOTP_SECRET` yet.
2. Sign in with `APP_PASSWORD`.
3. On the setup screen, scan the QR code (or type the setup key) into the authenticator app.
4. Paste the setup key into Streamlit secrets as `ADMIN_TOTP_SECRET = "..."`.
5. Reboot the app. The next admin sign-in asks for the password, then the 6-digit code.
6. After a successful code, the same browser can skip the code for the rest of that Eastern Time calendar day, as long as the network IP stays the same. A new day, a different IP, or Sign out asks for the code again. Switching a phone between Wi-Fi and cell data counts as a different IP.

You can also generate a key without the setup screen:

```bash
python3 scripts/generate_admin_totp.py
```

Never commit a real `ADMIN_TOTP_SECRET`.

4. Bookmark your `https://something.streamlit.app` URL in Chrome

Payroll, ELR, and parts math do not call an AI service. **Warranty Audit** does: it reads a repair-order photo with a vision model and compares it to the warranty manual you stored. Add this secret only if you use that page:

```toml
OPENAI_API_KEY = "sk-..."
# Optional. Must be a vision-capable chat model. Defaults to gpt-4o.
OPENAI_MODEL = "gpt-4o"
```

`OPENAI_API_KEY` is read from the environment or Streamlit secrets, same as `SUPABASE_KEY`. Never commit the real key.

## Payroll (every pay period)

See **[docs/PAYROLL-RUNBOOK.md](docs/PAYROLL-RUNBOOK.md)** for the locked-in upload/save workflow.

Regression guard:

```bash
python3 -m unittest tests.test_payroll_lockin tests.test_recall_pulse_bonus tests.test_json_safe tests.test_flag_pdf_parser -v
```

## Project structure

```
app.py                          # Main Streamlit entry
lib/                            # Calc, storage, auth, Supabase helpers
views/                          # One module per sidebar tab
supabase/schema.sql             # Database tables + RLS (run once in Supabase)
scripts/                        # Mac / Windows local launchers
```

The repo still contains a leftover `create-next-app` scaffold (`src/`, `package.json`). It is **not** the product — do not run `npm run dev` expecting Fixed Ops Hub.

## Current modules

| Tab | Status |
|-----|--------|
| Home | Live — connection status and module index |
| VIN Documents | Live — scan reports and other files, one folder per VIN |
| Payroll | Live — technician, advisor, and receptionist pay |
| Flag Sheet | Live — technician flag hours |
| Warranty | Live — warranty ELR analysis |
| Warranty Audit | Live — every repair order vs the warranty manual and the audit guide |
| Warranty Admin Bonus | Live |
| CSI Bonus | Live |
| Advisor Training | Live — daily training logs |
| EOM Report | Live |
| Labor Rate | Live — customer-pay rate grid |
| Parts | Live — returns and stocking |
| Reports | Live — saved runs, reopen / PDF / delete |

## Warranty Audit

1. On an existing Supabase project, run `supabase/warranty_audit_tables.sql` in the SQL Editor. A brand-new project that already ran `supabase/schema.sql` can skip this.
2. Set `OPENAI_API_KEY` (and optionally `OPENAI_MODEL`) as shown above.
3. Open **Warranty Audit**. Store the warranty manual and the dealer audit guide. A text PDF is stored directly. A photo scan is read once, then every repair order is checked against both documents.
4. On your phone, tap **Open camera**, snap every page, then tap **Add these pictures to the claim**. The camera stays open between pages. You can add up to 20. Click **Read repair order**, fix anything that was read wrong, then **Check this document**. To save the audit, this app's secrets need `SUPABASE_URL` and `SUPABASE_KEY` copied from the original Fixed Ops Hub app. The warranty audit tables are already in that Supabase project.
5. Download the findings CSV, or click **Save audit to history** to keep it on this page and under Reports.

## VIN Documents

Scan reports, pictures, and other repair-order files, stored in a folder named for the VIN. PDF, Excel (.xlsx), JPEG, PNG, and HEIC, up to 200 MB each. The page has three tabs. **Search** opens first: a VIN or repair order number, then preview and download. **Upload** takes one VIN, one repair order, and one document type, and can save several files or pictures in that same upload. **Library** lists every file already stored, newest first, filtered by document type. Anyone who can open the page can open any file. Only an admin signed in with `APP_PASSWORD` can delete a file, and only after confirming. Parts managers, technicians, advisors, and the warranty admin have no delete button. A file is removed after 24 months have passed from its repair order date (not the upload date).

On an existing Supabase project, run `supabase/vin_documents.sql` once in the SQL Editor. That creates the `vin_documents` table, the private `vin-documents` storage bucket, and a purge function. It does not delete anything and it does not turn on a schedule. Then run `supabase/vin_documents_document_type.sql` before rebooting the app. That adds the required document type column (existing rows become Misc Documents) and raises the bucket file size limit to 200 MB. A new project that runs `supabase/schema.sql` already includes both scripts. `supabase/vin_documents_repair_order_index.sql` is optional. Repair order search works without it. This project is on the Pro plan and the project-wide Storage upload limit is already 200 MB. A Free plan project is capped at 50 MB, so files larger than that would still be rejected there.

Technicians, advisors, and the warranty admin sign in and land on this page. They do not get the other pages. Add these lines at the top level of Streamlit secrets. Each password must be different. If a line is missing, the other passwords still work:

```toml
ADVISOR_PASSWORD = "choose-a-different-advisor-password"
WARRANTY_ADMIN_PASSWORD = "choose-a-different-warranty-admin-password"
```

`TECHNICIAN_PASSWORD` is unchanged and still opens only this page. `APP_PASSWORD` still opens the rest of the app, including this page. `PARTS_MANAGER_PASSWORD` still opens Parts, Reports, and this page.

Opening the page runs the cleanup once per signed-in session and deletes a file only when its repair order date is at least 24 months ago. The optional `pg_cron` lines in `supabase/vin_documents.sql` stay commented out. Uncomment them only if you also want Postgres to delete expired rows on a schedule. Streamlit Cloud does not run that schedule for you.

The checker flags what an auditor looks for: tech notes that do not justify the repair, missing time punches, hours in the notes that do not match the labor line, a plus sign next to a job number without your signature, and Goodwill without your signature. Blank boxes on the claim acknowledgement are not flagged. A finding from the warranty manual or the audit guide is added only when it quotes a sentence from that stored document. The checker does not fill in Stellantis policy from memory.
