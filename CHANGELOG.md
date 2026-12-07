# Changelog

## 3.0.0

- Project split into `capitup/` (shared code) and `views/` (one file per page); `app.py` stays the entry point.
- Navigation by section with icons; pages shown by role.
- Roles: Owner, Operations, Client HR admin/viewer, Auditor, Employee. Client roles see only their companies.
- Review queue for cards without an Employee ID (stored, not dropped), with suggested matches and bulk assign from a sheet.
- Auto-assignment from the tracker sheet; insurer and TPA detection (IndusInd General added); confidence per card.
- Card versions (last 3) with restore; unchanged cards skipped; R2 failures queued and retried instead of lost.
- Approvals (maker-checker) for card deletes, employee removals and e-mail runs over 25.
- Tamper-evident audit trail with Excel export and a chain check.
- Signed, expiring R2 download links; bulk export via link.
- Overview dashboard (KPIs, weekly cards, insurers, coverage, delivery, review age, renewals) in Altair.
- Reports: batch history with Excel reports, coverage gap finder, e-mail totals.
- System health page with free-tier usage (Mongo 512 MB, RAM, temp disk) and pending upload retry.
- Employee view (cards, family, cover answers from the benefit sheet, help and escalation contacts).
- Optional e-mailed sign-in code and optional SSO (`[auth]`).
- New look: navy sidebar, gold accents, step tracker, status pills, subtle motion (off for reduced-motion users).
