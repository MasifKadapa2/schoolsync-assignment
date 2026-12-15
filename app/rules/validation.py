"""Rules that look at the whole design rather than one field. Each problem becomes a 422.

Used twice: when a suggestion arrives, and again after a person's approval overrides are merged,
because an override can break a rule (for example, changing a column to a date without a format).
"""

from app.rules.model import DATE_FORMATS, Design


def design_problems(design: Design) -> list[str]:
    """Every rule the design breaks, as messages a person can act on. Empty means valid."""
    problems = []
    names = [c.source_name for c in design.columns]
    meanings = [c.meaning for c in design.columns]

    for name in sorted({n for n in names if names.count(n) > 1}):
        problems.append(f"Column {name!r} appears more than once; each raw column may appear once.")
    for meaning in sorted({m for m in meanings if meanings.count(m) > 1}):
        problems.append(f"Meaning {meaning!r} is used by more than one column; clean tables name columns by meaning.")
    for column in design.columns:
        if column.type == "date" and column.format not in DATE_FORMATS:
            got = "no format" if column.format is None else f"format {column.format!r}"
            problems.append(
                f"Column {column.source_name!r} is a date but has {got}; use one of {', '.join(DATE_FORMATS)}."
            )
    return problems
