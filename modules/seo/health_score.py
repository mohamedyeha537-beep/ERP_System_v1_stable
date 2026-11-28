"""حساب Health Score حتمي لآخر Internal SEO Scan ناجح."""
from __future__ import annotations

from typing import Any

# أوزان الخصم لكل مشكلة مفتوحة (حتمي — ليس AI)
SEVERITY_PENALTY = {
    "critical": 25,
    "high": 12,
    "medium": 5,
    "low": 2,
}

# قائمة الفحوصات الثابتة لحساب Passed
CHECK_TYPES = (
    "http_status",
    "missing_title",
    "missing_description",
    "missing_h1",
    "canonical_mismatch",
    "robots_meta",
    "missing_og",
    "invalid_schema",
    "image_alt",
    "broken_internal_link",
    "sitemap_inclusion",
    "indexability",
)


def score_from_severity_counts(severity_counts: dict[str, int]) -> int:
    """درجة صفحة أو مجموعة من 0..100."""
    score = 100
    for sev, penalty in SEVERITY_PENALTY.items():
        score -= int(severity_counts.get(sev, 0) or 0) * penalty
    return max(0, min(100, score))


def aggregate_health(
    *,
    pages_scanned: int,
    severity_counts: dict[str, int],
    issue_types_present: set[str],
    indexable_pages: int,
    noindex_pages: int,
) -> dict[str, Any]:
    """ملخص صحة من نتائج scan واحد."""
    overall = score_from_severity_counts(severity_counts)
    failed = {t for t in CHECK_TYPES if t in issue_types_present}
    # broken_internal_link قد يتكرر — نعدّه فاحصاً واحداً فاشلاً إن وُجد
    passed = len(CHECK_TYPES) - len(failed)
    return {
        "overall_score": overall,
        "severity_counts": {
            "critical": int(severity_counts.get("critical", 0) or 0),
            "high": int(severity_counts.get("high", 0) or 0),
            "medium": int(severity_counts.get("medium", 0) or 0),
            "low": int(severity_counts.get("low", 0) or 0),
        },
        "passed_checks": passed,
        "total_checks": len(CHECK_TYPES),
        "pages_scanned": pages_scanned,
        "indexable_pages": indexable_pages,
        "noindex_pages": noindex_pages,
        "missing_title": "missing_title" in issue_types_present,
        "missing_description": "missing_description" in issue_types_present,
        "canonical_problems": "canonical_mismatch" in issue_types_present,
        "schema_problems": "invalid_schema" in issue_types_present,
        "broken_internal_links": "broken_internal_link" in issue_types_present,
        "formula": (
            "start=100; −critical×25 −high×12 −medium×5 −low×2; floor 0; "
            "scope=last successful internal_scanner crawl only"
        ),
    }


def page_score_from_issues(issues: list[Any]) -> int:
    counts: dict[str, int] = {"critical": 0, "high": 0, "medium": 0, "low": 0}
    for iss in issues:
        sev = (getattr(iss, "severity", None) or "medium").lower()
        if sev not in counts:
            sev = "medium"
        counts[sev] += 1
    return score_from_severity_counts(counts)
