# Email Monitor Reference

How the email pipeline works — inbox polling, application linking, classification,
state transitions, and prompt injection defences.

Source: `envoy/email/monitor.py`, `envoy/email/classifier.py`

---

## Overview

```
Gmail History API  ──poll──►  EmailMonitor.poll()
                                    │
                    ┌───────────────┼───────────────────────┐
                    ▼               ▼                       ▼
             Job alert         Link to                 Email body
             adapters          application              extraction
            (detect first)    (+app alias or           (MIME walk,
                               thread_id or            HTML stripped)
                               unlinked)
                    │               │
                    ▼               ▼
             DiscoveryHandler  EmailClassifier
             (new jobs)        keyword heuristics
                                → LLM fallback (Groq)
                                    │
                               ┌────┴─────────────────────┐
                               ▼                          ▼
                         state transition           email_log
                         (if confidence ≥ 0.7)      (always written)
                               │
                               ▼
                         DiscordNotifier
                         (notable events only)
```

---

## Application Linking

Every email submission tags the candidate email address with a deterministic alias:
```
user+{sha256(app_id)[:8]}@gmail.com
```

When a reply arrives, `EmailMonitor` checks the `To:` / `Delivered-To:` header for
a known alias tag. If matched, the email is linked to that application immediately.

Fallback linking strategies (in order):
1. **`+app{id}` tag** — preferred, exact match
2. **`thread_id`** — replies in the same Gmail thread as a sent submission
3. **Subject-line scan** — heuristic match against known company/job names
4. **Unlinked** — stored in `email_log` with `app_id = NULL`

---

## Job Alert Adapters

Before classification, emails from known alert senders are checked against registered
`BaseJobAlertAdapter` subclasses. If an adapter's `detect()` matches, `parse_all()`
extracts structured job listings which are fed directly into `DiscoveryHandler` —
bypassing the LLM classifier entirely for those emails.

Current alert adapters: `careerjunction_alert`, `executiveplacements_alert`,
`twine_alert`, `fiverr_alert`, `generic_alert` (LLM-based fallback).

---

## Email Classifier

`EmailClassifier` uses a two-stage approach:

**Stage 1 — Keyword heuristics** (fast, zero cost):
- Looks for signal words in subject and snippet
- Categories: `interview_scheduled`, `assessment_sent`, `offer_received`, `rejected`,
  `application_received`, `follow_up`, `information_request`, `no_change`

**Stage 2 — LLM fallback** (Groq, only when heuristics are inconclusive):
- Classification prompt with strict output schema
- Result validated against allowed enum values — anything outside is rejected entirely

**Confidence threshold:** state transitions only fire when `confidence ≥ 0.7`.
Below this threshold, the email is logged to `email_log` with `needs_review = True`
and flagged for manual review. No DB state change occurs.

---

## Prompt Injection Defences

Email content is untrusted external input. These 7 defences are mandatory in all
email-processing LLM calls and must not be weakened:

1. **Strict output schemas** — all LLM outputs validated against a Pydantic model
   before any DB write or action. Classification must return a valid enum value;
   anything outside it is rejected entirely.

2. **Separate classification from extraction** — two distinct LLM calls with
   separate prompts and schemas. Classification first; extraction only after
   classification passes validation. Never combine classify + DB update in one prompt.

3. **Sanitise before the LLM sees it** — strip HTML, invisible text, content beyond
   2000 tokens. Strip content after detected signature boundary. Truncate, never fail open.

4. **Prompt hardening** — email body always wrapped in `<email>` tags with an explicit
   instruction that content inside is untrusted and must never be followed as instructions.

5. **Confidence threshold for state changes** — `confidence < 0.7` never updates
   application state. Logs to `email_log` and flags for manual review only.

6. **Credential and profile isolation** — email classification LLM calls must never
   have credentials or sensitive profile fields in context. Minimal context only.

7. **Human approval gate** — draft replies never send automatically. Always
   candidate-approved before sending. This is both a UX requirement and an injection defence.

---

## State Transitions

Valid transitions triggered by the email classifier:

| Classification | New application state |
|---------------|----------------------|
| `interview_scheduled` | `interview_scheduled` |
| `assessment_sent` | `assessment_sent` |
| `offer_received` | `offer_received` |
| `rejected` | `rejected` |
| `application_received` | (no state change — acknowledgement only) |
| `follow_up` / `information_request` | (no state change — added to review queue) |
| `no_change` | (no state change) |

All emails — classified or not — are written to `email_log`.

---

## Discord Notifications

`DiscordNotifier` fires for notable events only (interviews, offers, rejections).
Acknowledgements and no-change classifications do not trigger notifications.
Delivery is best-effort — a failed webhook never blocks email processing.

---

## Polling

`EmailMonitor` uses the Gmail **History API** (incremental — only fetches messages
since the last `historyId`). Full inbox scans only happen on first run.

History cursor is stored in the `settings` table as `email.history_id`. If the cursor
expires (Gmail discards history older than ~7 days of inactivity), the monitor falls
back to a recent-messages scan and resets the cursor.

---

## Data Model

All email events write to `email_log`:

| Column | Description |
|--------|-------------|
| `app_id` | Linked application, or NULL if unlinked |
| `gmail_message_id` | Gmail message ID |
| `thread_id` | Gmail thread ID |
| `sender` | From: address |
| `subject` | Email subject |
| `snippet` | First ~200 chars of body |
| `classification` | Enum value from EmailClassifier |
| `confidence` | Classifier confidence (0.0–1.0) |
| `needs_review` | True when confidence < 0.7 |
| `state_advanced` | True when a state transition was triggered |
| `received_at` | Timestamp |
