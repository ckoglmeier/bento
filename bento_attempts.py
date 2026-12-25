"""Format prior Bento test attempts for run reports."""
import re

_REVISION = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


def history(attempts):
    """Return a Markdown list of (revision, passed) attempts, or "" if none."""
    lines = []
    for number, entry in enumerate(attempts, 1):
        if not isinstance(entry, tuple) or len(entry) != 2:
            raise ValueError(f"malformed attempt: {entry!r}")
        revision, passed = entry
        if not isinstance(revision, str) or not _REVISION.fullmatch(revision):
            raise ValueError(f"malformed revision: {revision!r}")
        if not isinstance(passed, bool):
            raise ValueError(f"malformed result: {passed!r}")
        status = "Pass" if passed else "Fail"
        lines.append(f"{number}. {status} · `{revision}`\n")
    if not lines:
        return ""
    return "### Test attempts\n\n" + "".join(lines)
