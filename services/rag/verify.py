"""Grounding check: every value in an answer must appear in the sources it was given.

The chat model can copy a part number, setting or measurement wrongly, or invent
one. After generation, pull the checkable values out of the answer (tokens that
contain a digit: model codes, numbers, versions, terminal names) and look each
one up in the text of the retrieved sources. Values found nowhere are listed
under the answer so the reader knows which ones to check by hand.

This is a lexical check: it catches values that are not in the sources, not
values that are in the sources but attached to the wrong thing.
"""
import re

# A token worth checking contains at least one digit: 24, 0.5, M8, X4, AX.Z1, ABC-1234-X.
_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9.\-/_]*[A-Za-z0-9]|\d")
_CITATION = re.compile(r"\[\d+(?:\s*,\s*\d+)*\]")
_FOOTER = "\n\n---\n**Sources**"


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).lower()


def _compact(text: str) -> str:
    """Drop separators so '24 V', '24V' and 'ABC 1234' match 'ABC-1234'."""
    return re.sub(r"[\s\-_/]", "", text.lower())


def checkable_values(answer: str) -> list[str]:
    body = _CITATION.sub(" ", answer.split(_FOOTER)[0])
    body = re.sub(r"`", " ", body)
    seen, values = set(), []
    for tok in _TOKEN.findall(body):
        tok = tok.strip(".-/_")
        if not any(c.isdigit() for c in tok):
            continue
        if len(tok) < 2 and not tok.isdigit():
            continue
        # Single small integers ("step 1", "2 drives") are too common to be meaningful.
        if tok.isdigit() and len(tok) == 1:
            continue
        key = tok.lower()
        if key not in seen:
            seen.add(key)
            values.append(tok)
    return values


def unsupported(answer: str, sources: list[str]) -> list[str]:
    """Values in the answer that occur in none of the sources."""
    joined = _norm("\n".join(sources))
    compact = _compact(joined)
    missing = []
    for v in checkable_values(answer):
        if v.lower() in joined or _compact(v) in compact:
            continue
        missing.append(v)
    return missing


def footer(answer: str, sources: list[str]) -> str:
    """Markdown note appended after the answer; empty when there is nothing to check."""
    if not sources:
        return ""
    values = checkable_values(answer)
    if not values:
        return ""
    missing = unsupported(answer, sources)
    if not missing:
        return f"\n\n**Check:** all {len(values)} values in this answer appear in the sources."
    shown = ", ".join(f"`{v}`" for v in missing[:15])
    more = f" and {len(missing) - 15} more" if len(missing) > 15 else ""
    return (f"\n\n**Check:** {len(missing)} of {len(values)} values are not in the sources "
            f"and may be wrong: {shown}{more}.")
