"""Explainable 5-Factor Weighted Urgency Scoring Algorithm for resQ+.

Default configurable weights (must sum to 100%):
    - Severity (S):                          30%
    - Number of casualties / affected (P):   25%
    - Time sensitivity (T):                  20%
    - Incident escalation risk (R):          15%
    - Vulnerability of affected people (V):  10%

Formula:
    U = wS * S + wP * P + wT * T + wR * R + wV * V

Each input factor is normalized to a 0-100 scale.
Priority classification:
    - 80-100: Critical
    - 60-79:  High
    - 40-59:  Medium
    - 0-39:   Low
"""

import math
from typing import Dict, List, Tuple

DEFAULT_WEIGHTS = {
    "severity": 30.0,
    "peopleAffected": 25.0,
    "timeSensitivity": 20.0,
    "riskLevel": 15.0,
    "vulnerability": 10.0,
}

REQUIRED_WEIGHT_KEYS = [
    "severity",
    "peopleAffected",
    "timeSensitivity",
    "riskLevel",
    "vulnerability",
]

SEVERITY_LEVEL_SCORES: Dict[str, float] = {
    "Low": 25.0,
    "Medium": 52.0,
    "High": 78.0,
    "Critical": 100.0,
}

TIME_SENSITIVITY_SCORES: Dict[str, float] = {
    "Low": 25.0,
    "Moderate": 52.0,
    "Medium": 52.0,
    "High": 78.0,
    "Immediate": 100.0,
    "Critical": 100.0,
}

RISK_LEVEL_SCORES: Dict[str, float] = {
    "Low": 22.0,
    "Medium": 50.0,
    "High": 76.0,
    "Critical": 100.0,
}

VULNERABILITY_SCORES: Dict[str, float] = {
    "Low": 25.0,
    "Moderate": 50.0,
    "Medium": 50.0,
    "High": 78.0,
    "Critical": 100.0,
}


def normalize_weights(weights: Dict[str, float]) -> Dict[str, float]:
    """Normalize arbitrary non-negative weights so they sum to exactly 100.0%."""
    raw = {}
    for k in REQUIRED_WEIGHT_KEYS:
        val = float(weights.get(k, DEFAULT_WEIGHTS[k]))
        if val < 0:
            raise ValueError(f"Weight '{k}' cannot be negative.")
        raw[k] = val
    total = sum(raw.values())
    if total <= 0:
        raise ValueError("At least one scoring weight must be greater than zero.")
    norm = {k: round((v / total) * 100.0, 2) for k, v in raw.items()}
    diff = round(100.0 - sum(norm.values()), 2)
    norm["severity"] = round(norm["severity"] + diff, 2)
    return norm


def validate_weights(weights: Dict[str, float]) -> Tuple[bool, str]:
    """Ensure all five weights are non-negative numbers summing to 100%."""
    values = []
    for key in REQUIRED_WEIGHT_KEYS:
        if key not in weights:
            return False, f"Missing required weight field: {key}"
        try:
            val = float(weights[key])
        except (TypeError, ValueError):
            return False, f"Weight '{key}' must be a valid number."
        if val < 0 or val > 100:
            return False, f"Weight '{key}' must be between 0 and 100."
        values.append(val)

    total = round(sum(values), 2)
    if abs(total - 100.0) > 0.05:
        return False, f"Scoring weights must total exactly 100%. Current total is {total}%."
    return True, "Valid weights."


def normalize_people_affected(count: int) -> float:
    """Normalize affected population / casualties count to a 0-100 scale via log curve."""
    count = max(0, int(count))
    if count == 0:
        return 0.0
    score = (math.log10(count + 1) / math.log10(85)) * 100.0
    return round(min(100.0, max(10.0, score)), 1)


def normalize_severity(severity_level: str, severity_score_input: float = None) -> float:
    if severity_score_input is not None:
        return round(min(100.0, max(0.0, float(severity_score_input))), 1)
    return SEVERITY_LEVEL_SCORES.get(severity_level, 52.0)


def classify_priority(score: float) -> str:
    """Classify 0-100 urgency score into operational priority tier."""
    if score >= 80.0:
        return "Critical"
    if score >= 60.0:
        return "High"
    if score >= 40.0:
        return "Medium"
    return "Low"


def calculate_urgency(
    severity_level: str,
    people_affected: int,
    time_sensitivity: str,
    risk_level: str,
    vulnerability_level: str = "Moderate",
    weights: Dict[str, float] = None,
    severity_score_input: float = None,
) -> Dict:
    """Compute urgency score (0-100), priority category, and 5-factor breakdown."""
    if weights is None:
        w = dict(DEFAULT_WEIGHTS)
    else:
        w = dict(weights)
        # Gracefully tolerate legacy 4-key dict in callers by filling vulnerability=0
        if "vulnerability" not in w:
            w["vulnerability"] = 0.0

    is_valid, msg = validate_weights(w)
    if not is_valid:
        raise ValueError(msg)

    s_norm = normalize_severity(severity_level, severity_score_input)
    p_norm = normalize_people_affected(people_affected)
    t_norm = TIME_SENSITIVITY_SCORES.get(time_sensitivity, 52.0)
    r_norm = RISK_LEVEL_SCORES.get(risk_level, 50.0)
    v_norm = VULNERABILITY_SCORES.get(vulnerability_level, 50.0)

    ws = float(w["severity"]) / 100.0
    wp = float(w["peopleAffected"]) / 100.0
    wt = float(w["timeSensitivity"]) / 100.0
    wr = float(w["riskLevel"]) / 100.0
    wv = float(w["vulnerability"]) / 100.0

    s_contrib = round(s_norm * ws, 2)
    p_contrib = round(p_norm * wp, 2)
    t_contrib = round(t_norm * wt, 2)
    r_contrib = round(r_norm * wr, 2)
    v_contrib = round(v_norm * wv, 2)

    urgency_score = round(
        min(100.0, max(0.0, s_contrib + p_contrib + t_contrib + r_contrib + v_contrib)), 1
    )
    priority = classify_priority(urgency_score)

    breakdown: List[Dict] = [
        {
            "key": "severity",
            "label": "Severity",
            "rawValue": severity_level,
            "normalizedScore": s_norm,
            "weight": float(w["severity"]),
            "contribution": s_contrib,
        },
        {
            "key": "peopleAffected",
            "label": "Casualties / Affected",
            "rawValue": f"{people_affected} people",
            "normalizedScore": p_norm,
            "weight": float(w["peopleAffected"]),
            "contribution": p_contrib,
        },
        {
            "key": "timeSensitivity",
            "label": "Time Sensitivity",
            "rawValue": time_sensitivity,
            "normalizedScore": t_norm,
            "weight": float(w["timeSensitivity"]),
            "contribution": t_contrib,
        },
        {
            "key": "riskLevel",
            "label": "Escalation Risk",
            "rawValue": risk_level,
            "normalizedScore": r_norm,
            "weight": float(w["riskLevel"]),
            "contribution": r_contrib,
        },
        {
            "key": "vulnerability",
            "label": "Vulnerability",
            "rawValue": vulnerability_level,
            "normalizedScore": v_norm,
            "weight": float(w["vulnerability"]),
            "contribution": v_contrib,
        },
    ]

    return {
        "urgencyScore": urgency_score,
        "priority": priority,
        "formula": f"U = {ws:.2f}S + {wp:.2f}P + {wt:.2f}T + {wr:.2f}R + {wv:.2f}V",
        "breakdown": breakdown,
    }
