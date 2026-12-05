"""The xP harness on real 2025/26 data (skipped when there is no upstream checkout).

About a minute: one perturbation case through the production `redirect` (the loader's
`use_data_copy`, the real config's validation) on a copy made by `perturb.copy_data`, so the
extended corruption, the copy's view included, is shown to leave an honest read valid; and the
read-timing audit of three reads. Every read is checked to be 2025/26: this task never reads
the holdout.
"""

from __future__ import annotations

import functools
from collections.abc import Iterator
from pathlib import Path
from unittest import mock

import numpy as np
import pytest
from backtest.elo_check import corruption, load_settings
from backtest.perturb import copy_data, redirect
from backtest.perturb_files import file_rules
from backtest.run_backtest import default_timing
from backtest.snapshot_timing import deadlines, read_timing
from backtest.xp_inputs import baselines, pre_deadline_view
from backtest.xp_leakage import peeking_baselines, perturbation_case

import fpl.features
from fpl.ingest import ROOT, load_config, upstream_data_dir

CFG = load_config(ROOT / "config" / "pipeline.yaml")
DATA = upstream_data_dir(CFG)
SEASON = "2025-2026"
S = load_settings()["xp_backtest"]

pytestmark = pytest.mark.skipif(
    not (DATA / SEASON / "By Gameweek" / "GW38").exists(), reason="no upstream checkout")


@pytest.fixture(autouse=True)
def development_window_only() -> Iterator[None]:
    """Fail any read of a season other than 2025/26."""
    real = fpl.features.load_as_of

    def guarded(season: str, *a: object, **kw: object) -> dict:
        assert season == SEASON, f"read {season}: this task never reads the holdout"
        return real(season, *a, **kw)

    with mock.patch.object(fpl.features, "load_as_of", guarded):
        yield


def test_a_real_case_leaves_the_baselines_alone_and_catches_the_planted_leak(
        tmp_path: Path) -> None:
    p = S["perturbation"]
    dst = tmp_path / "data"
    copy_data(DATA, dst, [SEASON], list(p["files"]), CFG)
    fns = {"baselines": functools.partial(baselines, s=S, prem="prem"),
           "planted_leak": functools.partial(peeking_baselines, s=S, prem="prem")}
    out = perturbation_case(fns, SEASON, 20, DATA, dst, redirect, np.random.default_rng(3),
                            corruption({"perturbation": p}, CFG), file_rules(p["files"]),
                            "backtest", list(p["files"]), controls=["baselines"],
                            forbid=[DATA, ROOT / "data"],
                            view_rule=file_rules({"view": p["view"]})["view"])
    f = out["functions"]
    assert f["baselines"] == {"rows": f["baselines"]["rows"], "changed": 0, "error": None,
                              "by": None}
    assert f["baselines"]["rows"] > 500
    assert f["planted_leak"]["changed"] > 0
    assert out["control"]["baselines"]["changed"] > 0
    cells = out["corrupted_cells"]
    for name in ("results", "players", "playerstats", "player_gameweek_stats",
                 "playermatchstats", "shots", "incidents", "pre_deadline_view"):
        assert cells[name] > 0, name


def test_each_reads_player_fields_are_upstreams_before_its_deadline() -> None:
    """GW2's read used to be the GW1 snapshot, rewritten with GW15's state (29% of statuses
    differed); the pre-deadline view is what upstream held before the deadline."""
    fx = fpl.features.load_as_of(SEASON, 38, "backtest")["fact_fixture"]
    dl = deadlines(fx, "prem", int(CFG["loader"]["deadline_offset_minutes"]))
    reads = {g: pre_deadline_view(fpl.features.load_as_of(SEASON, g - 1, "backtest"))
             for g in (2, 3, 12)}
    t = S["snapshot_timing"]
    got = read_timing(ROOT / CFG["upstream"]["checkout_path"], CFG["upstream"]["data_dir"],
                      SEASON, dl, reads, t["fields"], float(t["late_share"])).set_index("target")
    assert not got.late.any()
    assert (got.not_upstream == 0).all() and (got.players > 500).all()
    assert (got.version < got.deadline).all()
    assert (got.filter(like="changed_") == 0).all().all()


def test_the_default_timing_hook_audits_each_scored_read() -> None:
    s = {**S, "seasons": [{"id": SEASON, "target_gameweeks": [2, 3]}]}
    finals = {SEASON: fpl.features.load_as_of(SEASON, 3, "backtest")}
    views = {SEASON: {g: pre_deadline_view(fpl.features.load_as_of(SEASON, g - 1, "backtest"))
                      for g in (2, 3)}}
    got = default_timing(CFG)(s, finals, views)
    assert got.target.tolist() == [2, 3] and (got.season == SEASON).all()
    assert not got.late.any()
