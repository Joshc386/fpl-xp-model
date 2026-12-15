"""Tune the minutes early-season blend: `python -m fpl.models.minutes_tune`.

Reproduces the rule written above `minutes.blend_matches` in config/model.yaml
(docs/plans/early-season-blend.md, point 6), on the tuning season only (`minutes_tune.season`,
2025/26; never the newest or the current season, the holdout). Every backtest read as of g in
`minutes_tune.as_of_gameweeks` runs the minutes core (`minutes_from_tables`) with last season
(`load_last_season`) at each k of `minutes_tune.blend_matches_grid`. Its rows for the players
with a last season, every fixture of their club in the next `max_horizon` gameweeks, are scored
against what happened in that match, from one read as of the last gameweek any window reaches:
60+ match minutes (`fact_player_match`; a player with no row played 0), a start (a spell from
kickoff, as `last_season` reads 2025/26) and the minutes played. Only Premier League matches
complete in that read are scored. Per k: the Brier score of `p_60` (the rule's measure), the
Brier score of `p_start` and the root-mean-square error of `exp_minutes`, over every read and
over `minutes_tune.early_as_of_gameweeks` alone. The k with the lowest `p_60` Brier over every
read is the rule's choice. It logs the curves and writes nothing; copy the chosen value into
config/model.yaml by hand.
"""

from __future__ import annotations

import dataclasses
import logging
import time

import numpy as np
import pandas as pd

from fpl.features import load_as_of
from fpl.ingest import load_config
from fpl.models.elo import model_config, pipeline_config
from fpl.models.last_season import load_last_season
from fpl.models.minutes import SCORING_CONFIG, MinutesSettings, minutes_from_tables

log = logging.getLogger(__name__)

SSE = ["rows", "p60_sse", "start_sse", "minutes_sse"]


def blend_grid(cfg: dict) -> list[float]:
    """`minutes_tune.blend_matches_grid` as floats. Raises `ValueError` on a negative or a
    duplicate value (a duplicate would otherwise become one row of the curve)."""
    grid = [float(k) for k in cfg["minutes_tune"]["blend_matches_grid"]]
    if dupes := sorted({k for k in grid if grid.count(k) > 1}):
        raise ValueError(f"minutes_tune.blend_matches_grid has duplicate values {dupes}: each "
                         f"k is one row of the curve")
    if any(k < 0 for k in grid):
        raise ValueError(f"minutes_tune.blend_matches_grid must be >= 0, got {grid}")
    return grid


def realised(rows: pd.DataFrame, final: dict[str, pd.DataFrame], prem_tag: str) -> pd.DataFrame:
    """`rows` (`minutes_from_tables` rows) in Premier League matches complete in `final`, with
    what happened: `minutes` (0 with no `fact_player_match` row) and `started`."""
    fx = final["fact_fixture"]
    done = fx.loc[(fx.tournament == prem_tag) & fx.stats_complete, "match_id"]
    played = final["fact_player_match"][["player_id", "match_id", "minutes"]]
    sp = final["fact_player_spell"]
    starts = (sp.loc[sp.spell_start == 0, ["player_id", "match_id"]].drop_duplicates()
              .assign(started=True))
    out = (rows[rows.match_id.isin(done)]
           .merge(played, on=["player_id", "match_id"], how="left", validate="one_to_one")
           .merge(starts, on=["player_id", "match_id"], how="left", validate="one_to_one"))
    return out.assign(minutes=out.minutes.fillna(0),
                      started=out.started.astype("boolean").fillna(False).astype("bool"))


def read_errors(tables: dict[str, pd.DataFrame], as_of_gw: int, last: pd.DataFrame,
                final: dict[str, pd.DataFrame], grid: list[float], settings: MinutesSettings,
                prem_tag: str) -> pd.DataFrame:
    """One read's summed squared errors at each k of `grid`, over the rows of its players with
    a last season (`last`, per player_code)."""
    codes = tables["dim_player"].set_index("player_id").player_code
    with_last = codes.index[codes.isin(last.index)]
    out = []
    for k in grid:
        rows = minutes_from_tables(tables, as_of_gw, dataclasses.replace(settings, blend_matches=k),
                                   prem_tag, last)
        s = realised(rows[rows.player_id.isin(with_last)], final, prem_tag)
        long = (s.minutes >= settings.long_minutes).astype("float64")
        out.append({"as_of_gw": as_of_gw, "blend_matches": k, "rows": len(s),
                    "p60_sse": float(((s.p_60 - long) ** 2).sum()),
                    "start_sse": float(((s.p_start - s.started) ** 2).sum()),
                    "minutes_sse": float(((s.exp_minutes - s.minutes) ** 2).sum())})
    return pd.DataFrame(out)


def curve(errors: pd.DataFrame) -> pd.DataFrame:
    """Per k over the reads in `errors` (`read_errors` rows): `rows`, `p60_brier`,
    `start_brier` and `minutes_rmse`. Raises `ValueError` if nothing was scored."""
    c = errors.groupby("blend_matches")[SSE].sum()
    if (c.rows == 0).any():
        raise ValueError("no row scored: the curve is undefined")
    return pd.DataFrame({"rows": c.rows, "p60_brier": c.p60_sse / c.rows,
                         "start_brier": c.start_sse / c.rows,
                         "minutes_rmse": np.sqrt(c.minutes_sse / c.rows)}).reset_index()


def tune(season: str, as_of_gws: list[int], last_gw: int, cfg: dict, scoring: dict,
         prem_tag: str) -> pd.DataFrame:
    """`read_errors` for every read of `as_of_gws`, scored from the backtest read as of
    `last_gw`. Raises `ValueError` if `season` has no last season."""
    settings, grid = MinutesSettings.from_config(cfg, scoring), blend_grid(cfg)
    last = load_last_season(season, settings.long_minutes, settings.prior_strength,
                            float(cfg["attack"]["penalty_xg"]))
    if last is None:
        raise ValueError(f"{season} is the first configured season: no last season to blend")
    final = load_as_of(season, last_gw, "backtest")
    return pd.concat([read_errors(load_as_of(season, g, "backtest"), g, last.minutes, final,
                                  grid, settings, prem_tag) for g in as_of_gws],
                     ignore_index=True)


def tuning_plan(cfg: dict, pcfg: dict) -> tuple[str, list[int], list[int], int]:
    """The tuning season, its as-of reads, the early reads logged alone, and the last gameweek
    the windows reach.

    Refuses a season not in config/pipeline.yaml and the newest or the current season (the
    holdout), as-of gameweeks outside 1 .. the season's last minus 1, and early reads outside
    the as-of reads, before anything is read.
    """
    tuning = cfg["minutes_tune"]
    season, ids = tuning["season"], [s["id"] for s in pcfg["seasons"]]
    if season not in ids:
        raise ValueError(f"tuning season {season} must be in {ids}")
    if season in (ids[-1], pcfg["current_season"]):
        raise ValueError(f"tuning season {season} is the newest or the current season: never "
                         f"tune on the holdout")
    first, last = tuning["as_of_gameweeks"]
    n_gw = int(pcfg["seasons"][ids.index(season)]["gameweeks"])
    if not 1 <= first <= last <= n_gw - 1:
        raise ValueError(f"minutes_tune.as_of_gameweeks must lie in 1..{n_gw - 1}, first <= "
                         f"last, got {[first, last]}")
    early_first, early_last = tuning["early_as_of_gameweeks"]
    if not first <= early_first <= early_last <= last:
        raise ValueError(f"minutes_tune.early_as_of_gameweeks must lie in {[first, last]}, "
                         f"first <= last, got {[early_first, early_last]}")
    return (season, list(range(first, last + 1)), list(range(early_first, early_last + 1)),
            min(last + int(cfg["max_horizon"]), n_gw))


def _log_report(errors: pd.DataFrame, season: str, as_of_gws: list[int], early: list[int],
                cfg: dict, seconds: float) -> None:
    """Log both curves, their minima, and whether config/model.yaml holds the rule's choice."""
    fmt = "{:.5f}".format
    every, alone = curve(errors), curve(errors[errors.as_of_gw.isin(early)])
    log.info("Brier of p_60 and p_start, and RMSE of exp_minutes, over every fixture in the "
             "next %d gameweeks of the players with a last season, %s backtest reads as of "
             "GW%d-%d:\n%s", cfg["max_horizon"], season, as_of_gws[0], as_of_gws[-1],
             every.to_string(index=False, float_format=fmt))
    log.info("As of GW%d-%d alone:\n%s", early[0], early[-1],
             alone.to_string(index=False, float_format=fmt))
    best = every.loc[every.p60_brier.idxmin()]
    best_early = alone.loc[alone.p60_brier.idxmin()]
    have = float(cfg["minutes"]["blend_matches"])
    log.info("Minimum: blend_matches %g (p_60 Brier %.5f over %d rows); as of GW%d-%d alone: "
             "blend_matches %g (%.5f); config/model.yaml has blend_matches %g (%s)",
             best.blend_matches, best.p60_brier, best.rows, early[0], early[-1],
             best_early.blend_matches, best_early.p60_brier, have,
             "matches" if best.blend_matches == have else "DIFFERS")
    log.info("Runtime %.0f s", seconds)


def main() -> None:
    """Score the grid on the tuning season and log the report."""
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    started = time.perf_counter()
    cfg, pcfg = model_config(), pipeline_config()
    season, as_of_gws, early, last_gw = tuning_plan(cfg, pcfg)
    blend_grid(cfg)  # refuse a bad grid before anything is read
    errors = tune(season, as_of_gws, last_gw, cfg, load_config(SCORING_CONFIG),
                  pcfg["premier_league_tag"])
    _log_report(errors, season, as_of_gws, early, cfg, time.perf_counter() - started)


if __name__ == "__main__":
    main()
