"""GET /api/overview — KPI summary counts + market intelligence panels."""

import json
from collections import defaultdict

from fastapi import APIRouter, Depends

from envoy.database.tracker import DatabaseTracker
from ..deps import get_db

router = APIRouter()

_SCORE_BANDS = [
    ("<0.5", 0.0, 0.5),
    ("0.5–0.6", 0.5, 0.6),
    ("0.6–0.7", 0.6, 0.7),
    ("0.7–0.8", 0.7, 0.8),
    ("0.8+", 0.8, 1.01),
]


def _band_label(score: float) -> str:
    for label, lo, hi in _SCORE_BANDS:
        if lo <= score < hi:
            return label
    return "0.8+"


@router.get("")
async def get_overview(db: DatabaseTracker = Depends(get_db)):
    conn = db._conn

    discovered = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
    applied = conn.execute(
        "SELECT COUNT(*) FROM applications WHERE state NOT IN ('pending', 'form_fetched', 'needs_input', 'ready_to_submit')"
    ).fetchone()[0]
    interviews = conn.execute(
        "SELECT COUNT(*) FROM applications WHERE state = 'interview_scheduled'"
    ).fetchone()[0]
    offers = conn.execute(
        "SELECT COUNT(*) FROM applications WHERE state = 'offer_received'"
    ).fetchone()[0]
    rejections = conn.execute(
        "SELECT COUNT(*) FROM applications WHERE state = 'rejected'"
    ).fetchone()[0]
    blocked_count = conn.execute(
        "SELECT COUNT(*) FROM applications WHERE state = 'needs_input'"
    ).fetchone()[0]

    # needs_attention: unactioned emails that require candidate review
    try:
        needs_attention = conn.execute(
            "SELECT COUNT(*) FROM email_log WHERE category IN ('follow_up_needed', 'unknown') AND actioned = 0"
        ).fetchone()[0]
    except Exception:
        needs_attention = 0

    responses = interviews + offers  # backwards compat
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
        disc_rows = conn.execute("""
            SELECT strftime('%Y-W%W', discovered_at) as week, COUNT(*) as discovered
            FROM jobs
            GROUP BY week
            ORDER BY week DESC
            LIMIT 8
        """).fetchall()
        applied_rows = conn.execute("""
            SELECT strftime('%Y-W%W', applied_at) as week, COUNT(*) as applied
            FROM applications
            WHERE applied_at IS NOT NULL
            GROUP BY week
            ORDER BY week DESC
            LIMIT 8
        """).fetchall()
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
    by_source: list[dict] = []
    try:
        rows = conn.execute("""
            SELECT source, COUNT(*) as count, ROUND(AVG(score), 3) as avg_score
            FROM jobs
            GROUP BY source
            ORDER BY count DESC
        """).fetchall()
        by_source = [
            {"source": r["source"], "count": r["count"], "avg_score": r["avg_score"]}
            for r in rows
        ]
    except Exception:
        pass

    # ── 2.3f: By Role Type ───────────────────────────────────────────────────
    by_role_type: list[dict] = []
    try:
        rows = conn.execute("""
            SELECT COALESCE(role_type, 'unknown') as role_type,
                   COUNT(*) as count,
                   ROUND(AVG(score), 3) as avg_score
            FROM jobs
            GROUP BY role_type
            ORDER BY count DESC
        """).fetchall()
        by_role_type = [
            {"role_type": r["role_type"], "count": r["count"], "avg_score": r["avg_score"]}
            for r in rows
        ]
    except Exception:
        pass

    # ── 7f.4: ATS Distribution ────────────────────────────────────────────────
    ats_distribution: list[dict] = []
    try:
        rows = conn.execute("""
            SELECT COALESCE(ats_type, 'unknown') as ats_type, COUNT(*) as count
            FROM jobs
            GROUP BY ats_type
            ORDER BY count DESC
            LIMIT 10
        """).fetchall()
        total_ats = sum(r["count"] for r in rows) or 1
        ats_distribution = [
            {"ats_type": r["ats_type"], "count": r["count"], "pct": round(r["count"] / total_ats, 4)}
            for r in rows
        ]
    except Exception:
        pass

    # ── 7f.6: Score Distribution ──────────────────────────────────────────────
    score_distribution: list[dict] = []
    try:
        score_rows = conn.execute(
            "SELECT score FROM jobs WHERE score IS NOT NULL"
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
        rows = conn.execute("""
            SELECT disqualify_reason, COUNT(*) as count
            FROM jobs
            WHERE status = 'disqualified' AND disqualify_reason IS NOT NULL
            GROUP BY disqualify_reason
            ORDER BY count DESC
        """).fetchall()
        total_disq = sum(r["count"] for r in rows) or 1
        # normalise: "company_blacklisted: reason" → "company_blacklisted"
        signal_counts: dict[str, int] = defaultdict(int)
        for r in rows:
            key = r["disqualify_reason"].split(":")[0].strip()
            signal_counts[key] += r["count"]
        disqualifier_hit_rates = [
            {"signal": k, "count": v, "pct": round(v / total_disq, 4)}
            for k, v in sorted(signal_counts.items(), key=lambda x: -x[1])
        ]
    except Exception:
        pass

    # ── 7f.8: Score Band vs. Application Rate ─────────────────────────────────
    score_band_stats: list[dict] = []
    try:
        rows = conn.execute("""
            SELECT j.id, j.score,
                   COUNT(a.id) as applied,
                   SUM(CASE WHEN a.state IN ('interview_scheduled', 'offer_received') THEN 1 ELSE 0 END) as responses
            FROM jobs j
            LEFT JOIN applications a ON a.job_id = j.id
                AND a.state NOT IN ('pending', 'form_fetched', 'needs_input', 'ready_to_submit', 'awaiting_approval')
            WHERE j.score IS NOT NULL
            GROUP BY j.id
        """).fetchall()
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

    return {
        "discovered": discovered,
        "applied": applied,
        "responses": responses,
        "interviews": interviews,
        "offers": offers,
        "rejections": rejections,
        "response_rate": response_rate,
        "blocked_count": blocked_count,
        "needs_attention": needs_attention,
        "profile_warnings": profile_warnings,
        # market intelligence panels
        "funnel_over_time": funnel_over_time,
        "by_source": by_source,
        "by_role_type": by_role_type,
        "ats_distribution": ats_distribution,
        "score_distribution": score_distribution,
        "disqualifier_hit_rates": disqualifier_hit_rates,
        "score_band_stats": score_band_stats,
    }
