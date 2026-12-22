"""Field-level coverage (not a probability of correctness).
Separate completeness from evidence reliability and retrieval quality.
"""
from .models import Company


def field_coverage(company: Company) -> dict:
    counts = {
        "overview_sentences": (2 if company.overview else len({
            fragment.kind for fragment in company.overview_fragments
        }), 2),
        "target_audience": (int(company.target_audience is not None), 1),
        "public_contacts": (int(bool(company.contacts)), 1),
        "current_leadership": (int(any(
            leader.relationship == "current" and bool(leader.role)
            for leader in company.leadership
        )), 1),
    }
    fields = {key: {"found": min(found, total), "expected": total,
                    "coverage": min(found, total) / total}
              for key, (found, total) in counts.items()}
    return {
        "core_coverage": round(sum(f["coverage"] for f in fields.values()) / len(fields), 4),
        "fields": fields,
        "leadership": {
            "total_found": len(company.leadership),
            "with_role": sum(bool(item.role) for item in company.leadership),
            "current_with_role": sum(item.relationship == "current" and bool(item.role)
                                     for item in company.leadership),
            "with_verified_linkedin": sum(item.linkedin is not None and item.linkedin_status == "verified"
                                          for item in company.leadership),
        },
        "source_quality": "not_evaluated",
        "interpretation": "Field availability only; not a calibrated fact-accuracy score.",
    }
