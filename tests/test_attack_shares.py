"""Attack shares (brief 6.3, task 7a): own npxG and xA over the team's on the pitch, shrunk.

One hand-built Premier League match, m1 (GW1, club 1 at home to club 2), plus a GW2 match
m2 that every test but the leakage one reads past. Club 1:
  11 FWD, starter off at 60, 60 minutes, xg 0.3 + one scored penalty (0.7884), xa 0.1
  12 MID, on at 60, 30 minutes, xg 0.2, xa 0.2
  13 DEF, 90 minutes, nothing
  14 MID, unused substitute (0 minutes, no spell)
  15 DEF, 90 minutes but no spell (dropped upstream as `spell_start_unknown`)
Club 1 shots: 11 at 10 (0.3), a blank-player shot at 30 (0.1), 11's penalty at 55, 12 at 60
(0.2: both 11 and 12 are on at the swap minute), and an own goal in its favour at 80 (0.5).
Club 1 npxG in m1 is 0.3 + 0.1 + 0.2 = 0.6; its xA is 0.3.
Club 2 (players 21, 90 minutes, xa 0.2; 22, off at 45, 45 minutes) has a penalty only, so
its npxG is 0 and its xA on the pitch falls back to minutes / 90.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from fpl.models.attack import (
    AttackSettings,
    player_match_history,
    shares_from_tables,
    shrunk_shares,
)
from shot_tables import frame

PREM = "prem"
PEN = 0.7884
SETTINGS = AttackSettings(penalty_xg=PEN, prior_minutes=90.0, assists_prior_xa=50.0,
                          last_season_discount=0.0)


def shot(mid: str, idx: int, team: int, player: int | None, clock: float, xg: float,
         penalty: bool = False, own_goal: bool = False) -> dict:
    return {"match_id": mid, "shot_index": idx, "team_id": team, "player_id": player,
            "minute": int(clock), "added_time": None, "clock": clock,
            "situation": "penalty" if penalty else "regular", "outcome": "miss", "xg": xg,
            "is_penalty": penalty, "is_own_goal": own_goal}


def spell(mid: str, player: int, team: int, start: float, end: float) -> dict:
    return {"player_id": player, "team_id": team, "match_id": mid, "spell_start": start,
            "spell_end": end, "spell_repaired": False}


def pmatch(mid: str, player: int, team: int, minutes: int, xg: float = 0.0, xa: float = 0.0,
           pens_scored: int = 0, pens_missed: int = 0) -> dict:
    return {"player_id": player, "team_id": team, "match_id": mid, "minutes": minutes,
            "xg": xg, "xa": xa, "pens_scored": pens_scored, "pens_missed": pens_missed}


def fixture(mid: str, gw: int, home: int, away: int, tournament: str = PREM,
            complete: bool = True) -> dict:
    return {"match_id": mid, "season": "s", "gw": gw, "kickoff_utc": "x",
            "tournament": tournament, "home_team_id": home, "away_team_id": away,
            "finished": complete, "stats_complete": complete}


def tables() -> dict[str, pd.DataFrame]:
    nan = np.nan
    pm = [pmatch("m1", 11, 1, 60, xg=0.3 + PEN, xa=0.1, pens_scored=1),
          pmatch("m1", 12, 1, 30, xg=0.2, xa=0.2),
          pmatch("m1", 13, 1, 90), pmatch("m1", 14, 1, 0), pmatch("m1", 15, 1, 90),
          pmatch("m1", 21, 2, 90, xa=0.2), pmatch("m1", 22, 2, 45),
          # GW2: 11 scores heavily; reading as of GW1 must not see it.
          pmatch("m2", 11, 1, 90, xg=2.0, xa=1.0), pmatch("m2", 21, 2, 90)]
    sp = [spell("m1", 11, 1, 0.0, 60.0), spell("m1", 12, 1, 60.0, nan),
          spell("m1", 13, 1, 0.0, nan), spell("m1", 21, 2, 0.0, nan),
          spell("m1", 22, 2, 0.0, 45.0),
          spell("m2", 11, 1, 0.0, nan), spell("m2", 21, 2, 0.0, nan)]
    sh = [shot("m1", 1, 1, 11, 10.0, 0.3), shot("m1", 2, 1, None, 30.0, 0.1),
          shot("m1", 3, 1, 11, 55.0, PEN, penalty=True), shot("m1", 4, 1, 12, 60.0, 0.2),
          shot("m1", 5, 1, None, 80.0, 0.5, own_goal=True),
          shot("m1", 6, 2, 21, 20.0, PEN, penalty=True),
          shot("m2", 7, 1, 11, 30.0, 2.0)]
    players = [{"player_id": p, "team_id": p // 10, "position": pos}
               for p, pos in [(11, "FWD"), (12, "MID"), (13, "DEF"), (14, "MID"), (15, "DEF"),
                              (21, "MID"), (22, "FWD"), (16, "FWD")]]  # 16: no history
    return {
        "dim_player": frame("dim_player", players),
        "fact_fixture": frame("fact_fixture", [fixture("m1", 1, 1, 2),
                                               fixture("m2", 2, 2, 1)]),
        "fact_player_match": frame("fact_player_match", pm),
        "fact_shot": frame("fact_shot", sh),
        "fact_player_spell": frame("fact_player_spell", sp),
    }


@pytest.fixture
def hist() -> pd.DataFrame:
    return player_match_history(tables(), 1, PREM, PEN).set_index("player_id")


def test_own_npxg_strips_penalty_attempts_and_own_xa_is_match_xa(hist: pd.DataFrame) -> None:
    assert hist.npxg.to_dict() == pytest.approx({11: 0.3, 12: 0.2, 13: 0.0, 15: 0.0,
                                                 21: 0.0, 22: 0.0})
    assert hist.xa.to_dict() == pytest.approx({11: 0.1, 12: 0.2, 13: 0.0, 15: 0.0,
                                               21: 0.2, 22: 0.0})


def test_a_missed_penalty_is_stripped_too() -> None:
    t = tables()
    pm = t["fact_player_match"]
    row = (pm.player_id == 12) & (pm.match_id == "m1")
    pm.loc[row, ["xg", "pens_missed"]] = [0.2 + PEN, 1]
    out = player_match_history(t, 1, PREM, PEN).set_index("player_id")
    assert out.npxg[12] == pytest.approx(0.2)


def test_an_unused_substitute_has_no_row(hist: pd.DataFrame) -> None:
    assert 14 not in hist.index


def test_team_npxg_on_the_pitch_counts_blank_shots_and_drops_penalties_and_own_goals(
        hist: pd.DataFrame) -> None:
    # 11 (0-60): 0.3 + blank 0.1 + 12's 0.2 at the swap minute; 12 (60-): 0.2 only.
    assert hist.team_npxg_on[11] == pytest.approx(0.6)
    assert hist.team_npxg_on[12] == pytest.approx(0.2)
    assert hist.team_npxg_on[13] == pytest.approx(0.6)
    assert hist.team_npxg_match[11] == pytest.approx(0.6)


def test_a_blank_shot_moves_the_denominator() -> None:
    t = tables()
    t["fact_shot"] = t["fact_shot"][t["fact_shot"].shot_index != 2]
    out = player_match_history(t, 1, PREM, PEN).set_index("player_id")
    assert out.team_npxg_on[11] == pytest.approx(0.5)


def test_a_player_without_a_spell_takes_minutes_over_90_of_the_match(hist: pd.DataFrame) -> None:
    assert hist.team_npxg_on[15] == pytest.approx(0.6 * 90 / 90)


def test_team_xa_on_the_pitch_is_scaled_by_the_npxg_on_the_pitch(hist: pd.DataFrame) -> None:
    # Club 1 match xA 0.3 = 0.1 + 0.2.
    assert hist.team_xa_on[11] == pytest.approx(0.3 * 0.6 / 0.6)
    assert hist.team_xa_on[12] == pytest.approx(0.3 * 0.2 / 0.6)
    assert hist.team_xa_match[12] == pytest.approx(0.3)


def test_zero_team_npxg_falls_back_to_minutes_over_90_for_xa(hist: pd.DataFrame) -> None:
    assert hist.team_npxg_on[21] == 0.0 and hist.team_npxg_match[21] == 0.0
    assert hist.team_xa_on[21] == pytest.approx(0.2 * 90 / 90)
    assert hist.team_xa_on[22] == pytest.approx(0.2 * 45 / 90)


def test_only_complete_premier_league_matches_up_to_as_of_count() -> None:
    t = tables()
    t["fact_fixture"] = frame("fact_fixture", [
        fixture("m1", 1, 1, 2), fixture("m2", 2, 2, 1, tournament="efl-cup")])
    out = player_match_history(t, 2, PREM, PEN)
    assert set(out.match_id) == {"m1"}
    assert set(player_match_history(tables(), 2, PREM, PEN).match_id) == {"m1", "m2"}


def test_an_incomplete_match_does_not_count() -> None:
    t = tables()
    t["fact_fixture"] = frame("fact_fixture", [
        fixture("m1", 1, 1, 2), fixture("m2", 2, 2, 1, complete=False)])
    assert set(player_match_history(t, 2, PREM, PEN).match_id) == {"m1"}


def test_rows_after_as_of_do_not_change_the_shares() -> None:
    t = tables()
    base = shares_from_tables(t, 1, SETTINGS, PREM)
    for name in ("fact_player_match", "fact_shot", "fact_player_spell"):
        t[name] = t[name][t[name].match_id == "m1"]
    pd.testing.assert_frame_equal(base, shares_from_tables(t, 1, SETTINGS, PREM))
    assert not base.equals(shares_from_tables(tables(), 2, SETTINGS, PREM))


def two_club_history() -> pd.DataFrame:
    """Club 1 had 1.8 npxG and 0.9 xA in its one match, club 2 had 0.9 and 0.45."""
    rows = [  # player, team, own npxg, on, own xa, xa on
        (1, 1, 0.9, 1.8, 0.3, 0.9),
        (2, 2, 0.1, 0.9, 0.05, 0.45),
        (3, 1, 0.3, 1.8, 0.2, 0.9),
        (5, 2, 0.0, 0.9, 0.15, 0.45),
    ]
    df = pd.DataFrame(rows, columns=["player_id", "team_id", "npxg", "team_npxg_on", "xa",
                                     "team_xa_on"])
    return df.assign(match_id="m", minutes=90,
                     team_npxg_match=df.team_id.map({1: 1.8, 2: 0.9}),
                     team_xa_match=df.team_id.map({1: 0.9, 2: 0.45}))


def test_shrinkage_by_hand() -> None:
    players = pd.DataFrame({"player_id": [1, 2, 3, 4, 5], "team_id": [1, 2, 1, 2, 2],
                            "position": ["FWD", "FWD", "MID", "MID", "MID"]})
    out = shrunk_shares(two_club_history(), players, 90.0).set_index("player_id")
    # k in npxG: 90 minutes at the club's npxG per minute, 1.8 / 90 and 0.9 / 90.
    k1, k2 = 1.8, 0.9
    league_fwd, league_mid = 1.0 / 2.7, 0.3 / 2.7
    prior_fwd_1 = (0.9 + k1 * league_fwd) / (1.8 + k1)
    prior_fwd_2 = (0.1 + k2 * league_fwd) / (0.9 + k2)
    prior_mid_2 = (0 + k2 * league_mid) / (0.9 + k2)  # club 2's MID history is player 5
    assert out.npxg_share[1] == pytest.approx((0.9 + k1 * prior_fwd_1) / (1.8 + k1))
    assert out.npxg_share[2] == pytest.approx((0.1 + k2 * prior_fwd_2) / (0.9 + k2))
    assert out.npxg_share[4] == pytest.approx(prior_mid_2)  # no history: the prior
    # xA uses the club's xA per minute for k: 0.9 / 90 * 90 and 0.45 (with club 1's npxG
    # rate, k would be 1.8 and player 3's share 0.2387 instead of 0.2315).
    xk1, xa_league_mid = 0.9, (0.2 + 0.15) / (0.9 + 0.45)
    prior_mid_1 = (0.2 + xk1 * xa_league_mid) / (0.9 + xk1)
    assert out.xa_share[3] == pytest.approx((0.2 + xk1 * prior_mid_1) / (0.9 + xk1))
    assert out.xa_share[3] == pytest.approx(0.231481, abs=1e-6)
    assert out.minutes.to_dict() == {1: 90, 2: 90, 3: 90, 4: 0, 5: 90}


def test_a_club_with_no_chances_falls_back_to_the_league_position_share() -> None:
    # Club 3 had no npxG, so its k is 0 and its players' on-the-pitch npxG is 0: the share
    # takes the club-position prior, which itself takes the league's FWD share, 1 / 2.7.
    hist = pd.concat([two_club_history(), pd.DataFrame([{
        "player_id": 6, "team_id": 3, "npxg": 0.0, "team_npxg_on": 0.0, "xa": 0.0,
        "team_xa_on": 0.0, "match_id": "m3", "minutes": 90, "team_npxg_match": 0.0,
        "team_xa_match": 0.0}])], ignore_index=True)
    players = pd.DataFrame({"player_id": [1, 2, 6, 7], "team_id": [1, 2, 3, 3],
                            "position": ["FWD"] * 4})
    out = shrunk_shares(hist, players, 90.0).set_index("player_id")
    assert out.npxg_share[[6, 7]].tolist() == pytest.approx([1 / 2.7, 1 / 2.7])


def test_k_zero_gives_the_raw_share_and_a_huge_k_gives_the_league_position_share() -> None:
    players = pd.DataFrame({"player_id": [1, 2], "team_id": [1, 2], "position": ["FWD"] * 2})
    raw = shrunk_shares(two_club_history(), players, 0.0).set_index("player_id")
    assert raw.npxg_share.to_dict() == pytest.approx({1: 0.5, 2: 0.1 / 0.9})
    flat = shrunk_shares(two_club_history(), players, 1e9).set_index("player_id")
    assert flat.npxg_share.to_dict() == pytest.approx({1: 1 / 2.7, 2: 1 / 2.7})


def test_shares_from_tables_has_one_row_per_player_and_the_contract_columns() -> None:
    out = shares_from_tables(tables(), 1, SETTINGS, PREM)
    assert list(out.columns) == ["player_id", "team_id", "position", "minutes", "npxg",
                                 "team_npxg_on", "npxg_share", "xa", "team_xa_on", "xa_share"]
    assert sorted(out.player_id) == [11, 12, 13, 14, 15, 16, 21, 22]
    assert out[["npxg_share", "xa_share"]].notna().all().all()
    assert ((out.npxg_share >= 0) & (out.xa_share >= 0)).all()


def test_no_history_at_all_gives_zero_shares_not_nan() -> None:
    out = shares_from_tables(tables(), 0, SETTINGS, PREM)
    assert (out.npxg_share == 0).all() and (out.xa_share == 0).all()
