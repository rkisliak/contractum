"""The JUnit XML of a report: one ``testsuite`` per tested object, one ``testcase`` per check.

The XML is only generated here, never parsed. Characters XML 1.0 cannot carry are removed and
``xml.etree.ElementTree`` escapes the markup characters, so a hostile cell value cannot break
the document or add elements to it.
"""

from __future__ import annotations

# Generation only, nothing is parsed.
import xml.etree.ElementTree as ET  # noqa: S405
from collections.abc import Sequence

from contractum.models import ColumnMeaning
from contractum.report.model import CheckResult, DatasetInfo, Report
from contractum.report.text import (
    detail_lines,
    meaning_text,
    should_mean_line,
    source_text,
    strip_xml_invalid,
)


def _text(value: object) -> str:
    return strip_xml_invalid(str(value))


def _body(check: CheckResult, meanings: Sequence[ColumnMeaning] = ()) -> str:
    return _text("\n".join(detail_lines(check, meanings=meanings)))


def _message(check: CheckResult, meanings: Sequence[ColumnMeaning] = ()) -> str:
    text = check.message or check.skipped_reason or check.status
    should = should_mean_line(check, meanings)
    return _text(f"{text} ({should})" if should else text)


def _add_case(
    suite: ET.Element, check: CheckResult, meanings: Sequence[ColumnMeaning] = ()
) -> None:
    case = ET.SubElement(
        suite, "testcase", classname=_text(check.category), name=_text(check.id), time="0"
    )
    message = _message(check, meanings)
    if check.status == "failed":
        ET.SubElement(case, "failure", message=message, type="failed").text = _body(check, meanings)
    elif check.status == "error":
        ET.SubElement(case, "error", message=message, type="error").text = _body(check, meanings)
    elif check.status == "skipped":
        ET.SubElement(case, "skipped", message=message)
    elif check.status == "warning":
        ET.SubElement(case, "system-out").text = _body(check, meanings)


def _properties(dataset: DatasetInfo) -> dict[str, str]:
    """The ``contractum.*`` properties of a live or partial read; none for a full local run."""
    if dataset.partial is None and dataset.sampling is None and dataset.source is None:
        return {}
    values: dict[str, object] = {
        "contractum.sampling": dataset.sampling,
        "contractum.rows_tested": dataset.rows_tested,
        "contractum.requested_limit": dataset.requested_limit,
        "contractum.stop_reason": dataset.stop_reason,
        "contractum.partial": None if dataset.partial is None else str(dataset.partial).lower(),
        "contractum.whole_table_not_evaluated": dataset.whole_table_not_evaluated,
        "contractum.source": None if dataset.source is None else source_text(dataset.source),
    }
    return {name: _text(value) for name, value in values.items() if value is not None}


def _meaning_properties(meanings: Sequence[ColumnMeaning]) -> dict[str, str]:
    """One ``contractum.meaning.<column>`` property per bound column (the first of a name)."""
    out: dict[str, str] = {}
    for meaning in meanings:
        name = _text(f"contractum.meaning.{meaning.column or meaning.pointer}")
        out.setdefault(name, _text(meaning_text(meaning)))
    return out


def _add_properties(suite: ET.Element, report: Report) -> None:
    properties = {**_properties(report.dataset), **_meaning_properties(report.meanings)}
    if not properties:
        return
    element = ET.SubElement(suite, "properties")
    for name, value in properties.items():
        ET.SubElement(element, "property", name=name, value=value)


def report_to_junit(report: Report) -> bytes:
    """The report as UTF-8 JUnit XML: failed -> failure, error -> error, skipped -> skipped.

    A warning stays a passed test case with its message in ``system-out``. A live or partial
    read adds a ``properties`` element (sampling, rows tested, stop reason, whole-table checks
    not evaluated, source) before the test cases; each bound column adds a
    ``contractum.meaning.<column>`` property, and a failed or errored check on a bound column
    says in its message what the column should mean.
    """
    summary = report.summary
    counts = {
        "tests": str(summary.total),
        "failures": str(summary.failed),
        "errors": str(summary.error),
        "skipped": str(summary.skipped),
    }
    suites = ET.Element("testsuites", {"name": "contractum", **counts})
    suite = ET.SubElement(
        suites,
        "testsuite",
        {
            "name": _text(report.object),
            **counts,
            "time": f"{report.duration_ms / 1000:.3f}",
            "timestamp": report.started_at.isoformat(timespec="seconds"),
        },
    )
    _add_properties(suite, report)
    for check in report.checks:
        _add_case(suite, check, report.meanings)
    ET.indent(suites)
    document: bytes = ET.tostring(suites, encoding="utf-8", xml_declaration=True)
    return document + b"\n"  # LF on every OS, like every text file contractum writes
