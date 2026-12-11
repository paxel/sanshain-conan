"""The compatibility report of Sanshain Service 2.22.0, which the command and
the helper print after a refused provide, and the command `compatibility`
prints on request."""

from collections.abc import Callable, Mapping
from typing import Any

import requests

from .client import SanshainClient, SanshainError, VersionConflictError

# The refusals the report explains. A 409 without a rule is not asked: a
# service before 2.22.0 sends no rule, and on 2.22.0 a message-contract
# conflict has none either, which the report's rules would not describe.
REPORT_RULES = ("breaking_without_major", "immutable_ga")


def wants_report(error: VersionConflictError) -> bool:
    """Whether a refused provide is explained by the compatibility report."""
    return error.rule in REPORT_RULES


def no_report_warning(url: str) -> str:
    return f"Sanshain {url} has no compatibility report (needs 2.22.0)"


def header_lines(report: Mapping[str, Any], file_path: str) -> list[str]:
    """The two lines that open a report, the same in every Sanshain client: the
    verdict, and what the spec was compared with when there is a baseline."""
    verdict = "accepted"
    if report.get("accepted") is not True:
        rule = report.get("rule")
        verdict = f"refused ({rule})" if rule else "refused"
    lines = [
        f"Compatibility of {report.get('producername', '?')} {report.get('version', '?')} "
        f"({report.get('api_type', '?')}, {report.get('stability', '?')}) from {file_path}: {verdict}"
    ]
    baseline = report.get("baseline")
    if isinstance(baseline, dict):
        impact = report.get("impact")
        lines.append(
            f"Compared with {baseline.get('version', '?')} ({baseline.get('stability', '?')})"
            + (f", impact {impact}" if impact else "")
        )
    return lines


def report_lines(report: Mapping[str, Any], file_path: str) -> list[str]:
    """The header, the explanation, each break as `<kind> <location>: <message>`,
    then each proposal's text and its YAML as the service sent them."""
    lines = header_lines(report, file_path)
    explanation = report.get("explanation")
    if isinstance(explanation, str) and explanation:
        lines.extend(explanation.splitlines())
    breaks = report.get("breaks")
    for item in breaks if isinstance(breaks, list) else []:
        if isinstance(item, dict):
            lines.append(f"{item.get('kind', '?')} {item.get('location', '?')}: {item.get('message', '')}")
    proposals = report.get("proposals")
    for item in proposals if isinstance(proposals, list) else []:
        if not isinstance(item, dict):
            continue
        text, snippet = item.get("text"), item.get("yaml")
        if isinstance(text, str) and text:
            lines.extend(text.splitlines())
        if isinstance(snippet, str) and snippet:
            lines.extend(snippet.splitlines())
    return lines


def explain_refusal(
    client: SanshainClient,
    error: VersionConflictError,
    producer_name: str,
    file_path: str,
    content: str,
    api_type: str | None,
    stability: str,
    emit: Callable[[str], object],
    warn: Callable[[str], object],
) -> None:
    """Print the compatibility report of a provide the service refused. The
    refusal stays the failure: a report that cannot be had is one warning."""
    if not wants_report(error):
        return
    try:
        report = client.compatibility_report(producer_name, content, api_type, stability)
    except (SanshainError, requests.RequestException) as e:
        warn(f"No compatibility report: {e}")
        return
    if report is None:
        warn(no_report_warning(client.url))
        return
    for line in report_lines(report, file_path):
        emit(line)
