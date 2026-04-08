"""Scoring schemas for Phase 2.2b."""

from __future__ import annotations

from dataclasses import dataclass, field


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
    status:        str = "active"   # "active" | "disqualified"
    disqualify_reason: str | None = None
    llm_reasoning: str | None = None   # one-sentence LLM explanation of the score

    def breakdown_as_dict(self) -> dict:
        return {
            "company_score":     self.company_score,
            "job_score":         self.job_score,
            "final_score":       self.final_score,
            "status":            self.status,
            "disqualify_reason": self.disqualify_reason,
            "llm_reasoning":     self.llm_reasoning,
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
