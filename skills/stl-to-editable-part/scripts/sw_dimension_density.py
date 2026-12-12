"""Audit dimension counts before approving dense native CAD parameterization."""

DIMENSION_REVIEW_THRESHOLD = 100


def review_dimension_counts(counts, *, review=None):
    """Counts are unique dimensions per scope, including driving and reference.

    This is an engineering review trigger, not a user-permission requirement or
    a maximum supported count. Unknown counts cannot receive a passed review.
    """
    if not isinstance(counts, dict) or not counts:
        raise ValueError("Supply nonempty dimension counts by scope")
    for scope, count in counts.items():
        if not isinstance(scope, str) or not scope.strip():
            raise ValueError("Dimension scopes must have names")
        if count is not None and (type(count) is not int or count < 0):
            raise ValueError("Dimension counts must be nonnegative integers or None")
    exceeded = {scope: count for scope, count in counts.items()
                if count is not None and count > DIMENSION_REVIEW_THRESHOLD}
    unknown = [scope for scope, count in counts.items() if count is None]
    needed = bool(exceeded)
    evidence = review.get("counts") if isinstance(review, dict) else None
    reviewed = (needed and not unknown and isinstance(evidence, dict)
                and evidence == counts and all(type(value) is int for value in evidence.values())
                and review.get("decision") == "retain"
                and isinstance(review.get("reason"), str) and bool(review["reason"].strip())
                and isinstance(review.get("alternatives_checked"), list)
                and bool(review["alternatives_checked"])
                and all(isinstance(item, str) and bool(item.strip())
                        for item in review["alternatives_checked"]))
    result = {"status": "pass" if not unknown and (not needed or reviewed) else "review_required",
              "threshold": DIMENSION_REVIEW_THRESHOLD, "comparison": ">",
              "counts": dict(counts), "exceeded_scopes": exceeded,
              "unknown_scopes": unknown, "necessity_review_required": needed,
              "review_completed": bool(reviewed),
              "user_confirmation_required": False}
    if reviewed:
        result["review"] = review
    return result
