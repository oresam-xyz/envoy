"""
Proactive Outreach Engine — Phase 8.

Evaluates companies in the DB that have high-confidence VCS pre-hiring signals
(GitHub or GitLab) but no active job posting, finds a contact email, drafts a
signal-anchored email, then either:
  - auto_submit_enabled=True  → sends immediately via GmailClient, transitions
                                 application to "submitted"
  - auto_submit_enabled=False → queues in review_queue for candidate approval;
                                 sending happens on dashboard approval

The +app{id} alias on from_address ensures email-monitor reply tracking works
regardless of which path was taken.

Entry point: OutreachEngine(config, db, credentials, profile, llm, gmail_client).run()
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from envoy.candidate.profile import CandidateProfile
    from envoy.config import AppConfig
    from envoy.credentials.store import CredentialsStore
    from envoy.database.tracker import DatabaseTracker
    from envoy.email.gmail_client import GmailClient
    from envoy.llm.client import LLMClient

logger = logging.getLogger("envoy.outreach.engine")


class OutreachEngine:
    def __init__(
        self,
        config: "AppConfig",
        db: "DatabaseTracker",
        credentials: "CredentialsStore",
        profile: "CandidateProfile",
        llm: "LLMClient",
        gmail_client: "GmailClient | None" = None,
    ) -> None:
        self._config = config
        self._db = db
        self._creds = credentials
        self._profile = profile
        self._llm = llm
        self._gmail = gmail_client

    # ------------------------------------------------------------------ #
    # Public entry point                                                   #
    # ------------------------------------------------------------------ #

    def run(self) -> dict:
        summary = {
            "drafted": 0,
            "auto_sent": 0,
            "skipped_no_contact": 0,
            "skipped_has_job": 0,
            "skipped_recent_outreach": 0,
            "skipped_no_signal": 0,
            "errors": 0,
        }

        if not self._config.outreach.enabled and not self._config.outreach.collaboration_enabled:
            logger.debug("Outreach engine disabled — skipping")
            return summary

        cfg = self._config.outreach

        if cfg.enabled:
            rows = self._db._conn.execute("""
                SELECT id, name, domain, company_match_score, risk_signals
                FROM companies
                WHERE blacklisted = 0
                  AND (
                    risk_signals LIKE '%"source": "github"%'
                    OR risk_signals LIKE '%"source": "gitlab"%'
                  )
                  AND company_match_score >= ?
                ORDER BY company_match_score DESC
            """, (cfg.min_company_score,)).fetchall()

            logger.info(
                "Outreach engine: evaluating %d companies with VCS signals (job-seeking)",
                len(rows),
                extra={"phase": "outreach", "action": "run_start"},
            )

            for row in rows:
                company_id   = row["id"]
                company_name = row["name"] or ""
                domain       = row["domain"]

                try:
                    signals = self._parse_vcs_signals(row["risk_signals"])
                    eligible, reason = self._is_eligible(company_id, signals)
                    if not eligible:
                        summary[f"skipped_{reason}"] = summary.get(f"skipped_{reason}", 0) + 1
                        continue

                    qualifying = [
                        s for s in signals
                        if s["confidence"] >= cfg.min_signal_confidence
                    ]

                    contact = self._find_contact(company_name, domain)
                    if contact is None:
                        logger.debug("No contact found for %r — skipping", company_name)
                        summary["skipped_no_contact"] += 1
                        continue

                    subject, body = self._draft_email(company_name, qualifying, contact)
                    auto_submit = getattr(self._config.limits, "auto_submit_enabled", False)
                    primary_source = next(
                        (s.get("source", "github") for s in qualifying), "github"
                    )
                    sent = self._create_outreach_records(
                        company_id, company_name, contact, subject, body, qualifying,
                        auto_submit=auto_submit,
                        source=f"{primary_source}_signal",
                    )
                    if sent:
                        summary["auto_sent"] += 1
                        logger.info(
                            "Auto-sent outreach email to %r → %s",
                            company_name, contact["email"],
                            extra={"phase": "outreach", "action": "auto_sent"},
                        )
                    else:
                        summary["drafted"] += 1
                        logger.info(
                            "Queued outreach draft for %r → %s",
                            company_name, contact["email"],
                            extra={"phase": "outreach", "action": "draft_queued"},
                        )

                except Exception as exc:
                    logger.warning(
                        "Outreach failed for company_id=%d (%r): %s",
                        company_id, company_name, exc,
                        extra={"phase": "outreach", "action": "draft_error"},
                    )
                    summary["errors"] += 1

        if cfg.collaboration_enabled:
            collab_summary = self._run_collaboration()
            for k, v in collab_summary.items():
                summary[k] = summary.get(k, 0) + v

        return summary

    # ------------------------------------------------------------------ #
    # Collaboration outreach mode                                          #
    # ------------------------------------------------------------------ #

    def _run_collaboration(self) -> dict:
        """Cold outreach to early-stage GitHub-seeded orgs with no job history.

        Targets companies where company_match_score IS NULL — these entered the
        DB via the GitHub org seeder, not job discovery. Lower confidence gate
        (0.65) to include ReleaseEvent and PublicEvent signals. Email framing is
        builder-to-builder, not job-seeking.
        """
        summary: dict[str, int] = {
            "drafted": 0, "auto_sent": 0,
            "skipped_no_contact": 0, "skipped_recent_outreach": 0,
            "skipped_no_signal": 0, "errors": 0,
        }
        cfg = self._config.outreach

        rows = self._db._conn.execute("""
            SELECT id, name, domain, risk_signals
            FROM companies
            WHERE blacklisted = 0
              AND company_match_score IS NULL
              AND (
                risk_signals LIKE '%"source": "github"%'
                OR risk_signals LIKE '%"source": "gitlab"%'
              )
            ORDER BY id DESC
        """).fetchall()

        logger.info(
            "Outreach engine: evaluating %d companies for collaboration outreach",
            len(rows),
            extra={"phase": "outreach", "action": "collaboration_start"},
        )

        for row in rows:
            company_id   = row["id"]
            company_name = row["name"] or ""
            domain       = row["domain"]

            try:
                signals = self._parse_vcs_signals(row["risk_signals"])
                qualifying = [
                    s for s in signals
                    if s["confidence"] >= cfg.collaboration_min_confidence
                ]
                if not qualifying:
                    summary["skipped_no_signal"] += 1
                    continue

                # Cooldown: skip if we already sent a collaboration outreach recently
                from datetime import datetime, timedelta, timezone
                cutoff = (
                    datetime.now(timezone.utc) - timedelta(days=cfg.outreach_cooldown_days)
                ).isoformat()
                recent = self._db._conn.execute("""
                    SELECT id FROM jobs
                    WHERE source = 'outreach' AND company_id = ? AND discovered_at >= ?
                    LIMIT 1
                """, (company_id, cutoff)).fetchone()
                if recent:
                    summary["skipped_recent_outreach"] += 1
                    continue

                contact = self._find_contact(company_name, domain)
                if contact is None:
                    logger.debug("Collaboration: no contact for %r — skipping", company_name)
                    summary["skipped_no_contact"] += 1
                    continue

                subject, body = self._draft_email(
                    company_name, qualifying, contact, mode="collaboration"
                )
                auto_submit = getattr(self._config.limits, "auto_submit_enabled", False)
                sent = self._create_outreach_records(
                    company_id, company_name, contact, subject, body, qualifying,
                    auto_submit=auto_submit,
                    source="collaboration",
                    external_id_prefix="collaboration",
                    title_prefix="Collaboration Prospect",
                )
                if sent:
                    summary["auto_sent"] += 1
                    logger.info(
                        "Auto-sent collaboration email to %r → %s",
                        company_name, contact["email"],
                        extra={"phase": "outreach", "action": "collaboration_sent"},
                    )
                else:
                    summary["drafted"] += 1
                    logger.info(
                        "Queued collaboration draft for %r → %s",
                        company_name, contact["email"],
                        extra={"phase": "outreach", "action": "collaboration_queued"},
                    )

            except Exception as exc:
                logger.warning(
                    "Collaboration outreach failed for company_id=%d (%r): %s",
                    company_id, company_name, exc,
                    extra={"phase": "outreach", "action": "collaboration_error"},
                )
                summary["errors"] += 1

        return summary

    # ------------------------------------------------------------------ #
    # Eligibility gates                                                    #
    # ------------------------------------------------------------------ #

    def _is_eligible(self, company_id: int, signals: list[dict]) -> tuple[bool, str]:
        cfg = self._config.outreach

        # Gate 1 — at least one high-confidence GitHub signal
        qualifying = [s for s in signals if s["confidence"] >= cfg.min_signal_confidence]
        if not qualifying:
            return False, "no_signal"

        # Gate 2 — no qualifying job posting in DB (exclude outreach synthetic jobs)
        row = self._db._conn.execute("""
            SELECT id FROM jobs
            WHERE company_id = ?
              AND status != 'disqualified'
              AND (score IS NULL OR score >= ?)
              AND source != 'outreach'
            LIMIT 1
        """, (company_id, self._config.limits.min_match_score)).fetchone()
        if row:
            return False, "has_job"

        # Gate 3 — no recent outreach within cooldown window
        cutoff = (
            datetime.now(timezone.utc) - timedelta(days=cfg.outreach_cooldown_days)
        ).isoformat()
        row = self._db._conn.execute("""
            SELECT id FROM jobs
            WHERE source = 'outreach' AND company_id = ? AND discovered_at >= ?
            LIMIT 1
        """, (company_id, cutoff)).fetchone()
        if row:
            return False, "recent_outreach"

        return True, ""

    # ------------------------------------------------------------------ #
    # Contact lookup                                                       #
    # ------------------------------------------------------------------ #

    def _find_contact(self, company_name: str, domain: str | None) -> dict | None:
        from envoy.enrichment.providers.contact_lookup import ContactLookupProvider

        provider = ContactLookupProvider(self._llm)
        result = provider.lookup(company_name, domain=domain)
        if result and result.confidence >= 0.70:
            return {
                "email": result.email,
                "name": result.name,
                "source": result.source,
                "confidence": result.confidence,
            }
        return None

    # ------------------------------------------------------------------ #
    # LLM email drafting                                                   #
    # ------------------------------------------------------------------ #

    def _draft_email(
        self,
        company_name: str,
        signals: list[dict],
        contact: dict,
        mode: str = "job_seeking",
    ) -> tuple[str, str]:
        profile = self._profile
        first_name = profile.preferred_name or profile.first_name or ""
        candidate_name = f"{profile.first_name} {profile.last_name}".strip()
        years_exp = profile.years_of_experience or ""
        skills_preview = ", ".join((profile.skills or [])[:5])

        greeting = (
            f"Hi {contact['name'].split()[0]},"
            if contact.get("name")
            else "Hi,"
        )

        signal_lines = "\n".join(
            f"- {s['label']} ({s.get('date', 'recently')})"
            for s in signals[:3]
        )

        sources = {s.get("source", "github") for s in signals}
        source_label = " & ".join(s.upper() for s in sorted(sources))

        if mode == "collaboration":
            prompt = (
                f"Write a short cold email from a software engineer to someone building {company_name}.\n\n"
                f"RECENT {source_label} ACTIVITY at {company_name}:\n{signal_lines}\n\n"
                f"SENDER:\n"
                f"Name: {candidate_name}\n"
                f"Experience: {years_exp} years\n"
                f"Skills: {skills_preview}\n\n"
                f"EMAIL REQUIREMENTS:\n"
                f"- Start with: {greeting}\n"
                f"- 3–4 sentences max. Natural and direct.\n"
                f"- Framing: builder-to-builder curiosity, NOT job-seeking. The sender is interested in what they're building, not looking for employment.\n"
                f"- Reference at least one specific {source_label} signal by name "
                f"(e.g. 'I saw you open-sourced scAgent' or 'noticed you pushed a few releases recently')\n"
                f"- One sentence on what the sender brings that's complementary (relevant skills, not a job pitch)\n"
                f"- Low-pressure close: open to a quick chat about what they're building\n"
                f"- Sign off: {first_name}\n\n"
                f"HARD RULES:\n"
                f"- Do NOT mention jobs, hiring, or being available for work\n"
                f"- Do NOT use: 'I am writing to', 'passionate', 'excited', 'synergy', 'leverage', 'reach out'\n"
                f"- Sound like a human, not a template\n"
                f"- No subject line in the body\n\n"
                f"Then on a new line output exactly:\n"
                f"SUBJECT: <one line subject>\n\n"
                f"Output format:\n"
                f"<email body>\n"
                f"SUBJECT: <subject line>"
            )
            system = (
                "You are writing a brief, genuine cold email on behalf of a software engineer who is curious "
                "about what another team is building — NOT looking for a job. "
                "Output only the email body followed by SUBJECT: on the last line. No preamble."
            )
        else:
            prompt = (
                f"Write a short cold outreach email from a software engineer to someone at {company_name}.\n\n"
                f"RECENT {source_label} ACTIVITY at {company_name}:\n{signal_lines}\n\n"
                f"CANDIDATE:\n"
                f"Name: {candidate_name}\n"
                f"Experience: {years_exp} years\n"
                f"Skills: {skills_preview}\n\n"
                f"EMAIL REQUIREMENTS:\n"
                f"- Start with: {greeting}\n"
                f"- 3–4 sentences max. Natural and direct.\n"
                f"- Reference at least one specific {source_label} signal by name "
                f"(e.g. 'I noticed you made take-home-backend public' or 'I saw you added a few engineers recently')\n"
                f"- One sentence on what the candidate brings that's relevant\n"
                f"- Low-pressure close: open to a quick call or conversation\n"
                f"- Sign off: {first_name}\n\n"
                f"HARD RULES:\n"
                f"- Do NOT use: 'I am writing to', 'passionate', 'excited', 'synergy', 'leverage', 'reach out'\n"
                f"- Sound like a human, not a template\n"
                f"- No subject line in the body\n\n"
                f"Then on a new line output exactly:\n"
                f"SUBJECT: <one line subject>\n\n"
                f"Output format:\n"
                f"<email body>\n"
                f"SUBJECT: <subject line>"
            )
            system = (
                "You are writing a brief, genuine cold outreach email on behalf of a software engineer. "
                "Output only the email body followed by SUBJECT: on the last line. No preamble."
            )

        raw = self._llm.complete(prompt, system=system).strip()

        if "SUBJECT:" in raw:
            parts = raw.rsplit("SUBJECT:", 1)
            body = parts[0].strip()
            subject = parts[1].strip()
        else:
            body = raw
            subject = f"Noticed your activity on {source_label} — {company_name}"

        if not body:
            raise RuntimeError("LLM returned empty email body")

        return subject, body

    # ------------------------------------------------------------------ #
    # Record creation                                                      #
    # ------------------------------------------------------------------ #

    def _create_outreach_records(
        self,
        company_id: int,
        company_name: str,
        contact: dict,
        subject: str,
        body: str,
        qualifying_signals: list[dict],
        auto_submit: bool = False,
        source: str = "github_signal",
        external_id_prefix: str = "outreach",
        title_prefix: str = "Proactive Outreach",
    ) -> bool:
        """Create synthetic job, application, and outreach log records.

        If *auto_submit* is True and a GmailClient is available, sends the email
        immediately and transitions the application to 'submitted'.  Otherwise
        queues in the review_queue for manual approval.

        Returns True if the email was sent automatically, False if queued.
        """
        db = self._db
        profile = self._profile

        if contact["email"].lower() == profile.email.lower():
            logger.warning(
                "Skipping outreach — contact email matches candidate inbox (%s)",
                contact["email"],
                extra={"phase": "outreach", "action": "self_email_skip"},
            )
            return False

        # 1. Synthetic job — UNIQUE(source, external_id) prevents duplicates
        job_id = db.upsert_job(
            source="outreach",
            external_id=f"{external_id_prefix}_{company_id}",
            title=f"{title_prefix} — {company_name}",
            company=company_name,
            ats_type="outreach",
            remote=True,
        )
        db.update_job_dedup_hash(job_id, f"{external_id_prefix}_{company_id}", company_id)

        # 2. Application record with +app{id} alias for email monitor linking
        app_id = db.create_application(job_id)
        db._conn.execute(
            "UPDATE applications SET adapter = 'outreach' WHERE id = ?", (app_id,)
        )
        db._conn.commit()

        parts = profile.email.split("@", 1)
        from_address = f"{parts[0]}+app{app_id}@{parts[1]}" if len(parts) == 2 else profile.email

        # 3. Outreach log
        outreach_id = db.create_outreach(
            source=source,
            company_name=company_name,
            contact_email=contact["email"],
            contact_name=contact.get("name"),
            contact_source=contact.get("source", "lookup"),
            contact_confidence=contact.get("confidence", 0.0),
            subject=subject,
            body=body,
            raw_json=json.dumps({
                "company_id": company_id,
                "app_id": app_id,
                "signals": [s["label"] for s in qualifying_signals],
            }),
        )

        # 4a. Auto-send path
        if auto_submit and self._gmail is not None:
            try:
                _, thread_id = self._gmail.send_message(
                    to=contact["email"],
                    subject=subject,
                    body=body,
                    from_address=from_address,
                )
                db.update_outreach_status(outreach_id, "sent", gmail_thread_id=thread_id or None)
                db.update_application_state(app_id, "submitted")
                return True
            except Exception as exc:
                # Fall through to review queue rather than losing the draft
                logger.warning(
                    "Auto-send failed for outreach to %r (%s) — falling back to review queue",
                    company_name, exc,
                    extra={"phase": "outreach", "action": "auto_send_failed"},
                )

        # 4b. Manual path — queue for review
        signal_summary = ", ".join(s["label"] for s in qualifying_signals[:2])
        review_id = db.create_review_item(
            "outreach_draft",
            {
                "to": contact["email"],
                "subject": subject,
                "body": body,
                "from_address": from_address,
                "app_id": app_id,
            },
            entity_id=outreach_id,
            entity_table="outreach_log",
            reason=f"VCS signals: {signal_summary}",
            confidence=max(s["confidence"] for s in qualifying_signals),
        )
        db.update_outreach_status(outreach_id, "draft", review_queue_id=review_id)
        return False

    # ------------------------------------------------------------------ #
    # Helpers                                                              #
    # ------------------------------------------------------------------ #

    _VCS_SOURCES = frozenset({"github", "gitlab"})

    @staticmethod
    def _parse_vcs_signals(risk_signals_json: str | None) -> list[dict]:
        if not risk_signals_json:
            return []
        try:
            signals = json.loads(risk_signals_json)
            return [
                s for s in signals
                if isinstance(s, dict) and s.get("source") in OutreachEngine._VCS_SOURCES
            ]
        except (ValueError, TypeError):
            return []
