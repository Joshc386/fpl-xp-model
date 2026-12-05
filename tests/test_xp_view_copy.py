"""The harness's data copies carry the pre-deadline view (`perturb.copy_data`), and the
perturbation corrupts the copy's view rows of later deadlines (`perturb_view`), on the synthetic
upstream."""

from __future__ import annotations

import functools
import json
import shutil
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from backtest.elo_check import load_settings
from backtest.elo_data import HarnessError
from backtest.perturb import Corruption, copy_data, copy_upstream
from backtest.perturb_files import file_rules
from backtest.perturb_view import corrupt_view_after, corrupt_view_up_to
from backtest.xp_inputs import baselines
from backtest.xp_leakage import perturbation_case

import synth
from fpl.deadline_view import ViewError
from test_xp_perturb_files import FILES, RULES
from xp_synth import synth_reads

SEASON = synth.SEASON
S = load_settings()["xp_backtest"]
VIEW_RULE = file_rules({"view": S["perturbation"]["view"]})["view"]
C = Corruption((0, 9), (1200.0, 2200.0), (0.0, 4.0), "prem", 90)
HONEST = functools.partial(baselines, s=S, prem="prem")


@pytest.fixture
def copied(synth_upstream: tuple[Path, dict], tmp_path: Path) -> Path:
    root, cfg = synth_upstream
    dst = tmp_path / "data"
    copy_data(root / "data", dst, [SEASON], FILES, cfg)
    return dst


def view(data_dir: Path) -> pd.DataFrame:
    return pd.read_parquet(data_dir / "pre_deadline" / f"{SEASON}.parquet")


def test_a_copy_carries_the_checkouts_view(synth_upstream: tuple[Path, dict],
                                           copied: Path) -> None:
    root, _ = synth_upstream
    for name in (f"{SEASON}.parquet", f"{SEASON}.json"):
        assert (copied / "pre_deadline" / name).read_bytes() == \
            (root / "pre_deadline" / name).read_bytes()
    assert (copied / SEASON / "By Gameweek" / "GW38" / "matches.csv").exists()


def test_a_stale_view_is_refused_before_anything_is_copied(
        synth_upstream: tuple[Path, dict], tmp_path: Path) -> None:
    root, cfg = synth_upstream
    stale = tmp_path / "view"
    shutil.copytree(root / "pre_deadline", stale)
    record = stale / f"{SEASON}.json"
    info = json.loads(record.read_text(encoding="utf-8"))
    record.write_text(json.dumps({**info, "checkout_commit": "0" * 40}), encoding="utf-8")
    cfg = {**cfg, "paths": {**cfg["paths"], "pre_deadline_dir": str(stale)}}
    with pytest.raises(ViewError, match="stale"):
        copy_data(root / "data", tmp_path / "data", [SEASON], FILES, cfg)
    assert not (tmp_path / "data").exists()


def test_after_corrupts_only_the_view_rows_of_later_deadlines(copied: Path) -> None:
    before = view(copied)
    cells = corrupt_view_after(copied, SEASON, 12, np.random.default_rng(1), VIEW_RULE)
    after = view(copied)
    assert list(after.columns) == list(before.columns)
    assert after.dtypes.equals(before.dtypes)
    keys = sorted(VIEW_RULE.keys)
    pd.testing.assert_frame_equal(after[keys], before[keys])
    later = before.gw > 13  # as-of 12 reads the view of GW13
    pd.testing.assert_frame_equal(after[~later], before[~later])
    moved = [c for c in before.columns
             if c not in VIEW_RULE.keys and before.loc[later, c].nunique() > 1]
    assert "team_id" in moved and "price_tenths" in moved
    for c in moved:
        assert not after.loc[later, c].equals(before.loc[later, c]), c
    assert cells > 0


def test_the_control_corrupts_up_to_the_next_deadline_and_keeps_the_clubs(copied: Path
                                                                          ) -> None:
    before = view(copied)
    cells = corrupt_view_up_to(copied, SEASON, 12, np.random.default_rng(2), VIEW_RULE)
    after = view(copied)
    upto = before.gw <= 13
    pd.testing.assert_frame_equal(after[~upto], before[~upto])
    for c in VIEW_RULE.keys | VIEW_RULE.club:
        assert after.loc[upto, c].equals(before.loc[upto, c]), c
    assert not after.loc[upto].equals(before.loc[upto]) and cells > 0


def nearest_later_view(data_dir: Path, column: str) -> object:
    """A leak through the copy's view that reads only the nearest later deadline's row, GW
    as-of + 2 (a price rise or a knock known one deadline early)."""
    def predict(season: str, as_of_gw: int, mode: str) -> pd.DataFrame:
        out = HONEST(season, as_of_gw, mode)
        v = pd.read_parquet(data_dir / "pre_deadline" / f"{season}.parquet")
        later = v[v.gw == as_of_gw + 2].set_index("player_id")[column]
        return out.assign(peek=out.player_id.map(later))
    return predict


def changeable(df: pd.DataFrame, keep: frozenset[str]) -> list[str]:
    """The columns a corruption can change: not kept, and more than one value in the view."""
    return [c for c in df.columns if c not in keep and df[c].nunique(dropna=False) > 1]


def unchanged(before: pd.DataFrame, after: pd.DataFrame, rows: pd.Series, col: str) -> int:
    a, b = before.loc[rows, col].astype(object), after.loc[rows, col].astype(object)
    return int(((a == b).fillna(False).astype(bool) | (a.isna() & b.isna())).sum())


def test_after_changes_every_cell_of_the_nearest_later_deadline(copied: Path) -> None:
    """The view row a leak would most likely read, GW as-of + 2: every corruptible cell of it
    changes, so no single-row peek can come through unchanged."""
    before = view(copied)
    corrupt_view_after(copied, SEASON, 12, np.random.default_rng(1), VIEW_RULE)
    after = view(copied)
    nearest = before.gw == 14
    cols = changeable(before, VIEW_RULE.keys)
    # status is "a" throughout the synthetic view, so no corruption can change it.
    assert {"team_id", "price_tenths", "chance_next"} <= set(cols)
    assert {c: unchanged(before, after, nearest, c) for c in cols} == dict.fromkeys(cols, 0)


def test_the_control_changes_every_corruptible_cell_up_to_the_next_deadline(copied: Path
                                                                            ) -> None:
    before = view(copied)
    corrupt_view_up_to(copied, SEASON, 12, np.random.default_rng(2), VIEW_RULE)
    after = view(copied)
    cols = changeable(before, VIEW_RULE.keys | VIEW_RULE.club)
    upto = before.gw <= 13
    assert {c: unchanged(before, after, upto, c) for c in cols} == dict.fromkeys(cols, 0)


def test_a_view_rule_on_a_copy_without_a_view_is_refused(synth_upstream: tuple[Path, dict],
                                                         tmp_path: Path) -> None:
    src = synth_upstream[0] / "data"
    bare = tmp_path / "bare"
    copy_upstream(src, bare, [SEASON], FILES)
    for corrupt in (corrupt_view_after, corrupt_view_up_to):
        with pytest.raises(HarnessError, match="no pre-deadline view"):
            corrupt(bare, SEASON, 12, np.random.default_rng(1), VIEW_RULE)
    called = []

    def fn(season: str, as_of_gw: int, mode: str) -> pd.DataFrame:
        called.append(as_of_gw)
        return HONEST(season, as_of_gw, mode)
    with synth_reads(bare) as reads, pytest.raises(HarnessError, match="no pre-deadline view"):
        perturbation_case({"f": fn}, SEASON, 12, src, bare, reads.point,
                          np.random.default_rng(7), C, RULES, "backtest", FILES,
                          controls=["f"], forbid=[src], view_rule=VIEW_RULE)
    assert called == [] and reads.calls == []


@pytest.mark.parametrize("column", ["price_tenths", "chance_next"])
def test_the_case_catches_a_read_of_the_nearest_later_deadlines_view_and_restores_the_copy(
        synth_upstream: tuple[Path, dict], copied: Path, column: str) -> None:
    src = synth_upstream[0] / "data"
    original = (copied / "pre_deadline" / f"{SEASON}.parquet").read_bytes()
    fns = {"baselines": HONEST, "later_view": nearest_later_view(copied, column)}
    with synth_reads(copied) as reads:
        out = perturbation_case(fns, SEASON, 12, src, copied, reads.point,
                                np.random.default_rng(7), C, RULES, "backtest", FILES,
                                controls=["baselines"], forbid=[src], view_rule=VIEW_RULE)
    f = out["functions"]
    assert f["baselines"]["changed"] == 0 and f["baselines"]["error"] is None
    assert f["later_view"]["changed"] > 0
    assert out["corrupted_cells"]["pre_deadline_view"] > 0
    assert (copied / "pre_deadline" / f"{SEASON}.parquet").read_bytes() == original


def test_the_synthetic_reads_take_the_copys_own_view(copied: Path) -> None:
    """As a real read inside a data copy does (docs/data_contract.md, "Another data copy")."""
    fields = ["status", "price_tenths", "chance_next", "ep_next"]
    with synth_reads(copied):
        clean = HONEST(SEASON, 12, "backtest")[fields]
        corrupt_view_up_to(copied, SEASON, 12, np.random.default_rng(3), VIEW_RULE)
        moved = HONEST(SEASON, 12, "backtest")[fields]
    assert not clean.equals(moved)
