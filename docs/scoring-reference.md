# Scoring Reference

How jobs are scored from 0.0 to 1.0.

---

## Pipeline

```
discover job
    │
    ▼
check_disqualifiers()          ← Python, no LLM. Score = 0.0 on first match.
    │ pass
    ▼
analyse_job_llm()              ← Groq llama-3.3-70b-versatile
    │
    ├── fit_score  (0.0–1.0)   ← candidate fit (tech stack · seniority · culture)
    └── interview_score (0.0–1.0) ← shortlist probability (competition · JD clarity)
    │
    ▼
final_score = fit_score × (1 - interview_weight)
            + interview_score × interview_weight

Default interview_weight = 0.70  (configurable in Settings → Score weights)
```

The two-component design separates *"is this a good fit for me?"* from *"will I get
interviewed?"*. A niche role at a startup may be a perfect fit but score low on
shortlist probability because the JD is poorly written or the competition is thin.

---

## Hard Disqualifiers

Checked in order, cheapest first. The first match terminates scoring with `final_score = 0.0`.

| # | Condition | Reason string |
|---|-----------|---------------|
| 1 | `company.blacklisted` is set | `company_blacklisted: <reason>` |
| 2 | Previously applied and outcome was rejected or ghosted | `previously_applied: rejected` or `previously_applied: ghosted` |
| 3 | `job.salary_max` (annualised) < candidate salary floor in the job's currency | `salary_below_floor` |
| 4 | On-site job, candidate has location preferences, and LLM resolves location as incompatible | `location_mismatch` |
| 5 | JD is written in a language the candidate does not speak (langdetect confidence ≥ 0.90, description ≥ 150 chars) | `jd_language_mismatch: <Language>` |
| 6 | Contract role is inside IR35 and candidate prefers outside-only | `inside_ir35` |
| 7 | Contract day rate < 80% of candidate's preferred day rate (in job's currency) | `rate_below_floor` |

**Salary currency conversion:** uses pre-computed `salary_floor_conversions` table
(exchange rates refreshed via Open Exchange Rates, stored in SQLite). On-the-fly
conversion is not done — if a conversion is unavailable, the check is skipped (conservative).

---

## LLM Pre-filters

Applied before the Groq call to avoid wasting tokens on obviously unsuitable jobs.
These cap `fit_score` and/or `interview_score` to 0.0 internally.

| Pre-filter | Trigger | Effect |
|-----------|---------|--------|
| Wrong primary language | JD contains C#/.NET, PHP, Ruby, Swift, Kotlin, COBOL, Lua, or Scala and candidate's skills list does not include any of them | `fit_score = 0.0` |
| Non-SWE title | Title matches QA, HR, recruiter, finance, civil/mechanical/structural engineer, tutor, content writer, etc. | `fit_score = 0.0` |
| Non-SWE description | Title is generic ("Senior Consultant") but description clearly signals storage/backup/network-infra work | `fit_score = 0.0` |
| Freelance micro-budget | Fixed-price project on Freelancer.com equivalent to < $50 USD | `interview_score = 0.0` |

Pre-filters run Python-side (regex), not via the LLM, so they have zero token cost.

---

## Freelance Platform Scoring

Freelancer, Twine, Truelancer, Upwork, and PeoplePerHour use a **win probability**
rubric instead of interview shortlist. `interview_score` becomes the estimated
probability of winning the bid given project description, competition, and rate.

---

## Score TTL and Rescoring

Scores are cached in `llm_score_cache` (keyed by `job_id` + `candidate_hash`).

- Cache is invalidated when the candidate profile changes (hash mismatch).
- Default TTL: `score_ttl_days` from config (typically 7 days for active jobs).
- Force rescore available from the Settings → Danger Zone → "Rescore all jobs" action.
- Source auto-disable: if a discovery source produces zero qualifying jobs over its
  lifetime (100+ job sample), it is automatically disabled in settings.

---

## Config Reference

```yaml
scoring:
  score_ttl_days: 7
  weights:
    interview_weight: 0.70   # weight of interview_score in final_score
    # (fit_score weight = 1 - interview_weight)
  source_auto_disable: false  # auto-disable sources with zero qualifying jobs
```

Score weight sliders are also available in the dashboard Settings view and persisted
to the `settings` table in SQLite.
