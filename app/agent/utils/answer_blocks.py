"""Serialize Markdown tables for structured answer clients, preserving text order."""
import re


def cells(line):
    line = line.strip()
    if not line.startswith("|") or not line.endswith("|"):
        return []
    return [cell.strip().replace(r"\|", "|") for cell in re.split(r"(?<!\\)\|", line[1:-1])]


def answer_blocks(text):
    blocks = []
    paragraph = []

    def flush():
        body = "\n".join(paragraph).strip()
        if body:
            blocks.append({"type": "markdown", "text": body})
        paragraph.clear()

    lines = text.splitlines()
    i = 0
    while i < len(lines):
        header = cells(lines[i])
        divider = cells(lines[i + 1]) if header and i + 1 < len(lines) else []
        if not divider or len(header) != len(divider) or not all(
            re.fullmatch(r":?-{3,}:?", cell) for cell in divider
        ):
            paragraph.append(lines[i])
            i += 1
            continue
        flush()
        i += 2
        rows = []
        while i < len(lines):
            # A source citation may follow the last row of a quoted table.
            line = re.sub(r"(?<=\|)（(?:表\s*)?\d+[.\d-]*）\s*$", "", lines[i])
            row = cells(line)
            if not row:
                break
            if len(row) < len(header):
                row += [""] * (len(header) - len(row))
            elif len(row) > len(header):
                row = row[: len(header)]
            rows.append(row)
            i += 1
        blocks.append({"type": "table", "columns": header, "rows": rows})
    flush()
    return blocks
