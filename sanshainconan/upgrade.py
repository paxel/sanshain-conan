"""The upgrade command (sancon-1012): move the pinned versions of sanshain.yaml.

The file is edited as text, so comments, order and formatting stay; only the
values change. Nothing is committed: the change is a diff to review.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

# Printed once before the upgrade notices of a run and before what `upgrade` moves.
ALERT_CAT = " /\\_/\\   !\n( o.o )  !  upgrade available\n > ^ <   !"

_TOP_LEVEL_KEY = re.compile(r"^[A-Za-z_][\w-]*\s*:")
_VALUE_END = set("\"' ,}#\t")


@dataclass(frozen=True)
class UpgradeProposal:
    """A newer version a require could move to: none of its endpoints breaks in it."""

    producer: str
    version: str
    upgrade: str

    def notice(self) -> str:
        return (
            f"Sanshain: {self.producer} {self.version} -> {self.upgrade} breaks none of your endpoints. "
            "Run 'sanshain-conan upgrade' to move sanshain.yaml."
        )


@dataclass
class YamlMove:
    """A require that moves: its index in `requires`, the new version and the endpoints that move."""

    index: int
    version: str
    endpoints: list[Mapping[str, Any]] = field(default_factory=list)


def yaml_moves(plan: Sequence[Mapping[str, Any]]) -> list[YamlMove]:
    """The moves of an upgrade plan, by the index of each require."""
    moves = []
    for index, planned in enumerate(plan):
        upgrade = planned.get("upgrade")
        if isinstance(upgrade, str) and upgrade:
            moves.append(YamlMove(index, upgrade, list(planned.get("replaced") or [])))
    return moves


def _require_items(lines: list[str]) -> list[tuple[int, int]]:
    header = next(
        (i for i, line in enumerate(lines) if _TOP_LEVEL_KEY.match(line) and line.startswith("requires")),
        -1,
    )
    items: list[tuple[int, int]] = []
    if header < 0:
        return items
    item_indent = -1
    current = -1
    end = len(lines)
    for i in range(header + 1, len(lines)):
        line = lines[i]
        trimmed = line.lstrip()
        if not trimmed or trimmed.startswith("#"):
            continue
        if _TOP_LEVEL_KEY.match(line):
            end = i
            break
        if trimmed.startswith("-"):
            indent = len(line) - len(trimmed)
            if item_indent < 0:
                item_indent = indent
            if indent == item_indent:
                if current >= 0:
                    items.append((current, i))
                current = i
    if current >= 0:
        items.append((current, end))
    return items


def _value_span(line: str, key: str, old: str | None = None) -> tuple[int, int] | None:
    start_at = 0
    while True:
        at = line.find(key, start_at)
        if at < 0:
            return None
        start_at = at + len(key)
        if at > 0 and (line[at - 1].isalnum() or line[at - 1] == "_"):
            continue
        rest = line[start_at:].lstrip()
        if not rest.startswith(":"):
            continue
        value = rest[1:].lstrip()
        if value[:1] in ('"', "'"):
            value = value[1:]
        start = len(line) - len(value)
        if old is not None:
            if not value.startswith(old):
                continue
            following = value[len(old) : len(old) + 1]
            if following and following not in _VALUE_END:
                continue
            length = len(old)
        else:
            length = next((i for i, c in enumerate(value) if c in _VALUE_END), len(value))
        if length == 0:
            continue
        return start, start + length


def _replace_value(
    lines: list[str], first: int, last: int, key: str, value: str, old: str | None = None
) -> int:
    for i in range(first, last):
        if _is_comment(lines[i]):
            continue
        span = _value_span(lines[i], key, old)
        if span:
            lines[i] = lines[i][: span[0]] + value + lines[i][span[1] :]
            return i
    what = f"{key} {old}" if old else key
    raise ValueError(f"{what} is not in require {lines[first].strip()}")


def _is_comment(line: str) -> bool:
    return line.lstrip().startswith("#")


def _is_entry(line: str) -> bool:
    return line.lstrip().startswith("-")


def _endpoint_method(
    lines: list[str], first: int, last: int, at: int, path_start: int
) -> tuple[int, int, int] | None:
    """The method of the endpoint whose path starts at `path_start` on line `at`: within the same
    braces on a flow-style line, else within the same list entry."""
    line = lines[at]
    opening = line.rfind("{", 0, path_start)
    if opening >= 0:
        closing = line.find("}", path_start)
        span = _value_span(line[opening : closing if closing >= 0 else len(line)], "method")
        return (at, opening + span[0], opening + span[1]) if span else None
    entry_start = next((j for j in range(at, first - 1, -1) if _is_entry(lines[j])), first)
    entry_end = next((j for j in range(at + 1, last) if _is_entry(lines[j])), last)
    for j in range(entry_start, entry_end):
        if _is_comment(lines[j]):
            continue
        span = _value_span(lines[j], "method")
        if span:
            return j, span[0], span[1]
    return None


def _replace_endpoint(lines: list[str], first: int, last: int, endpoint: Mapping[str, Any]) -> None:
    """Move one required endpoint: the entry whose path and method both match, never another one."""
    method, old_path = str(endpoint["method"]), str(endpoint["path"])
    to = endpoint["replaced_by"]
    new_method, new_path = str(to["method"]), str(to["path"])
    for at in range(first, last):
        if _is_comment(lines[at]):
            continue
        path = _value_span(lines[at], "path", old_path)
        if not path:
            continue
        found = _endpoint_method(lines, first, last, at, path[0])
        if not found or lines[found[0]][found[1] : found[2]].upper() != method.upper():
            continue
        change = method.upper() != new_method.upper()
        later = found[0] > at or (found[0] == at and found[1] > path[0])

        def put(line: int, start: int, end: int, value: str) -> None:
            lines[line] = lines[line][:start] + value + lines[line][end:]

        if change and later:
            put(found[0], found[1], found[2], new_method)
        put(at, path[0], path[1], new_path)
        if change and not later:
            put(found[0], found[1], found[2], new_method)
        return
    raise ValueError(f"{method} {old_path} is not in require {lines[first].strip()}")


def apply_yaml_moves(text: str, moves: Sequence[YamlMove]) -> str:
    """sanshain.yaml's text with the moves applied: only the values change."""
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = [line.removesuffix("\r") for line in text.split("\n")]
    items = _require_items(lines)
    for move in moves:
        if move.index < 0 or move.index >= len(items):
            raise ValueError(f"require {move.index + 1} is not in sanshain.yaml")
        first, last = items[move.index]
        _replace_value(lines, first, last, "version", move.version)
        for endpoint in move.endpoints:
            _replace_endpoint(lines, first, last, endpoint)
    return newline.join(lines)
