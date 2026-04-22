"""GET /api/overview — KPI summary counts + market intelligence panels."""

import json
import re
from collections import defaultdict

from fastapi import APIRouter, Depends

from envoy.database.tracker import DatabaseTracker
from envoy.utils.currency import CurrencyConverter
from ..deps import get_db

router = APIRouter()

_SCORE_BANDS = [
    ("<0.5", 0.0, 0.5),
    ("0.5–0.6", 0.5, 0.6),
    ("0.6–0.7", 0.6, 0.7),
    ("0.7–0.8", 0.7, 0.8),
    ("0.8+", 0.8, 1.01),
]

# ── Salary distribution helpers ────────────────────────────────────────────

_SALARY_MULTIPLIERS: dict[str, int] = {
    "hourly": 2080,
    "daily": 260,
    "weekly": 52,
    "monthly": 12,
    "annual": 1,
}

# Per-currency salary bands: list of (label, lo_inclusive, hi_exclusive)
_SALARY_BANDS: dict[str, list[tuple[str, int, int]]] = {
    "ZAR": [
        ("< 300K",    0,           300_000),
        ("300–500K",  300_000,     500_000),
        ("500–700K",  500_000,     700_000),
        ("700K–1M",   700_000,   1_000_000),
        ("1M–1.5M",  1_000_000,  1_500_000),
        ("1.5M+",    1_500_000,  10_000_000),
    ],
    "USD": [
        ("< $30K",     0,        30_000),
        ("$30–60K",   30_000,    60_000),
        ("$60–100K",  60_000,   100_000),
        ("$100–150K", 100_000,  150_000),
        ("$150K+",    150_000, 2_000_000),
    ],
    "GBP": [
        ("< £25K",     0,        25_000),
        ("£25–45K",   25_000,    45_000),
        ("£45–70K",   45_000,    70_000),
        ("£70–100K",  70_000,   100_000),
        ("£100K+",    100_000, 1_000_000),
    ],
    "EUR": [
        ("< €30K",     0,        30_000),
        ("€30–60K",   30_000,    60_000),
        ("€60–90K",   60_000,    90_000),
        ("€90–130K",  90_000,   130_000),
        ("€130K+",   130_000, 1_000_000),
    ],
}


_ANNUAL_SANITY_CAP: dict[str, int] = {
    "ZAR": 30_000_000,
    "USD": 3_000_000,
    "GBP": 2_000_000,
    "EUR": 2_500_000,
}

def _to_annual(val: int | None, period: str | None, currency: str | None = None) -> int | None:
    if val is None:
        return None
    mult = _SALARY_MULTIPLIERS.get(period or "annual", 1)
    annualised = val * mult
    # If the result is implausibly large the period tag is wrong — treat raw value as annual
    cap = _ANNUAL_SANITY_CAP.get(currency or "", 10_000_000)
    if annualised > cap:
        return val
    return annualised


def _salary_band_label(annual: int, currency: str) -> str:
    bands = _SALARY_BANDS.get(currency)
    if not bands:
        return "other"
    for label, lo, hi in bands:
        if lo <= annual < hi:
            return label
    return bands[-1][0]


# ── Role domain helpers ─────────────────────────────────────────────────────

_DOMAIN_PATTERNS: list[tuple[str, list[str]]] = [
    ("Software Engineering", [
        r"software engineer", r"developer", r"backend", r"front.?end", r"full.?stack",
        r"platform engineer", r"\bdevops\b", r"\bsre\b", r"site reliability",
        r"infrastructure eng", r"cloud engineer", r"\bmobile\b.*eng", r"eng.*\bmobile\b",
    ]),
    ("Data & ML", [
        r"data scientist", r"data engineer", r"machine learning", r"\bml\b",
        r"data analyst", r"analytics engineer", r"\bnlp\b", r"llm engineer",
        r"computer vision", r"deep learning", r"\bai\b.*eng", r"eng.*\bai\b",
    ]),
    ("Business Analysis", [
        r"business analyst", r"business analysis", r"\bba\b", r"systems analyst",
        r"process analyst", r"functional analyst",
    ]),
    ("Product Management", [
        r"product manager", r"product owner", r"product lead",
    ]),
    ("Design", [
        r"\bux\b", r"\bui\b.*design", r"product designer", r"ux/ui",
        r"interaction design", r"visual design",
    ]),
    ("Engineering Management", [
        r"engineering manager", r"head of eng", r"director of eng",
        r"\bvp\b.*eng", r"\bcto\b", r"tech lead", r"technical lead", r"team lead",
    ]),
    ("Quality Assurance", [
        r"\bqa\b", r"quality assurance", r"test engineer", r"software tester",
        r"quality engineer",
    ]),
]


def _classify_domain(title: str) -> str | None:
    t = title.lower()
    for domain, patterns in _DOMAIN_PATTERNS:
        for pat in patterns:
            if re.search(pat, t):
                return domain
    return None


def _band_label(score: float) -> str:
    for label, lo, hi in _SCORE_BANDS:
        if lo <= score < hi:
            return label
    return "0.8+"


@router.get("")
async def get_overview(db: DatabaseTracker = Depends(get_db)):
    conn = db._conn

    # Disabled discovery sources — computed first; used throughout to exclude their jobs
    _disabled_sources: set[str] = set()
    try:
        _src_rows = conn.execute(
            "SELECT key, value FROM settings WHERE key LIKE 'discovery.sources.%'"
        ).fetchall()
        _disabled_sources = {
            row["key"].removeprefix("discovery.sources.")
            for row in _src_rows
            if json.loads(row["value"]) is False
        }
    except Exception:
        pass
    # SQL fragments reused in every job-table query
    if _disabled_sources:
        _ph = ",".join("?" * len(_disabled_sources))
        _xp = list(_disabled_sources)          # params for source NOT IN (...)
        _xs  = f"AND source NOT IN ({_ph})"    # appended after existing WHERE
        _xs0 = f"WHERE source NOT IN ({_ph})"  # used when there is no WHERE yet
        _xs_j = f"AND j.source NOT IN ({_ph})" # j-aliased variant
    else:
        _xp = []
        _xs = _xs0 = _xs_j = ""

    discovered = conn.execute(
        f"SELECT COUNT(*) FROM jobs {_xs0}", _xp
    ).fetchone()[0]

    # Jobs scored above the application threshold
    try:
        min_score_row = conn.execute(
            "SELECT value FROM settings WHERE key = 'limits.min_match_score'"
        ).fetchone()
        min_score = float(min_score_row["value"]) if min_score_row else 0.6
    except Exception:
        min_score = 0.6
    qualifying = conn.execute(
        f"SELECT COUNT(*) FROM jobs WHERE score >= ? AND status = 'active' {_xs}",
        [min_score, *_xp],
    ).fetchone()[0]
    scored = conn.execute(
        f"SELECT COUNT(*) FROM jobs WHERE score IS NOT NULL AND status != 'disqualified' {_xs}",
        _xp,
    ).fetchone()[0]
    qualifying_jobs = [
        dict(r) for r in conn.execute(
            f"""
            SELECT j.id, j.title, COALESCE(c.name, j.company) AS company_name,
                   j.score, j.salary_min, j.salary_max, j.salary_currency AS currency,
                   j.salary_min_converted, j.salary_max_converted, j.salary_converted_currency,
                   j.remote, j.source, j.role_type
            FROM jobs j
            LEFT JOIN companies c ON j.company_id = c.id
            WHERE j.score >= ? AND j.status = 'active' {_xs_j}
            ORDER BY j.score DESC
            LIMIT 50
            """,
            [min_score, *_xp],
        ).fetchall()
    ]

    applied = conn.execute(
        f"""
        SELECT COUNT(*) FROM applications a
        JOIN jobs j ON a.job_id = j.id
        WHERE (
            a.state IN ('submitted', 'interview_scheduled', 'assessment_sent', 'offer_received')
            OR (a.state = 'rejected' AND a.applied_at IS NOT NULL)
        )
        {_xs_j}
        """,
        _xp,
    ).fetchone()[0]
    interviews = conn.execute(
        """
        SELECT COUNT(DISTINCT a.id)
        FROM applications a
        WHERE a.state = 'interview_scheduled'
           OR EXISTS (
               SELECT 1 FROM interview_rounds ir WHERE ir.application_id = a.id
           )
        """
    ).fetchone()[0]
    offers = conn.execute(
        "SELECT COUNT(*) FROM applications WHERE state = 'offer_received'"
    ).fetchone()[0]
    rejections = conn.execute(
        "SELECT COUNT(*) FROM applications WHERE state = 'rejected'"
    ).fetchone()[0]
    blocked_count = conn.execute(
        "SELECT COUNT(*) FROM applications WHERE state IN ('needs_input', 'awaiting_approval', 'unknown_ats')"
    ).fetchone()[0]

    # needs_attention: unactioned emails that require candidate review
    try:
        needs_attention = conn.execute(
            "SELECT COUNT(*) FROM email_log WHERE category IN ('follow_up_needed', 'unknown') AND actioned = 0"
        ).fetchone()[0]
    except Exception:
        needs_attention = 0

    try:
        review_count = conn.execute(
            "SELECT COUNT(*) FROM review_queue"
            " WHERE status = 'pending'"
            " AND type != 'outreach_contact'"
            " AND LOWER(json_extract(payload_original, '$.to')) IS NOT"
            " LOWER((SELECT json_extract(data_json, '$.email') FROM candidate_profile WHERE id = 1))"
        ).fetchone()[0]
    except Exception:
        review_count = 0

    try:
        outreach_replies = conn.execute(
            "SELECT COUNT(*) FROM outreach_log WHERE status = 'replied'"
        ).fetchone()[0]
    except Exception:
        outreach_replies = 0

    responses = interviews + offers + rejections + outreach_replies
    response_rate = round(responses / applied, 4) if applied else 0.0

    # Profile completeness warnings — surfaced as banner alerts in the dashboard
    profile_warnings: list[str] = []
    try:
        row = conn.execute(
            "SELECT data_json FROM candidate_profile LIMIT 1"
        ).fetchone()
        if row is None:
            profile_warnings.append("skills_not_configured")
        else:
            data = json.loads(row["data_json"] or "{}")
            if not data.get("skills") and not data.get("roles"):
                profile_warnings.append("skills_not_configured")
    except Exception:
        pass  # table may not exist yet

    # ── 7a: Funnel over time (last 8 ISO weeks) ──────────────────────────────
    funnel_over_time: list[dict] = []
    try:
        disc_rows = conn.execute(
            f"""
            SELECT strftime('%Y-W%W', discovered_at) as week, COUNT(*) as discovered
            FROM jobs {_xs0}
            GROUP BY week
            ORDER BY week DESC
            LIMIT 8
            """,
            _xp,
        ).fetchall()
        applied_rows = conn.execute(
            f"""
            SELECT strftime('%Y-W%W', a.applied_at) as week, COUNT(*) as applied
            FROM applications a
            JOIN jobs j ON a.job_id = j.id
            WHERE (
                a.state IN ('submitted', 'interview_scheduled', 'assessment_sent', 'offer_received')
                OR (a.state = 'rejected' AND a.applied_at IS NOT NULL)
            )
            {_xs_j}
            GROUP BY week
            ORDER BY week DESC
            LIMIT 8
            """,
            _xp,
        ).fetchall()
        disc_map = {r["week"]: r["discovered"] for r in disc_rows}
        appl_map = {r["week"]: r["applied"] for r in applied_rows}
        all_weeks = sorted(set(disc_map) | set(appl_map))[-8:]
        funnel_over_time = [
            {"week": w, "discovered": disc_map.get(w, 0), "applied": appl_map.get(w, 0)}
            for w in all_weeks
        ]
    except Exception:
        pass

    # ── 7b: By source ─────────────────────────────────────────────────────────
    # Metric: contribution to the qualifying pool (score >= min_match_score AND active).
    # A source with zero qualifying jobs is producing pure noise regardless of volume.
    by_source: list[dict] = []
    try:
        rows = conn.execute(
            f"""
            SELECT
                source,
                COUNT(*) as total,
                COUNT(CASE WHEN score >= ? AND status = 'active' THEN 1 END) as qualifying
            FROM jobs
            GROUP BY source
            ORDER BY qualifying DESC, total DESC
            """,
            [min_score],
        ).fetchall()
        total_qualifying = sum(
            r["qualifying"] for r in rows
            if r["source"] not in _disabled_sources
        ) or 1  # avoid div-by-zero
        by_source = [
            {
                "source": r["source"],
                "total": r["total"],
                "qualifying": r["qualifying"],
                "pct": round(r["qualifying"] / total_qualifying * 100, 1),
            }
            for r in rows
            if r["source"] not in _disabled_sources
        ][:10]
    except Exception:
        pass

    # ── 2.3f: By Role Type ───────────────────────────────────────────────────
    by_role_type: list[dict] = []
    try:
        rows = conn.execute(
            f"""
            SELECT COALESCE(role_type, 'unknown') as role_type,
                   COUNT(*) as count,
                   ROUND(AVG(score), 3) as avg_score
            FROM jobs
            WHERE status != 'disqualified' {_xs}
            GROUP BY role_type
            ORDER BY count DESC
            """,
            _xp,
        ).fetchall()
        by_role_type = [
            {"role_type": r["role_type"], "count": r["count"], "avg_score": r["avg_score"]}
            for r in rows
        ]
    except Exception:
        pass

    # ── 7f.4: ATS Distribution ────────────────────────────────────────────────
    ats_distribution: list[dict] = []
    try:
        _ats_rows = conn.execute(
            f"""
            SELECT COALESCE(ats_type, 'unknown') as ats_type, COUNT(*) as count
            FROM jobs {_xs0}
            GROUP BY ats_type
            ORDER BY count DESC
            LIMIT 10
            """,
            _xp,
        ).fetchall()
        total_ats = sum(r["count"] for r in _ats_rows) or 1
        ats_distribution = [
            {"ats_type": r["ats_type"], "count": r["count"], "pct": round(r["count"] / total_ats, 4)}
            for r in _ats_rows
        ]
    except Exception:
        pass

    # ── 7f.6: Score Distribution ──────────────────────────────────────────────
    score_distribution: list[dict] = []
    try:
        score_rows = conn.execute(
            f"SELECT score FROM jobs WHERE score IS NOT NULL {_xs}", _xp
        ).fetchall()
        buckets: dict[str, int] = defaultdict(int)
        for r in score_rows:
            buckets[_band_label(r["score"])] += 1
        total_scored = len(score_rows) or 1
        score_distribution = [
            {"band": label, "count": buckets[label], "pct": round(buckets[label] / total_scored, 4)}
            for label, _, _ in _SCORE_BANDS
        ]
    except Exception:
        pass

    # ── 7f.7: Disqualifier Hit Rate ───────────────────────────────────────────
    disqualifier_hit_rates: list[dict] = []
    try:
        rows = conn.execute(
            f"""
            SELECT disqualify_reason, COUNT(*) as count
            FROM jobs
            WHERE status = 'disqualified' AND disqualify_reason IS NOT NULL {_xs}
            GROUP BY disqualify_reason
            ORDER BY count DESC
            """,
            _xp,
        ).fetchall()
        total_disq = sum(r["count"] for r in rows) or 1
        # normalise: "company_blacklisted: reason" → "company_blacklisted"
        signal_counts: dict[str, int] = defaultdict(int)
        for r in rows:
            key = r["disqualify_reason"].split(":")[0].strip()
            signal_counts[key] += r["count"]
        disqualifier_hit_rates = [
            {"signal": k, "count": v, "pct": round(v / total_disq, 4)}
            for k, v in sorted(signal_counts.items(), key=lambda x: -x[1])
        ][:5]
    except Exception:
        pass

    # ── 7f.8: Score Band vs. Application Rate ─────────────────────────────────
    score_band_stats: list[dict] = []
    try:
        rows = conn.execute(
            f"""
            SELECT j.id, j.score,
                   COUNT(a.id) as applied,
                   SUM(CASE WHEN a.state IN ('interview_scheduled', 'offer_received') THEN 1 ELSE 0 END) as responses
            FROM jobs j
            LEFT JOIN applications a ON a.job_id = j.id
                AND (
                    a.state IN ('submitted', 'interview_scheduled', 'assessment_sent', 'offer_received')
                    OR (a.state = 'rejected' AND a.applied_at IS NOT NULL)
                )
            WHERE j.score IS NOT NULL {_xs_j}
            GROUP BY j.id
            """,
            _xp,
        ).fetchall()
        band_totals: dict[str, dict] = {
            label: {"total_jobs": 0, "applied": 0, "responses": 0}
            for label, _, _ in _SCORE_BANDS
        }
        for r in rows:
            b = _band_label(r["score"])
            band_totals[b]["total_jobs"] += 1
            band_totals[b]["applied"] += r["applied"]
            band_totals[b]["responses"] += r["responses"]
        score_band_stats = []
        for label, _, _ in _SCORE_BANDS:
            bt = band_totals[label]
            total = bt["total_jobs"] or 1
            appl = bt["applied"]
            resp = bt["responses"]
            score_band_stats.append({
                "band": label,
                "total_jobs": bt["total_jobs"],
                "applied": appl,
                "applied_pct": round(appl / total, 4),
                "responses": resp,
                "response_pct": round(resp / appl, 4) if appl else 0.0,
            })
    except Exception:
        pass

    # ── Salary distribution (in candidate's currency) ────────────────────────
    salary_distribution: dict | None = None
    try:
        # Fetch candidate's preferred currency
        cand_currency: str | None = None
        profile_row = conn.execute(
            "SELECT data_json FROM candidate_profile LIMIT 1"
        ).fetchone()
        if profile_row:
            cand_currency = (json.loads(profile_row["data_json"] or "{}").get("salary_currency") or "").upper() or None

        salary_rows = conn.execute(
            f"""
            SELECT salary_min, salary_max, salary_period,
                   UPPER(COALESCE(salary_currency, '')) AS currency,
                   score
            FROM jobs
            WHERE (salary_min IS NOT NULL OR salary_max IS NOT NULL)
              AND COALESCE(salary_period, 'annual') != 'fixed'
              AND status != 'disqualified' {_xs}
            """,
            _xp,
        ).fetchall()

        total_with_salary = len(salary_rows)
        no_salary_count = conn.execute(
            f"SELECT COUNT(*) FROM jobs WHERE salary_min IS NULL AND salary_max IS NULL AND status != 'disqualified' {_xs}",
            _xp,
        ).fetchone()[0]

        if total_with_salary > 0 and cand_currency and cand_currency in _SALARY_BANDS:
            # Convert all salaries to candidate's currency and bucket
            converter = CurrencyConverter(db)
            buckets: dict[str, int] = defaultdict(int)
            score_sums: dict[str, float] = defaultdict(float)
            score_counts: dict[str, int] = defaultdict(int)
            for r in salary_rows:
                job_currency = r["currency"] or cand_currency
                annual_min = _to_annual(r["salary_min"], r["salary_period"], job_currency)
                annual_max = _to_annual(r["salary_max"], r["salary_period"], job_currency)
                vals = [v for v in (annual_min, annual_max) if v is not None]
                if not vals:
                    continue
                midpoint = sum(vals) / len(vals)
                if job_currency and job_currency != cand_currency:
                    try:
                        midpoint = converter.convert(midpoint, job_currency, cand_currency)
                    except Exception:
                        pass  # keep unconverted if rate unavailable
                band = _salary_band_label(int(midpoint), cand_currency)
                buckets[band] += 1
                if r["score"] is not None:
                    score_sums[band] += r["score"]
                    score_counts[band] += 1
            bands_order = [label for label, _, _ in _SALARY_BANDS[cand_currency]]
            salary_distribution = {
                "currency": cand_currency,
                "converted": True,
                "no_salary_count": no_salary_count,
                "bands": [
                    {
                        "band": b,
                        "count": buckets.get(b, 0),
                        "avg_score": round(score_sums[b] / score_counts[b], 3) if score_counts.get(b) else None,
                    }
                    for b in bands_order
                ],
            }
        elif total_with_salary > 0:
            # Fallback: group by source currency (no conversion), top 3 currencies
            by_cur: dict[str, list[tuple[int, float | None]]] = defaultdict(list)
            for r in salary_rows:
                cur = r["currency"] or "UNKNOWN"
                annual_min = _to_annual(r["salary_min"], r["salary_period"], cur)
                annual_max = _to_annual(r["salary_max"], r["salary_period"], cur)
                vals = [v for v in (annual_min, annual_max) if v is not None]
                if not vals:
                    continue
                by_cur[cur].append((int(sum(vals) / len(vals)), r["score"]))
            top_currencies = sorted(by_cur, key=lambda c: -len(by_cur[c]))[:3]
            series = []
            for cur in top_currencies:
                bands_def = _SALARY_BANDS.get(cur)
                if not bands_def:
                    continue
                buckets_cur: dict[str, int] = defaultdict(int)
                score_sums_cur: dict[str, float] = defaultdict(float)
                score_counts_cur: dict[str, int] = defaultdict(int)
                for v, score in by_cur[cur]:
                    bl = _salary_band_label(v, cur)
                    buckets_cur[bl] += 1
                    if score is not None:
                        score_sums_cur[bl] += score
                        score_counts_cur[bl] += 1
                series.append({
                    "currency": cur,
                    "bands": [
                        {
                            "band": b,
                            "count": buckets_cur.get(b, 0),
                            "avg_score": round(score_sums_cur[b] / score_counts_cur[b], 3) if score_counts_cur.get(b) else None,
                        }
                        for b, _, _ in bands_def
                    ],
                })
            if series:
                salary_distribution = {
                    "currency": None,
                    "converted": False,
                    "no_salary_count": no_salary_count,
                    "series": series,
                }
    except Exception:
        pass

    # ── By domain ─────────────────────────────────────────────────────────────
    by_domain: list[dict] = []
    try:
        domain_rows = conn.execute(
            f"SELECT title, domain FROM jobs WHERE title IS NOT NULL AND status != 'disqualified' {_xs}",
            _xp,
        ).fetchall()
        domain_counts: dict[str, int] = defaultdict(int)
        for r in domain_rows:
            # Use LLM-classified domain when available; fall back to regex for unscored jobs
            d = r["domain"] or _classify_domain(r["title"]) or "Other"
            domain_counts[d] += 1
        by_domain = [
            {"domain": d, "count": c}
            for d, c in sorted(domain_counts.items(), key=lambda x: -x[1])
        ][:10]
    except Exception:
        pass

    # ── Skills gap ────────────────────────────────────────────────────────────
    skills_gap: list[dict] = []
    try:
        tag_rows = conn.execute(
            f"SELECT tags FROM jobs WHERE tags IS NOT NULL AND tags != '[]' AND status != 'disqualified' {_xs}",
            _xp,
        ).fetchall()
        tag_counts: dict[str, int] = defaultdict(int)
        for r in tag_rows:
            try:
                for skill in json.loads(r["tags"]):
                    if isinstance(skill, str) and skill.strip() and len(skill) <= 40:
                        tag_counts[skill.strip().lower()] += 1
            except Exception:
                pass
        candidate_skills: set[str] = set()
        if profile_row:
            for s in (json.loads(profile_row["data_json"] or "{}").get("skills") or []):
                if isinstance(s, str):
                    candidate_skills.add(s.strip().lower())
        skills_gap = [
            {"skill": skill, "count": count, "in_profile": skill in candidate_skills}
            for skill, count in sorted(tag_counts.items(), key=lambda x: -x[1])
            if count >= 2
        ][:30]
    except Exception:
        pass

    return {
        "discovered": discovered,
        "qualifying": qualifying,
        "scored": scored,
        "qualifying_jobs": qualifying_jobs,
        "applied": applied,
        "responses": responses,
        "interviews": interviews,
        "offers": offers,
        "rejections": rejections,
        "outreach_replies": outreach_replies,
        "response_rate": response_rate,
        "blocked_count": blocked_count,
        "needs_attention": needs_attention,
        "review_count": review_count,
        "profile_warnings": profile_warnings,
        # market intelligence panels
        "funnel_over_time": funnel_over_time,
        "by_source": by_source,
        "by_role_type": by_role_type,
        "ats_distribution": ats_distribution,
        "score_distribution": score_distribution,
        "disqualifier_hit_rates": disqualifier_hit_rates,
        "score_band_stats": score_band_stats,
        "salary_distribution": salary_distribution,
        "by_domain": by_domain,
        "skills_gap": skills_gap,
    }
