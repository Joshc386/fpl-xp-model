"""Each player's attack figures per Premier League complete match (brief 6.3), the history the
attack shares are summed from (`models/attack.py`) and last season's attack sums
(`models/last_season.py`). Kept apart from `attack.py` so `last_season.py` can use it while
the attack component uses `last_season.py`.

Per match a player played in (minutes > 0):
  - own npxG: `fact_player_match.xg` - (pens_scored + pens_missed) * penalty_xg; own xA:
    `fact_player_match.xa`. That table includes 2026/27's shots with no player id.
  - team npxG on the pitch: his club's `fact_shot` xG over shots whose clock is inside his
    `fact_player_spell` spell, penalties and own goals left out, blank-player shots kept. A
    played match with no spell (a dropped `spell_start_unknown`) takes the club's match npxG
    * minutes / 90.
  - team xA on the pitch: the club's match xA * (team npxG on the pitch / club match npxG), or
    * minutes / 90 when the club had no npxG (xA has no clock).
"""

from __future__ import annotations

import numpy as np
import pandas as pd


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
