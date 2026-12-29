"""Player-match rows and spells built from FPL's gameweek figures where upstream has no row
(brief data rule 17; docs/data_contract.md, "rows filled from FPL")."""

from __future__ import annotations

import copy

import numpy as np
import pandas as pd
import pytest

from fpl.clean import BuiltSeason, build_season
from fpl.fill_rows import fill_missing_rows
from fpl.frames import CleanError
from fpl.ingest import RawSeason
from fpl.schema import check_table_schema
from fpl.validate import ValidationError
from helpers import blank_frame, pms_frame, pms_row
from shot_tables import frame

PLAYER, CLUB = 7, 1
UNSPLIT = ["interceptions", "clearances", "blocks"]


def fixture_row(match_id: str, gw: int, home: int, away: int, **kw: object) -> dict:
    return {"match_id": match_id, "season": "s", "gw": gw, "kickoff_utc": "x",
            "tournament": "prem", "home_team_id": home, "away_team_id": away, "finished": True,
            "stats_complete": True} | kw


def fill(minutes: int = 90, starts: int = 1, *, fixtures: list[dict] | None = None,
         pms: list[dict] | None = None, shots: list[dict] | None = None,
         team: int | None = CLUB, **fpl: object) -> tuple[pd.DataFrame, pd.DataFrame]:
    """`fill_missing_rows` for one player in GW1, whose club plays m1 at home to club 2."""
    pgw = frame("fact_player_gw", [{
        "player_id": PLAYER, "team_id": team, "season": "s", "gw": 1, "minutes": minutes,
        "starts": starts, "fpl_goals": 2, "fpl_assists": 1, "tackles": 3, "cbi": 9,
        "recoveries": 4}])
    pgs = blank_frame("player_gameweek_stats", [{
        "id": PLAYER, "gw": 1, "expected_goals": 0.31, "expected_assists": 0.12, "saves": 5,
        "penalties_missed": 1} | fpl])
    return fill_missing_rows(
        pms_frame(pms or []), pgs, blank_frame("shots", shots or []),
        frame("fact_fixture", fixtures or [fixture_row("m1", 1, 1, 2)]), pgw, "prem")


def test_a_missing_row_takes_fpls_figures() -> None:
    rows, _ = fill()
    assert check_table_schema(rows, "fact_player_match") == []
    got = rows.iloc[0]
    assert len(rows) == 1 and got.from_fpl
    assert (got.player_id, got.team_id, got.match_id, got.minutes) == (PLAYER, CLUB, "m1", 90)
    assert (got.goals, got.assists, got.tackles, got.recoveries) == (2, 1, 3, 4)
    assert (got.xg, got.xa, got.saves, got.pens_missed) == (0.31, 0.12, 5, 1)
    assert rows[UNSPLIT].isna().all(axis=None)  # FPL gives only their sum


@pytest.mark.parametrize(("minutes", "starts", "start", "end"), [
    (90, 1, 0.0, None),   # played it all
    (58, 1, 0.0, 58.0),   # taken off
    (25, 0, 65.0, None),  # came on
])
def test_the_spell_comes_from_fpls_starts_and_minutes(
    minutes: int, starts: int, start: float, end: float | None
) -> None:
    _, spells = fill(minutes, starts)
    assert check_table_schema(spells, "fact_player_spell") == []
    got = spells.iloc[0]
    assert (got.player_id, got.team_id, got.match_id) == (PLAYER, CLUB, "m1")
    assert got.spell_start == start and not got.spell_repaired
    assert np.isnan(got.spell_end) if end is None else got.spell_end == end


def test_penalty_goals_come_from_his_shots_in_the_match() -> None:
    shot = {"match_id": "m1", "player_id": PLAYER, "situation": "penalty", "outcome": "goal"}
    rows, _ = fill(shots=[
        shot, shot | {"outcome": "save"}, shot | {"situation": "regular"},
        shot | {"player_id": 8}, shot | {"player_id": np.nan}, shot | {"match_id": "m0"}])
    assert rows.pens_scored.tolist() == [1]
    assert fill()[0].pens_scored.tolist() == [0]


@pytest.mark.parametrize("why", [
    {"minutes": 0, "starts": 0},
    {"team": None},
    {"pms": [pms_row(PLAYER, "m1", 90.0)]},
    {"pms": [pms_row(PLAYER, "m1", 0.0)]},
    {"fixtures": [fixture_row("m1", 1, 1, 2, stats_complete=False)]},
    {"fixtures": [fixture_row("m1", 1, 1, 2), fixture_row("m2", 1, 3, 1)]},
    {"fixtures": [fixture_row("m1", 1, 1, 2),
                  fixture_row("m2", 1, 3, 1, finished=False, stats_complete=False)]},
    {"fixtures": [fixture_row("m1", 2, 1, 2)]},
    {"fixtures": [fixture_row("m1", 1, 1, 2), fixture_row("m9", 1, 3, 4)],
     "pms": [pms_row(PLAYER, "m9", 90.0)]},
], ids=["no minutes", "no club", "has a row", "has a 0-minute row", "incomplete match",
        "double", "double, one to play", "blank gameweek", "row for another match"])
def test_no_row_is_filled(why: dict) -> None:
    rows, spells = fill(**why)
    assert len(rows) == len(spells) == 0
    assert check_table_schema(rows, "fact_player_match") == []


def test_a_cup_match_is_neither_a_second_fixture_nor_a_row() -> None:
    rows, _ = fill(fixtures=[fixture_row("m1", 1, 1, 2),
                             fixture_row("c1", 1, 1, 3, tournament="efl-cup")],
                   pms=[pms_row(PLAYER, "c1", 90.0)])
    assert rows.match_id.tolist() == ["m1"]


@pytest.mark.parametrize("col", ["expected_goals", "expected_assists", "saves",
                                 "penalties_missed"])
def test_a_blank_fpl_figure_fails_instead_of_becoming_zero(col: str) -> None:
    with pytest.raises(CleanError, match=col):
        fill(**{col: np.nan})


# --- in the season build, on the real samples ---------------------------------------------

def starter(built: BuiltSeason) -> tuple[int, str]:
    """A player who played all of a single-fixture 2026/27 match and took a shot in it."""
    t = built.tables
    full = t["fact_player_spell"]
    full = full[(full.spell_start == 0) & full.spell_end.isna()]
    shot = t["fact_shot"].dropna(subset=["player_id"]).astype({"player_id": "int64"})
    got = full.merge(shot[["player_id", "match_id"]], on=["player_id", "match_id"]).iloc[0]
    return int(got.player_id), got.match_id


def without(raw: RawSeason, keys: list[tuple[int, str]]) -> RawSeason:
    pms = raw.playermatchstats
    lost = pd.MultiIndex.from_frame(pms[["player_id", "match_id"]]).isin(keys)
    assert lost.sum() == len(keys)
    out = copy.deepcopy(raw)
    out.playermatchstats = pms[~lost].reset_index(drop=True)
    return out


def test_the_season_build_restores_a_lost_row_and_spell(raw_2627: RawSeason, cfg: dict) -> None:
    real = build_season(raw_2627, cfg)
    assert not real.tables["fact_player_match"].from_fpl.any()
    pid, mid = starter(real)
    built = build_season(without(raw_2627, [(pid, mid)]), cfg)

    def one(b: BuiltSeason, table: str) -> pd.Series:
        t = b.tables[table]
        return t[(t.player_id == pid) & (t.match_id == mid)].iloc[0]

    was, now = one(real, "fact_player_match"), one(built, "fact_player_match")
    assert now.from_fpl and now.minutes == was.minutes and now.goals == was.goals
    assert now.xg == pytest.approx(was.xg, abs=0.011) and now.team_id == was.team_id
    assert one(built, "fact_player_spell").equals(one(real, "fact_player_spell"))
    for table, df in built.tables.items():
        assert check_table_schema(df, table) == []
        assert len(df) == len(real.tables[table])
    rec = built.reconciliation.set_index(["table", "line", "reason"]).rows
    assert rec["fact_player_match", "added", "filled_from_fpl"] == 1
    assert rec["fact_shot", "info", "shooter_not_in_player_match"] == 0


def test_too_many_filled_rows_fail_the_build(raw_2627: RawSeason, cfg: dict) -> None:
    pid, mid = starter(build_season(raw_2627, cfg))
    strict = copy.deepcopy(cfg)
    strict["spells"]["max_filled_from_fpl"] = {"share": 0.0, "always_allowed": 0}
    build_season(raw_2627, strict)
    with pytest.raises(ValidationError, match="filled_from_fpl"):
        build_season(without(raw_2627, [(pid, mid)]), strict)
