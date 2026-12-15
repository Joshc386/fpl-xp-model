"""Tune the attack shares' early-season discount and prior strength:
`python -m fpl.models.attack_tune`.

Reproduces the rules written above `attack.last_season_discount` and `attack.prior_minutes` in
config/model.yaml, on the tuning season only (`attack_tune.season`, 2025/26; never the newest
or the current season, the holdout). Every backtest read as of g in
`attack_tune.as_of_gameweeks` gives each `dim_player` player his shrunk npxG and xA shares
(`player_match_history` and `shrunk_shares`, the core of `shares_from_tables`, with last
season from `last_season_for`) at each discount d of `attack_tune.last_season_discount_grid`
and each k of `attack_tune.prior_minutes_grid`. His prediction for the
next `max_horizon` gameweeks (g+1 .. g+max_horizon, capped at the season's last) is
share x his realised team npxG (xA) on the pitch in them; the target is his realised own npxG
(xA). Realised values come from one read as of the last gameweek any window reaches. A player
who plays in a window but is not in read g's `dim_player` has no share and is left out (his
player-windows are counted in the log). Per k, the sum of squared errors over every player and
read, for npxG and xA separately; each is divided by its own minimum over the grid and the two
are added. The rules, in order (docs/plans/early-season-blend.md, point 6): d is the one with
the lowest sum at k = `attack.prior_minutes` (also logged for `attack_tune.early_as_of_gameweeks`
alone), then k the one with the lowest sum at that d. The joint minimum is logged too. It logs
the curves and writes nothing; copy the chosen values into config/model.yaml by hand.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Sequence

import pandas as pd

from fpl.features import load_as_of
from fpl.models.attack import (
    AttackSettings,
    last_season_for,
    player_match_history,
    shrunk_shares,
)
from fpl.models.elo import model_config, pipeline_config

log = logging.getLogger(__name__)

SUMS = ["npxg", "team_npxg_on", "xa", "team_xa_on"]


def prior_grid(cfg: dict) -> list[float]:
    """`attack_tune.prior_minutes_grid` as floats. Raises `ValueError` on a negative or a
    duplicate value (a duplicate would otherwise become one row of the curve)."""
    grid = [float(k) for k in cfg["attack_tune"]["prior_minutes_grid"]]
    if dupes := sorted({k for k in grid if grid.count(k) > 1}):
        raise ValueError(f"attack_tune.prior_minutes_grid has duplicate values {dupes}: each k "
                         f"is one row of the curve")
    if any(k < 0 for k in grid):
        raise ValueError(f"attack_tune.prior_minutes_grid must be >= 0, got {grid}")
    return grid


def discount_grid(cfg: dict) -> list[float]:
    """`attack_tune.last_season_discount_grid` as floats. Raises `ValueError` on a value
    outside 0-1 or a duplicate."""
    grid = [float(d) for d in cfg["attack_tune"]["last_season_discount_grid"]]
    if dupes := sorted({d for d in grid if grid.count(d) > 1}):
        raise ValueError(f"attack_tune.last_season_discount_grid has duplicate values {dupes}: "
                         f"each d is one row of the curve")
    if any(not 0 <= d <= 1 for d in grid):
        raise ValueError(f"attack_tune.last_season_discount_grid must lie within 0-1, got "
                         f"{grid}")
    return grid


def window_totals(history: pd.DataFrame, match_gw: pd.Series, first: int,
                  last: int) -> pd.DataFrame:
    """Each player's realised own and on-the-pitch npxG and xA summed over the matches of
    gameweeks `first`..`last`, from `player_match_history` rows; `match_gw` maps match_id to gw.
    """
    gw = history.match_id.map(match_gw)
    rows = history[(gw >= first) & (gw <= last)]
    return rows.groupby("player_id")[SUMS].sum().reset_index()


def squared_errors(shares: pd.DataFrame, totals: pd.DataFrame) -> tuple[float, float, int]:
    """Summed squared errors of share x team on the pitch against own, for npxG and xA, over
    the players in both frames, and the number of those players."""
    rows = totals.merge(shares[["player_id", "npxg_share", "xa_share"]], on="player_id")
    npxg = ((rows.npxg_share * rows.team_npxg_on - rows.npxg) ** 2).sum()
    xa = ((rows.xa_share * rows.team_xa_on - rows.xa) ** 2).sum()
    return float(npxg), float(xa), len(rows)


def relative_curve(errors: pd.DataFrame, by: str | list[str] = "prior_minutes") -> pd.DataFrame:
    """Per value of `by`, the summed squared errors, each relative to its own minimum, and
    their sum.

    `errors` holds `by`, `npxg_sse`, `xa_sse`, `player_windows` per read and setting.
    Raises `ValueError` if a metric's minimum is 0 (relative error undefined).
    """
    curve = errors.groupby(by)[["player_windows", "npxg_sse", "xa_sse"]].sum()
    for m in ("npxg", "xa"):
        best = curve[f"{m}_sse"].min()
        if best <= 0:
            raise ValueError(f"the {m} squared error is 0 at its best k: relative error undefined")
        curve[f"{m}_rel"] = curve[f"{m}_sse"] / best
    curve["total_rel"] = curve.npxg_rel + curve.xa_rel
    return curve.reset_index()


def read_errors(tables: dict[str, pd.DataFrame], as_of_gw: int, totals: pd.DataFrame,
                grid: list[float], settings: AttackSettings, prem_tag: str,
                discounts: Sequence[float] = (0.0,),
                last: pd.DataFrame | None = None) -> pd.DataFrame:
    """One read's squared errors at each discount of `discounts` and each k of `grid`, against
    its window's `totals`; `last` is last season's sums per player_code (None: none)."""
    history = player_match_history(tables, as_of_gw, prem_tag, settings.penalty_xg)
    rows = []
    for d in discounts:
        for k in grid:
            shares = shrunk_shares(history, tables["dim_player"], k, last=last, discount=d)
            npxg, xa, n = squared_errors(shares, totals)
            rows.append({"as_of_gw": as_of_gw, "last_season_discount": d, "prior_minutes": k,
                         "player_windows": n, "npxg_sse": npxg, "xa_sse": xa,
                         "window_players": len(totals)})
    return pd.DataFrame(rows)


def tune(season: str, as_of_gws: list[int], last_gw: int, cfg: dict,
         prem_tag: str) -> tuple[pd.DataFrame, int]:
    """`read_errors` over `as_of_gws` at every discount and k of the grids, and the
    player-windows left out (no share in their read).

    Realised values come from the backtest read as of `last_gw`, the last gameweek any
    window reaches. Raises `ValueError` if `season` has no last season.
    """
    settings, grid, horizon = AttackSettings.from_config(cfg), prior_grid(cfg), cfg["max_horizon"]
    discounts = discount_grid(cfg)
    last = last_season_for(season, cfg)
    if last is None:
        raise ValueError(f"{season} is the first configured season: no last season to blend")
    final = load_as_of(season, last_gw, "backtest")
    realised = player_match_history(final, last_gw, prem_tag, settings.penalty_xg)
    match_gw = final["fact_fixture"].set_index("match_id").gw
    parts = []
    for g in as_of_gws:
        totals = window_totals(realised, match_gw, g + 1, min(g + horizon, last_gw))
        parts.append(read_errors(load_as_of(season, g, "backtest"), g, totals, grid, settings,
                                 prem_tag, discounts, last.attack))
    errors = pd.concat(parts, ignore_index=True)
    first = errors[(errors.prior_minutes == grid[0])
                   & (errors.last_season_discount == discounts[0])]
    left_out = int((first.window_players - first.player_windows).sum())
    return errors, left_out


def tuning_plan(cfg: dict, pcfg: dict) -> tuple[str, list[int], list[int], int]:
    """The tuning season, its as-of reads, the early reads logged alone, and the last gameweek
    the windows reach.

    Refuses a season not in config/pipeline.yaml and the newest or the current season (the
    holdout), as-of gameweeks outside 1 .. the season's last minus 1, and early reads outside
    the as-of reads, before anything is read.
    """
    tuning = cfg["attack_tune"]
    season, ids = tuning["season"], [s["id"] for s in pcfg["seasons"]]
    if season not in ids:
        raise ValueError(f"tuning season {season} must be in {ids}")
    if season in (ids[-1], pcfg["current_season"]):
        raise ValueError(f"tuning season {season} is the newest or the current season: never "
                         f"tune on the holdout")
    first, last = tuning["as_of_gameweeks"]
    n_gw = int(pcfg["seasons"][ids.index(season)]["gameweeks"])
    if not 1 <= first <= last <= n_gw - 1:
        raise ValueError(f"attack_tune.as_of_gameweeks must lie in 1..{n_gw - 1}, first <= "
                         f"last, got {[first, last]}")
    early_first, early_last = tuning["early_as_of_gameweeks"]
    if not first <= early_first <= early_last <= last:
        raise ValueError(f"attack_tune.early_as_of_gameweeks must lie in {[first, last]}, "
                         f"first <= last, got {[early_first, early_last]}")
    return (season, list(range(first, last + 1)), list(range(early_first, early_last + 1)),
            min(last + int(cfg["max_horizon"]), n_gw))


def _verdict(best: float, have: float) -> str:
    return "matches" if best == have else "DIFFERS"


def _log_report(errors: pd.DataFrame, left_out: int, season: str, as_of_gws: list[int],
                early: list[int], cfg: dict, seconds: float) -> None:
    """Log the discount curve at the configured k (all reads and the early ones), the k curve
    at the chosen discount, the joint minimum, and whether config/model.yaml holds them."""
    fmt = "{:.5f}".format
    k_have, d_have = float(cfg["attack"]["prior_minutes"]), float(
        cfg["attack"]["last_season_discount"])
    at_k = errors[errors.prior_minutes == k_have]
    d_curve = relative_curve(at_k, by="last_season_discount")
    d_early = relative_curve(at_k[at_k.as_of_gw.isin(early)], by="last_season_discount")
    log.info("Squared error of share x realised team on the pitch against own, next %d "
             "gameweeks, %s backtest reads as of GW%d-%d, by last_season_discount at "
             "prior_minutes %g; *_rel is each metric over its own best:\n%s",
             cfg["max_horizon"], season, as_of_gws[0], as_of_gws[-1], k_have,
             d_curve.to_string(index=False, float_format=fmt))
    log.info("As of GW%d-%d alone:\n%s", early[0], early[-1],
             d_early.to_string(index=False, float_format=fmt))
    d = d_curve.loc[d_curve.total_rel.idxmin()]
    d_e = d_early.loc[d_early.total_rel.idxmin()]
    log.info("Minimum: last_season_discount %g at prior_minutes %g (npxG %.5f, xA %.5f, sum "
             "%.5f); as of GW%d-%d alone: last_season_discount %g (sum %.5f); "
             "config/model.yaml has last_season_discount %g (%s)", d.last_season_discount,
             k_have, d.npxg_rel, d.xa_rel, d.total_rel, early[0], early[-1],
             d_e.last_season_discount, d_e.total_rel, d_have,
             _verdict(d.last_season_discount, d_have))
    k_curve = relative_curve(errors[errors.last_season_discount == d.last_season_discount])
    log.info("At last_season_discount %g, by prior_minutes:\n%s", d.last_season_discount,
             k_curve.to_string(index=False, float_format=fmt))
    k = k_curve.loc[k_curve.total_rel.idxmin()]
    log.info("Minimum: prior_minutes %g at last_season_discount %g (npxG %.5f, xA %.5f, sum "
             "%.5f) over %d player-windows; %d player-windows left out (not in their read's "
             "dim_player); config/model.yaml has prior_minutes %g (%s)", k.prior_minutes,
             d.last_season_discount, k.npxg_rel, k.xa_rel, k.total_rel, k.player_windows,
             left_out, k_have, _verdict(k.prior_minutes, k_have))
    joint = relative_curve(errors, by=["last_season_discount", "prior_minutes"])
    j = joint.loc[joint.total_rel.idxmin()]
    log.info("Joint minimum over the grid: last_season_discount %g, prior_minutes %g (sum "
             "%.5f)", j.last_season_discount, j.prior_minutes, j.total_rel)
    log.info("Runtime %.0f s", seconds)


def main() -> None:
    """Score the grids on the tuning season and log the report."""
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    started = time.perf_counter()
    cfg, pcfg = model_config(), pipeline_config()
    season, as_of_gws, early, last_gw = tuning_plan(cfg, pcfg)
    discount_grid(cfg)  # refuse bad grids before anything is read
    k_have = float(cfg["attack"]["prior_minutes"])
    if k_have not in prior_grid(cfg):
        raise ValueError(f"attack.prior_minutes {k_have:g} is not in "
                         f"attack_tune.prior_minutes_grid: the discount is tuned at it")
    errors, left_out = tune(season, as_of_gws, last_gw, cfg, pcfg["premier_league_tag"])
    _log_report(errors, left_out, season, as_of_gws, early, cfg, time.perf_counter() - started)


if __name__ == "__main__":
    main()
