"""What reading YouTube's own answers takes, wherever they are read: the client
a call says it comes from, a step down a nested answer and a piece of text."""

from __future__ import annotations


def web_context(client_version: str) -> dict:
    return {"client": {"clientName": "WEB", "clientVersion": client_version,
                       "hl": "en", "gl": "US"}}


def get_path(found, *path):
    """What lies at these keys and places, or None where the answer is not
    shaped that way."""
    for step in path:
        if isinstance(step, int):
            if not isinstance(found, list) or not -len(found) <= step < len(found):
                return None
            found = found[step]
        else:
            if not isinstance(found, dict):
                return None
            found = found.get(step)
    return found


def text_of(found) -> str:
    """A piece of text in any of the ways YouTube writes one."""
    if isinstance(found, str):
        return found
    if not isinstance(found, dict):
        return ""
    if "content" in found:
        return str(found["content"] or "")
    if "simpleText" in found:
        return str(found["simpleText"] or "")
    return "".join(str(run.get("text") or "") for run in found.get("runs") or []
                   if isinstance(run, dict))
