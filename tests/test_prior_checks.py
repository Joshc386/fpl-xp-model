"""The prior-season checks (docs/data_contract.md, "Prior seasons"), on hand-built tables: a
clean build passes, and each rule fails on its own breach."""

from __future__ import annotations

import pandas as pd
import pytest

from fpl.prior_checks import check_fpl_totals, check_player_rows, check_scores, run_checks

PCFG = {"team_xg_tolerance": 0.1, "fpl_player_tolerance": 0.5, "fpl_total_tolerance": 0.01}
FIXTURE = pd.DataFrame(
    {
        "match_id": ["m1", "m2"],
        "season": "2024-2025",
        "gw": [1, 2],
        "kickoff_utc": ["2024-08-17T14:00:00Z", "2024-08-24T19:30:00Z"],
        "tournament": "prem",
        "home_team_id": pd.array([10, 30], dtype="Int64"),
        "away_team_id": pd.array([20, 10], dtype="Int64"),
        "finished": True,
        "stats_complete": True,
        "home_xg": [1.5, 1.0],
        "away_xg": [0.5, 1.1],
        "home_npxg": [1.5, 1.0],
        "away_npxg": [0.5, 1.1],
        "home_goals": pd.array([2, 1], dtype="Int64"),
        "away_goals": pd.array([0, 1], dtype="Int64"),
    }
)
BEYOND = pd.DataFrame(
    {
        "id": ["b1", "b2"],
        "date": ["2024-08-17", "2024-08-24"],
        "home_team_id": [10, 30],
        "away_team_id": [20, 10],
        "home_score": [2.0, 1.0],
        "away_score": [0.0, 1.0],
        "played": True,
    }
)


def club_rows(match: str, team: int, first_id: int, xg: float, goals: int) -> list[dict]:
    """11 starters sharing `xg`, the first scoring `goals`, and one substitute."""
    rows = [
        {
            "player_id": first_id + i,
            "team_id": team,
            "match_id": match,
            "minutes": 90,
            "started": True,
            "goals": goals if i == 0 else 0,
            "xg": xg / 11,
            "xa": 0.01,
        }
        for i in range(11)
    ]
    return rows + [
        {
            "player_id": first_id + 11,
            "team_id": team,
            "match_id": match,
            "minutes": 15,
            "started": False,
            "goals": 0,
            "xg": 0.0,
            "xa": 0.0,
        }
    ]


PM = pd.DataFrame(
    club_rows("m1", 10, 100, 1.5, 2)
    + club_rows("m1", 20, 200, 0.5, 0)
    + club_rows("m2", 30, 300, 1.0, 1)
    + club_rows("m2", 10, 100, 1.1, 1)
)


def fpl_stats(pm: pd.DataFrame) -> pd.DataFrame:
    """playerstats whose last gameweek holds each player's exact sums (an earlier row is off)."""
    sums = pm.groupby("player_id")[["xg", "xa"]].sum().reset_index()
    last = sums.rename(
        columns={"player_id": "id", "xg": "expected_goals", "xa": "expected_assists"}
    ).assign(gw=38)
    return pd.concat([last.assign(gw=10, expected_goals=99.0), last], ignore_index=True)


STATS = fpl_stats(PM)


def test_a_clean_build_passes_every_check() -> None:
    problems, figures = run_checks(
        {"fact_fixture": FIXTURE, "fact_player_match": PM}, BEYOND, STATS, PCFG
    )
    assert problems == []
    assert figures["scores"]["beyondelo"]["ours/matched"] == 2
    assert figures["player_rows"]["club_matches"] == 4
    assert figures["fpl_totals"]["xg"]["relative_gap"] == pytest.approx(0.0)


def test_a_score_beyondelo_disagrees_with_fails() -> None:
    problems, _ = check_scores(FIXTURE, BEYOND.assign(away_score=[1.0, 1.0]), PM)
    assert any("score differs" in p and "m1" in p for p in problems)


def test_a_match_beyondelo_lacks_fails() -> None:
    problems, _ = check_scores(FIXTURE, BEYOND.iloc[[1]], PM)
    assert any("without a beyondELO partner" in p for p in problems)


def test_players_goals_above_the_score_fail() -> None:
    pm = PM.copy()
    pm.loc[(pm.match_id == "m1") & (pm.team_id == 20) & (pm.player_id == 200), "goals"] = 1
    problems, figures = check_scores(FIXTURE, BEYOND, pm)
    assert figures["player_goals_over_score"] == 1 and any("('m1', 20)" in p for p in problems)


@pytest.mark.parametrize(
    "breach, phrase",
    [
        ("ten_starters", "exactly 11 starters"),
        ("zero_minutes", "minutes outside 1-90"),
        ("long_minutes", "minutes outside 1-90"),
        ("wrong_club", "not in their match"),
        ("xg_gap", "xG differs"),
    ],
)
def test_each_player_row_rule_fails_on_its_breach(breach: str, phrase: str) -> None:
    pm = PM.copy()
    first = pm.index[(pm.match_id == "m1") & (pm.team_id == 10)][0]
    if breach == "ten_starters":
        pm.loc[first, "started"] = False
    elif breach == "zero_minutes":
        pm.loc[first, "minutes"] = 0
    elif breach == "long_minutes":
        pm.loc[first, "minutes"] = 91
    elif breach == "wrong_club":
        pm.loc[pm.player_id == 211, "team_id"] = 30  # club 20's m1 substitute; 30 isn't in m1
    else:
        pm.loc[first, "xg"] += 0.2
    problems, _ = check_player_rows(FIXTURE, pm, PCFG["team_xg_tolerance"])
    assert any(phrase in p for p in problems), problems


def test_fpl_totals_use_the_last_gameweek_and_fail_a_far_player() -> None:
    assert check_fpl_totals(PM, STATS, 0.5, 0.01)[0] == []  # the GW10 99.0 is ignored
    far = STATS.copy()
    far.loc[(far.gw == 38) & (far.id == 100), "expected_goals"] += 0.6
    problems, figures = check_fpl_totals(PM, far, 0.5, 1.0)
    assert any("for {100: 0.6}" in p for p in problems)
    assert figures["xg"]["players_over_tolerance"] == 1


def test_fpl_totals_fail_a_league_gap_even_with_every_player_close() -> None:
    near = STATS.copy()
    near.loc[near.gw == 38, "expected_assists"] *= 1.05
    problems, _ = check_fpl_totals(PM, near, 0.5, 0.01)
    assert any(p.startswith("total xa") for p in problems)


def test_a_player_without_playerstats_fails() -> None:
    problems, figures = check_fpl_totals(PM, STATS[STATS.id != 201], 0.5, 0.01)
    assert figures["players_without_playerstats"] == 1 and any("[201]" in p for p in problems)
