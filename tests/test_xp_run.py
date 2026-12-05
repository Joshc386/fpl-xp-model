"""The xP backtest end to end on the synthetic season, with stub models built against the
hand-off interfaces: the holdout switch, an honest stub, the planted leak as the model,
component stubs (one raising by design), a hand-off violation, determinism and the headings."""

from __future__ import annotations

import copy
import functools
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pandas as pd
import pytest
from backtest.elo_check import load_settings
from backtest.elo_data import HarnessError, Skip
from backtest.run_backtest import main, run
from backtest.xp_inputs import VIEW_COLUMNS, last5_per_fixture, read
from backtest.xp_leakage import peeking_baselines
from backtest.xp_report import render
from backtest.xp_report_parts import skips_table
from backtest.xp_settings import HoldoutError, Predictors

import synth
from elo_check_runs import INFO
from elo_check_synth import BASE_CFG
from fpl.models.team_goals import InsufficientSampleError
from xp_synth import synth_reads

SEASON = synth.SEASON
HEADINGS = ["**Verdict:**", "**Code under test:**", "**Headline results:**",
            "**Calibration:**", "**Ranking:**", "**Component checks:**", "**Leakage:**",
            "**Early season:**", "**Weakest areas:**", "**Concerns:**",
            "**Open questions and blockers:**"]


def settings(**over: object) -> dict:
    s = copy.deepcopy(load_settings()["xp_backtest"])
    s["seasons"] = [{"id": SEASON, "target_gameweeks": [4, 9]}]
    s["holdout_seasons"] = ["2026-2027"]
    s["perturbation"]["cases"] = [{"season": SEASON, "as_of": 6}]
    s["static_check"]["paths"] = []
    s["gate"]["calibration_min_count"] = 5
    s["weakest"]["min_rows"] = 3
    s["metrics"]["top_n"] = 3
    # The stub team goals raise by design at as-of 3, the first read.
    s["expected_skips"] = {"team_goals": {
        SEASON: {3: "fpl.models.team_goals:InsufficientSampleError"}}}
    return s | over


def stub_xp(season: str, as_of_gw: int, mode: str) -> pd.DataFrame:
    """An honest stub of `fpl.xp.xp` (the contract's Combine row): one row per player per
    Premier League fixture of his club in the next 3 gameweeks, with `team_id`, `match_id`,
    `gw`, `xp_appear`, `xp_cards` and `xp_total` (points per fixture over his last 3 fixture
    gameweeks, plus a little)."""
    t = read(season, as_of_gw, mode)
    rate = last5_per_fixture(t, as_of_gw, "prem", 3)
    fx = t["fact_fixture"]
    fx = fx[(fx.tournament == "prem") & fx.gw.between(as_of_gw + 1, as_of_gw + 3)]
    players = list(zip(t["dim_player"].player_id, t["dim_player"].team_id, strict=True))
    return pd.DataFrame([
        {"player_id": p, "team_id": club, "match_id": m.match_id, "gw": m.gw,
         "xp_appear": 1.5, "xp_cards": -0.1, "xp_total": rate.get(p, 0.0) + 0.1 * (p % 3)}
        for m in fx.itertuples() for p, club in players
        if club in (m.home_team_id, m.away_team_id)])


def stub_minutes(season: str, as_of_gw: int, mode: str) -> pd.DataFrame:
    """An honest stub of the minutes component: p_60 per player per fixture, from his FPL
    minutes in the as-of gameweek."""
    t = read(season, as_of_gw, mode)
    fx = t["fact_fixture"]
    fx = fx[(fx.gw > as_of_gw) & (fx.tournament == "prem")]
    gw = t["fact_player_gw"]
    last = gw[gw.gw == as_of_gw].set_index("player_id").minutes
    rows = [{"player_id": p, "match_id": m.match_id, "gw": m.gw,
             "p_60": min(1.0, 0.1 + float(last.get(p, 0)) / 100)}
            for m in fx.itertuples()
            for p, club in zip(t["dim_player"].player_id, t["dim_player"].team_id, strict=True)
            if club in (m.home_team_id, m.away_team_id)]
    return pd.DataFrame(rows)


def stub_team_goals(season: str, as_of_gw: int, mode: str) -> pd.DataFrame:
    """An honest stub of team goals (`lambda_for` per team per fixture of the next 3
    gameweeks), raising by design at as-of 3 as the real one does before enough matches."""
    if as_of_gw == 3:
        raise InsufficientSampleError("too few finished matches")
    fx = read(season, as_of_gw, mode)["fact_fixture"]
    fx = fx[(fx.tournament == "prem") & fx.gw.between(as_of_gw + 1, as_of_gw + 3)]
    return pd.DataFrame([{"team_id": int(t), "match_id": m.match_id, "gw": m.gw,
                          "lambda_for": 1.0 + 0.1 * int(t)}
                         for m in fx.itertuples() for t in (m.home_team_id, m.away_team_id)])


def peeking_xp(season: str, as_of_gw: int, mode: str) -> pd.DataFrame:
    """The planted leak dressed as a model: next gameweek's actual points."""
    s = settings()
    out = peeking_baselines(season, as_of_gw, mode, s=s, prem="prem")
    return out[["player_id", "team_id", "gw"]].assign(
        match_id="any", xp_appear=0.0, xp_cards=0.0, xp_total=out.last5)


def timing(s: dict, finals: dict, views: dict, late: tuple[int, ...] = ()) -> pd.DataFrame:
    """A stand-in for the git-history check of each read's player fields: the reads for the
    `late` target gameweeks are late. Checks it is given every scored read's player fields."""
    reads = views[SEASON]
    assert all(list(v.columns) == VIEW_COLUMNS and len(v) for v in reads.values())
    return pd.DataFrame([{"season": SEASON, "target": g, "deadline": "", "version": "",
                          "commit": "abc1234", "players": len(v), "not_upstream": 0,
                          "changed_status": 0.5 if g in late else 0.0, "late": g in late,
                          "note": ""} for g, v in sorted(reads.items())])


late_timing = functools.partial(timing, late=(6,))


def do_run(src: Path, preds: Predictors, s: dict | None = None, **kw: object) -> dict:
    with synth_reads(src) as reads:
        out = run(s or settings(), preds, synth.synth_cfg(BASE_CFG, src.parent), src,
                  point=reads.point, timing=kw.pop("timing", timing), **kw)
    out["_calls"] = reads.calls
    return out


@pytest.fixture(scope="module")
def src(synth_upstream: tuple[Path, dict]) -> Path:
    return synth_upstream[0] / "data"


@pytest.fixture(scope="module")
def honest(src: Path) -> dict:
    return do_run(src, Predictors(model=stub_xp, components={
        "minutes": stub_minutes, "team_goals": stub_team_goals}))


def test_a_holdout_season_is_refused_without_the_switch_before_any_read(src: Path) -> None:
    s = settings(seasons=[{"id": "2026-2027", "target_gameweeks": [2, 10]}])
    with synth_reads(src) as reads, pytest.raises(HoldoutError, match="holdout"):
        run(s, Predictors(), BASE_CFG, src, point=reads.point, timing=timing)
    assert reads.calls == []


def test_a_holdout_perturbation_case_is_refused_before_any_read(src: Path) -> None:
    s = settings()
    s["perturbation"]["cases"] = [{"season": "2026-2027", "as_of": 3}]
    refused = pytest.raises(HoldoutError, match="2026-2027")
    with synth_reads(src) as reads, refused, \
            mock.patch("backtest.run_backtest.copy_data") as copied:
        run(s, Predictors(), BASE_CFG, src, point=reads.point, timing=timing)
    assert reads.calls == [] and not copied.called


@pytest.mark.parametrize("held", [[SEASON], []], ids=["holdout-touched", "none-touched"])
def test_the_holdout_switch_is_refused_before_any_read(src: Path, held: list[str]) -> None:
    """Until the loader has an accessor for the view's `checkout_ends_early` flags, a holdout
    look can't leave the flagged target gameweeks out, so the switch itself is refused."""
    refused = pytest.raises(HoldoutError, match="accessor for .*checkout_ends_early")
    with synth_reads(src) as reads, refused, \
            mock.patch("backtest.run_backtest.copy_data") as copied:
        run(settings(holdout_seasons=held), Predictors(), BASE_CFG, src, point=reads.point,
            timing=timing, allow_holdout=True)
    assert reads.calls == [] and not copied.called


def test_the_holdout_flag_on_the_command_line_is_refused_before_any_read(src: Path) -> None:
    refused = pytest.raises(HoldoutError, match="checkout_ends_early")
    with synth_reads(src) as reads, refused, \
            mock.patch("backtest.run_backtest.run_info") as info, \
            mock.patch("backtest.run_backtest.collect") as walked, \
            mock.patch("backtest.run_backtest.copy_data") as copied:
        main(["--holdout", "--baselines-only"])
    assert reads.calls == [] and not (info.called or walked.called or copied.called)


def test_every_predictor_is_scored_on_identical_rows_in_backtest_mode(honest: dict) -> None:
    df = honest["scored"]
    assert sorted(df.gw.unique()) == list(range(4, 10))
    assert df[["ep_next", "last5", "ppg", "model"]].notna().all().all()
    assert {c[2] for c in honest["_calls"]} == {"backtest"}
    assert {c[1] for c in honest["_calls"]} <= set(range(3, 10))  # as-of g-1, final 9
    head = honest["summary"]["all"]["headline"].set_index("predictor")
    assert head.n.nunique() == 1 and head.loc["model", "n"] == len(df)


def test_the_honest_run_passes_leakage_and_catches_the_planted_leak(honest: dict) -> None:
    met = honest["leakage_met"]
    assert met == {"perturbation": True, "planted_leak_caught": True, "copy_reached": True,
                   "static": True, "refit": True, "pre_deadline_view": True}
    case = honest["leakage"]["cases"][0]
    assert set(case["functions"]) == {"baselines", "model", "minutes", "team_goals",
                                      "planted_leak"}
    assert case["functions"]["team_goals"]["changed"] == 0
    assert case["corrupted_cells"]["pre_deadline_view"] > 0


def full(src: Path, s: dict) -> dict:
    return do_run(src, Predictors(model=stub_xp, components={
        "minutes": stub_minutes, "team_goals": stub_team_goals}), s)


def test_a_perturbation_case_at_an_expected_skip_is_skipped_end_to_end(src: Path) -> None:
    """Team goals raise by design at as-of 3 (listed): that case skips them on every run and
    scores the rest, and the as-of 6 case shows they read the copy."""
    s = settings()
    s["perturbation"]["cases"] = [{"season": SEASON, "as_of": 3}, {"season": SEASON, "as_of": 6}]
    out = full(src, s)
    early, later = out["leakage"]["cases"]
    for side in ("functions", "control"):
        got = early[side]["team_goals"]
        assert got["skipped"].startswith("InsufficientSampleError") and got["changed"] == 0
        assert got["error"] is None and "skipped" not in later[side]["team_goals"]
        assert not any("skipped" in early[side][f] for f in ("baselines", "model", "minutes"))
    assert early["functions"]["minutes"]["changed"] == 0
    assert early["control"]["minutes"]["changed"] > 0
    assert later["control"]["team_goals"]["changed"] > 0
    assert all(out["leakage_met"].values())
    # The cases' skips are their own: the walk-forward's skip log is unchanged.
    assert [(x.function, x.as_of) for x in out["skips"].skips] == [("team_goals", 3)]
    assert out["skips"].unraised == []
    leak = render(out, INFO).split("**Leakage:**")[1]
    assert "skipped by design: InsufficientSampleError" in leak
    assert "1 skipped by design." in leak


def test_a_function_skipped_in_every_case_has_not_shown_it_reads_the_copy(src: Path) -> None:
    s = settings()
    s["perturbation"]["cases"] = [{"season": SEASON, "as_of": 3}]
    met = full(src, s)["leakage_met"]
    assert met["perturbation"] and met["planted_leak_caught"]
    assert met["copy_reached"] is False


def test_the_report_lists_the_walk_forwards_skips_by_design(honest: dict) -> None:
    head = render(honest, INFO).split("**Headline results:**")[1].split("**Calibration:**")[0]
    assert "Reads skipped by design" in head
    row = next(ln for ln in head.splitlines() if ln.startswith("| team_goals |"))
    assert [x.strip() for x in row.strip("|").split("|")] == [
        "team_goals", SEASON, "GW4", "3", "InsufficientSampleError",
        "too few finished matches", "its own diagnostics"]


def test_the_skips_table_groups_consecutive_gameweeks_and_says_what_is_left_out() -> None:
    skips = [Skip("team_goals", "2025-2026", g, "InsufficientSampleError", "few") for g in (1, 2)]
    skips += [Skip("team_goals", "2026-2027", 1, "MissingSeedError", "no seed"),
              Skip("model", "2025-2026", 5, "ValueError", "x"),
              Skip("model", "2025-2026", 7, "ValueError", "x")]
    rows = [[x.strip() for x in ln.strip("|").split("|")]
            for ln in skips_table(skips).splitlines()[2:]]
    assert rows == [
        ["model", "2025-2026", "GW6, GW8", "5, 7", "ValueError", "x", "every predictor"],
        ["team_goals", "2025-2026", "GW2-3", "1-2", "InsufficientSampleError", "few",
         "its own diagnostics"],
        ["team_goals", "2026-2027", "GW2", "1", "MissingSeedError", "no seed",
         "its own diagnostics"]]
    assert skips_table([]) == "None."


def test_the_planted_leak_as_the_model_fails_the_leakage_criteria(src: Path) -> None:
    out = do_run(src, Predictors(model=peeking_xp))
    assert out["leakage_met"]["perturbation"] is False
    assert out["gate"]["model"]["passed"] is False


def test_components_are_diagnosed_when_built_and_reported_missing_otherwise(honest: dict
                                                                            ) -> None:
    comp = honest["components"]
    summary = comp["minutes"]["summary"].set_index("group")
    assert summary.loc["all", "n"] == summary.loc["Europe", "n"] + summary.loc["rest", "n"]
    assert summary.loc["all", "n"] > 0
    assert set(comp) == {"minutes", "team_goals"}
    # The outcome-free minutes rows: those that entered the set by a recent start (every
    # synthetic row does; the subset is checked in test_xp_components).
    rows = comp["minutes"]["rows"]
    free = comp["minutes"]["summary_started"].set_index("group")
    assert 0 < free.loc["all", "n"] == int(rows.started.sum())
    assert comp["minutes"]["bins_started"]["count"].sum() == free.loc["all", "n"]
    # Team goals skipped GW4 (as-of 3, by design) and scored the rest.
    assert sorted(set(comp["team_goals"]["rows"].gw)) == list(range(5, 10))
    assert [(x.function, x.as_of) for x in honest["skips"].skips] == [("team_goals", 3)]


def test_a_model_missing_a_player_stops_the_run(src: Path) -> None:
    def short(season: str, as_of_gw: int, mode: str) -> pd.DataFrame:
        return stub_xp(season, as_of_gw, mode).query("player_id != 1")

    with pytest.raises(HarnessError, match="no prediction"):
        do_run(src, Predictors(model=short))


def test_the_evaluation_set_depends_on_no_predictor(honest: dict, src: Path) -> None:
    def contrarian(season: str, as_of_gw: int, mode: str) -> pd.DataFrame:
        out = stub_xp(season, as_of_gw, mode)
        return out.assign(xp_total=(out.player_id % 2) * 0.0 - out.xp_total)

    keys = ["season", "gw", "player_id"]
    base = do_run(src, Predictors())["scored"][keys]
    other = do_run(src, Predictors(model=contrarian))["scored"][keys]
    assert honest["scored"][keys].equals(base) and other.equals(base)
    assert honest["counts"].equals(do_run(src, Predictors())["counts"])


def test_the_report_has_every_heading_and_is_deterministic(honest: dict, src: Path) -> None:
    text = render(honest, INFO)
    positions = [text.index(h) for h in HEADINGS]
    assert positions == sorted(positions)
    assert "dry run" in text and "| pre_deadline_view | pass |" in text
    assert "pre-deadline view" in checklist_line(text, "Price, status and ownership")
    assert "minus 90 minutes" in text and "Controls:" in text
    assert "started one of" in text.split("**Component checks:**")[1]
    assert "checkout_ends_early" in text.split("**Open questions and blockers:**")[1]
    para = next(ln for ln in text.split("\n\n") if ln.startswith("**Perturbation test.**"))
    para = " ".join(para.split())
    assert "pre-deadline view's rows for the deadlines after GW a+1" in para
    assert "the view's rows up to GW a+1" in para
    again = do_run(src, Predictors(model=stub_xp, components={
        "minutes": stub_minutes, "team_goals": stub_team_goals}))
    assert render(again, INFO) == text


def test_baselines_only_scores_the_three_baselines_and_dry_runs_the_gate(src: Path) -> None:
    out = do_run(src, Predictors())
    assert "model" not in out["scored"].columns
    assert set(out["gate"]) == {"last5", "ppg"}
    assert out["components"] == {}
    text = render(out, INFO)
    assert "**Verdict:** none, harness build" in text


def test_a_run_scoring_only_components_says_so_in_its_verdict(src: Path) -> None:
    out = do_run(src, Predictors(components={"minutes": stub_minutes}))
    text = render(out, INFO)
    assert "**Verdict:** none: component diagnostics" in text
    assert "baselines only" not in text


def test_a_late_read_fails_the_pre_deadline_view_criterion(src: Path) -> None:
    """A read holding player fields from after the deadline (the audit's GW6) fails the
    leakage criteria, and the report lists the criterion with the others."""
    out = do_run(src, Predictors(), timing=late_timing)
    met = dict(out["leakage_met"])
    assert met.pop("pre_deadline_view") is False and all(met.values())
    text = render(out, INFO)
    assert "| pre_deadline_view | FAIL |" in text and "late reads" in text
    assert "pre_deadline_view" not in checklist_line(text, "Features for gameweek g")
    price = checklist_line(text, "Price, status and ownership")
    assert "| FAIL |" in price and "late reads" in price and "pre_deadline_view" in price


def test_only_the_price_row_carries_the_late_read_note() -> None:
    """Late reads fail `pre_deadline_view`, which only the "Price, status" row's result
    follows, so only that row says so."""
    from backtest.xp_report_parts import CHECKLIST, checklist
    met = {k: True for _, k in CHECKLIST} | {"planted_leak_caught": True,
                                            "copy_reached": True, "pre_deadline_view": False}
    text = checklist(met, True, ["GW6"])
    assert "pre_deadline_view" not in checklist_line(text, "Features for gameweek g")
    assert "pre_deadline_view" in checklist_line(text, "Price, status and ownership")


def checklist_line(text: str, item: str) -> str:
    return next(ln for ln in text.splitlines() if ln.startswith(f"| {item}"))


def test_the_synthetic_reads_reach_a_module_holding_the_loader_by_name(
        src: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A real component imports load_as_of by name: inside the swap it reads the synthetic
    season, not the real checkout."""
    import types

    from fpl.features import load_as_of
    holder = types.ModuleType("fpl.models.planted_component")
    holder.load_as_of = load_as_of
    monkeypatch.setitem(sys.modules, holder.__name__, holder)
    with synth_reads(src) as reads:
        holder.load_as_of(SEASON, 3, "backtest")
    assert reads.calls == [(SEASON, 3, "backtest")]
    assert holder.load_as_of is load_as_of


def reads_the_real_data(src: Path) -> object:
    """A model that adds the next gameweek's points, read straight from the real data."""
    def predict(season: str, as_of_gw: int, mode: str) -> pd.DataFrame:
        out = stub_xp(season, as_of_gw, mode)
        path = src / season / "By Gameweek" / f"GW{as_of_gw + 1}" / "player_gameweek_stats.csv"
        pts = pd.read_csv(path).set_index("id").event_points
        return out.assign(xp_total=out.xp_total + out.player_id.map(pts).fillna(0.0))
    return predict


def starts_a_process(season: str, as_of_gw: int, mode: str) -> pd.DataFrame:
    """A model that starts a process (which could read anything)."""
    subprocess.run([sys.executable, "-c", "pass"], check=True)
    return stub_xp(season, as_of_gw, mode)


def test_a_model_reading_the_real_data_fails_a_full_run(src: Path) -> None:
    out = do_run(src, Predictors(model=reads_the_real_data(src)))
    assert out["leakage_met"]["perturbation"] is False
    got = out["leakage"]["cases"][0]["functions"]["model"]
    assert got["changed"] is None and "outside the scratch copy" in got["error"]
    assert out["leakage"]["cases"][0]["functions"]["baselines"]["changed"] == 0


def test_a_model_starting_a_process_fails_a_full_run(src: Path) -> None:
    out = do_run(src, Predictors(model=starts_a_process))
    assert out["leakage_met"]["perturbation"] is False
    assert "subprocess.Popen" in out["leakage"]["cases"][0]["functions"]["model"]["error"]
