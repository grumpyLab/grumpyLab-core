"""The lines of a unit's run, from `journalctl --all --output=json --output-fields=MESSAGE,CONTAINER_NAME`."""

import json
import re

# What Podman says of the container itself: "… container create <64 digits> (image=…".
ABOUT_THE_CONTAINER = re.compile(r" (container|image) [a-z]+ [0-9a-f]{64} ")


def _text(value):
    """A field as journalctl gives it: a text, a list of bytes when something in it can't be printed, or null when it is too long."""
    if value is None:
        return "(a line that journalctl didn't give)"
    if isinstance(value, list):
        if all(isinstance(one, int) for one in value):
            return bytes(value).decode(errors="replace")
        return "\n".join(map(_text, value))
    return str(value)


def journal_lines(lines):
    """What the container writes is there twice, from the unit and from Podman's own log, with a line break at its end: Podman's is
    shown only where the unit has none. Podman's lines about the container are left out."""
    entries = [json.loads(line) for line in lines]
    said = [("CONTAINER_NAME" in entry, _text(entry.get("MESSAGE", ""))) for entry in entries]
    from_the_unit = {text.rstrip("\n") for by_podman, text in said if not by_podman}
    return [text.strip() for by_podman, text in said
            if not (by_podman and text.rstrip("\n") in from_the_unit) and not ABOUT_THE_CONTAINER.search(text)]


class FilterModule:
    def filters(self):
        return {"journal_lines": journal_lines}
