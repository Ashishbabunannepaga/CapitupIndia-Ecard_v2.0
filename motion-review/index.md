# CapitupIndia-Ecard_v2.0: motion review (branch feat/motion-patterns vs main)

All screens were captured with **synthetic data**: an in-memory mongomock database seeded with a fake HR user (demo.hr), a fake member (Asha Rao, DEMO1001, Demo Industries Pvt Ltd) and a "SAMPLE ONLY" e-card PDF. Outbound HTTP was blocked. Some input placeholders in app.py carry real-looking client names and policy numbers, so the screenshot browser swaps them for demo text (same for before and after). Desktop is 1440x900; mobile is 390x844.

"Frames" strips are left to right, with the animation slowed 10x so the in-between states can be seen. A `-before` strip shows the same interaction on main.

| File | What it shows |
|---|---|
| 01-login-desktop-before.png / -after.png | Login page at rest (only the 260 ms entrance fade changes; the resting frame is identical) |
| 01-login-mobile-before.png / -after.png | Same, 390x844 |
| 02-admin-hub-before.png / -after.png | HR admin hub, first tab, at rest |
| 03-launch-settings-toggle-before.png / -after.png | Portal Launch > Campaign settings with the Diwali toggle (at rest the toggle looks the same) |
| 04-resend-popover-before.png / -after.png | "Re-send to everyone" popover open |
| 05-company-dropdown-before.png / -after.png | Client-company selectbox open |
| 06-wallet-ecard-before.png / -after.png | Employee wallet with the e-card preview (after: soft card shadow, rounded corners) |
| 06-wallet-ecard-mobile-before.png / -after.png | Same on mobile |
| 07-tab-switch-frames.png | Switching to the Bulk Retrieval tab: panel fades in and rises 10 px in 220 ms; underline glides on the same curve |
| 07-tab-switch-frames-before.png | Same switch on main (instant swap) |
| 08-toggle-squash-frames.png | Diwali toggle turned off: first frame at rest, then the knob widens mid-slide and lands round |
| 08-toggle-squash-frames-before.png | Same toggle on main (plain slide) |
| 09-popover-fade-frames.png | Popover opening with a 150 ms fade |
| 09-popover-fade-frames-before.png | Same on main |
| 10-dropdown-unroll-frames.png | Selectbox list unrolling from the edge that touches its field (shadow stays visible throughout) |
| 10-dropdown-unroll-frames-before.png | Same on main |
| 11-expander-unfold-frames.png | "Launch assets" expander: body settles in 6 px from its header. The brief overlap with the tab bar below is Streamlit's own height animation at 10x slow-down; it shows on main too |
| 11-expander-unfold-frames-before.png | Same on main |
| 12-ecard-turn-frames.png | Member's e-card preview turning once in CSS 3D (720 ms, low-overshoot spring) when it first appears |
| 12-ecard-turn-frames-before.png | Same load on main (card just appears) |
| 12-ecard-turn-reduced-motion-frames.png | Same with prefers-reduced-motion: plain 120 ms fade, no turn |
| 13-page-entrance-frames.png | Login page load: one 260 ms opacity fade of the whole page |
| 13-page-entrance-frames-before.png | Same load on main |
