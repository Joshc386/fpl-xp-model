"""The attack component, part 1 (brief 6.3, task 7a): each player's shrunk share of his team's
non-penalty xG and xA while he is on the pitch.

Per Premier League complete match up to `as_of_gw` that a player played in (minutes > 0):
  - own npxG: `fact_player_match.xg` - (pens_scored + pens_missed) * `attack.penalty_xg`;
    own xA: `fact_player_match.xa`. That table includes 2026/27's shots with no player id.
  - team npxG on the pitch: his club's `fact_shot` xG over shots whose clock is inside his
    `fact_player_spell` spell, penalties and own goals left out, blank-player shots kept. A
    played match with no spell (a dropped `spell_start_unknown`) takes the club's match npxG
    * minutes / 90.
  - team xA on the pitch: the club's match xA * (team npxG on the pitch / club match npxG), or
    * minutes / 90 when the club had no npxG (xA has no clock).
Summed over his season to date, share = (own + k * prior) / (team on the pitch + k). `k` is
`attack.prior_minutes` minutes of his club's play, turned into xG (or xA) at his club's
season-to-date rate per minute. The prior is position-and-team: the pooled share of his
`dim_player` club's players at his position, itself shrunk the same way toward the league's
pooled share for the position, so a thin club-position group can't be its own prior.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import numpy as np
import pandas as pd

from fpl.features import load_as_of
from fpl.models.elo import model_config, pipeline_config

log = logging.getLogger(__name__)

OUT_COLUMNS = ["player_id", "team_id", "position", "minutes", "npxg", "team_npxg_on",
               "npxg_share", "xa", "team_xa_on", "xa_share"]
# metric -> (own column, team-on-the-pitch column, club match total column)
METRICS = {"npxg": ("npxg", "team_npxg_on", "team_npxg_match"),
           "xa": ("xa", "team_xa_on", "team_xa_match")}


@dataclass(frozen=True)
class AttackSettings:
    """`attack` in config/model.yaml."""

    penalty_xg: float
    prior_minutes: float

    @classmethod
    def from_config(cls, cfg: dict) -> AttackSettings:
        """The settings in `cfg["attack"]` (the parsed config/model.yaml)."""
        a = cfg["attack"]
        return cls(float(a["penalty_xg"]), float(a["prior_minutes"]))


def _ratio(num: pd.Series | np.ndarray, den: pd.Series | np.ndarray,
           fallback: pd.Series | np.ndarray | float) -> np.ndarray:
    """num / den, or `fallback` where den is 0."""
    num, den = np.asarray(num, dtype="float64"), np.asarray(den, dtype="float64")
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(den > 0, num / den, fallback)


def player_match_history(tables: dict[str, pd.DataFrame], as_of_gw: int, prem_tag: str,
                         penalty_xg: float) -> pd.DataFrame:
    """One row per player per Premier League complete match with `gw` <= `as_of_gw` that he
    played in: `player_id`, `team_id`, `match_id`, `minutes`, `npxg`, `xa`, `team_npxg_on`,
    `team_npxg_match`, `team_xa_on`, `team_xa_match` (see the module docstring)."""
    fx = tables["fact_fixture"]
    keep = fx.match_id[(fx.tournament == prem_tag) & fx.stats_complete & (fx.gw <= as_of_gw)]
    pm = tables["fact_player_match"]
    pm = pm[pm.match_id.isin(keep)]
    team_xa = pm.groupby(["match_id", "team_id"]).xa.sum().rename("team_xa_match")
    shots = tables["fact_shot"]
    shots = shots[shots.match_id.isin(keep) & ~shots.is_penalty & ~shots.is_own_goal]
    team_npxg = shots.groupby(["match_id", "team_id"]).xg.sum().rename("team_npxg_match")

    sp = tables["fact_player_spell"]
    on = sp[sp.match_id.isin(keep)].merge(
        shots[["match_id", "team_id", "clock", "xg"]], on=["match_id", "team_id"])
    inside = (on.spell_start <= on.clock) & (on.spell_end.isna() | (on.clock <= on.spell_end))
    on_xg = on[inside].groupby(["player_id", "match_id"]).xg.sum().rename("on_xg")
    has_spell = pd.Series(True, index=pd.MultiIndex.from_frame(sp[["player_id", "match_id"]]),
                          name="has_spell")

    df = pm.loc[pm.minutes > 0, ["player_id", "team_id", "match_id", "minutes"]].assign(
        npxg=pm.xg - (pm.pens_scored + pm.pens_missed) * penalty_xg, xa=pm.xa)
    df = (df.join(team_npxg, on=["match_id", "team_id"])
            .join(team_xa, on=["match_id", "team_id"])
            .join(on_xg, on=["player_id", "match_id"])
            .join(has_spell, on=["player_id", "match_id"]))
    df[["team_npxg_match", "team_xa_match", "on_xg"]] = (
        df[["team_npxg_match", "team_xa_match", "on_xg"]].fillna(0.0))
    played = df.minutes / 90.0
    df["team_npxg_on"] = np.where(df.has_spell.notna(), df.on_xg, df.team_npxg_match * played)
    df["team_xa_on"] = df.team_xa_match * _ratio(df.team_npxg_on, df.team_npxg_match, played)
    cols = ["player_id", "team_id", "match_id", "minutes", "npxg", "xa", "team_npxg_on",
            "team_npxg_match", "team_xa_on", "team_xa_match"]
    return df[cols].reset_index(drop=True)


def _shrink(own: pd.Series, on: pd.Series, k: pd.Series, prior: pd.Series) -> np.ndarray:
    """(own + k * prior) / (on + k), or `prior` where on + k is 0."""
    return _ratio(own + k * prior, on + k, prior)


def shrunk_shares(history: pd.DataFrame, players: pd.DataFrame,
                  prior_minutes: float) -> pd.DataFrame:
    """Each `players` row's shrunk npxG and xA shares from `player_match_history` rows.

    `players` holds `player_id`, `team_id` (his current club) and `position`. A history row of
    a player not in `players` feeds nothing (his position is unknown). Returns `players` with
    `minutes`, `npxg`, `team_npxg_on`, `npxg_share`, `xa`, `team_xa_on`, `xa_share`.
    """
    players = players[["player_id", "team_id", "position"]].reset_index(drop=True)
    hist = history.merge(players[["player_id", "position"]], on="player_id")
    sums = ["minutes", "npxg", "team_npxg_on", "xa", "team_xa_on"]
    own = hist.groupby("player_id")[sums].sum()
    out = players.join(own, on="player_id")
    out[sums] = out[sums].fillna(0)
    out["minutes"] = out.minutes.astype("int64")
    matches = history.drop_duplicates(["match_id", "team_id"])
    group = hist.groupby(["team_id", "position"])
    league = hist.groupby("position")
    pos_keys = pd.MultiIndex.from_frame(out[["team_id", "position"]])

    for name, (own_col, on_col, match_col) in METRICS.items():
        by_team = matches.groupby("team_id")[match_col].agg(["sum", "size"])
        overall = float(_ratio(by_team["sum"].sum(), 90.0 * by_team["size"].sum(), 0.0))
        per_min = pd.Series(_ratio(by_team["sum"], 90.0 * by_team["size"], overall),
                            index=by_team.index)
        lg = league[[own_col, on_col]].sum()
        lg_share = pd.Series(_ratio(lg[own_col], lg[on_col], 0.0), index=lg.index)
        grp = group[[own_col, on_col]].sum().reindex(pos_keys, fill_value=0.0)
        team_ids = pd.Series(pos_keys.get_level_values("team_id"))
        lg_prior = pd.Series(pos_keys.get_level_values("position")).map(lg_share).fillna(0.0)
        k = prior_minutes * team_ids.map(per_min).fillna(overall)
        prior = _shrink(grp[own_col].to_numpy(), grp[on_col].to_numpy(), k, lg_prior)
        out[f"{name}_share"] = _shrink(out[own_col], out[on_col], k, prior)
    return out[OUT_COLUMNS]


def shares_from_tables(tables: dict[str, pd.DataFrame], as_of_gw: int,
                       settings: AttackSettings, prem_tag: str) -> pd.DataFrame:
    """The pure core of `attack_shares`: its rows from one `load_as_of` read."""
    history = player_match_history(tables, as_of_gw, prem_tag, settings.penalty_xg)
    out = shrunk_shares(history, tables["dim_player"], settings.prior_minutes)
    return out.sort_values("player_id").reset_index(drop=True)


def attack_shares(season: str, as_of_gw: int, mode: str) -> pd.DataFrame:
    """Every `dim_player` player's shrunk share of his club's npxG and xA on the pitch, from
    `season`'s Premier League complete matches up to `as_of_gw` (brief 6.3).

    `mode` goes to `load_as_of`. One row per player: `player_id`, `team_id`, `position`,
    `minutes`, `npxg`, `team_npxg_on`, `npxg_share`, `xa`, `team_xa_on`, `xa_share` (the
    sums are over his season to date; a player with no minutes takes his prior).
    """
    settings = AttackSettings.from_config(model_config())
    out = shares_from_tables(load_as_of(season, as_of_gw, mode), as_of_gw, settings,
                             pipeline_config()["premier_league_tag"])
    log.info("attack shares %s as-of %d (%s): %d players", season, as_of_gw, mode, len(out))
    return out
