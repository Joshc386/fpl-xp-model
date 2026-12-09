"""The attack component (brief 6.3): expected goals and expected FPL assists per player-fixture.

Part 1 (task 7a), `attack_shares`: each player's shrunk share of his team's non-penalty xG and
xA while he is on the pitch.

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

Part 2 (task 7b), `attack`: the hand-off. For each `player_minutes` row (m = `exp_minutes`):
  - λ^np = (`lambda_for` - `lambda_pen`) x (1 - own-goal rate). The shares are rescaled per
    club-fixture so Σ share x m / 90 = 1 (npxG and xA separately); a club-fixture whose Σ is
    0 (no expected minutes) gets nothing.
  - xg = λ^np x share x m / 90 (rescaled) + `lambda_pen` x P(on pens). P follows
    `dim_player.pen_order` through the club's takers in order: with p = min(m / 90, 1), a
    taker's P is his p x Π (1 - p) over the takers ahead of him, so the first takes p and the
    second p x (1 - p_first). A taker absent from the squad is out (p = 0), so with no
    first-choice taker the next one up takes his own p; with no taker at all the penalties go
    to no one.
  - xa (expected FPL assists) = xA share x m / 90 (rescaled) x λ^np x (league xA / league
    npxG) x his position's assists ratio.
  - xp_goals = xg x the position's goal points, xp_assists = xa x its assist points.
League rates (`league_rates`), point in time: the own-goal rate (FPL own goals / goals) and
xA / npxG over the team goals pool's seasons; the assists ratio (Σ `fpl_assists` / Σ xA) over
every season of the run from `attack.assist_rules_from`. Each counts the Premier League
gameweeks up to the read's `as_of_gw` whose fixtures are all finished (own-goal rate) or all
complete (the xA rates), so FPL's gameweek counts and the matches cover the same games.
The assists ratio per position (`assists_by_position`) uses the same reads and gameweeks:
(its players' FPL assists + k x the league ratio) / (their xA + k), k = `attack.assists_prior_xa`,
positions from each read's `dim_player` (a player missing there counts in the league ratio only).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import NamedTuple

import numpy as np
import pandas as pd

from fpl.features import load_as_of
from fpl.ingest import load_config
from fpl.models.elo import EloSettings, SeasonRead, load_history, model_config, pipeline_config
from fpl.models.minutes import SCORING_CONFIG, MinutesSettings, minutes_from_tables
from fpl.models.team_goals import GoalsSettings, team_goals_from_history
from fpl.models.team_penalties import penalty_prior

log = logging.getLogger(__name__)

OUT_COLUMNS = ["player_id", "team_id", "position", "minutes", "npxg", "team_npxg_on",
               "npxg_share", "xa", "team_xa_on", "xa_share"]
# metric -> (own column, team-on-the-pitch column, club match total column)
METRICS = {"npxg": ("npxg", "team_npxg_on", "team_npxg_match"),
           "xa": ("xa", "team_xa_on", "team_xa_match")}
FIXTURE_COLUMNS = ["player_id", "team_id", "match_id", "gw", "xg", "xa", "xp_goals",
                   "xp_assists"]


class AttackError(ValueError):
    """The attack hand-off cannot be built from its inputs."""


class LeagueRates(NamedTuple):
    """The league-wide, point-in-time rates the fixture expectations use (module docstring)."""

    own_goal_rate: float
    xa_per_npxg: float
    assists_ratio: float


@dataclass(frozen=True)
class AttackSettings:
    """`attack` in config/model.yaml."""

    penalty_xg: float
    prior_minutes: float
    assists_prior_xa: float

    @classmethod
    def from_config(cls, cfg: dict) -> AttackSettings:
        """The settings in `cfg["attack"]` (the parsed config/model.yaml)."""
        a = cfg["attack"]
        return cls(float(a["penalty_xg"]), float(a["prior_minutes"]),
                   float(a["assists_prior_xa"]))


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


def _complete_gameweeks(read: SeasonRead, prem_tag: str, flag: str) -> pd.DataFrame:
    """The read's Premier League fixtures in gameweeks up to `as_of_gw` whose fixtures all
    have `flag` (`finished` or `stats_complete`) set."""
    fx = read.tables["fact_fixture"]
    fx = fx[(fx.tournament == prem_tag) & (fx.gw <= read.as_of_gw)]
    done = fx.groupby("gw")[flag].all()
    return fx[fx.gw.isin(done.index[done])]


def league_rates(history: Sequence[SeasonRead], pool_seasons: int, rules_from: str,
                 prem_tag: str) -> LeagueRates:
    """The own-goal rate and xA / npxG over the last `pool_seasons` reads (the team goals
    pool's seasons), and the assists ratio over the reads of season `rules_from` onwards.
    A rate with nothing to count is NaN."""
    goals = own_goals = xa = npxg = 0.0
    for read in history[-pool_seasons:]:
        finished = _complete_gameweeks(read, prem_tag, "finished")
        complete = _complete_gameweeks(read, prem_tag, "stats_complete")
        pg, pm = read.tables["fact_player_gw"], read.tables["fact_player_match"]
        goals += float((finished.home_goals + finished.away_goals).sum())
        own_goals += float(pg.own_goals[pg.gw.isin(finished.gw)].sum())
        npxg += float((complete.home_npxg + complete.away_npxg).sum())
        xa += float(pm.xa[pm.match_id.isin(complete.match_id)].sum())
    fpl_assists = rules_xa = 0.0
    for read in (r for r in history if r.season >= rules_from):
        complete = _complete_gameweeks(read, prem_tag, "stats_complete")
        pg, pm = read.tables["fact_player_gw"], read.tables["fact_player_match"]
        fpl_assists += float(pg.fpl_assists[pg.gw.isin(complete.gw)].sum())
        rules_xa += float(pm.xa[pm.match_id.isin(complete.match_id)].sum())
    return LeagueRates(*(float(_ratio(n, d, np.nan))
                         for n, d in [(own_goals, goals), (xa, npxg), (fpl_assists, rules_xa)]))


def assists_by_position(history: Sequence[SeasonRead], rules_from: str, prem_tag: str,
                        league_ratio: float, prior_xa: float,
                        positions: Sequence[str]) -> pd.Series:
    """Each position's assists ratio, (A + prior_xa x league_ratio) / (X + prior_xa), over
    the reads of season `rules_from` onwards (module docstring); `league_ratio` where the
    denominator is 0. Indexed by `positions`."""
    fpl_assists = xa = pd.Series(0.0, index=list(positions))
    for read in (r for r in history if r.season >= rules_from):
        complete = _complete_gameweeks(read, prem_tag, "stats_complete")
        pg, pm = read.tables["fact_player_gw"], read.tables["fact_player_match"]
        pos = read.tables["dim_player"].set_index("player_id").position
        a, x = pg[pg.gw.isin(complete.gw)], pm[pm.match_id.isin(complete.match_id)]
        fpl_assists = fpl_assists.add(a.fpl_assists.groupby(a.player_id.map(pos)).sum(),
                                      fill_value=0.0)
        xa = xa.add(x.xa.groupby(x.player_id.map(pos)).sum(), fill_value=0.0)
    fpl_assists, xa = fpl_assists.reindex(list(positions)), xa.reindex(list(positions))
    ratio = _ratio(fpl_assists + prior_xa * league_ratio, xa + prior_xa, league_ratio)
    return pd.Series(ratio, index=xa.index, name="assists_ratio")


def penalty_probability(rows: pd.DataFrame) -> np.ndarray:
    """Each row's chance of being his club's penalty taker in the fixture (module docstring).

    `rows` holds `team_id`, `match_id`, `exp_minutes` and `pen_order` (null: not a taker).
    """
    on = np.clip(rows.exp_minutes.to_numpy(dtype="float64") / 90.0, 0.0, 1.0)
    out = np.zeros(len(rows))
    takers = pd.DataFrame({"team_id": rows.team_id.to_numpy(),
                           "match_id": rows.match_id.to_numpy(),
                           "order": rows.pen_order.to_numpy(dtype="float64", na_value=np.nan),
                           "on": on, "pos": np.arange(len(rows))}).dropna(subset=["order"])
    takers = takers.sort_values(["team_id", "match_id", "order", "pos"], kind="stable")
    ahead = (1.0 - takers.on).groupby([takers.team_id, takers.match_id]).transform(
        lambda off: off.cumprod().shift(fill_value=1.0))
    out[takers.pos.to_numpy()] = (takers.on * ahead).to_numpy()
    return out


def fixture_returns(minutes: pd.DataFrame, team_goals: pd.DataFrame, players: pd.DataFrame,
                    rates: LeagueRates, assists_ratio: pd.Series, scoring: dict) -> pd.DataFrame:
    """The attack hand-off for each `minutes` row, in its order (module docstring).

    `minutes`: `player_id`, `team_id`, `match_id`, `gw`, `exp_minutes`. `team_goals`:
    `team_id`, `match_id`, `lambda_for`, `lambda_pen`. `players`: one row per player with
    `position`, `npxg_share`, `xa_share` and `pen_order`. `assists_ratio`: position -> ratio
    (`assists_by_position`). `scoring`: config/scoring.yaml. Raises `AttackError` if a row has
    no team goals row, player, position points or assists ratio, or a rate is undefined.
    """
    keys = ["player_id", "team_id", "match_id", "gw"]
    if minutes.empty:
        return pd.DataFrame({c: pd.Series(dtype="float64") for c in FIXTURE_COLUMNS}).astype(
            minutes[keys].dtypes.to_dict())
    for name, value in rates._asdict().items():
        if not np.isfinite(value):
            raise AttackError(f"league rate {name} is undefined (nothing to count in the read)")
    df = minutes[keys + ["exp_minutes"]].reset_index(drop=True).merge(
        players[["player_id", "position", "npxg_share", "xa_share", "pen_order"]],
        on="player_id", how="left", validate="many_to_one").merge(
        team_goals[["team_id", "match_id", "lambda_for", "lambda_pen"]],
        on=["team_id", "match_id"], how="left", validate="many_to_one")
    if df.lambda_for.isna().any():
        raise AttackError(f"{int(df.lambda_for.isna().sum())} minutes rows have no team goals row")
    goal_pts, assist_pts = (df.position.map(scoring[event]) for event in ("goal", "assist"))
    if goal_pts.isna().any() or assist_pts.isna().any():
        raise AttackError("a minutes row's player is missing or has no position points")
    if df[["npxg_share", "xa_share"]].isna().any(axis=None):
        raise AttackError("a minutes row's player has no shares")
    ratio = df.position.map(assists_ratio)
    if ratio.isna().any():
        raise AttackError("a minutes row's position has no assists ratio")

    lam_np = (df.lambda_for - df.lambda_pen) * (1.0 - rates.own_goal_rate)
    played = df.exp_minutes / 90.0
    club = [df.team_id, df.match_id]

    def rescaled(share: pd.Series) -> np.ndarray:
        part = share * played
        return _ratio(part, part.groupby(club).transform("sum"), 0.0)

    xg = lam_np * rescaled(df.npxg_share) + df.lambda_pen * penalty_probability(df)
    xa = lam_np * rates.xa_per_npxg * ratio * rescaled(df.xa_share)
    return df[keys].assign(xg=xg, xa=xa, xp_goals=xg * goal_pts,
                           xp_assists=xa * assist_pts)[FIXTURE_COLUMNS]


def attack_from_history(history: Sequence[SeasonRead], minutes: pd.DataFrame,
                        team_goals: pd.DataFrame, settings: AttackSettings, rules_from: str,
                        pool_seasons: int, scoring: dict, prem_tag: str) -> pd.DataFrame:
    """The pure core of `attack`: the shares from the last read, the league rates from all
    of `history`, and the fixture returns for the `minutes` rows."""
    current = history[-1]
    shares = shares_from_tables(current.tables, current.as_of_gw, settings, prem_tag)
    players = shares.merge(current.tables["dim_player"][["player_id", "pen_order"]],
                           on="player_id", how="left")
    rates = league_rates(history, pool_seasons, rules_from, prem_tag)
    by_pos = assists_by_position(history, rules_from, prem_tag, rates.assists_ratio,
                                 settings.assists_prior_xa, list(scoring["assist"]))
    log.info("attack rates as-of %d: own-goal rate %.4f, xA/npxG %.4f, assists ratio %.4f "
             "(%s)", current.as_of_gw, *rates,
             ", ".join(f"{k} {v:.4f}" for k, v in by_pos.items()))
    return fixture_returns(minutes, team_goals, players, rates, by_pos, scoring)


def attack(season: str, as_of_gw: int, mode: str) -> pd.DataFrame:
    """The attack hand-off for `season`'s next `max_horizon` gameweeks after `as_of_gw`
    (brief 6.3; docs/data_contract.md, "Component hand-offs").

    `mode` goes to `load_as_of`. The `player_minutes` rows (same players, fixtures and order):
    `player_id`, `team_id`, `match_id`, `gw`, `xg` (expected goals, open play plus
    penalties), `xa` (expected FPL assists), `xp_goals`, `xp_assists`. Raises where
    `team_goals` does, and `AttackError` (module docstring).
    """
    cfg, pipe = model_config(), pipeline_config()
    prem, scoring = pipe["premier_league_tag"], load_config(SCORING_CONFIG)
    rules_from = str(cfg["attack"]["assist_rules_from"])
    if rules_from not in [s["id"] for s in pipe["seasons"]]:
        raise AttackError(f"attack.assist_rules_from {rules_from!r} is not a pipeline season")
    goals_s = GoalsSettings.from_config(cfg)
    history = load_history(season, as_of_gw, mode)
    team_goals = team_goals_from_history(history, EloSettings.from_config(cfg), goals_s,
                                         penalty_prior(cfg), prem)
    minutes = minutes_from_tables(history[-1].tables, as_of_gw,
                                  MinutesSettings.from_config(cfg, scoring), prem)
    out = attack_from_history(history, minutes, team_goals, AttackSettings.from_config(cfg),
                              rules_from, goals_s.pool_seasons, scoring, prem)
    log.info("attack %s as-of %d (%s): %d rows, xg %.2f, xa %.2f", season, as_of_gw, mode,
             len(out), out.xg.sum(), out.xa.sum())
    return out
