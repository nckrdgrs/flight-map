# Plan: Info panel scrolling and section rearranging (web UI)

- **Tag:** infopanel-scroll-0842
- **Review:** [CODE_REVIEW-infopanel-scroll-0842.md](CODE_REVIEW-infopanel-scroll-0842.md)
- **Base commit:** ffd0f02
- **Status:** Done
- **Base branch:** main
- **Phase branch (phase 1):** claude/gracious-cray-xif1k0 (this session may push only there, so it stands in for `cleanup/infopanel-scroll-0842-phase-1`)
- **Pull requests:** phase 1: nckrdgrs/flight-map#33, merged as 9002275
- **Run with:** `/cleanup-apply infopanel-scroll-0842 phase <n>`, one phase per session

## Phase 1: Section drag ends and saves on drop

- [x] **1.1** (F1, F2) Finish the drag on drop: listen on `window`, and make the smoke test check the drop itself
  - **Where:** `globalmap/js/core/settings.js`, `setupRearrange()`, the `pointerdown` handler on `.cat-handle`; `tests/e2e/smoke.js`, the "Drag Stats above Nearest" block of the panel-groups check
  - **Change:**
    - In `setupRearrange()`, replace the three `handle.addEventListener("pointermove"|"pointerup"|"pointercancel", …)` calls with `window.addEventListener(…)`.
    - Replace the three matching `handle.removeEventListener(…)` calls in `onUp` with `window.removeEventListener(…)`.
    - Leave everything else in the handler unchanged: the `setPointerCapture` try/catch, `onMove`, the `pointercancel` restore and `saveState()`.
    - In `smoke.js`, directly after `await p2.mouse.up();` and before any other click, read `document.querySelector(".cat-dragging")` and the saved `rightOrder` from `localStorage[STATE_KEY]`. Expect the element to be `null` and the saved order to start with `stats,nearest`.
  - **Depends on:** nothing
  - **Verify:**
    - Run `python -m pytest -q tests/test_e2e_smoke.py`. It needs Node and Playwright, per `docs/development.md`. The new assertions must fail on the old `settings.js` (check by stashing the JS change) and pass with it.
    - Run `python -m pytest -q tests --deselect tests/test_e2e_smoke.py::E2ESmokeTest`; it should stay green.
    - Run `npx eslint globalmap/js` per `eslint.config.mjs`.
    - Manual check: drag a right-panel section on desktop. It returns to full opacity on release, and the order survives a reload with no other click in between. In a phone-sized window (≤ 700px, touch emulation), dragging a handle still reorders the section.
  - **Effort:** S
  - **Result:** done. Smoke test passes; with the old `settings.js` the new assertion fails ("section still dragging after drop"). Unit tests: 573 passed, 3 skipped. Touch drag under Pixel 7 emulation reorders, clears the dimming and saves. ESLint not run locally (needs the `globals` package installed); CI ran it on the pull request. The user confirmed the fix in their browser after the merge.

## Confirm first
- [-] **Q1** Resolved by phase 1, no phase 2 needed: after the merge, the user reports the Info panel scrolls fully with Receiver open. Original question: The wheel stall in desktop Chrome, `scrollTop` stuck at 492 while the maximum is 1698 with Receiver open. The wheel reaches the panel and is not cancelled, and the page has no wheel or scroll handlers. It cannot be reproduced in headless Chromium. The user needs to report, at the stuck point:
  - (a) Does wheeling over the "Receiver stats" text, or the panel's thin right edge, move past 492?
  - (b) Does dragging the scrollbar thumb reach the bottom?
  - (c) Does `document.getElementById("infoPanel").scrollTop = 1600` work, and does the wheel work after it?
  - (d) After a fresh reload with no section dragged, does the stall still happen?
  - (e) Does it happen in an Incognito window with extensions off?

  How the answers map to causes:
  - (a) works but the stall happens over the chart: the composited coverage canvas → a CSS or canvas change.
  - Only (b) and (c) work: Chrome has a stale scroll length → make Chrome re-measure the panel after the Receiver data loads.
  - (d) clears it: F1 is involved and phase 1 may be enough.
  - (e) clears it: an extension, no code change.

## Log
- 2026-12-22 @04dcb95, phase 1: validated, usable. 1.1 valid (no code changes since ffd0f02).
- 2026-12-22 @3593619, phase 1: applied. 1.1 done, waiting only on the user's real-browser drag check. Q1 (wheel stall) still open; it may add phase 2.
- 2026-12-22 @9002275, phase 1: nckrdgrs/flight-map#33 merged. The user confirmed the wheel stall with Receiver open is fixed. Q1 closed, no phase 2. Plan done.
