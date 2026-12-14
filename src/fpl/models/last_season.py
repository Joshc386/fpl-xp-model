"""Last season for the early-season blend (brief section 6, "Horizon and aggregation";
CONTEXT.md **Last season**; decided 2026-12-14).

Each route gives one row per player per complete Premier League match of his club while FPL
listed him, plus any such match he played in: his minutes, whether he started and attack's
figures (`HISTORY`). Only players with at least one minute get rows. `summarise` turns that
into last season's five minutes rates and attack sums per `player_code`.

* 2024/25, the prior-season build (`prior_history`): listed from `dim_player.first_gw`. A
  mover's old club counts up to his last row for it, his end-of-season club after it (the
  contract's row rule; more than one old club raises). `started` is upstream's. With no shot
  data, his team's npxG on the pitch is the club's match npxG x minutes / 90, and its xA on
  the pitch the club's match xA x minutes / 90 (phase 2 plan point 7).
* A pipeline season read at its last gameweek (`season_history`; 2025/26 for 2026/27 reads):
  listed, and his club, per gameweek from `fact_player_gw`. Started means a spell from kickoff,
  which matches FPL starts in all 11,190 single-fixture player-gameweeks of 2025/26. Attack's
  figures are `player_match_history`'s, shot-timed.
The minutes rates are v1's (`minutes_rates`) with each match weighted 1 as one fixture, so the
60-minute line is on match minutes (2024/25 has no FPL minutes).
"""

from __future__ import annotations

import logging
from typing import NamedTuple

import numpy as np
import pandas as pd

from fpl.features import load_as_of, load_prior_season
from fpl.models.attack_history import player_match_history
from fpl.models.elo import pipeline_config
from fpl.models.minutes_rates import gameweek_counts, player_rates, position_priors

log = logging.getLogger(__name__)

HISTORY = ["player_code", "position", "team_id", "match_id", "minutes", "started", "npxg",
           "xa", "team_npxg_on", "team_xa_on"]
ATTACK_SUMS = ["minutes", "npxg", "team_npxg_on", "xa", "team_xa_on"]
_UNPLAYED = {"minutes": 0, "started": False, "npxg": 0.0, "xa": 0.0, "team_npxg_on": 0.0,
             "team_xa_on": 0.0}


class LastSeason(NamedTuple):
    """Last season per `player_code`: `minutes` holds `start_rate` and the four shrunk rates of
    `minutes_rates.RATES`; `attack` holds `ATTACK_SUMS`."""

    minutes: pd.DataFrame
    attack: pd.DataFrame


def previous_season(season: str, cfg: dict) -> tuple[str, int | None] | None:
    """The season before `season` among the pipeline's `seasons` and `prior_seasons`, by id:
    (its id, its gameweeks), with gameweeks None for a prior-season build; None for the first."""
    regular = {s["id"]: int(s["gameweeks"]) for s in cfg["seasons"]}
    ordered = sorted([*regular, *(s["id"] for s in cfg.get("prior_seasons") or [])])
    if season not in ordered:
        raise ValueError(f"{season!r} is not a configured season: {ordered}")
    i = ordered.index(season)
    return None if i == 0 else (ordered[i - 1], regular.get(ordered[i - 1]))


def club_sides(fixtures: pd.DataFrame, prem_tag: str) -> pd.DataFrame:
    """One row per club per complete Premier League match: `match_id`, `gw`, `kickoff_utc`,
    `team_id`, `team_npxg_match`."""
    fx = fixtures[(fixtures.tournament == prem_tag) & fixtures.stats_complete]
    return pd.concat(
        [fx[["match_id", "gw", "kickoff_utc", f"{s}_team_id", f"{s}_npxg"]].rename(
            columns={f"{s}_team_id": "team_id", f"{s}_npxg": "team_npxg_match"})
         for s in ("home", "away")], ignore_index=True).astype({"team_id": "int64"})


def _history(listed: pd.DataFrame, played: pd.DataFrame, players: pd.DataFrame) -> pd.DataFrame:
    """`HISTORY` rows: every `listed` club match (`player_id`, `team_id`, `match_id`) and every
    `played` row, unplayed ones zero. `players` (indexed by player_id) gives the code and
    position; a player missing there is dropped and counted in the log."""
    rows = listed.merge(played, on=["player_id", "match_id"], how="outer",
                        suffixes=("_listed", ""))
    rows["team_id"] = rows.team_id.fillna(rows.team_id_listed).astype("int64")
    rows = rows.fillna(_UNPLAYED)
    known = rows.player_id.isin(players.index)
    if not known.all():
        log.warning("last season: %d rows of %d players not in dim_player dropped",
                    int((~known).sum()), rows.player_id[~known].nunique())
    rows = rows[known]
    rows = rows.assign(player_code=rows.player_id.map(players.player_code),
                       position=rows.player_id.map(players.position))
    return rows[HISTORY].astype({"minutes": "int64", "started": "bool"}).reset_index(drop=True)


def _club_spans(played: pd.DataFrame, players: pd.DataFrame) -> pd.DataFrame:
    """Each played player's listed spans: `player_id`, `team_id`, `first_gw`, `after` and
    `until` (kickoffs bounding the span, null for open). One club: his end-of-season club from
    `first_gw`. A mover: his old club up to his last row for it, then his end-of-season club."""
    spans = []
    for pid, rows in played.sort_values("kickoff_utc").groupby("player_id", sort=True):
        end_club, first = int(players.at[pid, "team_id"]), players.at[pid, "first_gw"]
        if pd.isna(first):
            raise ValueError(f"player {pid} played but has no first_gw")
        clubs = list(dict.fromkeys(rows.team_id.astype(int)))
        if clubs[-1] != end_club:
            clubs.append(end_club)
        if len(clubs) > 2:
            raise ValueError(f"player {pid} has rows for clubs {clubs}; one old club at most")
        if len(clubs) == 1:
            spans.append((pid, end_club, first, None, None))
        else:
            switch = rows.kickoff_utc[rows.team_id == clubs[0]].max()
            spans += [(pid, clubs[0], first, None, switch), (pid, end_club, first, switch, None)]
    return pd.DataFrame(spans, columns=["player_id", "team_id", "first_gw", "after", "until"])


def prior_history(tables: dict[str, pd.DataFrame], prem_tag: str,
                  penalty_xg: float) -> pd.DataFrame:
    """`HISTORY` from a prior-season build's tables (module docstring)."""
    sides = club_sides(tables["fact_fixture"], prem_tag)
    pm = tables["fact_player_match"]
    pm = pm[(pm.minutes > 0) & pm.match_id.isin(sides.match_id)]
    players = tables["dim_player"].set_index("player_id")
    team_xa = pm.groupby(["match_id", "team_id"]).xa.sum().rename("team_xa_match")
    played = pm.merge(sides, on=["match_id", "team_id"]).join(team_xa, on=["match_id", "team_id"])
    share = played.minutes / 90.0
    played = played.assign(
        npxg=played.xg - (played.pens_scored + played.pens_missed) * penalty_xg,
        team_npxg_on=played.team_npxg_match * share, team_xa_on=played.team_xa_match * share)
    spans = _club_spans(played, players).merge(sides, on="team_id")
    inside = ((spans.gw >= spans.first_gw)
              & (spans.after.isna() | (spans.kickoff_utc > spans.after))
              & (spans.until.isna() | (spans.kickoff_utc <= spans.until)))
    listed = spans.loc[inside, ["player_id", "team_id", "match_id"]]
    cols = ["player_id", "team_id", "match_id", "minutes", "started", "npxg", "xa",
            "team_npxg_on", "team_xa_on"]
    return _history(listed, played[cols], players)


def season_history(tables: dict[str, pd.DataFrame], last_gw: int, prem_tag: str,
                   penalty_xg: float) -> pd.DataFrame:
    """`HISTORY` from a pipeline season's read at its last gameweek `last_gw` (module
    docstring)."""
    sides = club_sides(tables["fact_fixture"], prem_tag)
    played = player_match_history(tables, last_gw, prem_tag, penalty_xg)
    sp = tables["fact_player_spell"]
    starters = sp.loc[sp.spell_start == 0, ["player_id", "match_id"]].assign(started=True)
    played = played.merge(starters, on=["player_id", "match_id"], how="left")
    played["started"] = played.started.astype("boolean").fillna(False).astype("bool")
    pg = tables["fact_player_gw"]
    pg = pg[pg.player_id.isin(played.player_id) & pg.team_id.notna()]
    listed = (pg[["player_id", "gw", "team_id"]].astype({"team_id": "int64"})
              .merge(sides[["match_id", "gw", "team_id"]], on=["gw", "team_id"]))
    cols = ["player_id", "team_id", "match_id", "minutes", "started", "npxg", "xa",
            "team_npxg_on", "team_xa_on"]
    return _history(listed[["player_id", "team_id", "match_id"]], played[cols],
                    tables["dim_player"].set_index("player_id"))


def summarise(history: pd.DataFrame, long_minutes: int, prior_strength: float) -> LastSeason:
    """Last season's rates and attack sums per `player_code` from `HISTORY` rows, for players
    with at least one minute. The rates are v1's, each match weighted 1, the four conditional
    ones shrunk toward last season's position averages by `prior_strength`."""
    h = history[history.groupby("player_code").minutes.transform("sum") > 0]
    counts = gameweek_counts(
        h.assign(player_id=h.player_code, recency=0, starts=h.started.astype("int64"),
                 fixtures=1), long_minutes)
    positions = h.groupby("player_code").position.first()
    rates = player_rates(counts, positions, np.ones(1), position_priors(counts, positions),
                         prior_strength).rename_axis("player_code")
    return LastSeason(rates, h.groupby("player_code")[ATTACK_SUMS].sum())


def load_last_season(season: str, long_minutes: int, prior_strength: float,
                     penalty_xg: float) -> LastSeason | None:
    """Last season for `season`'s reads: the prior-season build through `load_prior_season`,
    or the previous pipeline season read at its last gameweek in backtest mode (as
    `load_history` reads it); None when `season` is the first configured."""
    cfg = pipeline_config()
    previous = previous_season(season, cfg)
    if previous is None:
        return None
    last, gameweeks = previous
    prem = cfg["premier_league_tag"]
    if gameweeks is None:
        history = prior_history(load_prior_season(last), prem, penalty_xg)
    else:
        history = season_history(load_as_of(last, gameweeks, "backtest"), gameweeks, prem,
                                 penalty_xg)
    out = summarise(history, long_minutes, prior_strength)
    log.info("last season for %s: %s, %d players", season, last, len(out.minutes))
    return out
