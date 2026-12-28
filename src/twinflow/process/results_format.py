"""Number formatting for process reports and evidence."""


def money(x: float, *, cents_under: float = 100) -> str:
    """$1,500 or $0.25: cents only for small amounts that have them."""
    if abs(x) < cents_under and round(x, 2) != round(x):
        return f"${abs(x):,.2f}"
    return f"${round(abs(x)):,}"


def num(x: float) -> str:
    """A plain number: 1 decimal under 10, whole above."""
    if abs(x) >= 10 or round(x, 1) == round(x):
        return f"{round(x):,}"
    return f"{x:.1f}"


def pct(x: float) -> str:
    return f"{x * 100:.0f}%" if x * 100 >= 1 or x == 0 else f"{x * 100:.1f}%"


def r2(x: float) -> float:
    return round(x + 0.0, 2)
