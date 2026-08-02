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
