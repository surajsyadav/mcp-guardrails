from mcp_guardrails.grounding import check_answer, extract_figures

RESULTS = [
    {
        "source_id": "sales:2026-03",
        "total_revenue": 12345.67,
        "lines": [{"units": 126, "revenue": 6174.0}],
        "share": 0.125,
    },
    {"results": [{"source_id": "doc:returns", "text": "Unused items can be returned within 30 days."}]},
]


def test_extract_figures_reads_common_formats() -> None:
    figures = extract_figures("Paid $1,234.50, down -3.2%, on v2 [source:sales:2026-03] in 2026-03.")
    assert [(f.text, f.value, f.percent) for f in figures] == [("1,234.50", 1234.5, False), ("-3.2%", -3.2, True)]


def test_numbers_from_tool_results_pass() -> None:
    report = check_answer("Revenue was $12,345.67 from 126 units [source:sales:2026-03].", RESULTS)
    assert report.ok
    assert report.supported == ["12,345.67", "126"]
    assert report.cited == ["sales:2026-03"]


def test_rounding_is_allowed_only_to_the_written_precision() -> None:
    assert check_answer("About $12,346 in revenue.", RESULTS).ok
    report = check_answer("About $12,300 in revenue.", RESULTS)
    assert report.unsupported == ["12,300"]


def test_percentages_match_their_fraction() -> None:
    assert check_answer("That is 12.5% of sales.", RESULTS).ok


def test_made_up_numbers_are_flagged() -> None:
    report = check_answer("Revenue was $15,000 and 140 units were sold.", RESULTS)
    assert not report.ok
    assert report.unsupported == ["15,000", "140"]


def test_unknown_citations_are_flagged() -> None:
    report = check_answer("Revenue was $12,345.67 [source:sales:2026-09].", RESULTS)
    assert report.unknown_citations == ["sales:2026-09"]
    assert not report.ok


def test_dates_and_small_counts_are_not_checked() -> None:
    report = check_answer("In 2026-03 the top 3 products sold well.", RESULTS)
    assert report.ok
    assert report.supported == [] and report.unsupported == []


def test_numbers_written_inside_text_results_count() -> None:
    assert check_answer("Returns are accepted within 30 days [source:doc:returns].", RESULTS).ok
