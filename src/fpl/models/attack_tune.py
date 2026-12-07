"""Tune the attack shares' prior strength: `python -m fpl.models.attack_tune`.

Reproduces the rule written above `attack.prior_minutes` in config/model.yaml, on the tuning
season only (`attack_tune.season`, 2025/26; never the newest or the current season, the
holdout). Every backtest read as of g in `attack_tune.as_of_gameweeks` gives each `dim_player`
player his shrunk npxG and xA shares (`player_match_history` and `shrunk_shares`, the core of
`shares_from_tables`) at each k of `attack_tune.prior_minutes_grid`. His prediction for the
next `max_horizon` gameweeks (g+1 .. g+max_horizon, capped at the season's last) is
share x his realised team npxG (xA) on the pitch in them; the target is his realised own npxG
(xA). Realised values come from one read as of the last gameweek any window reaches. A player
who plays in a window but is not in read g's `dim_player` has no share and is left out (his
player-windows are counted in the log). Per k, the sum of squared errors over every player and
read, for npxG and xA separately; each is divided by its own minimum over the grid and the two
are added. The k with the lowest sum is the rule's choice. It logs the curve and writes
nothing; copy the chosen value into config/model.yaml by hand.
"""

from __future__ import annotations

import logging
import time

import pandas as pd

from fpl.features import load_as_of
from fpl.models.attack import AttackSettings, player_match_history, shrunk_shares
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


def relative_curve(errors: pd.DataFrame) -> pd.DataFrame:
    """Per k, the summed squared errors, each relative to its own minimum, and their sum.

    `errors` holds `prior_minutes`, `npxg_sse`, `xa_sse`, `player_windows` per read and k.
    Raises `ValueError` if a metric's minimum is 0 (relative error undefined).
    """
    curve = errors.groupby("prior_minutes")[["player_windows", "npxg_sse", "xa_sse"]].sum()
    for m in ("npxg", "xa"):
        best = curve[f"{m}_sse"].min()
        if best <= 0:
            raise ValueError(f"the {m} squared error is 0 at its best k: relative error undefined")
        curve[f"{m}_rel"] = curve[f"{m}_sse"] / best
    curve["total_rel"] = curve.npxg_rel + curve.xa_rel
    return curve.reset_index()


def read_errors(tables: dict[str, pd.DataFrame], as_of_gw: int, totals: pd.DataFrame,
                grid: list[float], settings: AttackSettings, prem_tag: str) -> pd.DataFrame:
    """One read's squared errors at each k of `grid`, against its window's `totals`."""
    history = player_match_history(tables, as_of_gw, prem_tag, settings.penalty_xg)
    rows = []
    for k in grid:
        npxg, xa, n = squared_errors(shrunk_shares(history, tables["dim_player"], k), totals)
        rows.append({"as_of_gw": as_of_gw, "prior_minutes": k, "player_windows": n,
                     "npxg_sse": npxg, "xa_sse": xa, "window_players": len(totals)})
    return pd.DataFrame(rows)


def tune(season: str, as_of_gws: list[int], last_gw: int, cfg: dict,
         prem_tag: str) -> tuple[pd.DataFrame, int]:
    """The curve over `as_of_gws`, and the player-windows left out (no share in their read).

    Realised values come from the backtest read as of `last_gw`, the last gameweek any
    window reaches.
    """
    settings, grid, horizon = AttackSettings.from_config(cfg), prior_grid(cfg), cfg["max_horizon"]
    final = load_as_of(season, last_gw, "backtest")
    realised = player_match_history(final, last_gw, prem_tag, settings.penalty_xg)
    match_gw = final["fact_fixture"].set_index("match_id").gw
    parts = []
    for g in as_of_gws:
        totals = window_totals(realised, match_gw, g + 1, min(g + horizon, last_gw))
        parts.append(read_errors(load_as_of(season, g, "backtest"), g, totals, grid, settings,
                                 prem_tag))
    errors = pd.concat(parts, ignore_index=True)
    first_k = errors[errors.prior_minutes == grid[0]]
    left_out = int((first_k.window_players - first_k.player_windows).sum())
    return relative_curve(errors), left_out


def tuning_plan(cfg: dict, pcfg: dict) -> tuple[str, list[int], int]:
    """The tuning season, its as-of reads and the last gameweek the windows reach.

    Refuses a season not in config/pipeline.yaml and the newest or the current season (the
    holdout), and as-of gameweeks outside 1 .. the season's last minus 1, before anything is
    read.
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
    return season, list(range(first, last + 1)), min(last + int(cfg["max_horizon"]), n_gw)


def _log_report(curve: pd.DataFrame, left_out: int, season: str, as_of_gws: list[int],
                cfg: dict, seconds: float) -> None:
    """Log the curve, its minimum, and whether config/model.yaml holds it."""
    log.info("Squared error of share x realised team on the pitch against own, next %d "
             "gameweeks, %s backtest reads as of GW%d-%d; *_rel is each metric over its own "
             "best:\n%s", cfg["max_horizon"], season, as_of_gws[0], as_of_gws[-1],
             curve.to_string(index=False, float_format="{:.5f}".format))
    best = curve.loc[curve.total_rel.idxmin()]
    have = float(cfg["attack"]["prior_minutes"])
    log.info("Minimum: prior_minutes %g (npxG %.5f, xA %.5f, sum %.5f) over %d player-windows; "
             "%d player-windows left out (not in their read's dim_player); config/model.yaml "
             "has prior_minutes %g (%s)", best.prior_minutes, best.npxg_rel, best.xa_rel,
             best.total_rel, best.player_windows, left_out, have,
             "matches" if best.prior_minutes == have else "DIFFERS")
    log.info("Runtime %.0f s", seconds)


def main() -> None:
    """Score the grid on the tuning season and log the report."""
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    started = time.perf_counter()
    cfg, pcfg = model_config(), pipeline_config()
    season, as_of_gws, last_gw = tuning_plan(cfg, pcfg)
    prior_grid(cfg)  # refuse a bad grid before anything is read
    curve, left_out = tune(season, as_of_gws, last_gw, cfg, pcfg["premier_league_tag"])
    _log_report(curve, left_out, season, as_of_gws, cfg, time.perf_counter() - started)


if __name__ == "__main__":
    main()
