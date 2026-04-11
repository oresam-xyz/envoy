# New Adapter Playbook

Reference guide for adding any new discovery source or ATS adapter to Envoy.
Also see the existing adapters in `envoy/discovery/adapters/` and `envoy/ats/` as concrete examples.

---

## General Playbook — New ATS Adapter from Scratch

Use this playbook for any new job board. It is board-agnostic.

---

### Step 0 — Classify the board before writing any code

Open the board in Chrome DevTools and answer these questions. The answers determine
your entire implementation strategy.

#### 0a. What ATS is underneath?

| Signal | Likely ATS |
|---|---|
| URL contains `greenhouse.io` or `boards.greenhouse.io` | Greenhouse |
| URL contains `lever.co` or `jobs.lever.co` | Lever |
| URL contains `workday.com` | Workday |
| URL contains `smartrecruiters.com` | SmartRecruiters |
| URL contains `icims.com` | iCIMS |
| URL contains `taleo.net` | Taleo |
| Custom job application form embedded via iframe | Proprietary apply flow |
| Custom domain, custom form | Proprietary ATS |

**Why it matters:** if the board is a thin wrapper over Greenhouse or Lever, you
already have an adapter — just add discovery and classifier support. Check
`envoy/ats/greenhouse.py` and `envoy/ats/lever.py` first before building anything.

#### 0b. Rate the bot difficulty (1–4)

| Level | Signals | Strategy |
|---|---|---|
| **1 — Open** | No challenges, standard HTML form, no JS required | Pure `httpx` — no browser needed |
| **2 — CF-lite** | Cloudflare JS challenge, but passes with valid cookies | Playwright + persistent Chrome profile |
| **3 — CF-hard / reCAPTCHA** | Cloudflare Turnstile or reCAPTCHA v2 present | Playwright + 2captcha API or vision model |
| **4 — IP-blocked** | Programmatic navigation returns block page regardless of cookies/stealth | Semi-automated: human navigates, script takes over after |

**Test for level quickly:**
```python
# Check if httpx can fetch the page at all
import httpx
r = httpx.get("https://board.example.com/jobs/123", follow_redirects=True)
print(r.status_code, r.text[:200])
```
- 200 + readable HTML → level 1
- 403, CAPTCHA page, or garbled JS → level 2+
- Immediate "Blocked" with no challenge → level 4

#### 0c. Map the apply flow in DevTools

With Chrome DevTools open (Network tab, Fetch/XHR filter), walk through an
application manually. Document:

1. **Every URL visited** — note which are same-domain vs cross-domain redirects
2. **Form structure at each step** — field names, types, options
3. **Any API calls** — look for `graphql`, `/api/`, `/apply` endpoints with JSON payloads
4. **Auth mechanism** — headers like `Authorization: Bearer`, session cookies, CSRF tokens
5. **Pagination** — is the form a single page, multi-step, or dynamically loaded?
6. **File upload** — how does resume upload work? (multipart form, presigned S3 URL, etc.)
7. **CAPTCHA location** — which step triggers it?
8. **2FA / OTP** — is there an OTP step? Where does the code come from?

Write these down before touching any code.

#### 0d. Verify any API endpoints actually exist before designing around them

Third-party documentation, blog posts, and even official API docs sometimes describe
endpoints that are private, deprecated, or simply wrong. Before designing a discovery
adapter that depends on a specific API endpoint, hit it:

```python
import httpx
r = httpx.get("https://api.example.com/v1/jobs?q=engineer", timeout=10)
print(r.status_code, r.text[:300])
```

**What to check:**
- 200 + expected JSON schema → endpoint exists, design around it
- 404 → endpoint doesn't exist; look for an alternative (per-company API, scrape, RSS)
- 401/403 → endpoint exists but requires auth — find out what kind before committing
- 429 → exists but rate-limited; note limits before deciding on pagination strategy
- 502/503 → exists but unstable; add aggressive retry logic

**SmartRecruiters lesson:** The plan initially assumed `api.smartrecruiters.com/v1/postings?q=`
existed as a public global search endpoint (documented in multiple places online). It 404s.
The only working unauthenticated endpoint is per-company: `/v1/companies/{id}/postings`.
This changed the entire adapter design from primary (global search) to secondary (per-company,
DB-driven). Discovering this after writing code would have meant a complete rewrite.

**Rule:** Always `curl` or `httpx.get()` every API endpoint you plan to use **before** writing
the adapter. One request can save hours of implementation work on a dead end.

---

### Step 1 — Choose your implementation approach

Based on Step 0, pick one of three approaches:

#### Approach A — API-first (level 1 boards)
Use `httpx` + BeautifulSoup/JSON parsing. No browser required.
- Discovery: `httpx.get(rss_or_json_feed)`
- `get_form()`: parse the form HTML or JSON schema with httpx
- `submit()`: `httpx.post()` to the form endpoint

Advantages: fast, no browser dependency, easily parallelisable.
Disadvantage: breaks if the board adds JS-rendering or bot checks.

#### Approach B — Playwright CDP (level 2–3 boards)
Full browser automation against the user's persistent Chrome session.
- Connects via `BrowserManager` (CDP to `localhost:9222`)
- `get_form()` and `submit()` both use `page.goto()` + Playwright interactions
- CAPTCHA handled by `CaptchaSolver` (Turnstile → 2captcha, reCAPTCHA → vision model)

This is the default for most boards. See existing adapters for the full pattern.

#### Approach C — Semi-automated (level 4 boards)
User manually navigates to the job page and clicks Apply. Script detects the
resulting form page and takes over from there.
- Discovery: RSS feed or hardcoded URLs (never navigate search pages via script)
- `get_form()` / `submit()`: poll `context.pages` for the expected URL pattern,
  then proceed with full Playwright automation
- Print a prompt telling the user which URL to open and wait for them to do it

Use this only when programmatic navigation is genuinely blocked.

---

### Step 2 — Research the form fields

For every question the board asks, you need to know:
- The HTML `name` attribute of the input (this is the key for `FilledAnswer`)
- The `type` (text, select, radio, checkbox, textarea, file)
- Whether it is `required`
- The label text (used by `AnswerResolver` for L1 profile mapping)

**How to extract this from the browser:**
```javascript
// Run in DevTools console on the form page
Array.from(document.querySelectorAll('input, select, textarea')).map(el => ({
  name: el.name, type: el.type, required: el.required,
  label: document.querySelector(`label[for="${el.id}"]`)?.innerText?.trim()
}))
```

Compare the extracted labels against `_L1_MAPPINGS` in `envoy/ats/resolver.py`.
If profile fields match cleanly, no resolver changes are needed. Add new L1
mappings for question types that aren't covered (e.g. "notice period", "languages").

---

### Step 3 — Decide on the form interaction strategy

Different boards use different rendering approaches. Identify yours:

| Board type | Detection | Interaction approach |
|---|---|---|
| **Plain HTML form** | `<form action="...">` in source HTML | `page.fill()`, `page.select_option()`, `page.check()` by name/id |
| **React SPA** | URL changes without page reload; `data-reactroot` or `__react` on DOM nodes | Fill by `name` attribute; poll URL for navigation; never use `wait_for_load_state` |
| **Shadow DOM** | Elements invisible to `querySelector`; `#shadow-root` in DevTools | `page.locator("css=... >> shadow=...")`  |
| **iframe-embedded form** | DevTools shows a nested `<iframe>` for the form | `frame = page.frame_locator("iframe[src*='...']")` then interact within frame |

**SPA navigation rule (applies to React, Vue, Angular boards):**
`wait_for_load_state()` resolves immediately on SPA route changes because no real
navigation fires. Always poll the URL instead:
```python
url_before = page.url
await page.click(next_button)
for _ in range(20):
    await asyncio.sleep(0.5)
    if page.url != url_before:
        break
```

**CSS selector rule:**
Never use `#id` selectors on dynamically generated IDs (React often generates IDs
with colons, e.g. `#field-:r0:` which is invalid CSS). Always use `[name="..."]`
or `[data-testid="..."]` instead.

---

### Step 4 — Handle the session

**Approach B (Playwright CDP):**
```bash
# One-time setup: launch Chrome with persistent profile
google-chrome --remote-debugging-port=9222 \
  --user-data-dir=~/.envoy/chrome-profile &

# Log in manually in that Chrome window — once only
# Cookies persist in chrome-profile across restarts
```

The `BrowserManager` reconnects to this Chrome instance on each run. If the
process dies, it relaunches Chrome automatically from the stored profile.

**Session freshness checks to add to your adapter:**
1. After `page.goto()`, check the title for CF challenge indicators:
   `"just a moment"`, `"checking your browser"`, `"attention required"` → wait up to 20s
2. Check the title for board-specific block pages:
   `"blocked"`, `"access denied"`, `"403"` → raise `ATSBlockedError`
3. Check you're on the expected URL before interacting

```python
async def _check_page_ok(self, page, expected_url_fragment: str) -> None:
    title = (await page.title()).lower()
    if "blocked" in title or "access denied" in title:
        raise ATSBlockedError(f"Board blocked this session: {page.url}")
    if expected_url_fragment not in page.url:
        raise ATSBlockedError(f"Expected {expected_url_fragment!r}, got: {page.url}")
```

---

### Step 5 — Handle CAPTCHA

| CAPTCHA type | Detection | Handler |
|---|---|---|
| **Cloudflare Turnstile** | `<div class="cf-turnstile">` or `cf-turnstile-response` input | `CaptchaSolver.solve_cloudflare_turnstile()` — uses 2captcha API |
| **reCAPTCHA v2 (checkbox)** | `<div class="g-recaptcha">` or `iframe[src*="recaptcha"]` | Vision model clicks tiles via Ollama |
| **reCAPTCHA v3** | No visible widget; score-based | Hard to beat — raise `ATSBlockedError` if form rejects |
| **hCaptcha** | `<div class="h-captcha">` | Same approach as reCAPTCHA v2; different tile layout |
| **CF JS challenge (auto)** | Title = "Just a moment..." | Wait up to 20s for auto-resolution — do NOT click anything |

**General CAPTCHA rule:** try the form submit first. Many boards have reCAPTCHA
configured but set to a permissive threshold — the checkbox auto-passes without any
image challenge for most traffic. Only invoke the full solver if the checkbox click
doesn't clear.

---

### Step 6 — Implement in this order

Always build and test in this sequence. Each step is independently testable.

**6a. Discovery adapter** (`envoy/discovery/adapters/<board>.py`)
- Fetch the feed (RSS, JSON API, or scraped HTML)
- Return `list[Job]` — no browser required
- Test: `python -m envoy.discovery.run` and check DB

**6b. ATS classifier** (`envoy/discovery/ats_classifier.py`)
- Add URL pattern → `ats_type` mapping
- One line: `if "board.example.com" in url: return "boardname", None`

**6c. `get_form()` only** — no submission yet
- Navigate to a real job URL
- Scrape the form spec: question labels, names, types
- Print the `FormSpec` — verify fields match expectations
- Test script: `python tools/test_<board>_get_form.py "<job_url>"`

**6d. Resolver mappings**
- For each question in the `FormSpec`, check if `AnswerResolver` resolves it correctly
- Add L1 mappings in `resolver.py` for anything profile-mappable that isn't covered
- Run with dry-run mode and print proposed answers — review for correctness

**6e. `submit()` — dry-run first**
- Patch `_click_submit` to stop at the review page (same pattern as `test_indeed_submit.py`)
- Run against a real job, verify all fields filled correctly on the review page
- Check no unexpected fields are blank

**6f. Real submission — limit 1**
- Remove dry-run patch
- Submit to one job, confirm post-apply page reached
- Verify DB: `state = "submitted"`, `status = "applied"`, `submitted_form_json` populated

---

### Step 7 — Wire into the orchestrator

Once submission is verified:

1. **`config.yaml`** — add `discovery.sources.<board>: false` (disabled by default)
2. **`envoy/config.py`** — add field to `DiscoverySourcesConfig`
3. **`envoy/orchestrator.py`** — instantiate and register the adapter in `self._adapters`
4. **`envoy/discovery/adapters/__init__.py`** — import the new discovery adapter

Enable in config and run one full orchestrator cycle to confirm end-to-end.

---

### Step 8 — Anti-rate-limit hygiene

Add these regardless of whether the board shows rate limit errors during testing.
They will matter at scale.

- **Between jobs:** random delay 30–120s (`_human_delay(30000, 120000)`)
- **Between form steps:** random delay 0.5–2s
- **Never** navigate search/discovery pages from the same Chrome session as apply
- **Max applications per run:** enforce `--limit N` in the CLI entry point
- **Retry budget:** at most 3 retries on transient errors (network timeout, stale element)
  then move on — never loop indefinitely

---

### Step 9 — What to record in the DB

Every adapter must record these on success, using the existing `DatabaseTracker` API:

```python
# Before get_form
app_id = db.create_application(job_id, status="discovered", adapter_used="<board>")

# After get_form succeeds
db.update_application_state(app_id, "form_fetched")

# After resolver runs with no blocked questions
db.update_application_state(app_id, "ready_to_submit")

# After submit succeeds
db.update_application_state(app_id, "submitted")
db.update_application_status(app_id, "applied", notes=result.notes)
db.save_application_audit(
    app_id,
    submitted_form_json=json.dumps([a.__dict__ for a in filled.answers]),
    tailored_cv_json=None,
)

# On any hard failure
db.update_application_status(app_id, "rejected", notes=str(error)[:500])
```

For bot-block failures specifically, raise `ATSBlockedError` from `envoy/ats/base.py`
and let `ApplicationRunner` handle the state transition to `ats_blocked`.

**If this adapter adds a new DB table** — register it in the **Data Controls Registry**
before marking the feature complete (see that section above). Pick a category, note FK
dependencies, and update the matching `_delete_*` helper in
`dashboard/api/routes/settings.py`.

---

### Common failure modes and fixes

| Symptom | Likely cause | Fix |
|---|---|---|
| `page.title() == "Blocked - <Board>"` immediately on goto | IP-level block | Change IP; wait; use semi-auto flow |
| `page.title() == "Just a moment..."` persists >20s | CF clearance expired or wrong IP | User must navigate to board in Chrome to refresh CF |
| `wait_for_selector` timeout on form inputs | React not rendered yet | Add `wait_for_selector('input[name^="q_"]', timeout=8000)` before scraping |
| Button click does nothing | SPA click not triggering React handler | Use JS click: `await btn.evaluate("b => b.click()")` |
| Next button advances but URL unchanged | SPA route change without URL change | Check DOM changes instead of URL; look for `aria-current="step"` progression |
| `FOREIGN KEY constraint failed` on `create_application` | `upsert_job` returned stale lastrowid | Always SELECT after upsert — never trust `cursor.lastrowid` for upserts |
| OTP filled into wrong field | `name*="code"` selector too broad | Use exact `name=` matches only |
| Answers show as blank on review page | React synthetic event not fired | Use `page.fill()` + `page.dispatch_event("input")` + `page.dispatch_event("change")` |
| Pop-up tab not captured by `expect_page` | Popup opened before listener registered | Fall back to polling `context.pages` |

---

---

## Adding a New Job Board Adapter

Follow this sequence for every new board.

### Phase 1 — Research (browser automation)

Before writing any code, explore the board's apply flow live using Claude's
browser tools (MCP chrome extension). The goal is to map every URL, DOM pattern,
and API call before designing anything.

**What to document during exploration:**
- Apply URL structure (direct link vs. redirect to a hosted ATS)
- Does it use an embedded iframe ATS?
- Step-by-step URL path for each form screen
- DOM structure of question pages (label selectors, input types, name attributes)
- Any CAPTCHA, 2FA, or bot-detection present
- Any GraphQL/REST API calls visible in DevTools Network tab
- Session/auth mechanism (cookie-based? OAuth? persistent?)
- Whether sessions survive Chrome restart (persistent user-data-dir)

**Output:** A written summary of every step, URL, and selector — saved in this
CLAUDE.md section as notes before any code is written.

### Phase 2 — Architecture decisions

For each board, answer:

| Question | Your board |
|---|---|
| Auth mechanism | |
| Apply approach (httpx / Playwright / hybrid) | |
| CAPTCHA type (if any) | |
| 2FA / OTP (if any) | |
| Discovery method (API / scrape / RSS) | |
| Session sharing needed? | |

### Phase 3 — Files to create/modify

**New files (minimal set for any board):**
```
envoy/ats/<board>.py                        ← ATSAdapter subclass
envoy/discovery/adapters/<board>.py         ← BaseDiscoveryAdapter subclass (if has feed)
```

**Files always modified:**
```
envoy/discovery/ats_classifier.py           ← add URL → ats_type detection
envoy/discovery/adapters/__init__.py        ← register new discovery adapter
envoy/orchestrator.py                       ← wire ATS adapter into self._adapters
config.yaml                                 ← add discovery.sources.<board>: false
envoy/config.py                             ← add DiscoverySourcesConfig field
```

**Files modified if new infrastructure needed:**
```
envoy/browser/manager.py                    ← already exists (shared)
envoy/captcha/solver.py                     ← already exists (shared)
envoy/candidate/profile.py                  ← add profile fields if new question types
envoy/ats/resolver.py                       ← add L1 mappings for new question patterns
```

### Phase 4 — CAPTCHA + session testing

Before wiring up the full adapter, test the CAPTCHA solver and session persistence
in isolation using the manual test script:

```bash
# 1. Start Chrome with persistent profile
google-chrome --remote-debugging-port=9222 \
  --user-data-dir=~/.envoy/chrome-profile &

# 2. Log into the board manually in that Chrome window

# 3. Run the e2e test script against a real job URL
python3 tools/test_<board>_e2e.py "<job_url>"
```

The test script should cover:
- CDP connection via `BrowserManager`
- CAPTCHA detection and solving via `CaptchaSolver` (if applicable)
- `get_form()` — scraping all question pages and printing the `FormSpec`

**Verify before shipping:**
- [ ] Chrome reconnects after restart without re-login
- [ ] CAPTCHA auto-passes on first checkbox click (most traffic)
- [ ] CAPTCHA image challenge solved correctly by gemma3:4b
- [ ] `get_form()` returns all screening questions with correct `field_type`
- [ ] OTP interception triggers and resolves within 60s (if 2FA present)

### Phase 5 — Full integration test

Once the adapter is implemented:
```bash
# Enable the board in config
# discovery.sources.<board>: true

# Run one discovery cycle and check jobs are stored
python3 -m envoy.discovery.run

# Run the orchestrator for one cycle (applies to top-scoring job)
python3 -m envoy.orchestrator
```

Check the dashboard Applications view to confirm the application was submitted
and `submitted_form_json` is populated.

---


---

### playwright-stealth

Installed (`pip install playwright-stealth`) and wired into `BrowserManager.get_page()`
via `_apply_stealth()`. Patches `navigator.webdriver`, timing APIs, and other JS
fingerprint signals. Apply it to every page, not just new ones:

```python
from playwright_stealth import stealth_async
await stealth_async(page)
```

**Limitation:** stealth only fixes JavaScript-level detection. It does NOT fix
HTTP-level blocks. If the IP or session is hard-blocked, stealth is irrelevant.

