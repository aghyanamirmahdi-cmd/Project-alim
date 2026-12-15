"""تصحیح آزمون: درصد به روش کنکور (هر غلط یک‌سوم نمره منفی) و تحلیل به تفکیک درس، مبحث، منبع و سطح."""
from __future__ import annotations


def percent(correct: int, wrong: int, total: int, negative: bool) -> float:
    if total <= 0:
        return 0.0
    if negative:
        return round((3 * correct - wrong) / (3 * total) * 100, 1)
    return round(correct / total * 100, 1)


def _bucket():
    return {"total": 0, "correct": 0, "wrong": 0, "blank": 0}


def grade(questions: list[dict], answers: dict, *, negative: bool) -> dict:
    """questions must include 'answer'. answers: {qid: choice(1-based)}. Returns the result summary."""
    totals = _bucket()
    groups = {name: {} for name in ("subject", "topic", "source", "difficulty", "grade")}
    review = []
    for q in questions:
        choice = answers.get(q["id"])
        try:
            choice = int(choice) if choice not in (None, "", 0, "0") else None
        except (TypeError, ValueError):
            choice = None
        if choice is not None and not 1 <= choice <= len(q["options"]):
            choice = None
        status = "blank" if choice is None else ("correct" if choice == q["answer"] else "wrong")
        totals["total"] += 1
        totals[status] += 1
        for name in groups:
            label = q.get(name) or "—"
            if name == "topic":
                label = f"{q.get('subject')} › {q.get('topic') or 'سایر'}"
            b = groups[name].setdefault(label, _bucket())
            b["total"] += 1
            b[status] += 1
        review.append({"id": q["id"], "choice": choice, "answer": q["answer"], "status": status})
    for name, values in groups.items():
        for b in values.values():
            b["percent"] = percent(b["correct"], b["wrong"], b["total"], negative)
    weak = sorted((dict(b, label=label) for label, b in groups["topic"].items() if b["total"] >= 1),
                  key=lambda b: (b["percent"], -b["total"]))
    return {
        **totals,
        "percent": percent(totals["correct"], totals["wrong"], totals["total"], negative),
        "negative": negative,
        "by": {name: [dict(b, label=label) for label, b in sorted(values.items(), key=lambda kv: -kv[1]["total"])]
               for name, values in groups.items()},
        "weak_topics": [w for w in weak if w["percent"] < 50][:5],
        "strong_topics": [w for w in reversed(weak) if w["percent"] >= 70][:5],
        "review": review,
    }


def level_label(p: float) -> str:
    if p >= 80:
        return "عالی"
    if p >= 60:
        return "خیلی خوب"
    if p >= 40:
        return "خوب"
    if p >= 20:
        return "نیاز به تمرین"
    return "شروع دوباره"


def merge_history(results: list[dict]) -> list[dict]:
    """Aggregate topic performance over many attempts (for the student's strengths/weaknesses page)."""
    agg = {}
    for res in results:
        for b in (res or {}).get("by", {}).get("topic", []):
            a = agg.setdefault(b["label"], _bucket())
            for k in ("total", "correct", "wrong", "blank"):
                a[k] += b.get(k, 0)
    out = [dict(b, label=label, percent=percent(b["correct"], b["wrong"], b["total"], True)) for label, b in agg.items()]
    return sorted(out, key=lambda b: (b["percent"], -b["total"]))
