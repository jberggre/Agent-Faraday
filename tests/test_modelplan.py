"""The hardware-to-model advisor: catalog integrity, fit arithmetic, and honest recommendations."""
from __future__ import annotations

from pathlib import Path

import pytest

from faraday_ops import modelplan as mp
from faraday_ops.hardware import Gpu, Hardware


def _hw(vram_gb=0, ram_gb=32, disk=500, gpus=None, ollama="running"):
    if gpus is None:
        gpus = (Gpu("nvidia", "Test GPU", int(vram_gb * 1024), "discrete"),) if vram_gb else ()
    return Hardware("Linux", "x86_64", "Test CPU", 8, int(ram_gb * 1024), disk, gpus, ollama)


THIS_CARD = _hw(ram_gb=31.0, disk=1476, gpus=(Gpu("nvidia", "NVIDIA GeForce RTX 4070 Ti SUPER", 16376, "discrete"),))


@pytest.fixture(scope="module")
def catalog():
    return mp.load_catalog(user_path=Path("/nonexistent/none.yaml"))


def test_every_catalog_entry_is_complete_and_its_evidence_is_labelled(catalog) -> None:
    assert len(catalog.models) >= 10
    for m in catalog.models:
        assert m.weights_gb > 0 and m.roles and all(r in catalog.roles for r in m.roles), m.id
        status = m.evidence["status"]
        assert status in ("measured", "claimed"), m.id
        assert m.evidence.get("source") and m.evidence.get("note"), m.id
        if status == "measured":
            assert m.evidence.get("card") and m.evidence.get("date") and m.measured_fit, m.id
    assert all(role in catalog.hosted for role in catalog.roles), "every role has a hosted option"


def test_a_user_catalog_replaces_an_entry_and_can_add_one(tmp_path: Path) -> None:
    extra = tmp_path / "mine.yaml"
    extra.write_text(
        "models:\n"
        "  - {id: 'qwen3:8b', roles: {worker: 99}, weights_gb: 5.2, context_gb_32k: 4.8, moe: false, tools: true,\n"
        "     license: x, evidence: {status: claimed, source: me, note: mine}}\n"
        "  - {id: 'my-model:1b', roles: {router: 10}, weights_gb: 1, context_gb_32k: 1, moe: false, tools: true,\n"
        "     license: x, evidence: {status: claimed, source: me, note: mine}}\n"
    )
    cat = mp.load_catalog(user_path=extra)
    by_id = {m.id: m for m in cat.models}
    assert by_id["qwen3:8b"].roles["worker"] == 99 and "my-model:1b" in by_id
    assert sum(1 for m in cat.models if m.id == "qwen3:8b") == 1


def _entry(catalog, id):
    return next(m for m in catalog.models if m.id == id)


def test_a_small_dense_model_fits_an_8gb_card_and_a_big_one_does_not(catalog) -> None:
    card = _hw(vram_gb=8, ram_gb=16)
    assert mp.fit(_entry(catalog, "qwen3:4b"), card, context=16384).level == "gpu"
    assert mp.fit(_entry(catalog, "qwen3:14b"), card).level == "no"  # dense models never silently spill


def test_a_mixture_of_experts_model_spills_to_ram_only_when_ram_covers_it(catalog) -> None:
    big = _entry(catalog, "qwen3:30b-a3b")
    assert mp.fit(big, _hw(vram_gb=12, ram_gb=32)).level == "offload"
    assert mp.fit(big, _hw(vram_gb=12, ram_gb=8)).level == "no"


def test_no_gpu_means_cpu_only_for_small_models_and_no_for_big_ones(catalog) -> None:
    box = _hw(vram_gb=0, ram_gb=16)
    assert mp.fit(_entry(catalog, "qwen3:4b"), box).level == "cpu"
    assert mp.fit(_entry(catalog, "qwen3.6:35b-a3b"), box).level == "no"


def test_not_enough_disk_rules_a_model_out(catalog) -> None:
    f = mp.fit(_entry(catalog, "qwen3:14b"), _hw(vram_gb=24, ram_gb=32, disk=5))
    assert f.level == "no" and "disk" in f.reason


def test_a_measurement_on_a_card_this_size_overrides_the_arithmetic(catalog) -> None:
    f = mp.fit(_entry(catalog, "qwen3.6:35b-a3b"), THIS_CARD, context=32768)
    assert f.level == "gpu" and "measured" in f.reason
    # a smaller card, or a longer context than was measured, falls back to arithmetic
    assert "measured" not in mp.fit(_entry(catalog, "qwen3.6:35b-a3b"), _hw(vram_gb=12, ram_gb=32)).reason
    assert "measured" not in mp.fit(_entry(catalog, "qwen3.6:35b-a3b"), THIS_CARD, context=131072).reason


def test_the_recommendation_for_this_machine_matches_what_was_measured(catalog) -> None:
    plan = mp.recommend(THIS_CARD, catalog)
    ids = {role: (p.entry.id if p else None) for role, p in plan.picks.items()}
    assert ids["worker"] == "qwen3.6:35b-a3b"
    assert ids["router"] == "gpt-oss:20b"
    assert ids["vision"] == "gemma4:26b-a4b"
    assert ids["embedder"] == "nomic-embed-text"


def test_a_machine_with_no_local_worker_is_told_which_login_it_needs(catalog) -> None:
    plan = mp.recommend(_hw(vram_gb=0, ram_gb=4), catalog)
    assert plan.picks["worker"] is None
    text = mp.render(plan)
    assert "worker" in text and "Anthropic" in text and "needs" in text.lower()
    assert "nothing was downloaded" in text.lower()


def test_the_report_labels_evidence_and_shows_the_pull_command_and_size(catalog) -> None:
    text = mp.render(mp.recommend(THIS_CARD, catalog))
    assert "measured" in text and "ollama pull qwen3.6:35b-a3b" in text and "22 GB" in text
    assert "RTX 4070 Ti SUPER" in text and "claimed" in mp.render(mp.recommend(_hw(vram_gb=8, ram_gb=16), catalog))


def test_a_bigger_but_slower_option_is_offered_as_a_stretch_not_the_pick(catalog) -> None:
    plan = mp.recommend(_hw(vram_gb=12, ram_gb=32), catalog)
    worker, stretch = plan.picks["worker"], plan.stretch.get("worker")
    assert worker.fit.level == "gpu"
    assert stretch is not None and stretch.fit.level == "offload" and stretch.entry.roles["worker"] > worker.entry.roles["worker"]


def test_a_small_card_gets_a_shorter_context_not_a_false_no(catalog) -> None:
    plan = mp.recommend(_hw(vram_gb=8, ram_gb=16), catalog)
    worker = plan.picks["worker"]
    assert worker is not None and worker.fit.context == 16384 and worker.fit.level == "gpu"
    router = plan.picks["router"]
    assert router is not None and router.fit.context >= 4096


def test_a_model_that_only_fits_below_the_roles_minimum_context_is_not_recommended(catalog) -> None:
    # 5 GB: qwen3:4b loads at 8k but a worker needs 16k, so there is no local worker.
    plan = mp.recommend(_hw(vram_gb=5, ram_gb=16), catalog)
    assert plan.picks["worker"] is None
    assert plan.picks["router"] is not None  # a router is useful at a short context


def test_a_16gb_card_is_described_as_16_not_15(catalog) -> None:
    f = mp.fit(_entry(catalog, "qwen3.6:35b-a3b"), THIS_CARD)
    assert "16 GB card" in f.reason and "15 GB" not in f.reason
