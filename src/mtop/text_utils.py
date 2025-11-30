from typing import List
import textwrap


def wrap_text(text: str, width: int) -> List[str]:
    """Wrap text using textwrap module."""
    if not text:
        return [""]
    return textwrap.wrap(
        text, width=width, break_long_words=True, break_on_hyphens=True
    )


def truncate_text(text: str, width: int) -> str:
    """Truncate text to fit within width, adding ellipsis if needed."""
    if len(text) <= width:
        return text
    return text[: width - 3] + "..."
