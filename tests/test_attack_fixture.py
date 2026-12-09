"""Attack fixture expectations (brief 6.3, task 7b): expected goals and FPL assists per
player-fixture, and their points.

Hand-computed cases. The league rates come from small `SeasonRead`s; the fixture maths from
hand-built minutes, team-goals and shares frames.
"""

from __future__ import annotations

import pandas as pd
import pytest

from fpl.models.attack import (
    FIXTURE_COLUMNS,
    AttackError,
    LeagueRates,
    assists_by_position,
    fixture_returns,
    league_rates,
    penalty_probability,
)
from fpl.models.elo import SeasonRead

PREM = "prem"
SCORING = {"goal": {"GKP": 10, "DEF": 6, "MID": 5, "FWD": 4},
           "assist": {"GKP": 3, "DEF": 3, "MID": 3, "FWD": 3}}


# --- league rates -------------------------------------------------------------------------

def fx(mid: str, gw: int, goals: tuple[int, int] | None, npxg: tuple[float, float] | None,
       tournament: str = PREM, finished: bool = True, complete: bool | None = None) -> dict:
    """A fixture; `complete` (stats_complete) defaults to `finished`; None scores: unplayed."""
    goals, npxg = goals or (None, None), npxg or (None, None)
    return {"match_id": mid, "gw": gw, "tournament": tournament, "finished": finished,
            "stats_complete": finished if complete is None else complete,
            "home_goals": goals[0], "away_goals": goals[1],
            "home_npxg": npxg[0], "away_npxg": npxg[1]}


def read(season: str, as_of: int, fixtures: list[dict], player_gw: list[tuple],
         player_match: list[tuple]) -> SeasonRead:
    """`player_gw`: (gw, own_goals, fpl_assists); `player_match`: (match_id, xa)."""
    return SeasonRead(season, as_of, {
        "fact_fixture": pd.DataFrame(fixtures),
        "fact_player_gw": pd.DataFrame(player_gw, columns=["gw", "own_goals", "fpl_assists"]),
        "fact_player_match": pd.DataFrame(player_match, columns=["match_id", "xa"]),
    })


# Three seasons whose rates all differ, so the pool's season slice shows. Each earlier season
# is read in full. OLDER: 20 goals (5 own goals), npxG 10, xA 9 (own-goal rate 1/4, xA/npxG
# 0.9). OLD (pre-rules): 10 goals (1 own goal), npxG 8, xA 2, 9 FPL assists (1/10, 1/4).
OLDER = read("2023-2024", 1, [fx("q1", 1, (12, 8), (6.0, 4.0))], [(1, 5, 0)], [("q1", 9.0)])
OLD = read("2024-2025", 1, [fx("o1", 1, (6, 4), (5.0, 3.0))], [(1, 1, 9)], [("o1", 2.0)])
# Current season read at as-of 2 (own-goal rate 1/5, xA/npxG 1/2, assists ratio 3/2).
# GW1: 3 goals (1 own goal), npxG 2.5, xA 1.5, 2 FPL assists.
# GW2: 2 goals, npxG 1.5, xA 0.5, 1 FPL assist. A cup match in GW2 adds xA that never counts.
# GW3 (after the read) is finished with heavy numbers: reading at as-of 2 must not see them.
NEW_FIXTURES = [fx("n1", 1, (2, 1), (1.5, 1.0)), fx("n2", 2, (1, 1), (1.0, 0.5)),
                fx("c1", 2, (5, 0), (4.0, 0.0), tournament="cup"),
                fx("n3", 3, (9, 9), (9.0, 9.0))]
NEW_XA = [("n1", 1.5), ("n2", 0.5), ("c1", 3.0), ("n3", 20.0)]
NEW = read("2025-2026", 2, NEW_FIXTURES, [(1, 1, 2), (2, 0, 1), (3, 9, 30)], NEW_XA)
HISTORY = [OLDER, OLD, NEW]


def test_rates_pool_the_goals_seasons_and_the_ratio_only_the_current_rules() -> None:
    rates = league_rates(HISTORY, pool_seasons=2, rules_from="2025-2026", prem_tag=PREM)
    # OLD and NEW only: own goals 1 + 1 over goals 10 + 5; xA 2 + 2 over npxG 8 + 4;
    # FPL assists 3 over xA 2 from NEW alone.
    assert rates.own_goal_rate == pytest.approx(2 / 15)
    assert rates.xa_per_npxg == pytest.approx(4 / 12)
    assert rates.assists_ratio == pytest.approx(3 / 2)


def test_ratio_pools_every_season_from_the_rules_season() -> None:
    rates = league_rates(HISTORY, pool_seasons=2, rules_from="2024-2025", prem_tag=PREM)
    assert rates.assists_ratio == pytest.approx((9 + 3) / (2 + 2))


def test_rates_use_only_the_goals_pool_seasons() -> None:
    one = league_rates(HISTORY, pool_seasons=1, rules_from="2025-2026", prem_tag=PREM)
    assert (one.own_goal_rate, one.xa_per_npxg) == pytest.approx((1 / 5, 2 / 4))
    every = league_rates(HISTORY, pool_seasons=3, rules_from="2025-2026", prem_tag=PREM)
    assert (every.own_goal_rate, every.xa_per_npxg) == pytest.approx((7 / 35, 13 / 22))


def test_rates_read_nothing_after_the_as_of_gameweek() -> None:
    early = SeasonRead(NEW.season, 1, NEW.tables)
    rates = league_rates([early], pool_seasons=2, rules_from="2025-2026", prem_tag=PREM)
    assert rates == LeagueRates(own_goal_rate=pytest.approx(1 / 3),
                                xa_per_npxg=pytest.approx(1.5 / 2.5),
                                assists_ratio=pytest.approx(2 / 1.5))


def test_a_gameweek_with_one_unfinished_match_feeds_no_rate() -> None:
    # GW2 gains a second Premier League fixture, unplayed, and 1 own goal in n2: the whole
    # gameweek drops out of every rate, its own goal included.
    gappy = read("2025-2026", 2, NEW_FIXTURES + [fx("n2b", 2, None, None, finished=False)],
                 [(1, 1, 2), (2, 1, 1)], NEW_XA)
    rates = league_rates([gappy], pool_seasons=2, rules_from="2025-2026", prem_tag=PREM)
    assert rates == LeagueRates(own_goal_rate=pytest.approx(1 / 3),
                                xa_per_npxg=pytest.approx(1.5 / 2.5),
                                assists_ratio=pytest.approx(2 / 1.5))


def test_a_finished_match_without_stats_counts_for_own_goals_only() -> None:
    # n2 is finished (its score counts) but not stats_complete (its xG and xA don't).
    fixtures = NEW_FIXTURES.copy()
    fixtures[1] = fx("n2", 2, (1, 1), (1.0, 0.5), complete=False)
    partial = read("2025-2026", 2, fixtures, [(1, 1, 2), (2, 1, 1)], NEW_XA)
    rates = league_rates([partial], pool_seasons=2, rules_from="2025-2026", prem_tag=PREM)
    assert rates == LeagueRates(own_goal_rate=pytest.approx(2 / 5),
                                xa_per_npxg=pytest.approx(1.5 / 2.5),
                                assists_ratio=pytest.approx(2 / 1.5))


def test_no_matches_under_the_current_rules_gives_no_ratio() -> None:
    rates = league_rates([OLDER, OLD], pool_seasons=2, rules_from="2025-2026", prem_tag=PREM)
    assert pd.isna(rates.assists_ratio)


# --- assists ratio per position -----------------------------------------------------------

POSITIONS = ["GKP", "DEF", "MID", "FWD"]


def player_read(season: str, as_of: int, fixtures: list[dict], player_gw: list[tuple],
                player_match: list[tuple], positions: dict[int, str]) -> SeasonRead:
    """`player_gw`: (player_id, gw, fpl_assists); `player_match`: (player_id, match_id, xa);
    `positions`: the read's `dim_player`."""
    pg = pd.DataFrame(player_gw, columns=["player_id", "gw", "fpl_assists"]).assign(own_goals=0)
    return SeasonRead(season, as_of, {
        "fact_fixture": pd.DataFrame(fixtures),
        "fact_player_gw": pg,
        "fact_player_match": pd.DataFrame(player_match, columns=["player_id", "match_id", "xa"]),
        "dim_player": pd.DataFrame({"player_id": list(positions),
                                    "position": list(positions.values())}),
    })


# 2025/26 read at as-of 2. Player 1 FWD, 2 MID, 3 DEF; 9 is not in the read's dim_player.
# GW1: 1 has xA 0.5 and 2 FPL assists, 2 has 1.0 and 1, 9 has 0.5 and 1. GW2: 1 has 0.5 and 1,
# 3 has 0.5 and 0; a cup match adds xA for 2 that never counts. GW3 is after the read.
# By position: FWD 3 / 1.0, MID 1 / 1.0, DEF 0 / 0.5; league (9 included) 5 / 3.0.
POS_READ = player_read(
    "2025-2026", 2, NEW_FIXTURES,
    [(1, 1, 2), (2, 1, 1), (9, 1, 1), (1, 2, 1), (3, 2, 0), (1, 3, 9)],
    [(1, "n1", 0.5), (2, "n1", 1.0), (9, "n1", 0.5), (1, "n2", 0.5), (3, "n2", 0.5),
     (2, "c1", 3.0), (1, "n3", 5.0)],
    {1: "FWD", 2: "MID", 3: "DEF"})


def test_position_ratio_shrinks_each_position_toward_the_league_ratio() -> None:
    league = league_rates([POS_READ], pool_seasons=1, rules_from="2025-2026",
                          prem_tag=PREM).assists_ratio
    assert league == pytest.approx(5 / 3)          # the player outside dim_player counts here
    got = assists_by_position([POS_READ], "2025-2026", PREM, league, prior_xa=1.0,
                              positions=POSITIONS)
    # (A + k x R) / (X + k) with k = 1; a position with no xA takes R.
    assert got.to_dict() == pytest.approx({"GKP": 5 / 3, "DEF": (5 / 3) / 1.5,
                                           "MID": (1 + 5 / 3) / 2, "FWD": (3 + 5 / 3) / 2})


def test_with_no_prior_a_position_takes_its_own_ratio_or_the_league_ratio_if_empty() -> None:
    got = assists_by_position([POS_READ], "2025-2026", PREM, 5 / 3, prior_xa=0.0,
                              positions=POSITIONS)
    assert got.to_dict() == pytest.approx({"GKP": 5 / 3, "DEF": 0.0, "MID": 1.0, "FWD": 3.0})


def test_position_ratio_pools_rules_seasons_with_each_reads_own_positions() -> None:
    # A pre-rules season never counts. 2026/27 adds a read in which player 1 is a midfielder:
    # his 2025/26 numbers stay with FWD, his 2026/27 GW1 (xA 1.0, 2 FPL assists) go to MID.
    old = player_read("2024-2025", 1, [fx("o1", 1, (1, 0), (1.0, 0.0))], [(1, 1, 50)],
                      [(1, "o1", 1.0)], {1: "FWD"})
    new = player_read("2026-2027", 1, [fx("m1", 1, (1, 0), (1.0, 0.0))], [(1, 1, 2)],
                      [(1, "m1", 1.0)], {1: "MID"})
    got = assists_by_position([old, POS_READ, new], "2025-2026", PREM, 7 / 4, prior_xa=0.0,
                              positions=POSITIONS)
    assert got.to_dict() == pytest.approx({"GKP": 7 / 4, "DEF": 0.0, "MID": (1 + 2) / 2,
                                           "FWD": 3.0})


# --- penalty duty -------------------------------------------------------------------------

def test_penalty_chain_first_second_and_a_missing_first() -> None:
    rows = pd.DataFrame({
        "team_id":     [1, 1, 1, 2, 3, 3, 4],
        "match_id":    ["a", "a", "a", "b", "c", "c", "d"],
        "exp_minutes": [72.0, 45.0, 90.0, 60.0, 81.0, 90.0, 90.0],
        "pen_order":   [1, 2, None, 2, 1, 3, None],
    }).astype({"pen_order": "Int64"})
    p = penalty_probability(rows)
    # Club 1: first 72/90 = 0.8; second 45/90 x (1 - 0.8) = 0.1; non-taker 0.
    # Club 2: no first-choice taker in the squad, so he is out and the second takes 60/90.
    # Club 3: orders 1 and 3 only: 0.9, then 1.0 x (1 - 0.9) = 0.1. Club 4: no taker.
    assert p == pytest.approx([0.8, 0.1, 0.0, 60 / 90, 0.9, 0.1, 0.0])


def test_penalty_chain_follows_pen_order_not_row_order() -> None:
    rows = pd.DataFrame({"team_id": [5, 5, 5], "match_id": ["e", "e", "e"],
                         "exp_minutes": [45.0, 90.0, 72.0],
                         "pen_order": [2, 3, 1]}).astype({"pen_order": "Int64"})
    # First 0.8; second 0.5 x 0.2 = 0.1; third 1.0 x 0.2 x 0.5 = 0.1.
    assert penalty_probability(rows) == pytest.approx([0.1, 0.1, 0.8])


def test_penalty_chain_runs_per_fixture_in_a_double() -> None:
    rows = pd.DataFrame({"team_id": [1, 1, 1, 1], "match_id": ["a", "a", "b", "b"],
                         "exp_minutes": [90.0, 90.0, 0.0, 90.0],
                         "pen_order": [1, 2, 1, 2]}).astype({"pen_order": "Int64"})
    assert penalty_probability(rows) == pytest.approx([1.0, 0.0, 0.0, 1.0])


# --- fixture returns ----------------------------------------------------------------------

RATES = LeagueRates(own_goal_rate=0.05, xa_per_npxg=0.7, assists_ratio=1.4)
ASSISTS = pd.Series({"GKP": 1.5, "DEF": 1.2, "MID": 1.3, "FWD": 2.0})
# Club 1: GW2 match "f1"; GW3 a double, "f2" and "f3". Club 2: GW2 match "f1" too, but all its
# players are out (Σ share x minutes / 90 = 0). Club 3: a blank GW2 and GW3, a GW4 fixture "f4".
TEAM_GOALS = pd.DataFrame({
    "team_id":    [1, 2, 1, 1, 3],
    "match_id":   ["f1", "f1", "f2", "f3", "f4"],
    "gw":         [2, 2, 3, 3, 4],
    "lambda_for": [1.6, 1.0, 2.0, 1.2, 1.5],
    "lambda_pen": [0.2, 0.1, 0.15, 0.1, 0.1],
})
PLAYERS = pd.DataFrame({
    "player_id": [11, 12, 13, 21, 31],
    "position":  ["FWD", "MID", "DEF", "MID", "GKP"],
    "npxg_share": [0.4, 0.3, 0.1, 0.5, 0.01],
    "xa_share":   [0.2, 0.4, 0.1, 0.3, 0.02],
    "pen_order": [1, 2, None, 1, None],
}).astype({"pen_order": "Int64"})


def minutes_rows(rows: list[tuple]) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=["player_id", "team_id", "match_id", "gw", "exp_minutes"])


MINUTES = minutes_rows([
    (11, 1, "f1", 2, 72.0), (12, 1, "f1", 2, 45.0), (13, 1, "f1", 2, 90.0),
    (21, 2, "f1", 2, 0.0),
    (11, 1, "f2", 3, 90.0), (12, 1, "f2", 3, 90.0), (13, 1, "f2", 3, 90.0),
    (11, 1, "f3", 3, 0.0), (12, 1, "f3", 3, 90.0), (13, 1, "f3", 3, 90.0),
    (31, 3, "f4", 4, 90.0),
])


@pytest.fixture(scope="module")
def out() -> pd.DataFrame:
    return fixture_returns(MINUTES, TEAM_GOALS, PLAYERS, RATES, ASSISTS, SCORING)


def row(out: pd.DataFrame, player: int, match: str) -> pd.Series:
    hit = out[(out.player_id == player) & (out.match_id == match)]
    assert len(hit) == 1
    return hit.iloc[0]


def test_one_row_per_minutes_row_with_the_hand_off_columns(out: pd.DataFrame) -> None:
    assert list(out.columns) == FIXTURE_COLUMNS
    keys = ["player_id", "team_id", "match_id", "gw"]
    pd.testing.assert_frame_equal(out[keys], MINUTES[keys])


def test_expected_goals_and_assists_by_hand(out: pd.DataFrame) -> None:
    lam_np = (1.6 - 0.2) * (1 - 0.05)                       # 1.33
    s_np = 0.4 * 0.8 + 0.3 * 0.5 + 0.1 * 1.0                # 0.57
    s_xa = 0.2 * 0.8 + 0.4 * 0.5 + 0.1 * 1.0                # 0.46
    club_xa = lam_np * 0.7                                  # before the assists ratio
    # Each player's xA times his position's assists ratio: FWD 2.0, MID 1.3, DEF 1.2.
    want = {11: (lam_np * 0.32 / s_np + 0.2 * 0.8, club_xa * 0.16 / s_xa * 2.0, 4),
            12: (lam_np * 0.15 / s_np + 0.2 * 0.5 * 0.2, club_xa * 0.20 / s_xa * 1.3, 5),
            13: (lam_np * 0.10 / s_np, club_xa * 0.10 / s_xa * 1.2, 6)}
    for player, (xg, xa, goal_pts) in want.items():
        r = row(out, player, "f1")
        assert r.xg == pytest.approx(xg)
        assert r.xa == pytest.approx(xa)
        assert r.xp_goals == pytest.approx(xg * goal_pts)
        assert r.xp_assists == pytest.approx(xa * 3)


def test_open_play_adds_up_to_lambda_np_and_penalties_to_at_most_lambda_pen(
        out: pd.DataFrame) -> None:
    club = out[(out.team_id == 1) & (out.match_id == "f1")]
    pens = 0.2 * (0.8 + 0.1)
    assert club.xg.sum() == pytest.approx((1.6 - 0.2) * 0.95 + pens)
    assert club.xa.sum() == pytest.approx(
        (1.6 - 0.2) * 0.95 * 0.7 * (0.16 * 2.0 + 0.20 * 1.3 + 0.10 * 1.2) / 0.46)


def test_a_club_fixture_with_no_expected_minutes_gets_nothing(out: pd.DataFrame) -> None:
    r = row(out, 21, "f1")
    assert (r.xg, r.xa, r.xp_goals, r.xp_assists) == (0.0, 0.0, 0.0, 0.0)


def test_a_double_gameweek_has_two_rows_each_with_its_own_fixture(out: pd.DataFrame) -> None:
    gw3 = out[(out.player_id == 12) & (out.gw == 3)]
    assert list(gw3.match_id) == ["f2", "f3"]
    # f2: three players at 90; f3: the first-choice taker is out, so 12 takes the penalties.
    f2 = (2.0 - 0.15) * 0.95 * 0.3 / 0.8 + 0.15 * 1.0 * 0.0
    f3 = (1.2 - 0.1) * 0.95 * 0.3 / 0.4 + 0.1 * 1.0
    assert list(gw3.xg) == pytest.approx([f2, f3])
    assert row(out, 11, "f3").xg == 0.0


def test_a_blank_gameweek_has_no_row(out: pd.DataFrame) -> None:
    assert set(out[out.player_id == 31].gw) == {4}


def test_a_lone_player_takes_the_whole_club_expectation(out: pd.DataFrame) -> None:
    r = row(out, 31, "f4")
    assert r.xg == pytest.approx((1.5 - 0.1) * 0.95)
    assert r.xp_goals == pytest.approx(r.xg * 10)


def test_a_minutes_row_with_no_team_goals_row_raises() -> None:
    with pytest.raises(AttackError, match="team goals"):
        fixture_returns(MINUTES, TEAM_GOALS[TEAM_GOALS.match_id != "f4"], PLAYERS, RATES,
                        ASSISTS, SCORING)


def test_a_player_with_no_shares_raises() -> None:
    gap = PLAYERS.assign(xa_share=PLAYERS.xa_share.where(PLAYERS.player_id != 12))
    with pytest.raises(AttackError, match="no shares"):
        fixture_returns(MINUTES, TEAM_GOALS, gap, RATES, ASSISTS, SCORING)


def test_a_missing_rate_raises_when_there_are_rows() -> None:
    with pytest.raises(AttackError, match="assists_ratio"):
        fixture_returns(MINUTES, TEAM_GOALS, PLAYERS, RATES._replace(assists_ratio=float("nan")),
                        ASSISTS, SCORING)


def test_a_position_with_no_assists_ratio_raises() -> None:
    with pytest.raises(AttackError, match="assists ratio"):
        fixture_returns(MINUTES, TEAM_GOALS, PLAYERS, RATES, ASSISTS.drop("DEF"), SCORING)


def test_no_minutes_rows_need_no_rates() -> None:
    nan = float("nan")
    empty = fixture_returns(MINUTES.iloc[:0], TEAM_GOALS, PLAYERS, LeagueRates(nan, nan, nan),
                            ASSISTS, SCORING)
    assert list(empty.columns) == FIXTURE_COLUMNS and empty.empty
