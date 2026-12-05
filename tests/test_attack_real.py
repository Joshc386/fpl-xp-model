"""Attack shares on the real upstream checkout (skipped when it is not there).

Internal consistency only: keys, ranges, position order and the club totals the shares
rebuild. Nothing here compares a prediction with an outcome; 2026/27 is the holdout.
"""

from __future__ import annotations

from collections.abc import Iterator

import pandas as pd
import pytest

from fpl.features import load_as_of
from fpl.ingest import ROOT, load_config, upstream_data_dir
from fpl.models import attack
from fpl.models.attack import OUT_COLUMNS, attack_shares, player_match_history
from fpl.models.elo import model_config

CFG = load_config(ROOT / "config" / "pipeline.yaml")
PENALTY_XG = float(model_config()["attack"]["penalty_xg"])
pytestmark = pytest.mark.skipif(
    not (upstream_data_dir(CFG) / "2026-2027" / "By Gameweek" / "GW10").exists(),
    reason="no upstream checkout",
)
READS = [("2025-2026", 38, "backtest"), ("2025-2026", 10, "backtest"),
         ("2026-2027", 10, "live")]


@pytest.fixture(scope="module")
def real() -> Iterator[dict]:
    """(tables, attack_shares) for each of `READS`, the loader memoised for the module."""
    cache: dict[tuple[str, int, str], dict] = {}

    def load(season: str, as_of: int, mode: str) -> dict:
        if (season, as_of, mode) not in cache:
            cache[(season, as_of, mode)] = load_as_of(season, as_of, mode)
        return cache[(season, as_of, mode)]

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(attack, "load_as_of", load)
        yield {r: (load(*r), attack_shares(*r)) for r in READS}


@pytest.mark.parametrize("read", READS)
def test_one_row_per_dim_player_player_with_bounded_shares(real: dict, read: tuple) -> None:
    tables, out = real[read]
    assert list(out.columns) == OUT_COLUMNS
    assert not out.player_id.duplicated().any()
    assert set(out.player_id) == set(tables["dim_player"].player_id)
    assert not out.isna().any().any()
    for col in ("npxg_share", "xa_share"):
        assert out[col].between(0, 1).all()


@pytest.mark.parametrize("read", READS)
def test_forwards_take_the_biggest_npxg_share_and_keepers_the_smallest(
        real: dict, read: tuple) -> None:
    _, out = real[read]
    mean = out[out.minutes >= 450].groupby("position").npxg_share.mean()
    assert mean["FWD"] > mean["MID"] > mean["DEF"] > mean["GKP"]


@pytest.mark.parametrize("read", READS)
def test_shares_times_team_on_the_pitch_rebuild_each_clubs_total(real: dict, read: tuple) -> None:
    # Within 15%: players who left the league are not in dim_player, and fact_player_match xG
    # differs from the shot table's (decided 2026-12-05; 2026/27 runs about 1.5% above it).
    tables, out = real[read]
    hist = player_match_history(tables, read[1], CFG["premier_league_tag"], PENALTY_XG)
    hist = hist.merge(out[["player_id", "npxg_share", "xa_share"]], on="player_id")
    total = hist.drop_duplicates(["match_id", "team_id"]).groupby("team_id")[
        ["team_npxg_match", "team_xa_match"]].sum()
    rebuilt = pd.DataFrame({
        "npxg": (hist.npxg_share * hist.team_npxg_on).groupby(hist.team_id).sum(),
        "xa": (hist.xa_share * hist.team_xa_on).groupby(hist.team_id).sum()})
    ratio = rebuilt.npxg / total.team_npxg_match, rebuilt.xa / total.team_xa_match
    for r in ratio:
        assert r.between(0.85, 1.15).all(), r.describe()


def test_2627_blank_shots_count_on_the_pitch(real: dict) -> None:
    tables, _ = real[("2026-2027", 10, "live")]
    shots = tables["fact_shot"]
    assert shots.player_id.isna().sum() > 100
    hist = player_match_history(tables, 10, CFG["premier_league_tag"], PENALTY_XG)
    open_play = shots[~shots.is_penalty & ~shots.is_own_goal]
    by_match = hist.drop_duplicates(["match_id", "team_id"]).team_npxg_match.sum()
    assert by_match == pytest.approx(open_play.xg.sum())
