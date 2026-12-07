# CapitUp E-Card Platform (v3.0)

Streamlit app that splits insurer e-card booklets into per-family files, stores them,
and sends each employee a welcome kit. `app.py` is still the entry point, so the
Streamlit Cloud app settings do not change.

## Layout

```
app.py                 entry point: theme, sign-in gate, role-based navigation
capitup/               shared code (no Streamlit pages)
  config.py            constants, support contacts, secrets helpers, free-tier limits
  db.py                Mongo client and indexes
  storage.py           R2 + Mongo card storage, versions, pending uploads, review queue
  auth.py              roles, permissions, sessions, e-mailed codes, settings
  audit.py             tamper-evident audit trail (hash chain)
  approvals.py         maker-checker requests (deletes, removals, large e-mail runs)
  mailer.py            SMTP, welcome-kit template, e-mail logs and monthly totals
  analytics.py         cached data for the dashboards
  batches.py           temp workspaces, one-big-job lock, batch records
  tabular.py           CSV/Excel reading, sheet checks, templates
  ocr.py               lazy PaddleOCR loader
  ui.py                theme CSS, page header, pills, steps, Altair charts
  launch_center.py     portal launch e-mail centre
  pipeline/
    splitter.py        booklet scanning, cutting and family ZIPs
    parser.py          card text parser
    insurers.py        insurer and TPA profiles
views/                 one module per page (overview, ingest, review_queue, ...)
assets/                claim form, logo, poster, launch kit files
tests/                 unit tests (run: python -m unittest discover -s tests)
webhook.py             separate WhatsApp bot (not part of the Streamlit deploy)
```

## Roles

| Role | Sees |
|---|---|
| Owner | everything, approves requests, manages users and settings |
| Operations | ingest, review, find, directory, e-mails, reports |
| Client HR admin | their own companies: overview, find, directory, reports |
| Client HR viewer | their own companies, read only |
| Auditor | overview, reports, audit trail |
| Employee | their own cards and help (when the employee portal is on) |

Existing `ADMIN` users are treated as Owner. New registrations get Operations;
an Owner changes roles and company access under **Users & settings**.

## Secrets

Required (unchanged): `[mongo] uri, dbname`.
Optional: `[r2]` (card PDFs in Cloudflare R2), `[smtp]` (e-mail).

Optional single sign-on (Google or Microsoft) uses Streamlit's `st.login`:

```toml
[auth]
redirect_uri = "https://<your-app>.streamlit.app/oauth2callback"
cookie_secret = "<long random string>"
client_id = "..."
client_secret = "..."
server_metadata_url = "https://accounts.google.com/.well-known/openid-configuration"
```

SSO also needs `Authlib>=1.3.2` in requirements.txt. It is not added by default
so the deploy's dependencies stay exactly as they were. Without `[auth]` the app
uses password sign-in, with an optional e-mailed code (setting in the app).

## Free-tier limits this build stays inside

- Streamlit Community Cloud: about 2.7 GB RAM. Batches are processed on disk, one
  large batch at a time (lock), temp files cleared after 6 hours.
- MongoDB Atlas M0: 512 MB. Card PDFs go to R2; Mongo holds metadata only.
  If R2 fails, the PDF waits in `pending_uploads` and is retried (System health).
- Cloudflare R2: 10 GB free. Only the last 3 versions of a card are kept; export
  ZIPs are deleted after 24 hours. Download links are signed and expire in 15 minutes.

## Do not change

paddlepaddle==2.6.2, paddleocr==2.7.3, numpy<2, pyarrow<26, starlette<1.8, and
Python 3.12 or lower on Streamlit Cloud.
