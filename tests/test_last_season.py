"""Last season for the early-season blend (brief 6, "Horizon and aggregation"; CONTEXT.md
**Last season**): both routes give each player's five minutes rates and attack sums.

Prior route (2024/25 style), clubs 10, 20, 30, all matches complete:
  m1 GW1 10 v 20, m2 GW2 30 v 10, m3 GW3 20 v 30, m4 GW4 10 v 20.
  1 MID, club 10, listed GW1: m1 start 90 (one scored penalty), m2 start 45, m4 on for 20.
  2 DEF, club 10, listed GW2: m2 start 90; not in m4's squad.
  3 FWD, mover 30 -> 20, listed GW1: m2 for 30 (start 90), m4 for 20 (on for 30); so 30's
    matches up to m2 count, then 20's after it (m3, where he didn't play, and m4).
  4 GKP, club 10: listed, never played, so no last season.
One player per position, so each shrunk rate equals his own (the position prior is his).

Season route (2025/26 style, read at its last gameweek 3), clubs 1 and 2:
  s1 GW1 1 v 2, s2 GW2 2 v 1, s3 GW3 1 v 2, and a GW2 cup match c1 that never counts.
  11 MID: s1 start 90, s2 start off at 60, s3 unused (a 0-minute row), c1 start 90.
  12 FWD, listed from GW2: s2 on at 60, s3 start 90.
  21 DEF, club 2: starts all three. 13 GKP, club 1: only a 0-minute row, so no last season.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from fpl.models.attack_history import player_match_history
from fpl.models.last_season import (
    LastSeason,
    previous_season,
    prior_history,
    season_history,
    summarise,
)
from shot_tables import frame

PREM = "prem"
PEN = 0.7884
LONG = 60  # scoring.yaml appearance.long_min_minutes
K = 1.0  # minutes.prior_strength


def side(mid: str, gw: int, day: str, home: int, away: int, npxg: tuple[float, float]) -> dict:
    return {"match_id": mid, "season": "s", "gw": gw, "kickoff_utc": f"2024-{day}T14:00:00Z",
            "tournament": PREM, "home_team_id": home, "away_team_id": away, "finished": True,
            "stats_complete": True, "home_npxg": npxg[0], "away_npxg": npxg[1]}


def pm_row(pid: int, team: int, mid: str, minutes: int, started: bool, xg: float = 0.0,
           xa: float = 0.0, pens_scored: int = 0) -> dict:
    return {"player_id": pid, "team_id": team, "match_id": mid, "minutes": minutes,
            "started": started, "xg": xg, "xa": xa, "pens_scored": pens_scored,
            "pens_missed": 0}


def prior_tables() -> dict[str, pd.DataFrame]:
    fixtures = [side("m1", 1, "08-17", 10, 20, (1.2, 0.6)),
                side("m2", 2, "08-24", 30, 10, (0.9, 0.6)),
                side("m3", 3, "08-31", 20, 30, (1.0, 1.0)),
                side("m4", 4, "09-14", 10, 20, (0.9, 0.45))]
    players = [(1, 10, "MID", 1), (2, 10, "DEF", 2), (3, 20, "FWD", 1), (4, 10, "GKP", 1)]
    pm = [pm_row(1, 10, "m1", 90, True, xg=0.3 + PEN, xa=0.2, pens_scored=1),
          pm_row(1, 10, "m2", 45, True, xg=0.1),
          pm_row(1, 10, "m4", 20, False, xa=0.1),
          pm_row(2, 10, "m2", 90, True, xa=0.1),
          pm_row(3, 30, "m2", 90, True, xg=0.4),
          pm_row(3, 20, "m4", 30, False, xg=0.2)]
    return {
        "fact_fixture": pd.DataFrame(fixtures),
        "dim_player": pd.DataFrame(
            [{"player_id": p, "player_code": 1000 + p, "team_id": t, "position": pos,
              "first_gw": g} for p, t, pos, g in players]).astype({"first_gw": "Int64"}),
        "fact_player_match": pd.DataFrame(pm),
    }


@pytest.fixture(scope="module")
def prior() -> LastSeason:
    return summarise(prior_history(prior_tables(), PREM, PEN), LONG, K)


def test_a_player_who_never_played_has_no_last_season(prior: LastSeason) -> None:
    assert set(prior.minutes.index) == set(prior.attack.index) == {1001, 1002, 1003}


def test_prior_rates_count_club_matches_from_first_listing(prior: LastSeason) -> None:
    r = prior.minutes
    # 2 was listed at GW2, so m1 isn't a non-start: 1 of 2, not 1 of 3.
    assert r.start_rate.to_dict() == pytest.approx({1001: 2 / 3, 1002: 1 / 2, 1003: 1 / 3})
    assert r.loc[1001].to_dict() == pytest.approx({
        "start_rate": 2 / 3, "p60_given_start": 1 / 2, "minutes_given_start": 67.5,
        "bench_rate": 1.0, "minutes_given_bench": 20.0})
    # 3: m3 (for his new club, unplayed) and m4 are matches he didn't start.
    assert r.loc[1003, ["bench_rate", "minutes_given_bench"]].tolist() == pytest.approx(
        [1 / 2, 30.0])
    # 2 never came off the bench: his position has no bench minutes, so the league's (20, 30).
    assert r.loc[1002, ["bench_rate", "minutes_given_bench"]].tolist() == pytest.approx(
        [0.0, 25.0])


def test_prior_attack_sums_use_match_npxg_times_minutes(prior: LastSeason) -> None:
    a = prior.attack
    # 1: team npxG on 1.2 x 90/90 + 0.6 x 45/90 + 0.9 x 20/90; club xA 0.2, 0.1 and 0.1.
    assert a.loc[1001].to_dict() == pytest.approx({
        "minutes": 155, "npxg": 0.4, "team_npxg_on": 1.7, "xa": 0.3,
        "team_xa_on": 0.2 + 0.1 * 45 / 90 + 0.1 * 20 / 90})
    assert a.loc[1003, ["npxg", "team_npxg_on"]].tolist() == pytest.approx(
        [0.6, 0.9 + 0.45 * 30 / 90])


def test_a_mover_with_a_third_club_fails() -> None:
    t = prior_tables()
    pm = t["fact_player_match"]
    t["fact_player_match"] = pd.concat(
        [pm, pd.DataFrame([pm_row(3, 10, "m1", 90, True)])], ignore_index=True)
    with pytest.raises(ValueError, match="clubs"):
        prior_history(t, PREM, PEN)


def season_tables() -> dict[str, pd.DataFrame]:
    nan = np.nan
    fixtures = [
        {"match_id": mid, "season": "s", "gw": g, "kickoff_utc": "x", "tournament": tour,
         "home_team_id": h, "away_team_id": a, "finished": True, "stats_complete": True,
         "home_npxg": 0.5, "away_npxg": 0.5}
        for mid, g, h, a, tour in [("s1", 1, 1, 2, PREM), ("s2", 2, 2, 1, PREM),
                                   ("s3", 3, 1, 2, PREM), ("c1", 2, 1, 3, "cup")]]
    pm = [{"player_id": p, "team_id": t, "match_id": m, "minutes": mins, "xg": xg, "xa": xa}
          for p, t, m, mins, xg, xa in [
              (11, 1, "s1", 90, 0.3, 0.1), (11, 1, "s2", 60, 0.1, 0.0), (11, 1, "s3", 0, 0, 0),
              (11, 1, "c1", 90, 1.0, 1.0), (12, 1, "s2", 30, 0.2, 0.0),
              (12, 1, "s3", 90, 0.4, 0.2), (21, 2, "s1", 90, 0.5, 0.0),
              (21, 2, "s2", 90, 0.0, 0.0), (21, 2, "s3", 90, 0.0, 0.0),
              (13, 1, "s1", 0, 0, 0)]]
    spells = [{"player_id": p, "team_id": t, "match_id": m, "spell_start": s, "spell_end": e,
               "spell_repaired": False}
              for p, t, m, s, e in [(11, 1, "s1", 0.0, nan), (11, 1, "s2", 0.0, 60.0),
                                    (12, 1, "s2", 60.0, nan), (12, 1, "s3", 0.0, nan),
                                    (21, 2, "s1", 0.0, nan), (21, 2, "s2", 0.0, nan),
                                    (21, 2, "s3", 0.0, nan)]]
    shots = [{"match_id": m, "shot_index": i, "team_id": t, "player_id": p, "minute": int(c),
              "clock": c, "situation": "regular", "outcome": "miss", "xg": xg,
              "is_penalty": False, "is_own_goal": False}
             for i, (m, t, p, c, xg) in enumerate([
                 ("s1", 1, 11, 10.0, 0.3), ("s2", 1, 11, 30.0, 0.1), ("s2", 1, 12, 70.0, 0.2),
                 ("s3", 1, 12, 50.0, 0.4), ("s1", 2, 21, 20.0, 0.5)])]
    gws = [{"player_id": p, "team_id": t, "season": "s", "gw": g}
           for p, t, gs in [(11, 1, [1, 2, 3]), (12, 1, [2, 3]), (21, 2, [1, 2, 3]),
                            (13, 1, [1, 2, 3])] for g in gs]
    players = [{"player_id": p, "player_code": 2000 + p, "team_id": t, "position": pos}
               for p, t, pos in [(11, 1, "MID"), (12, 1, "FWD"), (21, 2, "DEF"),
                                 (13, 1, "GKP")]]
    return {
        "fact_fixture": frame("fact_fixture", fixtures),
        "fact_player_match": frame("fact_player_match", pm),
        "fact_player_spell": frame("fact_player_spell", spells),
        "fact_shot": frame("fact_shot", shots),
        "fact_player_gw": frame("fact_player_gw", gws),
        "dim_player": frame("dim_player", players),
    }


@pytest.fixture(scope="module")
def season() -> LastSeason:
    return summarise(season_history(season_tables(), 3, PREM, PEN), LONG, K)


def test_season_route_starts_come_from_spells_and_listing(season: LastSeason) -> None:
    r = season.minutes
    assert set(r.index) == {2011, 2012, 2021}
    # 11: s1 and s2 started of s1-s3, the cup match left out; 12 listed from GW2.
    assert r.start_rate.to_dict() == pytest.approx({2011: 2 / 3, 2012: 1 / 2, 2021: 1.0})
    assert r.loc[2011, ["p60_given_start", "minutes_given_start", "bench_rate"]].tolist() == (
        pytest.approx([1.0, 75.0, 0.0]))


def test_season_route_attack_sums_match_the_attack_history(season: LastSeason) -> None:
    t = season_tables()
    want = (player_match_history(t, 3, PREM, PEN)
            .assign(player_code=lambda d: d.player_id + 2000)
            .groupby("player_code")[["minutes", "npxg", "team_npxg_on", "xa", "team_xa_on"]]
            .sum())
    pd.testing.assert_frame_equal(season.attack.sort_index(), want.sort_index(),
                                  check_dtype=False)
    # 11: on for club 1's 0.3 in s1 and its 0.1 (not 12's 0.2 at 70) in s2.
    assert season.attack.loc[2011, "team_npxg_on"] == pytest.approx(0.4)


def test_previous_season_is_the_prior_build_or_a_season_read() -> None:
    cfg = {"seasons": [{"id": "2025-2026", "gameweeks": 38}, {"id": "2026-2027",
                                                             "gameweeks": 38}],
           "prior_seasons": [{"id": "2024-2025"}]}
    assert previous_season("2025-2026", cfg) == ("2024-2025", None)
    assert previous_season("2026-2027", cfg) == ("2025-2026", 38)
    assert previous_season("2025-2026", {"seasons": cfg["seasons"]}) is None
