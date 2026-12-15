"""The minutes component's early-season blend (brief 6, "Horizon and aggregation"; CONTEXT.md
**Early-season blend**): each of the five rates is w x this season's + (1 - w) x last season's,
w = n / (n + k), n his club's fixtures this season while FPL listed him (a double counts 2).

As-of 5, club 1 at home to club 2 in GW1-10, with a double in GW3 (also away at club 3):
  10 and 12 (MID) start every fixture for 90 minutes, so this season they have start rate 1,
     P(60 | start) 1, 90 minutes a start, and the bench rate and its minutes 0 (no bench
     observation anywhere). n = 6.
  11 (MID) is listed but has no gameweek yet: n = 0.
Last season holds 10 and 11 (codes 1010 and 1011), not 12.
"""

from __future__ import annotations

import dataclasses

import pandas as pd
import pytest

from fpl.models.minutes import MinutesSettings, minutes_from_tables
from minutes_tables import PREM, tables

SETTINGS = MinutesSettings(windows=(1, 3, 6), weights=(1.0, 1.0, 1.0), prior_strength=1.0,
                           second_fixture_discount=0.1, long_minutes=60, max_horizon=5,
                           blend_matches=6.0)
RATES = ["start_rate", "p60_given_start", "minutes_given_start", "bench_rate",
         "minutes_given_bench"]
LAST = pd.DataFrame([(1010, 0.5, 0.8, 80.0, 0.4, 20.0), (1011, 0.2, 0.5, 70.0, 0.6, 15.0)],
                    columns=["player_code", *RATES]).set_index("player_code")


def blend_tables() -> dict[str, pd.DataFrame]:
    """The read described in the module docstring."""
    weeks = {g: (180, 2) if g == 3 else (90, 1) for g in range(1, 6)}
    history = [(p, 1, g, m, s) for p in (10, 12) for g, (m, s) in weeks.items()]
    fixtures = [(g, 1, 2) for g in range(1, 11)] + [(3, 3, 1)]
    t = tables(history, fixtures, [(11, 1, "MID", "a", None)])
    t["dim_player"] = t["dim_player"].assign(player_code=t["dim_player"].player_id + 1000)
    return t


def gw7(out: pd.DataFrame) -> pd.DataFrame:
    """Each player's outputs in GW7, a single fixture after the next gameweek."""
    return out[out.gw == 7].set_index("player_id")[["p_appear", "p_start", "p_60",
                                                    "exp_minutes"]]


def test_each_rate_is_weighted_by_fixtures_listed_against_last_season() -> None:
    got = gw7(minutes_from_tables(blend_tables(), 5, SETTINGS, PREM, LAST))
    # 10: n = 6 (GW3's double counts 2), k = 6, so w = 1/2: start 0.75, P(60 | start) 0.9,
    # 85 minutes a start, bench rate 0.2 at 10 minutes.
    assert got.loc[10].tolist() == pytest.approx([0.75 + 0.25 * 0.2, 0.75, 0.75 * 0.9,
                                                  0.75 * 85 + 0.25 * 0.2 * 10])
    # 11: n = 0, so w = 0 and last season's rates stand.
    assert got.loc[11].tolist() == pytest.approx([0.2 + 0.8 * 0.6, 0.2, 0.2 * 0.5,
                                                  0.2 * 70 + 0.8 * 0.6 * 15])
    # 12: no last season, so this season's rates stand.
    assert got.loc[12].tolist() == pytest.approx([1.0, 1.0, 1.0, 90.0])


def test_with_k_0_a_last_season_changes_nothing() -> None:
    t = blend_tables()
    v1 = minutes_from_tables(t, 5, SETTINGS, PREM)
    k0 = minutes_from_tables(t, 5, dataclasses.replace(SETTINGS, blend_matches=0.0), PREM, LAST)
    pd.testing.assert_frame_equal(k0, v1, check_exact=True)
