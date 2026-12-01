"""JUnit XML: well formed whatever the data holds, and honest about every status."""

from __future__ import annotations

import xml.etree.ElementTree as ET

from support.reports import all_statuses, check, live_report, live_source, make_report, sample

from contractum.report.junit import report_to_junit

HOSTILE = "a\x00b\x0bc\x0cd\x01e<&>\"'f\ud800g"


def _parse(data: bytes) -> ET.Element:
    return ET.fromstring(data)  # noqa: S314


def _cases(root: ET.Element) -> dict[str, ET.Element]:
    return {case.get("name") or "": case for case in root.iter("testcase")}


def test_counts_and_structure_match_the_report() -> None:
    report = all_statuses()

    root = _parse(report_to_junit(report))

    suite = root.find("testsuite")
    assert suite is not None
    assert suite.attrib["name"] == "orders"
    assert suite.attrib["tests"] == "5"
    assert suite.attrib["failures"] == "1"
    assert suite.attrib["errors"] == "1"
    assert suite.attrib["skipped"] == "1"
    assert suite.attrib["timestamp"] == "2026-11-21T09:30:00+00:00"
    assert suite.attrib["time"] == "1.250"
    assert root.attrib["tests"] == "5"
    assert len(suite.findall("testcase")) == 5


def test_each_status_maps_to_its_junit_element() -> None:
    cases = _cases(_parse(report_to_junit(all_statuses())))

    assert [child.tag for child in cases["orders.id.present"]] == []
    failure = cases["orders.id.required"].find("failure")
    assert failure is not None
    assert failure.get("message") == "1 of 4 values are null"
    assert "row 1: None" in (failure.text or "")
    assert cases["orders.type"].find("error") is not None
    skipped = cases["orders.q[0]"].find("skipped")
    assert skipped is not None
    assert skipped.get("message") == "sql rules are not run"
    warning = cases["orders.amount.range"]
    assert warning.find("failure") is None
    assert "close to the limit" in (warning.findtext("system-out") or "")


def test_hostile_characters_are_stripped_and_markup_is_escaped() -> None:
    report = make_report(
        check(
            HOSTILE,
            "failed",
            column=HOSTILE,
            message=HOSTILE,
            samples=(sample(0, HOSTILE), sample(1, "x\x00y")),
        )
    )

    data = report_to_junit(report)
    root = _parse(data)

    case = next(root.iter("testcase"))
    failure = case.find("failure")
    assert failure is not None
    assert "<&>\"'" in (failure.get("message") or "")
    assert "<&>\"'" in (failure.text or "")
    assert "\x00" not in (failure.get("message") or "")
    assert b"&lt;&amp;&gt;" in data
    assert "row 1: xy" in (failure.text or "")


def test_a_markup_value_cannot_add_elements() -> None:
    report = make_report(
        check("orders.id", "failed", message="</failure><testcase name='injected'/>")
    )

    root = _parse(report_to_junit(report))

    assert [case.get("name") for case in root.iter("testcase")] == ["orders.id"]


def test_a_report_without_checks_is_an_empty_suite() -> None:
    root = _parse(report_to_junit(make_report()))

    suite = root.find("testsuite")
    assert suite is not None
    assert suite.attrib["tests"] == "0"
    assert list(suite) == []


def _properties(root: ET.Element) -> dict[str, str]:
    return {prop.get("name") or "": prop.get("value") or "" for prop in root.iter("property")}


def test_a_live_sample_carries_its_window_as_suite_properties() -> None:
    root = _parse(report_to_junit(live_report(check("a", "passed"))))

    suite = root.find("testsuite")
    assert suite is not None
    assert suite[0].tag == "properties"
    assert _properties(root) == {
        "contractum.sampling": "first-N (not random)",
        "contractum.rows_tested": "10000",
        "contractum.requested_limit": "10000",
        "contractum.stop_reason": "rows",
        "contractum.partial": "true",
        "contractum.whole_table_not_evaluated": "2",
        "contractum.source": (
            "postgres: host db.example, port 5432, database shop, schema public, "
            "table public.orders, sign-in password, TLS verify-full"
        ),
    }


def test_a_local_full_run_has_no_properties() -> None:
    root = _parse(report_to_junit(make_report(check("a", "passed"))))

    assert root.find("testsuite/properties") is None


def test_a_local_partial_run_has_only_the_properties_it_knows() -> None:
    report = make_report(
        check("a", "passed"), rows_tested=3, partial=True, whole_table_not_evaluated=1
    )

    assert _properties(_parse(report_to_junit(report))) == {
        "contractum.rows_tested": "3",
        "contractum.partial": "true",
        "contractum.whole_table_not_evaluated": "1",
    }


def test_a_hostile_source_host_stays_one_escaped_attribute() -> None:
    report = live_report(check("a", "passed"), source=live_source(host=HOSTILE))

    data = report_to_junit(report)

    source = _properties(_parse(data))["contractum.source"]
    assert "host ab" in source
    assert "<&>\"'f" in source
    assert b"<&>" not in data
    assert len(_parse(data).findall("testsuite/properties/property")) == 7


def test_junit_adds_the_meaning_to_a_failure_and_a_property_per_bound_column() -> None:
    from support.reports import bound_report, meaning

    report = bound_report(meaning("id"), meaning("amount", available=False), meaning("id"))
    root = ET.fromstring(report_to_junit(report))  # noqa: S314  (our own output)
    properties = {p.get("name"): p.get("value") for p in root.iter("property")}
    assert properties == {
        "contractum.meaning.id": "Customer ID v1.2: Who placed the order.",
        "contractum.meaning.amount": "meaning not available",
    }
    failure = next(root.iter("failure"))
    assert failure.get("message") == (
        "1 of 4 values are null (should mean: Customer ID v1.2: Who placed the order.)"
    )
    assert "should mean: Customer ID v1.2" in (failure.text or "")


def test_junit_without_meanings_has_no_meaning_properties() -> None:
    root = ET.fromstring(report_to_junit(all_statuses()))  # noqa: S314  (our own output)
    assert not [p for p in root.iter("property") if "meaning" in (p.get("name") or "")]
