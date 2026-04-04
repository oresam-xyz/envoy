"""Scoring schemas for Phase 2.2b."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class ScoringCandidateProfile:
    """Minimal candidate profile for Phase 2.2b.
    Replace with job_agent.candidate.profile.CandidateProfile in Phase 4a.
    """

    salary_floor:    int = 0
    salary_currency: str | None = None
    remote_ok:       bool = True
    locations:       list[str] = field(default_factory=list)


@dataclass
class SignalResult:
    name:        str
    value:       float | None   # None = data absent, signal excluded
    weight:      float          # configured weight for this signal
    contributed: bool           # False when excluded due to missing data
    note:        str | None = None  # e.g. "layoff 8 months ago"


@dataclass
class ScoringResult:
    company_score: float
    job_score:     float
    final_score:   float        # weighted blend: blend*company + (1-blend)*job
    signals:       list[SignalResult] = field(default_factory=list)
    disqualified:  bool = False
    disqualify_reason: str | None = None

    def breakdown_as_dict(self) -> dict:
        return {
            "company_score":     self.company_score,
            "job_score":         self.job_score,
            "final_score":       self.final_score,
            "disqualified":      self.disqualified,
            "disqualify_reason": self.disqualify_reason,
            "signals": [
                {
                    "name":        s.name,
                    "value":       s.value,
                    "weight":      s.weight,
                    "contributed": s.contributed,
                    "note":        s.note,
                }
                for s in self.signals
            ],
        }
