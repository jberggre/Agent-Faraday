"""The sweep finds what it can measure and says so where it cannot."""
from __future__ import annotations

import json
from types import SimpleNamespace

from faraday_ops import config, health, watchman


def cfg():
    return config.load()


def test_a_template_literal_in_prepare_is_critical(tmp_path):
    (tmp_path / "db.js").write_text(
        "db.prepare(`SELECT * FROM t WHERE id = ${id}`).get()\n", encoding="utf-8"
    )
    report = watchman.query_scan(tmp_path)
    assert report["available"] is True
    finding = report["findings"][0]
    assert finding.severity is health.Severity.CRITICAL
    assert finding.evidence.endswith("db.js:1")


def test_a_parameterised_query_is_clean(tmp_path):
    (tmp_path / "db.js").write_text("db.prepare('SELECT * FROM t WHERE id = ?').get(id)\n")
    assert watchman.query_scan(tmp_path)["findings"] == []


def test_node_modules_are_not_scanned(tmp_path):
    nested = tmp_path / "node_modules" / "pkg"
    nested.mkdir(parents=True)
    (nested / "x.js").write_text("db.exec(`${sql}`)\n")
    assert watchman.query_scan(tmp_path)["findings"] == []


def test_missing_headers_are_one_finding():
    report = watchman.header_probe(
        "https://example.test", fetch=lambda url: {"x-frame-options": "DENY"}
    )
    assert report["available"] is True
    detail = report["findings"][0].detail
    assert "content-security-policy" in detail
    assert "x-frame-options" not in detail


def test_a_full_header_set_is_silent():
    headers = {name: "x" for name in watchman.DEFAULT_HEADERS}
    assert watchman.header_probe("https://example.test", fetch=lambda url: headers)["findings"] == []


def test_a_probe_failure_is_unavailable_not_clean():
    def broken(url):
        raise RuntimeError("connection refused")

    report = watchman.header_probe("https://example.test", fetch=broken)
    assert report["available"] is False
    assert "refused" in report["reason"]


def test_npm_audit_without_a_package_is_unavailable(tmp_path):
    report = watchman.npm_audit(tmp_path)
    assert report["available"] is False
    assert "package.json" in report["reason"]


def test_npm_audit_reports_high_severity(tmp_path, monkeypatch):
    (tmp_path / "package.json").write_text("{}")
    monkeypatch.setattr(watchman.shutil, "which", lambda name: "/usr/bin/npm")
    payload = {
        "vulnerabilities": {
            "left-pad": {"severity": "high", "via": [{"title": "Prototype pollution"}]},
            "tiny": {"severity": "low", "via": ["noise"]},
        }
    }

    def runner(argv, **kwargs):
        return SimpleNamespace(returncode=1, stdout=json.dumps(payload), stderr="")

    report = watchman.npm_audit(tmp_path, run=runner)
    assert report["available"] is True
    assert len(report["findings"]) == 1
    assert report["findings"][0].severity is health.Severity.CRITICAL
    assert "Prototype pollution" in report["findings"][0].detail


def test_exif_gps_in_a_public_image_is_critical(tmp_path):
    (tmp_path / "photo.jpg").write_bytes(b"not really a jpeg")
    report = watchman.exif_scan([tmp_path], reader=lambda path: {34853: "GPS"})
    assert report["findings"][0].severity is health.Severity.CRITICAL
    assert "GPS" in report["findings"][0].detail


def test_exif_reader_errors_are_warnings(tmp_path):
    (tmp_path / "photo.jpg").write_bytes(b"")
    report = watchman.exif_scan([tmp_path], reader=lambda path: {"error": "truncated"})
    assert report["findings"][0].severity is health.Severity.WARN


def test_a_clean_sweep_queues_nothing(tmp_path):
    headers = {name: "x" for name in watchman.DEFAULT_HEADERS}

    def tls(host):
        return health.Finding(f"tls {host}", health.Severity.OK, "expires in 40 days")

    report = watchman.sweep(
        cfg(),
        root=tmp_path,
        images=[],
        fetch=lambda url: headers,
        tls=tls,
    )
    assert report["counts"]["findings"] == 0
    assert report["worst"] == "ok"
    # npm and the privacy check could not run here; that is stated, not hidden.
    assert report["counts"]["unavailable"] >= 1


def test_findings_become_one_owner_item_each(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    (tmp_path / "data").mkdir()
    report = {
        "findings": [
            {
                "check": "query construction",
                "severity": "critical",
                "title": "unparameterised SQL",
                "detail": "line",
                "evidence": "db.js:1",
                "tool": "static scan",
            }
        ]
    }
    from faraday_ops import needs_owner

    queued = watchman.queue_owner(cfg(), report)
    assert queued["queued"] == 1
    items = needs_owner.open_items(cfg())
    assert len(items) == 1
    assert "No patch is proposed" in items[0]["detail"]
    assert watchman.queue_owner(cfg(), report)["queued"] == 0  # deduplicated


def test_http_client_gets_and_bound_parameters_are_not_sql(tmp_path) -> None:
    (tmp_path / "app.js").write_text(
        "const p = await state.api.get(`/workbench/runs/${encodeURIComponent(id)}`);\n"
        "db.prepare('UPDATE t SET image = ? WHERE id = ?').run(`uploads/${name}`, id);\n",
        encoding="utf-8",
    )
    assert watchman.query_scan(tmp_path)["findings"] == []


def test_a_template_literal_sql_in_run_is_still_caught(tmp_path) -> None:
    (tmp_path / "db.js").write_text("stmt.run(`DELETE FROM t WHERE id = ${id}`)\n", encoding="utf-8")
    assert len(watchman.query_scan(tmp_path)["findings"]) == 1


def _finding(evidence):
    return {"check": "query construction", "severity": "critical", "title": "unparameterised SQL",
            "detail": "x", "evidence": evidence, "tool": "static scan"}


def test_an_item_whose_finding_no_longer_reproduces_is_closed(tmp_path, monkeypatch):
    from faraday_ops import needs_owner

    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    (tmp_path / "data").mkdir()
    c = cfg()
    ran = [{"check": "query construction", "available": True}]
    watchman.queue_owner(c, {"findings": [_finding("a.mjs:1")], "checks": ran})
    assert len(needs_owner.open_items(c)) == 1
    # Still reproducing (even at another line): stays open.
    assert watchman.queue_owner(c, {"findings": [_finding("a.mjs:9")], "checks": ran})["resolved"] == 0
    assert len(needs_owner.open_items(c)) == 1
    # Gone: closed.
    assert watchman.queue_owner(c, {"findings": [], "checks": ran})["resolved"] == 1
    assert needs_owner.open_items(c) == []


def test_a_check_that_did_not_run_closes_nothing(tmp_path, monkeypatch):
    from faraday_ops import needs_owner

    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    (tmp_path / "data").mkdir()
    c = cfg()
    watchman.queue_owner(c, {"findings": [_finding("a.mjs:1")], "checks": [{"check": "query construction", "available": True}]})
    out = watchman.queue_owner(c, {"findings": [], "checks": [{"check": "query construction", "available": False}]})
    assert out["resolved"] == 0 and len(needs_owner.open_items(c)) == 1
