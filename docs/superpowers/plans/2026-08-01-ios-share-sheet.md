# iOS Share Sheet Integration Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let the user share a URL from any iOS app into AudibleWeb via the Share Sheet, using an iOS Shortcut that calls the existing REST API — no backend changes.

**Architecture:** A hand-built iOS Shortcut (Shortcuts app) receives a shared URL, fetches the voice list from `GET /api/voices`, lets the user pick a voice (or "Default"), builds a JSON body with a native `Dictionary` action, and POSTs it to `POST /api/jobs`. Errors from either HTTP call surface as a native alert; success is silent.

**Tech Stack:** iOS Shortcuts app (no code, no Xcode). Talks to the existing Flask API (`audibleweb/api/routes.py`) over a private network (Tailscale-style hostname).

## Global Constraints

- No backend code changes — `POST /api/jobs` and `GET /api/voices` already exist and are used as-is (spec section "Scope decision").
- No auth token added — spec assumes a private-network `{SERVER_URL}` (Tailscale or equivalent), not a public URL (spec section "Assumption").
- Silent on success, always an alert on failure — matches this repo's "no silent failures" convention (spec section "Error handling").
- No speed prompt / no per-share config beyond voice choice — YAGNI (spec section "Voice picker").
- **Task 2 requires a physical iPhone with the Shortcuts app and network access to the running AudibleWeb server.** It cannot be executed headlessly by an agentic worker — it is written for the user (or a human-in-the-loop session) to carry out by hand, using Task 1's guide as the source of truth. If you are an agentic worker executing this plan, do Task 1, then stop and hand Task 2 to the user.

---

### Task 1: Author the Shortcut build guide

**Files:**
- Create: `docs/ios-share-shortcut-setup.md`

**Interfaces:**
- Produces: a standalone markdown guide, `docs/ios-share-shortcut-setup.md`, containing every Shortcuts-app action, field value, and JSON shape needed to hand-build the Shortcut. Task 2 consumes this file as its only input — it must be complete enough that someone can follow it with no other context.

- [ ] **Step 1: Write the guide's setup section**

Create `docs/ios-share-shortcut-setup.md`:

````markdown
# AudibleWeb — iOS Share Sheet Shortcut Setup

Build this once in the Shortcuts app on your iPhone. No code, no Mac/Xcode
needed. Design reference: `docs/superpowers/specs/2026-08-01-ios-share-sheet-design.md`.

## Prerequisites

- AudibleWeb server running and reachable from your phone over a private
  network (e.g. Tailscale hostname/IP — this guide assumes no auth token,
  so do **not** point `{SERVER_URL}` at a public URL).
- Note your server's base URL, e.g. `http://100.101.102.103:5000`. You'll
  paste this into Step 2 below. The server must actually be **bound** to
  that reachable interface — check `config.yaml`'s `server.host` isn't
  narrowed to `127.0.0.1`/localhost-only, or the Shortcut will fail to
  connect with no clue why beyond a generic "unreachable" alert.

## Build steps

1. Open the **Shortcuts** app → **+** (new shortcut) → name it **"Send to
   AudibleWeb"**.

2. Add action **Text**. Set its content to your server's base URL, e.g.
   `http://100.101.102.103:5000` (no trailing slash). Tap the `...` menu on
   this action → **Rename Variable** → name it `ServerURL`.

3. Add action **Get Contents of URL**.
   - URL: tap the field, select the `ServerURL` variable, then type
     `/api/voices` right after it so the field reads
     `[ServerURL]/api/voices`.
   - Method: `GET` (default).
   - Tap the action's `...` menu → enable **Show Errors** (this routes
     network failures to an error path instead of Shortcuts' default
     silent stop).
   - Rename this action's result variable to `VoicesResponse` (tap the
     `...` menu → **Rename Variable**, if shown; otherwise you'll select
     "Get Contents of URL" from the variable picker in later steps — either
     way, note it's the response from this step).

4. Add action **If**: on the `VoicesResponse` magic variable, tap it and
   choose the **Status Code** property (Shortcuts exposes this for
   "Get Contents of URL" results) → condition: Status Code **is** `200`.
   - **If branch** (success): leave empty — no action. Fall through to the
     next step to parse the voice list.
   - **Otherwise branch** (non-200, e.g. a 502 if the TTS engine backing
     voice listing is down): add **Get Dictionary Value**, key `error`,
     from `VoicesResponse` → add **Show Alert**, message = that value →
     add action **Stop This Shortcut** (so it doesn't fall through and
     silently show an empty/partial "Default only" voice menu).
   - End If.

5. Add action **Get Dictionary Value**. Get value for key `voices` in
   `VoicesResponse`. Rename its output to `VoicesList`.

6. Add action **Set Variable**. Variable: `VoiceNames`. Value: a **List**
   action's output containing a single text item `Default` (add a **List**
   action right before this step, set its one item to the text `Default`,
   then feed that List into this Set Variable).

7. Add action **Repeat with Each**, Input: `VoicesList`.
   - Inside the repeat: add **Add to Variable**, Variable: `VoiceNames`,
     Value: `Repeat Item` (each item in `VoicesList` is already a plain text
     voice name string; no dictionary extraction needed). ("Add to Variable"
     appends to an existing list rather than replacing it.)
   - End Repeat.

8. Add action **Choose from List**. List: `VoiceNames`. Prompt: "Choose a
   voice". Rename its result to `ChosenVoice`.

9. Add action **If**: `ChosenVoice` **is** `Default`.
   - **In the If branch** (chosen voice is Default): add action
     **Dictionary** with two keys:
     - `type` (Text) = `url`
     - `input` (Text) = the Shortcut's input value (tap the field, pick
       **Shortcut Input** from the variable picker — this is the URL/text
       the Share Sheet passed in).
     Rename this Dictionary's output to `RequestBody`.
   - **In the Otherwise branch** (a real voice was chosen): add action
     **Dictionary** with three keys:
     - `type` (Text) = `url`
     - `input` (Text) = **Shortcut Input**
     - `voice_config` (**Dictionary** type) — tap the value field, choose
       **Dictionary**, and inside it add one key `voice` (Text) =
       `ChosenVoice`.
     Rename this Dictionary's output to `RequestBody` as well (same
     variable name in both branches, so the step after the If can use it
     either way).
   - End If.

10. Add action **Get Contents of URL**.
    - URL: `[ServerURL]/api/jobs`.
    - Method: `POST`.
    - Request Body: **JSON**, value = `RequestBody`.
    - Tap the `...` menu → enable **Show Errors**.
    - Rename its result to `JobsResponse`.

11. Add action **If**: on the `JobsResponse` magic variable, tap it and
    choose the **Status Code** property (Shortcuts exposes this for
    "Get Contents of URL" results) → condition: Status Code **is** `201`.
    - **If branch** (success): leave empty — no action. The Shortcut ends
      silently.
    - **Otherwise branch** (non-201): add **Get Dictionary Value**, key
      `error`, from `JobsResponse` → add **Show Alert**, message = that
      value (if the key is missing because the body wasn't JSON, Shortcuts
      shows an empty string, which is an acceptable degraded case — the
      user still sees *an* alert, satisfying "never silent on failure").
    - End If.

12. Add a top-level error path for both **Get Contents of URL** actions:
    tap each action → with **Show Errors** enabled, a red "On Error" path
    becomes available in the shortcut editor. Attach a **Show Alert**
    action to each, message text: `AudibleWeb unreachable — check network`.

13. Open the Shortcut's settings (`...` at top) → **Use as Share Sheet
    Action**: ON. Under **Share Sheet Types**, restrict to **URLs** and
    **Text** (so it doesn't clutter the Share Sheet for photos/other types
    it can't use).

## JSON bodies this Shortcut sends

Default voice:

```json
{"type": "url", "input": "<shared URL>"}
```

Specific voice chosen:

```json
{"type": "url", "input": "<shared URL>", "voice_config": {"voice": "<chosen voice name>"}}
```

Both match `POST /api/jobs` in `audibleweb/api/routes.py`.
````

- [ ] **Step 2: Self-check the guide against the spec's verification steps**

Re-read `docs/superpowers/specs/2026-08-01-ios-share-sheet-design.md`
section "Testing / verification" (4 steps) and confirm the guide above, if
followed exactly, produces a Shortcut capable of each one:

1. Share → queued job appears — steps 1–11 cover this.
2. Specific voice chosen → `voice_config.voice` matches — step 9's
   Otherwise branch covers this.
3. Server stopped → alert appears — step 12's error path covers this.
4. Malformed/empty share → API's 400 `error` surfaces — step 11's
   Otherwise branch covers this (assuming Share Sheet passes something;
   note in the guide that iOS won't invoke a Shortcut with no input at all
   for a Share Sheet action, so this case is bounded to "shared item isn't
   a usable URL/text", which the restricted Share Sheet Types in step 13
   already narrows down).

No gaps found — proceed.

- [ ] **Step 3: Commit**

```bash
git add docs/ios-share-shortcut-setup.md
git commit -m "docs: add iOS Share Sheet Shortcut build guide"
```

---

### Task 2: Build and verify the Shortcut (manual, on-device)

> **Requires a physical iPhone.** This task cannot be run by an agentic
> worker — hand it to the user.

**Files:**
- None (Shortcuts app state lives on-device, not in this repo).

**Interfaces:**
- Consumes: `docs/ios-share-shortcut-setup.md` (Task 1's output) as the
  exact build instructions.

- [ ] **Step 1: Build the Shortcut**

Follow `docs/ios-share-shortcut-setup.md` top to bottom in the Shortcuts
app, substituting your actual server URL in the guide's Step 2.

- [ ] **Step 2: Verify — default voice**

With the AudibleWeb server running and reachable, share any article URL
from Safari, choose the new **AudibleWeb** Shortcut from the Share Sheet,
choose **Default** when prompted. Confirm:

```bash
curl -s {SERVER_URL}/api/jobs | python3 -m json.tool | head -30
```

shows a new job with `status: "queued"` and `input_value` matching the
shared URL, `voice_config: null`.

- [ ] **Step 3: Verify — specific voice**

Repeat step 2, but choose a named voice instead of Default. Confirm the new
job's `voice_config.voice` matches what you picked.

- [ ] **Step 4: Verify — server unreachable**

Stop the AudibleWeb server. Share a URL again. Confirm an alert appears
(either "AudibleWeb unreachable — check network" from the `GET /api/voices`
step, since that runs first). Restart the server afterward.

- [ ] **Step 5: Verify — error surfaces from the API**

With the server running again, temporarily share something that will fail
validation — e.g. edit the Shortcut's `input` key to send an empty string
once, run it, and confirm the alert shows the API's actual `error` message
(`"'input' is required"`) rather than staying silent. Revert the edit
afterward.

- [ ] **Step 6: Confirm and close out**

No commit needed (nothing in the repo changed in this task). Report back
that all four verification steps (Steps 2-5) passed, or note which one
didn't and why.
