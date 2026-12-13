"""Measurement logic of the incident drill, with synthetic request records (no Docker)."""
import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "run_incident_drill.py"
spec = importlib.util.spec_from_file_location("incident_drill_script", SCRIPT)
drill = importlib.util.module_from_spec(spec)
import sys
sys.modules[spec.name] = drill
spec.loader.exec_module(drill)

Rec = drill.Rec
T_STOP, T_START = 45.0, 135.0


def healthy_run():
    recs = []
    for t in range(0, 225, 1):
        out = T_STOP <= t < T_START
        recs += [
            Rec(t, "overview", 200, 0.3, degraded=out),
            Rec(t, "promise", 200, 0.28, degraded=out),
            Rec(t, "ask", 200, 0.12),
            Rec(t, "allocate", 201, 0.1),
            Rec(t, "forecast", (503 if t >= T_STOP + 12 else 502) if out else 200, 0.02 if out else 0.2),
        ]
    return recs


FACTS = {"breaker_opened_at": 52.0, "alert_fired_at": 62.0, "alert_resolved_at": 150.0}


def test_percentile_and_phase_boundaries():
    assert drill.percentile([1, 2, 3, 4, 5], 0.5) == 3
    assert drill.percentile([], 0.5) is None
    assert drill.phase_of(10, T_STOP, T_START) == "baseline"
    assert drill.phase_of(45, T_STOP, T_START) == "outage"
    assert drill.phase_of(135, T_STOP, T_START) == "recovery"


def test_summary_counts_requests_per_phase():
    s = drill.summarise(healthy_run(), T_STOP, T_START)
    assert s["baseline"]["overview"]["n"] == 45
    assert s["outage"]["overview"]["degraded"] == 90
    assert s["recovery"]["allocate"]["codes"] == {"201": 90}


def test_a_graceful_outage_passes_every_invariant():
    results = drill.check_invariants(healthy_run(), T_STOP, T_START, FACTS)
    assert all(r["passed"] for r in results), [r for r in results if not r["passed"]]
    assert len(results) == 9


def test_a_5xx_from_overview_during_the_outage_is_caught():
    recs = healthy_run()
    recs.append(Rec(80, "overview", 502, 5.0))
    failed = [r["name"] for r in drill.check_invariants(recs, T_STOP, T_START, FACTS) if not r["passed"]]
    assert any("never returns 5xx" in n for n in failed)
    assert any("overview that starts during the outage is HTTP 200" in n for n in failed)


def test_slow_failures_and_missing_alert_are_caught():
    recs = [r if not (r.kind == "forecast" and r.status == 503) else Rec(r.t, r.kind, 503, 2.0)
            for r in healthy_run()]
    facts = {**FACTS, "alert_fired_at": None, "breaker_opened_at": None, "alert_resolved_at": None}
    failed = [r["name"] for r in drill.check_invariants(recs, T_STOP, T_START, facts) if not r["passed"]]
    assert any("fail fast" in n for n in failed)
    assert any("breaker opened" in n for n in failed)
    assert any("fires within 60 s" in n for n in failed)
    assert any("resolves" in n for n in failed)


def test_no_recovery_is_caught():
    recs = [r if not (r.kind == "overview" and r.t >= T_START) else Rec(r.t, r.kind, 200, 0.3, degraded=True)
            for r in healthy_run()]
    failed = [r["name"] for r in drill.check_invariants(recs, T_STOP, T_START, FACTS) if not r["passed"]]
    assert any("returns to fully healthy" in n for n in failed)


def test_report_files_are_written(tmp_path):
    recs = healthy_run()
    summary = drill.summarise(recs, T_STOP, T_START)
    inv = drill.check_invariants(recs, T_STOP, T_START, FACTS)
    path = drill.write_reports(tmp_path, summary, inv, {**FACTS, "t_stop_s": T_STOP},
                               {"rps": 10, "baseline": 45, "outage": 90, "recovery": 90})
    text = path.read_text(encoding="utf-8")
    assert "## Invariants" in text and "PASS" in text and (tmp_path / "forecast-outage-drill.json").exists()


def test_baseline_problems_flags_degraded_or_failing_baseline():
    R = drill.Rec
    clean = [R(1, "overview", 200, 0.1, False), R(1, "promise", 200, 0.1, False), R(1, "forecast", 200, 0.05)]
    assert drill.baseline_problems(clean, False) == []
    degraded = clean + [R(2, "overview", 200, 5.0, True)]
    assert any("degraded" in m for m in drill.baseline_problems(degraded, False))
    failing = clean + [R(2, "promise", 504, 20.0)]
    assert any("failed" in m for m in drill.baseline_problems(failing, False))
    assert any("breaker" in m for m in drill.baseline_problems(clean, True))


def test_overview_that_started_before_the_stop_may_finish_healthy():
    recs = healthy_run()
    # Began at t=44.5 (before the stop), finished at t=46 with a healthy answer: legitimate.
    recs.append(Rec(46.0, "overview", 200, 1.5, degraded=False))
    results = drill.check_invariants(recs, T_STOP, T_START, FACTS)
    assert all(r["passed"] for r in results), [r for r in results if not r["passed"]]
    # The same healthy answer for a request that began well after the stop is a real failure.
    recs.append(Rec(90.0, "overview", 200, 0.3, degraded=False))
    failed = [r["name"] for r in drill.check_invariants(recs, T_STOP, T_START, FACTS) if not r["passed"]]
    assert any("overview that starts during the outage" in n for n in failed)
