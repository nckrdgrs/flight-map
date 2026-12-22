# Code Review: Info panel scrolling and section rearranging (web UI)

- **Tag:** infopanel-scroll-0842
- **Plan:** [PLAN-infopanel-scroll-0842.md](PLAN-infopanel-scroll-0842.md)
- **Date:** 2026-12-22
- **Base commit:** ffd0f02
- **Uncommitted changes at review time:** none
- **Files reviewed:** `globalmap/index.html` (`#infoPanel`, `#receiverSection`), `globalmap/style.css` (`.side-panel`, `#infoPanel`, `.scroll-box`, `.cat-handle`, mobile rules), `globalmap/js/core/settings.js` (`setupRearrange`, `applyCategoryOrder`, `saveState`, `restoreState`, `syncRightDock`), `globalmap/js/main.js` (start-up order, map hover handlers), `globalmap/js/panels/receiver.js`, `globalmap/js/panels/feed-health.js`, `globalmap/js/panels/event-log.js` (`openEventLog`), `globalmap/js/panels/search.js` (`updateNearest`), `globalmap/js/ui/wiring.js`, `tests/e2e/smoke.js` (rearrange check), `tests/test_frontend.py` (scroll-box assertions)

## Summary
The reported problem: on desktop Chrome, with the Receiver section open, the mouse wheel stops scrolling the Info panel before the end of the section. Measured in the user's browser: Chrome stops at `scrollTop` 492 while the panel reports a maximum of 1698. The wheel event reaches the panel (target `coverageCanvas`), is not cancelled (`defaultPrevented` false), and nothing scrolls the panel back. The page has no wheel or scroll handlers. Headless Chromium on the same code always scrolls to the bottom, so the stall itself is not yet explained. It is listed under "Confirm first". Checking the rearrange logic, as the user asked, found a real defect: a section dragged by its handle never finishes its drag. It stays dimmed, and the new order is not saved on drop. Best first move: fix the drag (one spot) and tighten the smoke test that hides it.

## Findings

### Fix
#### F1. A section dragged by its handle never finishes its drag
- **Where:** `globalmap/js/core/settings.js:88-119`, `setupRearrange()`, the `pointerdown` handler on `.cat-handle`
- **Severity / Effort:** High / S
- **Problem:** The handler captures the pointer on the handle (`setPointerCapture`). It listens for `pointermove` / `pointerup` / `pointercancel` on the handle itself. `onMove` then moves the whole `<details>` with `insertBefore` / `appendChild`. Moving it takes the handle out of the document for a moment, and the browser releases the pointer capture. From then on, `pointerup` goes to whatever is under the pointer, not to the handle, so `onUp` never runs. Consequences:
  - the section keeps `cat-dragging` (45% opacity) until the page reloads;
  - `saveState()` is not called on drop, so the new order is saved only if some later action happens to save state;
  - the three listeners stay attached to the handle, and every later drag of the same section adds three more.
- **Evidence:** Headless Chromium, real `index.html` and `js/`, `/api/*` stubbed with `{}`, viewport 1366×882. Drag the Analysis handle above the Receiver summary with `mouse.down` → `mouse.move` → `mouse.up`. Afterwards `document.querySelectorAll('.cat-dragging').length` is 1 (Analysis, opacity 0.45), and `localStorage['flightmap-state-v1'].rightOrder` is undefined. With the six `handle.*EventListener("pointer…")` calls changed to `window.*EventListener`, the same run gives 0 dimmed sections and a saved `rightOrder`. A plain hover over the leftover handle afterwards did not reorder anything, so no reorder-on-hover effect is claimed.
- **Change:** Listen on `window` for the duration of the drag. Pointer events from a moved node still bubble to `window`, so mouse and touch both work. The capture call can stay; it is harmless.
  ```js
  const onUp = ev2 => {
    window.removeEventListener("pointermove", onMove);
    window.removeEventListener("pointerup", onUp);
    window.removeEventListener("pointercancel", onUp);
    ...
  };
  window.addEventListener("pointermove", onMove);
  window.addEventListener("pointerup", onUp);
  window.addEventListener("pointercancel", onUp);
  ```
- **Risk:** Touch drags on phones: `.cat-handle` has `touch-action: none`, so the browser does not turn the touch into a scroll, and `pointermove` keeps arriving at `window`. Check this on a phone or under device emulation. Left-panel sections use the same function, so they get the fix too.

#### F2. The smoke test passes despite F1
- **Where:** `tests/e2e/smoke.js:470-487`, the "Drag Stats above Nearest" block
- **Severity / Effort:** Medium / S
- **Problem:** After `mouse.up()` the test clicks the Analysis summary and tabs. The tab click calls `saveState()` (`pickTab` in `globalmap/js/ui/wiring.js`), which writes the DOM order. So the `rightOrder` assertion passes even though the drop never saved, and the test never checks that `cat-dragging` is cleared.
- **Evidence:** Code path traced: `wiring.js` `pickTab` → `selectAnalysisTab(id); saveState()`. The test reads `localStorage` only after those clicks.
- **Change:** Right after `mouse.up()`, before any other click, assert two things: `document.querySelector(".cat-dragging") === null`, and that the saved `rightOrder` already starts with `stats,nearest`.
- **Risk:** None found.

## Not reviewed
- Server-side code (`globalmap/*.py`, `httpapi/`): it doesn't affect how the panel scrolls.
- Left panels (`#panel`, `#filtersPanel`, `#layersPanel`) beyond the shared `setupRearrange()` code.
- The wheel stall at `scrollTop` 492 itself: it can't be reproduced in headless Chromium (software compositing). The cause is still open; see the plan's "Confirm first".
- Ruled out during diagnosis, and not findings: the `#infoPanel` CSS (fixed, full height, `overflow-y: auto`, scrolls to the end with scripts removed); JS scroll resets (none run periodically; `openEventLog` / `openGeofenceManager` call `scrollIntoView` only on user action); inner `.scroll-box` lists (Chromium passes the scroll to the panel once a list reaches its end).
