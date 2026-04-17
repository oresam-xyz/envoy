"""
SmartRecruiters ATS adapter.

Uses Playwright (via BrowserManager) to navigate the oneclick-ui apply flow,
extract the server-injected form configuration, and fill + submit applications.

Architecture notes
------------------
The SmartRecruiters apply flow uses an Angular SPA hosted at
jobs.smartrecruiters.com/oneclick-ui/.  The page is protected by DataDome
(both the HTML and the backend API), so pure httpx cannot be used.

The server injects a ``window.__OC_CONTEXT__`` object into the page HTML that
contains everything needed to drive the application:
  - ``screeningConfiguration.questions`` — screening question definitions
  - ``company.*`` — company identifiers
  - ``job.*`` — job metadata
  - ``publicationUuid`` — used in the submission API URL

Form steps
----------
1. Personal info page  (standard fields: firstName, lastName, email, phone …)
2. Screening page  (``/screening`` route — custom questions from
   ``screeningConfiguration.questions``)

Submission
----------
``POST jobs.smartrecruiters.com/oneclick-ui/api/company/{companyId}/publication/{pubUuid}/application``

The payload is a JSON body built by the Angular app; it includes a Seon fraud-
detection session token generated at runtime.  Because of this, submission
must also be done via Playwright (fill-and-click) rather than a direct API call.

Question type mapping (from __OC_CONTEXT__):
  radio       → multi_value_single_select  (Yes/No implicit, or explicit options)
  text        → input_text
  textarea    → textarea
  currency    → input_text
  select      → multi_value_single_select
  multiselect → multi_value_multi_select
  date        → input_text
  number      → input_text

Bot detection: DataDome (Level 2 — passes with persistent Chrome session cookies)
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from envoy.ats.base import ATSAdapter, ATSBlockedError, ATSSessionExpiredError
from envoy.ats.schemas import (
    FormQuestion,
    FormSpec,
    QuestionOption,
)

if TYPE_CHECKING:
    from envoy.browser.manager import BrowserManager
    from envoy.ats.schemas import ApplicationResult, FilledForm

logger = logging.getLogger("envoy.ats.smartrecruiters")

_ONECLICK_HOST = "jobs.smartrecruiters.com"
_CONTEXT_READY_TIMEOUT = 30_000  # ms to wait for __OC_CONTEXT__ to appear

# oneclick-ui question types → FormQuestion.field_type
_SR_TYPE_MAP: dict[str, str] = {
    "radio":       "multi_value_single_select",
    "text":        "input_text",
    "textarea":    "textarea",
    "currency":    "input_text",
    "select":      "multi_value_single_select",
    "multiselect": "multi_value_multi_select",
    "date":        "input_text",
    "number":      "input_text",
}

# Standard personal-info questions present on every SR application.
_STANDARD_QUESTIONS: list[FormQuestion] = [
    FormQuestion(name="firstName",    label="First Name",  field_type="input_text", required=True),
    FormQuestion(name="lastName",     label="Last Name",   field_type="input_text", required=True),
    FormQuestion(name="email",        label="Email",       field_type="input_text", required=True),
    FormQuestion(name="phoneNumber",  label="Phone",       field_type="input_text", required=False),
    FormQuestion(name="web.linkedIn", label="LinkedIn",    field_type="input_text", required=False),
    FormQuestion(name="web.portfolio",label="Portfolio",   field_type="input_text", required=False),
    FormQuestion(name="resume",       label="Resume",      field_type="input_file", required=True),
]

_LOGIN_URL_SIGNALS = ("/login", "/sign-in", "/signin", "/auth/", "/session/expired")
_LOGIN_TITLE_SIGNALS = ("log in", "sign in", "login")

_SUBMIT_NAV_TIMEOUT  = 30_000
_SPA_HYDRATE_TIMEOUT = 15_000
_CONFIRM_TIMEOUT     = 20_000

_SUCCESS_URL_SIGNALS  = ("/confirmation", "/success", "/thank", "/submitted")
_SCREENING_URL_SIGNAL = "/screening"

# Personal info DOM IDs — SR oneclick-ui uses spl-input#{id} elements, not [name=...].
# Confirmed via live DOM inspection of jobs.smartrecruiters.com oneclick-ui.
# Confirm-email IDs tried in order (first match wins).
_PERSONAL_INFO_ID_MAP: dict[str, str] = {
    "firstName":     "first-name-input",
    "lastName":      "last-name-input",
    "email":         "email-input",
    "phoneNumber":   "phone-number-input",
    "web.linkedIn":  "linkedin-input",    # actual DOM id (not "web-linkedin-input")
    "web.portfolio": "website-input",     # actual DOM id (not "web-portfolio-input")
}
_EMAIL_CONFIRM_IDS = ("confirm-email-input", "email-confirmation-input", "emailConfirmation-input")

# ── JS shadow-DOM helpers (shared traversal functions inlined per template) ───
# All use var/function syntax — arrow functions lack `arguments` in some engines.

_FILL_BY_ID_JS = """(args) => {
    var el_id = args[0], value = args[1];
    function fi(root, d) {
        if (!root || d > 12) return null;
        if (root.tagName === 'INPUT') return root;
        // Check this element's own shadow root (web component hosts like spl-input)
        if (root.shadowRoot) { var sf = fi(root.shadowRoot, d+1); if (sf) return sf; }
        for (var i = 0; i < (root.children||[]).length; i++) {
            var f = fi(root.children[i], d+1); if (f) return f;
            if (root.children[i].shadowRoot) { f = fi(root.children[i].shadowRoot, d+1); if (f) return f; }
        }
        return null;
    }
    // getElementById bypasses depth limits — works for personal info IDs.
    // Screening question IDs (question_{uuid}) live inside sr-screening-questions-form.shadowRoot
    // and are invisible to document.getElementById(); fall back to querying the shadow root.
    var host = document.getElementById(el_id);
    if (!host) {
        var srForm = document.querySelector('sr-screening-questions-form');
        if (srForm && srForm.shadowRoot) {
            host = srForm.shadowRoot.getElementById
                ? srForm.shadowRoot.getElementById(el_id)
                : srForm.shadowRoot.querySelector('#' + el_id);
        }
    }
    if (!host) return 'not_found:' + el_id;
    var input = fi(host);
    if (!input) return 'no_input:' + host.tagName + '#' + host.id;
    // Scroll into view — inputs above the viewport may not receive Angular change events.
    host.scrollIntoView({behavior: 'instant', block: 'nearest'});
    var pd = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value');
    if (pd && pd.set) pd.set.call(input, value);
    input.dispatchEvent(new Event('input',  {bubbles:true}));
    input.dispatchEvent(new Event('change', {bubbles:true}));
    input.dispatchEvent(new Event('blur',   {bubbles:true}));
    return 'ok:' + String(input.value).substring(0, 40);
}"""

_CLICK_NEXT_BTN_JS = """() => {
    // SR uses spl-button web components. The text "Next" lives in the spl-button's
    // light DOM (slot), NOT in the shadow's inner <button> (which is empty).
    // Strategy: match on spl-button outerText, then click the shadow's <button>.
    var texts = ['next', 'continue'];
    var splBtns = document.querySelectorAll('spl-button');
    for (var i = 0; i < splBtns.length; i++) {
        var t = (splBtns[i].textContent||'').trim().toLowerCase();
        for (var j = 0; j < texts.length; j++) {
            if (t.indexOf(texts[j]) >= 0) {
                var shadow = splBtns[i].shadowRoot;
                if (shadow) {
                    var inner = shadow.querySelector('button');
                    if (inner) { inner.click(); return 'clicked:' + splBtns[i].textContent.trim(); }
                }
                splBtns[i].click(); return 'clicked_outer:' + splBtns[i].textContent.trim();
            }
        }
    }
    // Fallback: deep search for regular <button> with matching text
    function findBtn(root, d) {
        if (!root || d > 15) return null;
        if (root.tagName === 'BUTTON' && !root.disabled) {
            var t = (root.textContent||'').trim().toLowerCase();
            for (var i = 0; i < texts.length; i++) { if (t.indexOf(texts[i]) >= 0) return root; }
        }
        for (var i = 0; i < (root.children||[]).length; i++) {
            var f = findBtn(root.children[i], d+1); if (f) return f;
            if (root.children[i].shadowRoot) { f = findBtn(root.children[i].shadowRoot, d+1); if (f) return f; }
        }
        return null;
    }
    var btn = findBtn(document, 0);
    if (btn) { btn.click(); return 'clicked_fallback:' + btn.textContent.trim(); }
    return 'not_found';
}"""

_CLICK_DIALOG_YES_JS = """() => {
    // Confirm delete dialog — find the Yes/Delete/Confirm button.
    // Use querySelectorAll to avoid depth limit on Angular component trees.
    var found = null;
    var targets = ['yes', 'delete', 'confirm', 'remove'];
    document.querySelectorAll('spl-button, button').forEach(function(el) {
        if (found) return;
        var t = (el.textContent||'').trim().toLowerCase();
        for (var i = 0; i < targets.length; i++) {
            if (t === targets[i]) { found = el; return; }
        }
    });
    if (!found) return 'no_dialog';
    var shadow = found.shadowRoot;
    var inner = shadow && shadow.querySelector('button');
    if (inner) { inner.click(); } else { found.click(); }
    return 'clicked:' + (found.textContent||'').trim();
}"""

_FIND_AND_CLICK_DELETE_JS = """() => {
    // Find and click ONE delete button (education or experience entry).
    // data-test='education-entry-delete' / 'experience-entry-delete' confirmed via live DOM inspection.
    // Clicks only the first match so each deletion can be confirmed before the next.
    var found = null;
    document.querySelectorAll('spl-button').forEach(function(el) {
        if (found) return;
        var dt   = (el.getAttribute('data-test')||'').toLowerCase();
        var aria = (el.getAttribute('aria-label')||'').toLowerCase();
        var text = (el.textContent||'').trim().toLowerCase();
        if (dt.indexOf('delete') >= 0 || dt.indexOf('remove') >= 0 ||
            aria.indexOf('delete') >= 0 || text === 'delete' || text === 'remove') {
            found = el;
        }
    });
    if (!found) return 0;
    var shadow = found.shadowRoot;
    var inner = shadow && shadow.querySelector('button');
    if (inner) { inner.click(); } else { found.click(); }
    return 1;
}"""

_CLICK_RADIO_JS = """(args) => {
    var q_id = args[0], label_text = args[1];
    // SR radio questions: spl-radio elements are light-DOM children of spl-radio-group, which lives
    // inside sr-question-field-radio (in sr-screening-questions-form.shadowRoot).
    // Radio questions do NOT get id="question_{uuid}" on their container — only autocomplete/input
    // questions do. Fallback: find the first sr-question-field-radio whose spl-radio-group is
    // still unfilled (value='') and that contains a radio matching our target label.
    var srForm = document.querySelector('sr-screening-questions-form');
    var srRoot = srForm && srForm.shadowRoot;

    // Step 1: try UUID-based lookup (works for autocomplete-rendered selects that have an ID)
    var host = null;
    if (srRoot) {
        host = srRoot.getElementById
            ? srRoot.getElementById('question_' + q_id)
            : srRoot.querySelector('#question_' + q_id);
    }
    if (!host) host = document.getElementById('question_' + q_id);

    var label_lower = label_text.toLowerCase();

    // Step 2: if no UUID match, scan all sr-question-field-radio elements and find the one
    // that (a) contains our target label AND (b) whose radio group isn't already filled.
    // This avoids needing an external counter — each fill operation marks that group as done.
    if (!host && srRoot) {
        var containers = srRoot.querySelectorAll('sr-question-field-radio');
        var foundUnfilled = false;
        for (var ci = 0; ci < containers.length; ci++) {
            var c = containers[ci];
            // Check if this container has a radio option matching our label
            var radioEls = c.querySelectorAll('spl-radio, spl-radio-button');
            for (var ri = 0; ri < radioEls.length; ri++) {
                var lbl = (radioEls[ri].getAttribute('label') || radioEls[ri].getAttribute('value') || '').trim().toLowerCase();
                if (lbl === label_lower || lbl.indexOf(label_lower) === 0) {
                    // Prefer unfilled groups (value='') over already-filled ones.
                    var group = c.querySelector('spl-radio-group');
                    var groupVal = group && group.getAttribute('value');
                    if (!groupVal || groupVal === '') {
                        host = c;
                        foundUnfilled = true;
                        break;  // stop searching in this container
                    }
                    // Group already has a value — keep as fallback but continue searching
                    if (!host) host = c;
                }
            }
            if (foundUnfilled) break;  // only exit outer loop when we found an unfilled group
        }
    }
    if (!host) return 'not_found:' + q_id;

    // Step 3: find and click the spl-radio matching label_text
    var radioEls = host.querySelectorAll('spl-radio, spl-radio-button');
    var radio = null;
    for (var i = 0; i < radioEls.length; i++) {
        var el = radioEls[i];
        var lbl = (el.getAttribute('label') || el.getAttribute('value') || el.textContent||'').trim().toLowerCase();
        if (lbl === label_lower || lbl.indexOf(label_lower) === 0) { radio = el; break; }
    }
    if (!radio) return 'no_radio:' + label_text;
    // Scroll into view — elements above the viewport ignore JS clicks (Angular event binding
    // only fires when the element is in the composed document, which requires visibility).
    radio.scrollIntoView({behavior: 'instant', block: 'center'});
    radio.click();
    // Also dispatch change on the parent spl-radio-group to ensure Angular picks it up
    var group = radio.closest('spl-radio-group');
    if (group) group.dispatchEvent(new Event('change', {bubbles:true}));
    return 'clicked:' + (radio.getAttribute('label') || radio.getAttribute('value') || '?');
}"""

_FILL_AUTOCOMPLETE_JS = """(args) => {
    var q_id = args[0], label_text = args[1];
    function fi(root, d) {
        if (!root || d > 12) return null;
        if (root.tagName === 'INPUT') return root;
        if (root.shadowRoot) { var sf = fi(root.shadowRoot, d+1); if (sf) return sf; }
        for (var i = 0; i < (root.children||[]).length; i++) {
            var f = fi(root.children[i], d+1); if (f) return f;
            if (root.children[i].shadowRoot) { f = fi(root.children[i].shadowRoot, d+1); if (f) return f; }
        }
        return null;
    }
    // Screening question elements live inside sr-screening-questions-form.shadowRoot;
    // document.getElementById() cannot pierce shadow roots — fall back to shadow root query.
    var host = document.getElementById('question_' + q_id);
    if (!host) {
        var srForm = document.querySelector('sr-screening-questions-form');
        if (srForm && srForm.shadowRoot) {
            host = srForm.shadowRoot.getElementById
                ? srForm.shadowRoot.getElementById('question_' + q_id)
                : srForm.shadowRoot.querySelector('#question_' + q_id);
        }
    }
    if (!host) return 'not_found:' + q_id;
    var input = fi(host);
    if (!input) return 'no_input';
    // Scroll into view — autocomplete inputs above viewport don't open their dropdowns properly.
    host.scrollIntoView({behavior: 'instant', block: 'nearest'});
    input.focus();
    var pd = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value');
    if (pd && pd.set) pd.set.call(input, label_text);
    input.dispatchEvent(new Event('input', {bubbles:true}));
    input.dispatchEvent(new Event('keyup', {bubbles:true}));
    return 'typed:' + label_text;
}"""

_CLICK_DROPDOWN_OPTION_JS = """(args) => {
    var label_text = (args[0]||'').toLowerCase();
    var q_id      = args[1] || null;  // optional: UUID of the question whose dropdown is open

    function textMatches(el, lbl) {
        var t = (el.textContent||el.getAttribute('label')||el.getAttribute('value')||'').trim().toLowerCase();
        return t.indexOf(lbl) >= 0 || lbl.indexOf(t) >= 0 && t.length > 5;
    }
    function findOption(root, d) {
        if (!root || d > 8) return null;
        var tag = (root.tagName||'').toLowerCase();
        // spl-select-option: SR's primary option element (inside spl-autocomplete dropdown)
        // spl-dropdown-option, li[role=option]: other SR variants
        if ((tag === 'spl-select-option' || tag === 'spl-dropdown-option' || tag === 'li') && textMatches(root, label_text)) return root;
        for (var i = 0; i < (root.children||[]).length; i++) {
            var f = findOption(root.children[i], d+1); if (f) return f;
            if (root.children[i].shadowRoot) { f = findOption(root.children[i].shadowRoot, d+1); if (f) return f; }
        }
        return null;
    }
    function findFirstOption(root, d) {
        // Fallback: return the first spl-select-option or spl-dropdown-option regardless of text
        if (!root || d > 8) return null;
        var tag = (root.tagName||'').toLowerCase();
        if (tag === 'spl-select-option' || tag === 'spl-dropdown-option') return root;
        for (var i = 0; i < (root.children||[]).length; i++) {
            var f = findFirstOption(root.children[i], d+1); if (f) return f;
            if (root.children[i].shadowRoot) { f = findFirstOption(root.children[i].shadowRoot, d+1); if (f) return f; }
        }
        return null;
    }

    // Strategy 1: document light DOM (portals rendered to document.body)
    var opt = findOption(document.body, 0);
    if (opt) { opt.scrollIntoView({behavior:'instant',block:'nearest'}); opt.click(); return 'clicked_portal:' + opt.textContent.trim().substring(0,60); }

    // Strategy 2: search inside the specific spl-autocomplete shadow root (q_id-based)
    var targetShadow = null;
    if (q_id) {
        var srForm = document.querySelector('sr-screening-questions-form');
        var srRoot = srForm && srForm.shadowRoot;
        var host = srRoot && srRoot.querySelector('#question_' + q_id);
        if (host && host.shadowRoot) targetShadow = host.shadowRoot;
    }
    if (targetShadow) {
        var opt2 = findOption(targetShadow, 0) || findFirstOption(targetShadow, 0);
        if (opt2) { opt2.scrollIntoView({behavior:'instant',block:'nearest'}); opt2.click(); return 'clicked_shadow:' + opt2.textContent.trim().substring(0,60); }
    }

    // Strategy 3: scan all open autocomplete shadows in the screening form
    var srForm3 = document.querySelector('sr-screening-questions-form');
    var srRoot3 = srForm3 && srForm3.shadowRoot;
    if (srRoot3) {
        var candidates = srRoot3.querySelectorAll('spl-autocomplete, spl-multiselect-autocomplete');
        for (var i = 0; i < candidates.length; i++) {
            if (candidates[i].shadowRoot) {
                var opt3 = findOption(candidates[i].shadowRoot, 0) || findFirstOption(candidates[i].shadowRoot, 0);
                if (opt3) { opt3.scrollIntoView({behavior:'instant',block:'nearest'}); opt3.click(); return 'clicked_scan:' + opt3.textContent.trim().substring(0,60); }
            }
        }
    }
    return 'not_found:' + label_text;
}"""

_CLICK_SUBMIT_BTN_JS = """() => {
    var texts = ['submit application', 'submit', 'apply'];
    var splBtns = document.querySelectorAll('spl-button');
    for (var i = 0; i < splBtns.length; i++) {
        var t = (splBtns[i].textContent||'').trim().toLowerCase();
        for (var j = 0; j < texts.length; j++) {
            if (t === texts[j] || t.indexOf(texts[j]) === 0) {
                var shadow = splBtns[i].shadowRoot;
                if (shadow) {
                    var inner = shadow.querySelector('button');
                    if (inner) { inner.click(); return 'clicked:' + splBtns[i].textContent.trim(); }
                }
                splBtns[i].click(); return 'clicked_outer:' + splBtns[i].textContent.trim();
            }
        }
    }
    function findBtn(root, d) {
        if (!root || d > 15) return null;
        if (root.tagName === 'BUTTON' && !root.disabled) {
            var t = (root.textContent||'').trim().toLowerCase();
            for (var i = 0; i < texts.length; i++) { if (t === texts[i] || t.indexOf(texts[i]) === 0) return root; }
        }
        for (var i = 0; i < (root.children||[]).length; i++) {
            var f = findBtn(root.children[i], d+1); if (f) return f;
            if (root.children[i].shadowRoot) { f = findBtn(root.children[i].shadowRoot, d+1); if (f) return f; }
        }
        return null;
    }
    var btn = findBtn(document, 0);
    if (btn) { btn.click(); return 'clicked_fallback:' + btn.textContent.trim(); }
    return 'not_found';
}"""


_IS_PRIVACY_CHECKED_JS = """() => {
    var el = document.querySelector('spl-checkbox');
    if (!el) return null;
    var shadow = el.shadowRoot;
    var inp = shadow && shadow.querySelector('input[type=checkbox]');
    return inp ? inp.checked : null;
}"""


async def _check_sr_page_ok(page: object) -> None:
    """Raise ATSSessionExpiredError if the page is a login redirect."""
    current = getattr(page, "url", "").lower()
    if any(s in current for s in _LOGIN_URL_SIGNALS):
        raise ATSSessionExpiredError(
            "smartrecruiters", f"SmartRecruiters: redirected to login page — {page.url}"  # type: ignore[attr-defined]
        )
    title = (await page.title()).lower()  # type: ignore[attr-defined]
    if any(t in title for t in _LOGIN_TITLE_SIGNALS):
        raise ATSSessionExpiredError(
            "smartrecruiters", f"SmartRecruiters: login page detected — title={title!r}"
        )


def _option_label(question: "FormQuestion", value: str) -> str:
    """Return the display label for an option value.

    The resolver may store either the value UUID or the label text, so both are
    tried.  Falls back to value-as-is so we can still attempt a fill.
    """
    if not question.options:
        return value
    for opt in question.options:
        if opt.value == value:
            return opt.label
    for opt in question.options:
        if opt.label == value:
            return opt.label
    return value


_READ_BY_ID_JS = """(el_id) => {
    function fi(root, d) {
        if (!root || d > 12) return null;
        if (root.tagName === 'INPUT') return root;
        if (root.shadowRoot) { var sf = fi(root.shadowRoot, d+1); if (sf) return sf; }
        for (var i = 0; i < (root.children||[]).length; i++) {
            var f = fi(root.children[i], d+1); if (f) return f;
            if (root.children[i].shadowRoot) { f = fi(root.children[i].shadowRoot, d+1); if (f) return f; }
        }
        return null;
    }
    var host = document.getElementById(el_id);
    if (!host) return null;
    var input = fi(host);
    return input ? input.value : null;
}"""


async def _fill_personal_info_async(page: object, answers: dict) -> None:
    """Fill the SR personal info page using JS shadow-DOM traversal.

    SR renders each field as ``spl-input#{dom-id}`` wrapping a native ``<input>``.
    Playwright's ``locator.fill()`` writes the DOM value but bypasses Angular's
    reactive form change detection — the framework never sees the change and the
    field stays logically empty.  Using ``_FILL_BY_ID_JS`` (native property-
    descriptor setter + bubbling events) is the only reliable approach.

    The email field is filled twice and verified: SmartRecruiters re-hydrates the
    form from any active account session after resume upload, which can silently
    overwrite the tagged alias with the bare account email.  A read-back check
    detects this and re-fills so that employer replies arrive at the tagged address
    and can be linked back to the application by the email monitor.
    """
    for name, dom_id in _PERSONAL_INFO_ID_MAP.items():
        val = str(answers.get(name, "") or "")
        if not val:
            continue
        result = await page.evaluate(_FILL_BY_ID_JS, [dom_id, val])  # type: ignore[attr-defined]
        logger.debug("SmartRecruiters: fill %r (%s) → %s", name, dom_id, result)

    # Verify the email field still holds the tagged value — SmartRecruiters can
    # re-hydrate it from an active account session after resume upload, silently
    # replacing the alias with the bare account email.
    email_val = str(answers.get("email", "") or "")
    if email_val:
        await page.wait_for_timeout(400)  # type: ignore[attr-defined]
        current = await page.evaluate(_READ_BY_ID_JS, "email-input")  # type: ignore[attr-defined]
        if current is not None and current != email_val:
            logger.warning(
                "SmartRecruiters: email field overwritten by SR session (%r → %r) — re-filling",
                current,
                email_val,
                extra={"phase": "ats", "action": "email_refill"},
            )
            await page.evaluate(_FILL_BY_ID_JS, ["email-input", email_val])  # type: ignore[attr-defined]
            await page.wait_for_timeout(200)  # type: ignore[attr-defined]

    # Confirm-email field (try candidate IDs in order, first match wins)
    if email_val:
        for confirm_id in _EMAIL_CONFIRM_IDS:
            result = await page.evaluate(_FILL_BY_ID_JS, [confirm_id, email_val])  # type: ignore[attr-defined]
            if not result.startswith("not_found"):
                logger.debug("SmartRecruiters: fill confirm-email (%s) → %s", confirm_id, result)
                break


async def _upload_resume(page: object, resume_path: str, filename: str | None) -> None:
    """Set the hidden file input for the resume upload."""
    import pathlib
    import shutil
    import tempfile

    src = pathlib.Path(resume_path)
    if not src.exists():
        logger.warning("SmartRecruiters: resume not found at %s", resume_path)
        return
    if filename and src.name != filename:
        tmp = pathlib.Path(tempfile.mkdtemp()) / filename
        shutil.copy2(src, tmp)
        upload_path = tmp
    else:
        upload_path = src
    file_input = page.locator("input[type='file']").first  # type: ignore[attr-defined]
    if await file_input.count():
        await file_input.set_input_files(str(upload_path))
        await page.wait_for_timeout(2_000)  # type: ignore[attr-defined]


_CANCEL_OPEN_FORMS_JS = """() => {
    // Cancel any open education/experience edit forms (they block Angular validation).
    // Use querySelectorAll — recursive traversal misses elements deep in Angular trees.
    var count = 0;
    document.querySelectorAll('spl-button').forEach(function(el) {
        var text = (el.textContent||'').trim().toLowerCase();
        var aria = (el.getAttribute('aria-label')||'').toLowerCase();
        if (text === 'cancel' || aria.indexOf('cancel') >= 0) {
            var shadow = el.shadowRoot;
            var inner = shadow && shadow.querySelector('button');
            if (inner) { inner.click(); count++; }
            else { el.click(); count++; }
        }
    });
    return count;
}"""


async def _cleanup_education_async(page: object) -> None:
    """Delete all auto-filled education entries that block the Next button.

    When a resume is uploaded, SR auto-populates education entries.  Some entries
    have an open edit form or invalid required fields that prevent Next from advancing.

    Steps:
      1. Cancel any open edit forms (they cause a form-level validation error that
         blocks Next even when personal info is complete).
      2. Delete all remaining education entries (each triggers a confirmation dialog).
    """
    # Step 1: cancel any open education edit forms
    cancelled = await page.evaluate(_CANCEL_OPEN_FORMS_JS)  # type: ignore[attr-defined]
    if cancelled:
        await page.wait_for_timeout(600)
        logger.debug("SmartRecruiters: cancelled %d open education edit form(s)", cancelled)

    # Step 2: delete all entries
    for _ in range(10):  # safety limit
        count = await page.evaluate(_FIND_AND_CLICK_DELETE_JS)  # type: ignore[attr-defined]
        if not count:
            break
        await page.wait_for_timeout(600)  # wait for dialog to appear
        result = await page.evaluate(_CLICK_DIALOG_YES_JS)  # type: ignore[attr-defined]
        await page.wait_for_timeout(600)  # wait for animation
        logger.debug("SmartRecruiters: deleted education entry, dialog=%s", result)


async def _click_next_async(page: object) -> str:
    """Click the Next button using JS shadow-DOM traversal.

    Playwright locator clicks sometimes miss because the button is outside the
    viewport or partially obscured.  Direct JS click bypasses that limitation.
    """
    result = await page.evaluate(_CLICK_NEXT_BTN_JS)  # type: ignore[attr-defined]
    logger.debug("SmartRecruiters: click Next → %s", result)
    await page.wait_for_timeout(2_000)  # Angular route settle
    return result  # type: ignore[return-value]


async def _fill_screening_question(page: object, question: "FormQuestion", value: object) -> None:
    """Fill a single screening question using JS shadow-DOM helpers.

    SR renders screening as nested web components:
    - TEXT:   SR-QUESTION-FIELD-TEXT  → SPL-INPUT#question_{uuid}
    - SELECT: SR-QUESTION-FIELD-SELECT → SPL-AUTOCOMPLETE#question_{uuid}
    - RADIO:  SR-QUESTION-FIELD-RADIO  → spl-radio-group → spl-radio[label]

    The question ``name`` attribute is the bare UUID from __OC_CONTEXT__; the
    DOM element ID is ``question_{uuid}`` (absent for radio questions, which use
    auto-generated ``spl-form-element_NNN`` IDs instead).
    """
    q_id = question.name
    ft   = question.field_type

    if ft in ("input_text", "textarea"):
        result = await page.evaluate(_FILL_BY_ID_JS, [f"question_{q_id}", str(value)])  # type: ignore[attr-defined]
        logger.debug("SmartRecruiters: fill text %r → %s", q_id, result)
        if result.startswith("not_found"):
            # Plain textarea fallback
            ta = page.locator(f"textarea[name='{q_id}']")  # type: ignore[attr-defined]
            if await ta.count():
                await ta.fill(str(value))

    elif ft == "multi_value_single_select":
        label = _option_label(question, str(value))
        # Try radio first (Yes/No radio groups and any other radio-rendered selects).
        # _CLICK_RADIO_JS falls back to scanning sr-question-field-radio elements by
        # matching label text when no question_{uuid} ID exists in the DOM.
        result = await page.evaluate(_CLICK_RADIO_JS, [q_id, label])  # type: ignore[attr-defined]
        logger.debug("SmartRecruiters: radio %r label=%r → %s", q_id, label, result)
        if result.startswith("not_found") or result.startswith("no_radio"):
            # Autocomplete/select dropdown — pass q_id so the click searches the right shadow
            r2 = await page.evaluate(_FILL_AUTOCOMPLETE_JS, [q_id, label])  # type: ignore[attr-defined]
            await page.wait_for_timeout(900)
            r3 = await page.evaluate(_CLICK_DROPDOWN_OPTION_JS, [label, q_id])  # type: ignore[attr-defined]
            logger.debug("SmartRecruiters: autocomplete %r → fill=%s click=%s", q_id, r2, r3)

    elif ft == "multi_value_multi_select":
        vals = value if isinstance(value, list) else [value]
        for v in vals:
            label = _option_label(question, str(v))
            result = await page.evaluate(_CLICK_RADIO_JS, [q_id, label])  # type: ignore[attr-defined]
            if result.startswith("not_found") or result.startswith("no_radio"):
                r2 = await page.evaluate(_FILL_AUTOCOMPLETE_JS, [q_id, label])  # type: ignore[attr-defined]
                await page.wait_for_timeout(900)
                await page.evaluate(_CLICK_DROPDOWN_OPTION_JS, [label, q_id])  # type: ignore[attr-defined]


class SmartRecruitersATSAdapter(ATSAdapter):
    """Playwright-driven ATS adapter for SmartRecruiters oneclick-ui."""

    can_auto_submit = True
    source_name = "smartrecruiters"

    def __init__(self, browser: "BrowserManager") -> None:
        self._browser = browser

    # ------------------------------------------------------------------
    # ATSAdapter interface
    # ------------------------------------------------------------------

    def detect(self, apply_url: str) -> bool:
        lower = apply_url.lower()
        return (
            "jobs.smartrecruiters.com" in lower
            or "careers.smartrecruiters.com" in lower
        )

    def get_form(self, job: dict) -> FormSpec:
        """Navigate to the apply URL and extract the form spec from __OC_CONTEXT__."""
        # Use a persistent event loop (get or create) rather than asyncio.run() so that
        # Playwright Browser/Page objects (which have event-loop affinity) survive across
        # multiple get_form/submit calls on the same adapter instance.
        # asyncio.run() closes the event loop after each call, invalidating those objects.
        try:
            loop = asyncio.get_event_loop()
            if loop.is_closed():
                raise RuntimeError("event loop is closed")
        except RuntimeError:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
        return loop.run_until_complete(self._async_get_form(job))

    # ------------------------------------------------------------------
    # Async implementation
    # ------------------------------------------------------------------

    async def _async_get_form(self, job: dict) -> FormSpec:
        apply_url = job.get("apply_url", "")
        company_id, posting_id = _parse_sr_url(apply_url)

        logger.debug(
            "SmartRecruitersATSAdapter.get_form: navigating to %r",
            apply_url,
            extra={"phase": "ats", "action": "get_form", "company_id": company_id},
        )

        page = await self._browser.get_page()
        try:
            # The oneclick-ui Angular SPA does not render after a Playwright goto()
            # reload — DataDome/Angular serves a blank page on programmatic reload.
            # Strategy: scan all open browser pages for one that already has
            # __OC_CONTEXT__ loaded for this publication URL.  If found, use it
            # directly.  Only fall back to goto() when no loaded page exists.
            # NOTE: apply_url is the job-listing URL (e.g. /Wise/744000...) but the
            # form loads at the oneclick-ui URL (/oneclick-ui/company/Wise/publication/...).
            # We must match against the oneclick-ui prefix, not the original URL.
            _co_id, _ = _parse_sr_url(apply_url)
            target_path = f"jobs.smartrecruiters.com/oneclick-ui/company/{_co_id}/publication"
            loaded_page = await _find_loaded_sr_page(
                self._browser, target_path
            )
            if loaded_page is not None:
                page = loaded_page
                logger.info(
                    "SmartRecruitersATSAdapter.get_form: reusing loaded SR page at %r",
                    page.url,  # type: ignore[attr-defined]
                    extra={"phase": "ats", "action": "reuse_page"},
                )
            else:
                await _navigate_to_sr_page(page, apply_url, timeout=30_000)
            await _check_sr_page_ok(page)

            # Wait for Angular app to inject __OC_CONTEXT__
            try:
                await page.wait_for_function(
                    "() => window.__OC_CONTEXT__ && "
                    "window.__OC_CONTEXT__.screeningConfiguration !== undefined",
                    timeout=_CONTEXT_READY_TIMEOUT,
                )
            except Exception:
                logger.warning(
                    "SmartRecruiters: __OC_CONTEXT__ did not appear within %dms for %r",
                    _CONTEXT_READY_TIMEOUT,
                    apply_url,
                    extra={"phase": "ats", "action": "context_timeout"},
                )
                # Return standard questions only if context unavailable
                return FormSpec(
                    job_id=job.get("id", 0),
                    ats_type="smartrecruiters",
                    board_token=f"{company_id}/{posting_id}",
                    questions=list(_STANDARD_QUESTIONS),
                )

            context_json: str = await page.evaluate(
                """() => {
                    const ctx = window.__OC_CONTEXT__;
                    return JSON.stringify({
                        publicationUuid: ctx.publicationUuid,
                        companyIdentifier: ctx.company && ctx.company.companyIdentifier,
                        questions: ctx.screeningConfiguration
                            ? ctx.screeningConfiguration.questions
                            : []
                    });
                }"""
            )
            context = json.loads(context_json)

        finally:
            pass  # keep the page open for potential submit()

        raw_questions: list[dict] = context.get("questions") or []
        screener_questions = _parse_questions(raw_questions)
        questions = list(_STANDARD_QUESTIONS) + screener_questions

        pub_uuid = context.get("publicationUuid") or posting_id
        board_token = f"{company_id}/{pub_uuid}"

        logger.info(
            "SmartRecruitersATSAdapter.get_form: company=%r posting=%r "
            "pub_uuid=%r screener=%d total=%d",
            company_id, posting_id, pub_uuid, len(screener_questions), len(questions),
            extra={"phase": "ats", "action": "get_form_complete"},
        )
        return FormSpec(
            job_id=job.get("id", 0),
            ats_type="smartrecruiters",
            board_token=board_token,
            questions=questions,
        )

    def submit(self, job: dict, filled_form: "FilledForm") -> "ApplicationResult":
        # Python 3.10+: get_event_loop() raises RuntimeError when no loop exists.
        # Fall back to creating a new loop so that synchronous callers (tests, scripts)
        # work correctly.  Production calls go through BrowserManager which always has
        # an active loop, so this path is only hit in tests.
        try:
            loop = asyncio.get_event_loop()
            if loop.is_closed():
                raise RuntimeError("event loop is closed")
        except RuntimeError:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
        return loop.run_until_complete(self._submit_async(job, filled_form))

    async def _submit_async(self, job: dict, filled_form: "FilledForm") -> "ApplicationResult":
        from envoy.ats.schemas import ApplicationResult
        from envoy.browser.manager import BrowserManager as _BM

        apply_url = job.get("apply_url", "")
        answers   = {fa.name: fa.value for fa in filled_form.answers}
        page      = await self._browser.get_page()

        # Prefer a page that already has the SR form loaded at step 1 (personal info).
        # Reloading via CDP causes a blank-page regression on the oneclick-ui SPA.
        # We must NOT reuse a page that is already at /screening (step 2) because
        # we need to fill personal info fields first.
        _co_id_s, _ = _parse_sr_url(apply_url)
        target_path = f"jobs.smartrecruiters.com/oneclick-ui/company/{_co_id_s}/publication"
        loaded_page = await _find_loaded_sr_page(self._browser, target_path)
        if loaded_page is not None:
            page = loaded_page
            loaded_url = getattr(loaded_page, "url", "")
            if _SCREENING_URL_SIGNAL in loaded_url.lower():
                # Page is at step 2 (/screening) — use history.back() to return to step 1.
                # CDP goto() causes DataDome/Angular blank page on SPA re-navigation;
                # history.back() is a SPA-internal route change and works correctly.
                logger.info(
                    "SmartRecruitersATSAdapter.submit: page at /screening — using history.back()",
                    extra={"phase": "ats", "action": "navigate_step1"},
                )
                await page.evaluate("() => window.history.back()")  # type: ignore[attr-defined]
                # Wait for Angular router to settle on step 1
                try:
                    await page.wait_for_url(  # type: ignore[attr-defined]
                        lambda url: _SCREENING_URL_SIGNAL not in url.lower() and "smartrecruiters.com" in url.lower(),
                        timeout=8_000,
                    )
                except Exception:
                    pass  # If it didn't navigate, we'll attempt fill anyway
                await page.wait_for_timeout(1_500)  # type: ignore[attr-defined]
            else:
                logger.info(
                    "SmartRecruitersATSAdapter.submit: reusing loaded SR page at %r",
                    page.url,  # type: ignore[attr-defined]
                    extra={"phase": "ats", "action": "reuse_page"},
                )
        else:
            await _navigate_to_sr_page(page, apply_url, timeout=_SUBMIT_NAV_TIMEOUT)
        await _BM.humanize(page)
        await _check_sr_page_ok(page)

        try:
            await page.wait_for_selector("spl-input", timeout=_SPA_HYDRATE_TIMEOUT)
        except Exception:
            raise ATSBlockedError(f"SmartRecruiters: SPA did not hydrate at {apply_url}")

        # ── Step 1: Resume upload ────────────────────────────────────────────
        # Must happen first: resume upload auto-fills education/experience and
        # resets Angular's reactive form state.  Filling personal info before
        # upload means Angular discards those values when processing the upload.
        if filled_form.resume_path:
            logger.info("SmartRecruitersATSAdapter.submit: uploading resume")
            await _upload_resume(page, filled_form.resume_path, filled_form.attachment_filename)
            await page.wait_for_timeout(1_000)  # type: ignore[attr-defined]

        # ── Step 2: Clean up auto-filled education entries ───────────────────
        # Resume upload prefills education rows and may open an edit form.
        # Delete all entries to avoid Angular validation blocking Next.
        logger.info("SmartRecruitersATSAdapter.submit: cleaning up education entries")
        await _cleanup_education_async(page)
        await page.wait_for_timeout(800)  # type: ignore[attr-defined]

        # ── Step 3: Personal info ────────────────────────────────────────────
        # Fill AFTER upload+cleanup: the upload resets Angular's FormControl
        # state, so filling before upload has no lasting effect.
        logger.info("SmartRecruitersATSAdapter.submit: filling personal info")
        await _fill_personal_info_async(page, answers)
        await page.wait_for_timeout(500)  # type: ignore[attr-defined]

        # ── Step 4: Navigate to screening page ──────────────────────────────
        logger.info("SmartRecruitersATSAdapter.submit: clicking Next")
        next_result = await _click_next_async(page)
        if next_result == "not_found":
            logger.warning("SmartRecruiters: Next button not found — may be single-page form")

        # Wait for screening route to load, watching for session-expired redirect too
        try:
            await page.wait_for_url(  # type: ignore[attr-defined]
                lambda url: (
                    _SCREENING_URL_SIGNAL in url.lower()
                    or "/session/expired" in url.lower()
                    or any(s in url.lower() for s in _SUCCESS_URL_SIGNALS)
                ),
                timeout=12_000,
            )
        except Exception:
            pass  # Single-page form (no /screening route) — continue to submit

        await _check_sr_page_ok(page)  # raises ATSSessionExpiredError if expired

        current_url = getattr(page, "url", "")  # type: ignore[attr-defined]
        on_screening = _SCREENING_URL_SIGNAL in current_url.lower()
        logger.info(
            "SmartRecruitersATSAdapter.submit: after Next — url=%r screening=%s",
            current_url, on_screening,
            extra={"phase": "ats", "action": "after_next"},
        )

        await page.wait_for_timeout(1_500)  # type: ignore[attr-defined]

        # ── Step 5: Privacy notice + screening questions ────────────────────
        # Tick the GDPR/privacy notice spl-checkbox (required before submit).
        # Present on BOTH the /screening page (Wise-style 2-step forms) AND on
        # single-page forms (Workato-style) — always tick regardless of on_screening.
        # Use Playwright locator click — JS el.click() / inp.click() doesn't
        # trigger Angular's ControlValueAccessor for this web component.
        checked = await page.evaluate(_IS_PRIVACY_CHECKED_JS)  # type: ignore[attr-defined]
        if checked is False:
            try:
                cb = page.locator("spl-checkbox").first  # type: ignore[attr-defined]
                if await cb.count():
                    await cb.click(timeout=4_000)
                    await page.wait_for_timeout(300)  # type: ignore[attr-defined]
                    logger.info("SmartRecruitersATSAdapter.submit: ticked privacy notice checkbox")
            except Exception as exc:
                logger.warning("SmartRecruiters: privacy notice click failed: %s", exc)

        standard_names = {q.name for q in _STANDARD_QUESTIONS}
        screening_qs = [q for q in filled_form.form_spec.questions if q.name not in standard_names]
        if screening_qs and on_screening:
            logger.info(
                "SmartRecruitersATSAdapter.submit: filling %d screening questions",
                len(screening_qs),
            )
            for q in screening_qs:
                val = answers.get(q.name)
                if val is not None:
                    await _fill_screening_question(page, q, val)
                    await page.wait_for_timeout(300)  # type: ignore[attr-defined]
            # Verify session is still alive after filling
            await _check_sr_page_ok(page)

        # ── Step 6: Submit ───────────────────────────────────────────────────
        logger.info("SmartRecruitersATSAdapter.submit: clicking Submit")
        submit_result = await page.evaluate(_CLICK_SUBMIT_BTN_JS)  # type: ignore[attr-defined]
        logger.info("SmartRecruitersATSAdapter.submit: submit_result=%r", submit_result)
        if submit_result == "not_found":
            current_url = getattr(page, "url", "")  # type: ignore[attr-defined]
            return ApplicationResult(
                success=False,
                notes=f"Submit button not found — url={current_url}",
                adapter="smartrecruiters",
            )

        # ── Step 7: Confirmation ─────────────────────────────────────────────
        try:
            await page.wait_for_url(  # type: ignore[attr-defined]
                lambda url: any(s in url.lower() for s in _SUCCESS_URL_SIGNALS),
                timeout=_CONFIRM_TIMEOUT,
            )
            logger.info(
                "SmartRecruitersATSAdapter.submit: success job_id=%s", job.get("id"),
                extra={"phase": "ats", "action": "submit_success"},
            )
            return ApplicationResult(success=True, adapter="smartrecruiters")
        except Exception:
            title = (await page.title()).lower()
            if any(s in title for s in ("thank", "submitted", "success", "received")):
                logger.info(
                    "SmartRecruitersATSAdapter.submit: success (title match) job_id=%s",
                    job.get("id"),
                    extra={"phase": "ats", "action": "submit_success"},
                )
                return ApplicationResult(success=True, adapter="smartrecruiters")
            current_url = getattr(page, "url", "")  # type: ignore[attr-defined]
            return ApplicationResult(
                success=False,
                notes=f"No confirmation detected after submit — url={current_url}",
                adapter="smartrecruiters",
            )


# ── Internal helpers ──────────────────────────────────────────────────────────


async def _navigate_to_sr_page(page: object, apply_url: str, *, timeout: int = 30_000) -> None:
    """Navigate to a SmartRecruiters oneclick-ui page without triggering blank-page.

    DataDome/Angular returns a blank page when CDP ``Page.navigate`` arrives with
    no SmartRecruiters referrer.  Strategy:
      1. If the page is NOT already on SR, do a warm-up goto() to the SR jobs root
         so the next hop has the right referer + established session cookies.
      2. From within SR, do a second CDP goto() to the oneclick-ui URL — SR→SR
         navigation looks like a normal in-site visit to DataDome.
      3. Wait for ``load`` state (not just domcontentloaded) so that client-side
         Angular routing has time to stabilise before we inspect the page.
    """
    current_url: str = getattr(page, "url", "")

    if "smartrecruiters.com" not in current_url.lower():
        await page.goto(  # type: ignore[attr-defined]
            "https://jobs.smartrecruiters.com/",
            wait_until="domcontentloaded",
            timeout=timeout,
        )
        await asyncio.sleep(2.0)

    # Second hop: SR-internal CDP navigation with SR referer
    await page.goto(apply_url, wait_until="domcontentloaded", timeout=timeout)  # type: ignore[attr-defined]
    # Extra settle time: Angular router does additional client-side navigation
    # after domcontentloaded; give it a moment before we inspect the page.
    await asyncio.sleep(2.0)


async def _find_loaded_sr_page(browser: object, target_path: str) -> object | None:
    """Return an open browser page that has __OC_CONTEXT__ loaded for target_path.

    Playwright goto() on the oneclick-ui SPA causes a blank-page regression
    (DataDome/Angular doesn't re-render on programmatic reload).  This helper
    finds a page the user already navigated to manually, avoiding the reload.
    Returns None if no such page exists.
    """
    try:
        ctx = browser._browser.contexts[0]  # type: ignore[attr-defined]
        for p in ctx.pages:
            try:
                if target_path not in p.url.split("?")[0]:
                    continue
                has_ctx = await p.evaluate(
                    "() => !!(window.__OC_CONTEXT__ && "
                    "window.__OC_CONTEXT__.screeningConfiguration !== undefined)"
                )
                if has_ctx:
                    return p
            except Exception:
                continue
    except Exception:
        pass
    return None


def _parse_sr_url(apply_url: str) -> tuple[str, str]:
    """Extract (companyIdentifier, postingIdOrUuid) from a SmartRecruiters URL.

    Handles:
      https://jobs.smartrecruiters.com/{companyId}/{postingId}[-title]
      https://jobs.smartrecruiters.com/{companyId}/{postingId}[-title]?oga=true
      https://jobs.smartrecruiters.com/oneclick-ui/company/{companyId}/publication/{uuid}
    """
    try:
        parsed = urlparse(apply_url)
        segments = [s for s in parsed.path.split("/") if s]

        # oneclick-ui URL: /oneclick-ui/company/{companyId}/publication/{uuid}
        if "oneclick-ui" in segments:
            try:
                co_idx = segments.index("company")
                pu_idx = segments.index("publication")
                return segments[co_idx + 1], segments[pu_idx + 1]
            except (ValueError, IndexError):
                pass

        # Standard URL: /{companyId}/{postingId}[-title-slug]
        if len(segments) >= 2:
            # The posting ID may be prefixed with digits before a dash
            posting_segment = segments[1]
            # Strip title slug: "744000118333897-some-title" → "744000118333897"
            posting_id = posting_segment.split("-")[0] if "-" in posting_segment else posting_segment
            return segments[0], posting_id

        if len(segments) == 1:
            raise ValueError(
                f"SmartRecruiters apply URL has no posting ID: {apply_url!r}"
            )
    except ValueError:
        raise
    except Exception:
        pass
    raise ValueError(f"Cannot parse SmartRecruiters apply URL: {apply_url!r}")


def _extract_sr_options(q: dict) -> list["QuestionOption"]:
    """Extract answer options from an SR __OC_CONTEXT__ question dict.

    SR stores options nested under q["fields"][0]["questionsFieldValues"] with
    each entry having {"fieldValue": "<uuid>", "label": "<text>"}.  The legacy
    top-level "answerOptions" key is also checked as a fallback.
    """
    # Primary location: nested fields[0].questionsFieldValues
    fields = q.get("fields") or q.get("questionsFields") or []
    if fields:
        raw = fields[0].get("questionsFieldValues") or fields[0].get("values") or []
        if raw:
            return [
                QuestionOption(
                    label=str(opt.get("label", "")),
                    value=str(opt.get("fieldValue") or opt.get("id", "")),
                )
                for opt in raw
            ]
    # Fallback: top-level answerOptions (older SR API shape)
    raw = q.get("answerOptions") or []
    return [
        QuestionOption(label=str(opt.get("label", "")), value=str(opt.get("id", "")))
        for opt in raw
    ]


def _parse_questions(raw_questions: list[dict]) -> list[FormQuestion]:
    """Map oneclick-ui screeningConfiguration.questions to list[FormQuestion]."""
    questions: list[FormQuestion] = []
    for q in raw_questions:
        q_id = q.get("id", "")
        label = q.get("label", "")
        required = bool(q.get("required", False))
        sr_type = (q.get("type") or "text").lower()
        field_type = _SR_TYPE_MAP.get(sr_type, "input_text")

        if sr_type in ("select", "multiselect"):
            options = _extract_sr_options(q)
        elif sr_type == "radio":
            options = _extract_sr_options(q)
            if not options:
                # Implicit Yes/No radio
                options = [
                    QuestionOption(label="Yes", value="true"),
                    QuestionOption(label="No",  value="false"),
                ]
        else:
            options = []

        if not q_id:
            continue  # skip malformed questions

        questions.append(
            FormQuestion(
                name=q_id,
                label=label,
                field_type=field_type,
                required=required,
                options=options,
            )
        )
    return questions
