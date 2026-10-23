from typing import List
import textwrap


def wrap_text(text: str, width: int) -> List[str]:
    """Wrap text using textwrap module."""
    if not text:
        return [""]
    return textwrap.wrap(
        text, width=width, break_long_words=True, break_on_hyphens=True
    )


def wrap_instance_type(text: str, width: int) -> List[str]:
    splited = text.split(".")
    output = [splited[0]]
    for piece in splited[1:]:
        if len(output[-1]) + len(piece) + 1 <= width:
            output[-1] = output[-1] + "." + piece
        else:
            output.append(piece)
    return output


def wrap_hyphenated(text: str, width: int) -> List[str]:
    """Wrap on hyphens without dropping characters (full job names)."""
    if not text:
        return [""]
    width = max(1, width)
    parts = text.split("-")
    lines = [parts[0]]
    for piece in parts[1:]:
        candidate = f"{lines[-1]}-{piece}" if lines[-1] else piece
        if len(candidate) <= width:
            lines[-1] = candidate
        else:
            lines.append(piece)
    out: List[str] = []
    for line in lines:
        if not line:
            continue
        while len(line) > width:
            out.append(line[:width])
            line = line[width:]
        out.append(line)
    return out or [""]


def truncate_text(text: str, width: int) -> str:
    """Truncate text to fit within width, adding ellipsis if needed."""
    if len(text) <= width:
        return text
    return text[: width - 3] + "..."
