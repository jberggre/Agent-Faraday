from __future__ import annotations

from faraday_ops.workbench.page_look_report import format_report


def _base_views():
    return {
        "1400": {
            "text": ["Hello", "World"],
            "hidden_at_load": [],
            "hidden_after_scroll": [],
            "overflow": None,
            "blank_bands": [],
            "console": [],
            "failed": [],
            "page_height": 3000,
            "no_viewport_meta": False,
        }
    }


def test_every_kind_of_finding():
    views = _base_views()
    views["1400"].update(
        {
            "hidden_at_load": [
                {"el": "h1.hero", "text": "Ada Lovelace", "why": ["opacity 0"]},
                {"el": "p.lead", "text": "Intro", "why": ["opacity 0"]},
            ],
            "hidden_after_scroll": [
                {"el": "p.lead", "text": "Intro", "why": ["opacity 0"]},
                {"el": "div.footer", "text": "Footer", "why": ["opacity 0"]},
            ],
            "overflow": {
                "scroll_width": 500,
                "offenders": [{"el": "div.row", "right": 500}],
            },
            "blank_bands": [{"from": 900, "to": 1700}],
            "console": ["boom"],
            "failed": [{"url": "http://x/y.png", "why": "blocked"}],
            "no_viewport_meta": True,
        }
    )
    data = {
        "file": "index.html",
        "title": "Ada",
        "screenshots": {"1400": "/p/a.png", "400": "/p/b.png"},
        "views": {"1400": views["1400"]},
    }

    report = format_report(data)
    lines = report.splitlines()

    assert lines[0] == "page_look: index.html (title: Ada)"
    assert lines[1] == "visible text at 1400 wide:"
    assert lines[2:4] == ["Hello", "World"]

    assert "1400 still hidden after scrolling: p.lead (Intro): opacity 0" in report
    assert "1400 still hidden after scrolling: div.footer (Footer): opacity 0" in report
    # hidden_at_load that also appears after scrolling is not repeated.
    assert "hidden at load, shown after scrolling: p.lead" not in report
    assert "1400 1 hidden at load, shown after scrolling (fine if a fade-in effect): h1.hero (Ada Lovelace): opacity 0" in report
    assert "1400 sideways overflow at 1400: page is 500 wide (reaching furthest: div.row 500)" in report
    assert "1400 blank band 900-1700px with no text or image" in report
    assert "1400 console error: boom" in report
    assert "1400 failed load: http://x/y.png (blocked)" in report
    assert "1400 missing viewport meta" in report

    assert lines[-1] == "screenshots saved for the owner: /p/a.png /p/b.png"
    assert "problems:" in report


def test_no_problems():
    data = {
        "file": "index.html",
        "title": "Clean",
        "screenshots": {"1400": "/p/a.png"},
        "views": _base_views(),
    }

    report = format_report(data)

    assert "no problems found (contrast on gradients or images is not measured)" in report
    assert "still hidden" not in report
    assert "overflow" not in report


def test_problem_limit_and_more_count():
    views = _base_views()
    views["1400"]["console"] = [f"error {index}" for index in range(20)]

    data = {
        "file": "index.html",
        "title": "Loud",
        "screenshots": {"1400": "/p/a.png"},
        "views": views,
    }

    report = format_report(data)
    problem_lines = [
        line for line in report.splitlines() if line.startswith("1400 console error:")
    ]

    assert len(problem_lines) == 12
    assert "... and 8 more" in report
    assert all(len(line) <= 260 for line in problem_lines)


def test_long_item_text_is_cut_to_100_characters():
    views = _base_views()
    views["1400"]["hidden_after_scroll"] = [
        {"el": "p.long", "text": "x" * 300, "why": ["opacity 0.00"]}
    ]
    data = {"file": "index.html", "title": "Long", "screenshots": {}, "views": views}

    report = format_report(data)
    problem_line = next(
        line for line in report.splitlines() if "still hidden after scrolling" in line
    )

    assert "x" * 100 in problem_line and "x" * 101 not in problem_line


def test_whole_result_is_cut_to_limit():
    data = {
        "file": "index.html",
        "title": "Tiny",
        "screenshots": {"1400": "/p/a.png"},
        "views": _base_views(),
    }

    report = format_report(data, limit=10)

    assert len(report) <= 10


def test_problems_from_all_widths_are_included():
    views = _base_views()
    views["400"] = {
        "text": ["narrow"],
        "hidden_at_load": [],
        "hidden_after_scroll": [],
        "overflow": {"scroll_width": 500, "offenders": []},
        "blank_bands": [],
        "console": [],
        "failed": [],
        "page_height": 3000,
        "no_viewport_meta": False,
    }
    data = {
        "file": "index.html",
        "title": "Both",
        "screenshots": {},
        "views": views,
    }

    report = format_report(data)

    assert "visible text at 1400 wide:" in report
    assert "400 sideways overflow at 400: page is 500 wide" in report


def test_the_reason_an_item_is_hidden_and_the_overflowing_elements_are_named():
    views = _base_views()
    views["1400"]["hidden_after_scroll"] = [
        {"el": "h1.hero", "text": "Ada", "why": ["opacity 0", "contrast 1.2:1"]}
    ]
    views["1400"]["overflow"] = {
        "scroll_width": 900,
        "offenders": [{"el": "div.row", "right": 900}, {"el": "img.wide", "right": 700}],
    }
    data = {"file": "i.html", "title": "t", "screenshots": {}, "views": views}

    report = format_report(data)

    assert "h1.hero (Ada): opacity 0, contrast 1.2:1" in report
    assert "div.row" in report and "img.wide" in report


def test_the_screenshots_line_survives_the_limit():
    views = _base_views()
    views["1400"]["text"] = [f"line {n} " + "x" * 80 for n in range(200)]
    data = {"file": "i.html", "title": "t", "screenshots": {"1400": "/p/a.png"}, "views": views}

    report = format_report(data, limit=1500)

    assert len(report) <= 1500
    assert report.splitlines()[-1] == "screenshots saved for the owner: /p/a.png"
    assert "problems:" in report


def test_many_items_that_fade_in_are_one_line_with_a_count(tmp_path=None):
    views = _base_views()
    views["1400"]["hidden_at_load"] = [
        {"el": f"p.row{n}", "text": f"Row {n}", "why": ["opacity 0.00"]} for n in range(80)
    ]
    data = {"file": "i.html", "title": "t", "screenshots": {}, "views": views}

    report = format_report(data)
    lines = [line for line in report.splitlines() if "hidden at load" in line]

    assert len(lines) == 1 and "80 hidden at load" in lines[0] and "p.row0" in lines[0]
