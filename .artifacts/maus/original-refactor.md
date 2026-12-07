# TODO

**What to rebuild in nutcracker**

Nutcracker's entire multi-hour debugging saga traces back to one design choice: it memorizes two fixed numbers (JOIN coordinates) and two fixed reference images, tied to one specific screen layout. Everything that broke; the community-vs-official mismatch, the focus-capture-on-hover bug; is a symptom of "remembers exactly what it was shown once" rather than "understands what it's looking for." Eight concrete changes, each a real technique, not just "make it smarter":

1. **Template localization instead of memorized coordinates.** Capture a small reference image of just the button, then find it in the live frame via normalized cross-correlation (sliding-window template matching) and click the match's centroid. The button can move, the window can resize, a patch can shift the UI by 20px — it still finds it. Right now a single pixel drift between what setup saw and what's live breaks everything; this removes that failure class entirely.

2. **Variance-based masking instead of a two-screenshot diff.** The masking fix I added mid-session (compare only the cells that differ most between two references) was a patch on a weak idea. The real version: sample the "idle" screen several times a second apart, compute per-cell variance across those samples, and discard high-variance cells automatically — that's background-subtraction, the same core idea video motion-detection uses. It builds a correct mask from evidence instead of from one lucky pair of screenshots.

3. **OCR as a first-class signal, not absent.** Windows has a free, on-device OCR API (`Windows.Media.Ocr`, no network call, no cost). "FAILED TO JOIN" as actual read text is a vastly stronger signal than "this blob of pixels is kind of close to that blob of pixels" — and it survives UI reskins, resolution changes, and even translated clients, none of which survive pixel-diff matching.

4. **Event-driven instead of polling.** `SetWinEventHook` fires the instant a new window or dialog appears — no 120ms poll loop guessing when to look. Faster reaction, near-zero CPU at idle.

5. **Perception and action split into separate layers.** Right now detection logic and clicking logic are woven into one big loop function. Split them: a Watcher that only classifies state and emits events, an Actor that only decides what to click in response. You can replay a folder of saved screenshots through the Watcher with zero mouse movement — that's how you'd actually unit test this instead of debugging it live against a real queue.

6. **Statistical cooldown instead of a one-way ratchet.** It already collects a rolling array of real cycle times and only uses it to push the value up on a miss, never back down. The fix is trivial and sitting right there: track the 10th-percentile of recent successful cycles as the floor, with slow decay, so it can re-tighten if conditions improve instead of getting stuck at whatever the worst moment pushed it to.

7. **Structured logs (JSONL), not formatted text.** One JSON object per line means you can `ConvertFrom-Json` the whole log and actually compute things — success rate by hour, median time-to-close — instead of eyeballing timestamps like we did all night.

8. **A frame ring-buffer alongside the log.** Save the actual thumbnail bytes for the last N transitions, not just the diff numbers. When something misclassifies, you replay exactly what it saw instead of trying to reproduce a live bug against a real server queue at 1am.

**One Eyed Maus**

The name maps directly onto point 5 above, which is the real unlock: split perception from action and generalize both.

*The eye* is the Watcher — capture, template-match localization, optional OCR, state classification, event emission. *The maus* is the Actor — the DPI-aware SendInput click layer nutcracker already proved works, plus the edge-triggered "click, then verify the screen actually responded" pattern instead of blind click-and-hope.

Two file types fall naturally out of that split:

- **`.maus`** — a declarative watch profile. Not code, a manifest: target window, a list of named anchors (each one a reference image and/or OCR text pattern plus the action to take when matched), and a state graph connecting them — "from screen A, clicking anchor X should lead to screen B within 2s, else retry N times then alert." This is the page-object pattern UI test frameworks like Appium use, borrowed wholesale, because it's exactly the right abstraction: nutcracker's hardcoded BROWSER/DIALOG/UNKNOWN if-else branches become data instead of code, so the same binary handles any app by loading a different `.maus` file.

- **`.oemaus`** — the recorded output of a run: a packaged bundle (manifest + the frame ring-buffer + a JSONL transition log). A flight recorder, scrubbable after the fact.

What actually blows nutcracker out of the water as a *tool*, not just a rename:

- **A recorder mode that builds the `.maus` file from watching you**, instead of "hover here, press F9" repeated per button. Hook real click events for 30 seconds while you do the task once normally; the tool captures each click's target region and the screen state before/after automatically, and proposes a draft state graph for you to confirm or rename. This is what would have made tonight take ten minutes instead of six hours — the tool builds its own ground truth from demonstrated behavior instead of from your verbal description of coordinates that drift between setups.

- **Anchors as named, reusable objects**, not two hardcoded fields — so the same engine handles "click Login, then OK, then Accept License, then wait for the main window" for literally any application, not a fixed two-button loop.

- **Image-match OR text-match OR both per anchor**, so it's robust to a visual reskin that a pixel-only matcher would silently fail against, and robust to a localization/translation that an OCR-only matcher would miss.

- **Pluggable action backends** — SendInput is one option, but `SendMessage`/`PostMessage` straight to a window handle is a real alternative worth exposing: it can act on a window that isn't even focused or visible, which is a genuinely different capability and risk profile than synthetic input injection, and a serious tool should let you choose rather than hide that there's a choice.

- **An actual CLI grammar** — `maus record`, `maus watch --dry-run`, `maus run profile.maus`, `maus replay session.oemaus` — because once there are two real file formats in play, a pile of PowerShell flags stops being the right interface.

That's the real difference: nutcracker is one script that knows two buttons in one game. One Eyed Maus would be an engine that learns any app's buttons from watching you use it once, and ships that knowledge as a portable file instead of a page of hardcoded coordinates.

---
