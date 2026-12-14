"""Last season on the real data (skipped when the upstream checkout or the prior build is not
there): both routes against counts already logged. Nothing scores a prediction; 2026/27 isn't
read.
"""

from __future__ import annotations

import pytest

from fpl.features import load_as_of, load_prior_season
from fpl.ingest import ROOT, load_config, upstream_data_dir
from fpl.models.elo import model_config
from fpl.models.last_season import (
    LastSeason,
    load_last_season,
    prior_history,
    season_history,
    summarise,
)

CFG = load_config(ROOT / "config" / "pipeline.yaml")
PREM = CFG["premier_league_tag"]
PEN = float(model_config()["attack"]["penalty_xg"])
K = float(model_config()["minutes"]["prior_strength"])
LONG = int(load_config(ROOT / "config" / "scoring.yaml")["appearance"]["long_min_minutes"])
pytestmark = pytest.mark.skipif(
    not ((upstream_data_dir(CFG) / "2025-2026").exists()
         and (ROOT / CFG["paths"]["prior_dir"] / "2024-2025" / "build.json").exists()),
    reason="no upstream checkout or prior-season build",
)


@pytest.fixture(scope="module")
def prior() -> tuple:
    tables = load_prior_season("2024-2025")
    history = prior_history(tables, PREM, PEN)
    return tables, history, summarise(history, LONG, K)


@pytest.fixture(scope="module")
def season() -> tuple:
    tables = load_as_of("2025-2026", 38, "backtest")
    history = season_history(tables, 38, PREM, PEN)
    return tables, history, summarise(history, LONG, K)


def check_shape(history, out: LastSeason) -> None:
    assert not history.duplicated(["player_code", "match_id"]).any()
    # Per club: a mover can reach 39 in all (2024/25: four loans and recalls whose two clubs
    # had played different numbers of matches by the switch).
    assert history.groupby(["player_code", "team_id"]).size().max() <= 38
    rates = out.minutes
    assert rates.notna().all(axis=None)
    assert ((rates.drop(columns=["minutes_given_start", "minutes_given_bench"]) >= 0)
            & (rates.drop(columns=["minutes_given_start", "minutes_given_bench"]) <= 1)).all(
        axis=None)
    assert (rates.minutes_given_start <= 90).all() and (rates.minutes_given_bench <= 90).all()
    assert (out.attack.minutes > 0).all()


def test_prior_route_keeps_every_played_row(prior: tuple) -> None:
    tables, history, out = prior
    pm = tables["fact_player_match"]
    played = history[history.minutes > 0]
    assert len(played) == len(pm) and played.minutes.sum() == pm.minutes.sum()
    assert int(history.started.sum()) == 8360  # 760 club-matches x 11 (check 2)
    assert len(out.minutes) == pm.player_id.nunique() == 562
    assert out.attack.npxg.sum() == pytest.approx(
        (pm.xg - (pm.pens_scored + pm.pens_missed) * PEN).sum())
    check_shape(history, out)


def test_prior_route_counts_from_first_listing(prior: tuple) -> None:
    tables, history, _ = prior
    dp = tables["dim_player"].set_index("player_code")
    fx = tables["fact_fixture"].set_index("match_id").gw
    first = history.match_id.map(fx).groupby(history.player_code).min()
    assert (first >= dp.first_gw.reindex(first.index)).all()
    late = dp.first_gw.reindex(first.index) > 20  # listed after GW20 (31 such players)
    assert (first[late] > 20).all() and late.sum() == 31


def test_season_route_starts_match_fpl_starts(season: tuple) -> None:
    tables, history, out = season
    assert int(history.started.sum()) == 8360
    pg = tables["fact_player_gw"]
    prem_gws = set(tables["fact_fixture"].query("tournament == @PREM").gw)
    code = tables["dim_player"].set_index("player_id").player_code
    fpl = pg[pg.gw.isin(prem_gws)].groupby(pg.player_id.map(code)).starts.sum()
    ours = history.groupby("player_code").started.sum()
    assert (ours == fpl.reindex(ours.index)).all()
    check_shape(history, out)


def test_returning_players_at_2025_26_as_of_1() -> None:
    # decisions 2026-12-14: 404 of 699 players at 2025/26 as-of 1 have 2024/25 minutes.
    last = load_last_season("2025-2026", LONG, K, PEN)
    players = load_as_of("2025-2026", 1, "backtest")["dim_player"]
    assert len(players) == 699 and players.player_code.isin(last.minutes.index).sum() == 404
