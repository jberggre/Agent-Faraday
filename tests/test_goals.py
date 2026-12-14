"""The goals file is the owner's, forgiving to parse, and load-bearing."""
from __future__ import annotations

from faraday_ops import config, goals

TEXT = """# Faraday — goals

Some prose that is context, not a goal.

## Company — nothing sells under the floor
- metric: sites_not_live
- target: 0
- horizon: 2027-03-31
- source: sites
- weight: 3
- note: raising a price is my call

## Family — a wish without a number
- note: nobody has measured this yet
"""


def cfg():
    return config.load()


def test_a_goal_carries_its_metric_and_weight():
    parsed = goals.parse(TEXT)
    goal = parsed.by_id()["company-nothing-sells-under-the-floor"]
    assert goal.metric == "sites_not_live"
    assert goal.target_value == 0.0
    assert goal.source == "sites"
    assert goal.weight == 3.0
    assert goal.scorable is True
    assert goal.group == "company"


def test_a_goal_without_a_metric_is_context_not_zero():
    parsed = goals.parse(TEXT)
    wish = parsed.by_id()["family-a-wish-without-a-number"]
    assert wish.scorable is False
    assert parsed.mode == "goals"
    assert len(parsed.scorable) == 1


def test_prose_is_context():
    assert any("Some prose" in line for line in goals.parse(TEXT).context)


def test_an_unknown_source_is_kept_as_context_with_a_warning():
    parsed = goals.parse("## G\n- metric: m\n- target: 1\n- source: vibes\n")
    assert parsed.goals[0].scorable is False
    assert any("unknown source" in warning["message"] for warning in parsed.warnings)


def test_a_bullet_without_a_colon_is_named_not_fatal():
    parsed = goals.parse("## G\n- metric: m\n- target 0\n")
    assert any("without `key: value`" in warning["message"] for warning in parsed.warnings)
    assert parsed.goals[0].metric == "m"


def test_a_bad_weight_falls_back_to_one():
    parsed = goals.parse("## G\n- weight: lots\n")
    assert parsed.goals[0].weight == 1.0
    assert any("not a number" in warning["message"] for warning in parsed.warnings)


def test_a_missing_file_is_hygiene_only(tmp_path):
    loaded = goals.load(cfg(), path=tmp_path / "nope.md")
    assert loaded.missing is True
    assert loaded.mode == "hygiene-only"
    assert loaded.ok is False


def test_an_empty_file_says_so():
    parsed = goals.parse("# nothing here\n")
    assert parsed.goals == []
    assert any("no `##` goals" in warning["message"] for warning in parsed.warnings)


def test_eligibility_needs_a_goal_or_a_hygiene_reason(tmp_path):
    parsed = goals.parse(TEXT, path=tmp_path / "g.md")
    bare = goals.eligibility({"id": "j"}, parsed)
    assert bare["eligible"] is False
    hygienic = goals.eligibility({"id": "j", "hygiene": "an open order"}, parsed)
    assert hygienic["eligible"] is True
    named = goals.eligibility({"id": "j", "goal": "company-nothing-sells-under-the-floor"}, parsed)
    assert named["eligible"] is True
    assert named["weight"] == 3.0


def test_a_job_naming_a_deleted_goal_is_ineligible(tmp_path):
    parsed = goals.parse(TEXT, path=tmp_path / "g.md")
    verdict = goals.eligibility({"id": "j", "goal": "retired-goal"}, parsed)
    assert verdict["eligible"] is False
    assert "no longer in" in verdict["reason"]


def test_attach_goals_maps_a_source_to_its_goal(tmp_path):
    parsed = goals.parse(TEXT, path=tmp_path / "g.md")
    attached = goals.attach_goals([{"id": "j", "source": "sites"}], parsed)
    assert attached[0]["goal"] == "company-nothing-sells-under-the-floor"


def test_jobs_are_only_for_unmet_measured_goals(tmp_path):
    parsed = goals.parse(TEXT, path=tmp_path / "g.md")
    report = {
        "goals": [
            {
                "id": "company-nothing-sells-under-the-floor",
                "scorable": True,
                "metric": "sites_not_live",
                "target_value": 0.0,
                "source": "sites",
                "horizon": "2027-03-31",
                "measurement": {"measured": True, "value": 2.0},
            },
            {
                "id": "company-met",
                "scorable": True,
                "metric": "release_items_open",
                "target_value": 0.0,
                "source": "release",
                "measurement": {"measured": True, "value": 0.0},
            },
            {
                "id": "company-unmeasured",
                "scorable": True,
                "metric": "x",
                "target_value": 0.0,
                "source": "bench",
                "measurement": {"measured": False, "value": None},
            },
        ]
    }
    produced = goals.jobs(cfg(), parsed, status_report=report)
    assert [job["id"] for job in produced] == ["goal:company-nothing-sells-under-the-floor"]
    job = produced[0]
    assert job["needs_model"] is True
    assert job["goal"] == "company-nothing-sells-under-the-floor"
    assert "raising a price" not in str(job)  # the note never leaves the file


def test_the_shipped_example_parses_without_warnings():
    text = (config.REPO_ROOT / "config" / "goals.example.md").read_text(encoding="utf-8")
    parsed = goals.parse(text)
    assert parsed.warnings == []
    # The private tree and the public export ship different examples; both must
    # score at least two goals.
    assert len(parsed.scorable) >= 2
    assert parsed.mode == "goals"


def test_an_unknown_metric_is_not_given_an_invented_number():
    result = goals._measure(cfg(), "print_queue_finishing_after_6pm", "orders")
    assert result["measured"] is False
    assert result["value"] is None
    assert "yet" in result["reason"]


def test_scaffold_never_overwrites(tmp_path):
    target = tmp_path / "FARADAY-GOALS.md"
    target.write_text("mine\n", encoding="utf-8")
    result = goals.scaffold(cfg(), path=target)
    assert result["ok"] is True
    assert result["created"] is False
    assert target.read_text(encoding="utf-8") == "mine\n"


def test_scaffold_writes_the_example_once(tmp_path):
    target = tmp_path / "FARADAY-GOALS.md"
    result = goals.scaffold(cfg(), path=target)
    assert result["created"] is True
    example = (config.REPO_ROOT / "config" / "goals.example.md").read_text(encoding="utf-8")
    assert target.read_text(encoding="utf-8") == example


def test_backup_copies_outside_git(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    source = tmp_path / "FARADAY-GOALS.md"
    source.write_text(TEXT, encoding="utf-8")
    result = goals.backup(cfg(), path=source)
    assert result["ok"] is True
    assert (tmp_path / "data" / "goals-backup").is_dir()


def test_release_checklist_resolves_explicit_and_goals_sibling(tmp_path, monkeypatch):
    monkeypatch.delenv("FARADAY_GOALS_FILE", raising=False)
    monkeypatch.setattr(config, "REPO_ROOT", tmp_path / "public_repo")
    (tmp_path / "public_repo").mkdir()

    companion = tmp_path / "companion"
    sibling_list = companion / "docs" / "owner" / "release" / "CHECKLIST.md"
    sibling_list.parent.mkdir(parents=True)
    sibling_list.write_text("- [x] done\n- [ ] open1\n- [ ] open2\n", encoding="utf-8")
    goals_file = companion / "FARADAY-GOALS.md"
    goals_file.write_text("# Goals\n", encoding="utf-8")

    inferred = goals._measure({"daemon": {"goals_file": str(goals_file)}}, "release_items_open", "release")
    assert inferred["measured"] is True
    assert inferred["value"] == 2.0
    assert "CHECKLIST.md" in inferred["reason"]

    explicit_list = tmp_path / "custom" / "MY_CHECKLIST.md"
    explicit_list.parent.mkdir(parents=True)
    explicit_list.write_text("- [x] a\n- [x] b\n- [ ] c\n", encoding="utf-8")
    explicit = goals._measure(
        {"daemon": {"goals_file": str(goals_file), "release_checklist": str(explicit_list)}},
        "release_items_open",
        "release",
    )
    assert explicit["measured"] is True
    assert explicit["value"] == 1.0
    assert "MY_CHECKLIST.md" in explicit["reason"]
