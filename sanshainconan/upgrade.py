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
        span = _value_span(lines[i], key, old)
        if span:
            lines[i] = lines[i][: span[0]] + value + lines[i][span[1] :]
            return i
    what = f"{key} {old}" if old else key
    raise ValueError(f"{what} is not in require {lines[first].strip()}")


def _replace_method_near(lines: list[str], first: int, last: int, at: int, method: str, value: str) -> None:
    for i in (at, at - 1, at + 1, at - 2, at + 2):
        if i < first or i >= last:
            continue
        span = _value_span(lines[i], "method")
        if span and lines[i][span[0] : span[1]].upper() == method.upper():
            lines[i] = lines[i][: span[0]] + value + lines[i][span[1] :]
            return
    raise ValueError(f"method {method} next to path is not in require {lines[first].strip()}")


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
            to = endpoint["replaced_by"]
            at = _replace_value(lines, first, last, "path", str(to["path"]), old=str(endpoint["path"]))
            if str(endpoint["method"]).upper() != str(to["method"]).upper():
                _replace_method_near(lines, first, last, at, str(endpoint["method"]), str(to["method"]))
    return newline.join(lines)
