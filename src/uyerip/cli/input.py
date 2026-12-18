import sys
from collections.abc import Sequence
from pathlib import Path

from uyerip.services.errors import InvalidInputError
from uyerip.services.models import ItemKind, ItemRef
from uyerip.services.refs import parse_refs
from uyerip.utils.stdin import read_stdin_if_piped

STDIN_FILE = "-"


def collect_refs(
    refs: Sequence[str] | None, input_file: Path | None, default_kind: ItemKind | None
) -> list[ItemRef]:
    """Parse references from arguments, a file (`-` for stdin), or piped stdin, in that order.

    Arguments and a file are read together; stdin is read only when neither is given.
    """
    lines = list(refs or ())
    if input_file is not None:
        lines.extend(_read_lines(input_file))
    if not lines:
        piped = read_stdin_if_piped()
        lines = [] if piped is None else piped.splitlines()

    parsed = parse_refs(lines, default_kind)
    if not parsed:
        raise InvalidInputError("No references given: pass them as arguments, -i FILE, or stdin")
    return parsed


def _read_lines(path: Path) -> list[str]:
    path = path.expanduser()
    if str(path) == STDIN_FILE:
        return sys.stdin.read().splitlines()
    try:
        return path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as error:
        raise InvalidInputError(f"Cannot read {path}: {error}") from error
