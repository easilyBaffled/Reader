# iOS Share Sheet Integration — Design

**Date:** 2026-08-01
**Status:** Approved, ready for implementation plan

## Problem

Getting a URL into AudibleWeb today requires opening the web UI and pasting
the link in manually. On iOS, the natural way to send a URL from Safari (or
any app) into another tool is the system Share Sheet. There is no path from
Share Sheet → AudibleWeb today.

## Goal

Tap Share on a URL in any iOS app → pick "AudibleWeb" (or run a named
Shortcut) → the URL is queued as a job, with an optional voice choice, with
zero manual copy/paste and no new server-side code.

## Scope decision: Shortcut, not a native app

Two approaches were considered:

- **iOS Shortcut** (chosen) — built entirely in the Shortcuts app, calls the
  existing REST API (`POST /api/jobs`, `GET /api/voices`). No new codebase,
  no signing, no Xcode.
- **Native Share Extension** — a real Swift/Xcode project with its own
  Share Extension target. Nicer native UX, but a wholesale new toolchain
  (Swift, Xcode, code signing, TestFlight or 7-day resign cycles for
  sideloading) for a single-user convenience feature. Rejected as
  disproportionate to the problem — this repo is pure Python and the feature
  doesn't need a second codebase to exist.

**No backend code changes are required.** `POST /api/jobs` already accepts
`{"type": "url", "input": "<url>", "voice_config": {...}}` and creates a
`queued` job (`audibleweb/api/routes.py:113`). `GET /api/voices` already
lists available voices (`audibleweb/api/routes.py:363`). This spec is a
client-side (Shortcuts app) build guide plus one explicit assumption about
network reachability.

## Assumption: private network only, no auth token

The server has no request authentication today — `config.server.api_key`
exists in `config.py` but is not wired to any enforcement (checked directly:
no `before_request`/header check exists in `app.py` or `api/routes.py`).

Remote (off-LAN) reachability is required for this feature (confirmed with
user), so the Shortcut talks to the server over a private network — a
Tailscale hostname/IP (or equivalent VPN), not a public URL. This keeps
`POST /api/jobs` reachable from anywhere without adding auth.

**If the server is ever put behind a public URL instead, this design is not
safe as-is** — anyone with the URL could queue arbitrary jobs. Revisit then:
add a shared-secret header check to `api_bp` and bake the secret into the
Shortcut's request headers. Out of scope for this spec.

## Flow

```
Safari/any app → Share Sheet → "AudibleWeb" Shortcut
  → GET  {SERVER_URL}/api/voices
       on failure (unreachable): Show Alert "AudibleWeb unreachable", stop
  → Choose from Menu: "Default", <voice1>, <voice2>, ...
  → POST {SERVER_URL}/api/jobs
       body: {"type": "url", "input": <shared URL>}
       body (voice chosen): {"type": "url", "input": <shared URL>,
                              "voice_config": {"voice": "<chosen>"}}
  → response 201:  end silently, no alert
  → response non-2xx: Show Alert with body's "error" field
  → network error: Show Alert "AudibleWeb unreachable"
```

`{SERVER_URL}` is a Shortcut variable, set once, to the Tailscale
hostname/IP of the machine running AudibleWeb.

## Voice picker

- Menu is built dynamically from `GET /api/voices` at share-time (not
  hardcoded), so it stays in sync with whatever voices the server actually
  has.
- "Default" is prepended to the menu and omits `voice_config` from the POST
  entirely — the server already applies its own default when the field is
  absent.
- No speed prompt. Speed is out of scope; the server's default speed
  applies. (YAGNI — nothing in this feature's purpose calls for per-share
  speed control.)

## Error handling

Matches this repo's existing "no silent failures" convention
(`CLAUDE.md`): silent only on success, always surfaced on failure.

- `GET /api/voices` fails (network/unreachable) → Show Alert, stop before
  reaching the POST step. No broken/empty menu is shown.
- `POST /api/jobs` returns non-2xx → Show Alert using the response body's
  `error` field (the API already returns `{"error": "..."}` on 4xx, see
  `create_job` in `audibleweb/api/routes.py`).
- `POST /api/jobs` network failure → Show Alert, generic unreachable
  message.
- `POST /api/jobs` returns 201 → Shortcut ends with no alert.

## Testing / verification

This produces a Shortcuts-app artifact, not repo code, so there is no pytest
coverage to add. Verification is manual:

1. Share a URL from Safari → run the Shortcut → confirm a `queued` job
   appears via `GET /api/jobs` or the web UI.
2. Repeat with a specific voice chosen from the menu → confirm the job's
   `voice_config.voice` matches.
3. Stop the server, repeat step 1 → confirm an alert appears (not a silent
   no-op).
4. Feed the Shortcut a malformed/empty share (if reachable via the Share
   Sheet input type at all) → confirm the API's 400 `error` message surfaces
   in the alert.

## Deliverable

There is no importable Shortcut file format this spec can hand over
reliably across iOS versions, so the deliverable is a precise build guide
(exact action sequence, JSON body templates, the `SERVER_URL` variable to
fill in) for the user to assemble by hand in the Shortcuts app — produced as
the implementation plan's output, not new repo code.
