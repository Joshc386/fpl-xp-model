"""The attack shares' early-season blend (brief 6, "Horizon and aggregation"; CONTEXT.md
**Early-season blend**): last season's own and on-the-pitch npxG and xA join this season's at a
discount d before the shrinkage toward the club-position prior, which stays this season's:
    share = (own + d x own last + k x prior) / (on the pitch + d x on the pitch last + k)

This season is `test_attack_shares.two_club_history` (club 1: 1.8 npxG, 0.9 xA in one match;
club 2: 0.9 and 0.45). Last season, by code (player_id + 100):
  1 (FWD, club 1), a regular: own npxG 6.0 of 30.0 on the pitch, xA 2.0 of 15.0.
  2 (FWD, club 2), a backup: own npxG 0.2 of 2.0, xA 0.1 of 1.0.
  4 (MID, club 2), no minutes yet this season: own npxG 1.0 of 10.0, xA 0.5 of 5.0.
  3 (MID, club 1) has no last season.
"""

from __future__ import annotations

import dataclasses

import pandas as pd
import pytest

from fpl.models.attack import (
    AttackError,
    AttackSettings,
    player_match_history,
    shares_from_tables,
    shrunk_shares,
)
from fpl.models.elo import model_config
from test_attack_shares import PEN, PREM, two_club_history
from test_attack_shares import tables as attack_tables

PLAYERS = pd.DataFrame({"player_id": [1, 2, 3, 4, 5], "team_id": [1, 2, 1, 2, 2],
                        "position": ["FWD", "FWD", "MID", "MID", "MID"],
                        "player_code": [101, 102, 103, 104, 105]})
LAST = pd.DataFrame([(101, 2700, 6.0, 30.0, 2.0, 15.0), (102, 200, 0.2, 2.0, 0.1, 1.0),
                     (104, 900, 1.0, 10.0, 0.5, 5.0)],
                    columns=["player_code", "minutes", "npxg", "team_npxg_on", "xa",
                             "team_xa_on"]).set_index("player_code")


def test_last_season_joins_at_a_discount_before_the_shrinkage() -> None:
    v1 = shrunk_shares(two_club_history(), PLAYERS, 90.0).set_index("player_id")
    out = shrunk_shares(two_club_history(), PLAYERS, 90.0, last=LAST,
                        discount=0.5).set_index("player_id")
    # k in npxG is 90 minutes at the club's npxG per minute; the priors are v1's.
    k1, k2 = 1.8, 0.9
    league_fwd, league_mid = 1.0 / 2.7, 0.3 / 2.7
    prior_fwd_1 = (0.9 + k1 * league_fwd) / (1.8 + k1)
    prior_fwd_2 = (0.1 + k2 * league_fwd) / (0.9 + k2)
    prior_mid_2 = (0 + k2 * league_mid) / (0.9 + k2)
    assert out.npxg_share[1] == pytest.approx((0.9 + 0.5 * 6.0 + k1 * prior_fwd_1)
                                              / (1.8 + 0.5 * 30.0 + k1))
    assert out.npxg_share[2] == pytest.approx((0.1 + 0.5 * 0.2 + k2 * prior_fwd_2)
                                              / (0.9 + 0.5 * 2.0 + k2))
    assert out.npxg_share[4] == pytest.approx((0.5 * 1.0 + k2 * prior_mid_2)
                                              / (0.5 * 10.0 + k2))
    # xA for the regular: k is 90 minutes at club 1's xA per minute (0.9).
    xa_prior_fwd_1 = (0.3 + 0.9 * (0.35 / 1.35)) / (0.9 + 0.9)
    assert out.xa_share[1] == pytest.approx((0.3 + 0.5 * 2.0 + 0.9 * xa_prior_fwd_1)
                                            / (0.9 + 0.5 * 15.0 + 0.9))
    # No last season: v1's share. The sums reported are this season's.
    assert out.loc[[3, 5], ["npxg_share", "xa_share"]].equals(
        v1.loc[[3, 5], ["npxg_share", "xa_share"]])
    sums = ["minutes", "npxg", "team_npxg_on", "xa", "team_xa_on"]
    assert out[sums].equals(v1[sums])


def test_with_d_0_a_last_season_changes_nothing() -> None:
    pd.testing.assert_frame_equal(
        shrunk_shares(two_club_history(), PLAYERS, 90.0, last=LAST, discount=0.0),
        shrunk_shares(two_club_history(), PLAYERS, 90.0), check_exact=True)


def test_the_discount_comes_from_model_yaml_and_lies_in_0_to_1() -> None:
    s = AttackSettings.from_config(model_config())
    assert 0 <= s.last_season_discount <= 1
    for bad in (-0.1, 1.1, float("nan")):
        with pytest.raises(AttackError):
            dataclasses.replace(s, last_season_discount=bad)


def test_shares_from_tables_blends_at_the_settings_discount() -> None:
    t = attack_tables()
    t["dim_player"] = t["dim_player"].assign(player_code=t["dim_player"].player_id + 100)
    last = LAST.rename(index={101: 111, 102: 122})  # players 11 (FWD) and 22 (FWD)
    s = AttackSettings(PEN, 90.0, 50.0, last_season_discount=0.5)
    got = shares_from_tables(t, 1, s, PREM, last)
    want = shrunk_shares(player_match_history(t, 1, PREM, PEN), t["dim_player"], 90.0,
                         last=last, discount=0.5)
    pd.testing.assert_frame_equal(got, want.sort_values("player_id").reset_index(drop=True))
    assert not got.equals(shares_from_tables(t, 1, s, PREM))
