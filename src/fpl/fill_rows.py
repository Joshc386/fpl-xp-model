"""Player-match rows and spells for players upstream has no `playermatchstats` row for.

Pure over DataFrames. Upstream has no row at all for a few players FPL says played, so their
row and spell are built from FPL's per-gameweek figures (brief data rule 17;
docs/data_contract.md, "rows filled from FPL").
"""

from __future__ import annotations

import pandas as pd

from fpl.frames import CleanError, checked_merge, to_int
from fpl.schema import PROCESSED_SCHEMA, column_names, expected_dtype

# player_gameweek_stats column -> fact_player_match column, for what fact_player_gw lacks.
FPL_SOURCE = {"expected_goals": "xg", "expected_assists": "xa", "saves": "saves",
              "penalties_missed": "pens_missed"}
FULL_MATCH = 90


def _typed(df: pd.DataFrame, table: str) -> pd.DataFrame:
    """`df` with the contract's columns, in order, and dtypes."""
    out = df[column_names(table)].reset_index(drop=True)
    return out.astype({c: expected_dtype(kind, nullable)
                       for c, kind, nullable in PROCESSED_SCHEMA[table]})


def _missing(pms: pd.DataFrame, prem: pd.DataFrame, pgw: pd.DataFrame) -> pd.DataFrame:
    """The fact_player_gw rows to fill, each with its `match_id`.

    FPL minutes, one Premier League fixture for the club that gameweek, that match complete,
    and no `playermatchstats` row in any Premier League match of the gameweek.
    """
    sides = pd.concat([
        prem[["match_id", "gw", "stats_complete", f"{side}_team_id"]].rename(
            columns={f"{side}_team_id": "team_id"})
        for side in ("home", "away")
    ]).astype({"team_id": "int64"})
    single = sides[~sides.duplicated(["team_id", "gw"], keep=False) & sides.stats_complete]
    played = pgw[(pgw.minutes > 0) & pgw.team_id.notna()].astype({"team_id": "int64"})
    played = played.merge(single[["match_id", "gw", "team_id"]], on=["team_id", "gw"],
                          how="inner", validate="many_to_one")
    has = pms[["player_id", "match_id"]].merge(
        prem[["match_id", "gw"]], on="match_id", how="inner", validate="many_to_one")
    known = pd.MultiIndex.from_frame(has[["player_id", "gw"]].astype("int64"))
    return played[~pd.MultiIndex.from_frame(played[["player_id", "gw"]]).isin(known)]


def _penalty_goals(shots: pd.DataFrame) -> pd.DataFrame:
    """Each named shooter's goals from penalties per match (FPL has no such count)."""
    scored = shots[(shots.situation == "penalty") & (shots.outcome == "goal")
                   & shots.player_id.notna()].astype({"player_id": "int64"})
    return scored.groupby(["player_id", "match_id"]).size().rename("pens_scored").reset_index()


def fill_missing_rows(
    pms: pd.DataFrame, pgs: pd.DataFrame, shots: pd.DataFrame, fixture: pd.DataFrame,
    pgw: pd.DataFrame, prem_tag: str,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """The fact_player_match rows upstream lacks, and their fact_player_spell rows.

    `pms`, `pgs` and `shots` are the raw playermatchstats, player_gameweek_stats and shots rows;
    `fixture` and `pgw` are the fact_fixture and fact_player_gw rows. A starter's spell runs
    from 0 to his minutes (or the whistle), a substitute's from 90 - minutes to the whistle.
    Raises `CleanError` if FPL leaves one of the figures blank.
    """
    df = _missing(pms, fixture[fixture.tournament == prem_tag], pgw)
    fpl = pgs[["id", "gw", *FPL_SOURCE]].rename(columns={"id": "player_id"})
    df = checked_merge(df, fpl.astype({"player_id": "int64", "gw": "int64"}),
                       on=["player_id", "gw"], how="left", validate="one_to_one",
                       name="filled rows -> player_gameweek_stats")
    df = checked_merge(df, _penalty_goals(shots), on=["player_id", "match_id"], how="left",
                       validate="one_to_one", name="filled rows -> shots")
    blank = [c for c in FPL_SOURCE if df[c].isna().any()]
    if blank:
        raise CleanError(f"rows filled from FPL: blank {blank} in player_gameweek_stats")
    for col in ("saves", "penalties_missed"):
        df[col] = to_int(df[col], col)
    rows = df.rename(columns=FPL_SOURCE | {"fpl_goals": "goals", "fpl_assists": "assists"})
    rows = rows.assign(pens_scored=df.pens_scored.fillna(0), interceptions=pd.NA,
                       clearances=pd.NA, blocks=pd.NA, from_fpl=True)
    started = df.starts > 0
    spells = df.assign(
        spell_start=(FULL_MATCH - df.minutes).where(~started, 0),
        spell_end=df.minutes.astype("float64").where(started & (df.minutes < FULL_MATCH)),
        spell_repaired=False)
    return _typed(rows, "fact_player_match"), _typed(spells, "fact_player_spell")
