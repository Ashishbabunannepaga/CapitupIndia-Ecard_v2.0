"""Shown in the sidebar's "What's new" panel. Newest first."""

WHATS_NEW = """
**Version 3.0 (December 2026)**

- New layout: pages grouped by job (Work, People, Communicate, Insights, Admin).
- **Overview dashboard** with cards by insurer, weekly ingestion, coverage by company and e-mail delivery.
- **Cards without an Employee ID are now stored.** Find them in the **Review queue**, where the app
  suggests the matching employee; or upload a Card No to Employee ID sheet to file many at once.
- **Batch report**: every ingestion run is saved with a downloadable Excel listing each card,
  how its Employee ID was found and how confident the match is.
- IndusInd General (formerly Reliance General) and TPA names are now recognised.
- A failed cloud upload no longer loses a card: it is kept and retried automatically.
- Find & download accepts a card number or a name, not only an Employee ID.
- Roles for client HR teams, a tamper-evident audit trail, and a second person's approval for
  deleting cards and for large e-mail batches.
- Secure download links that expire after 15 minutes.
"""
