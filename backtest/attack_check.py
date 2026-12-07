"""Attack diagnostics (phase 2 task 7; plan point 1: reported, no pass mark):
`python -m backtest.attack_check`.

The attack hand-off (`xp_backtest.components.attack`, `(season, as_of_gw, mode)`) is called at
as-of g-1 for each target gameweek g of the development seasons, as the live pipeline calls it,
and its `xg` and `xa` rows for g are scored on the evaluation set (`xp_eval`) against goals
and FPL assists (`xp_components`, outcomes `goals` and `assists`). Never a holdout season.

Two simple baselines per outcome, from the same as-of g-1 read (`load_as_of`): the player's
season-to-date per-90 rate x the minutes component's `exp_minutes` / 90, so they differ from
the model only in the rate. Goals: xG per 90 and FPL goals per 90; assists: raw xA per 90 and
FPL assists per 90. A player with no minutes yet has rate 0.

Also, outcome-free, every player's rows summed per club-fixture against the club's player
goals and assists in the match, next to the team goals component's `lambda_for`.
"""

from __future__ import annotations

import argparse
import logging
import math
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd

from backtest.elo_check import load_settings
from backtest.elo_data import HarnessError, SkipLog
from backtest.md import table
from backtest.provenance import report_path, run_info
from backtest.run_backtest import _europe, _seasons
from backtest.xp_components import _goals_against, player_rows, resolve
from backtest.xp_eval import actuals, evaluation_rows
from backtest.xp_inputs import baselines, long_min_minutes, read
from backtest.xp_metrics import bin_table
from backtest.xp_settings import config_hashes, expected_skips
from fpl.ingest import ROOT, load_config

log = logging.getLogger(__name__)

KEYS = ["player_id", "match_id", "gw"]
FLOOR = 1e-4  # predictions below this count as FLOOR in the Poisson log-loss
# outcome -> (prediction column, edges, baselines: name -> (season-to-date sum, minutes))
SPEC = {"goals": ("xg", "xg_edges", {"xG per 90": ("m_xg", "m_minutes"),
                                     "goals per 90": ("g_fpl_goals", "g_minutes")}),
        "assists": ("xa", "xa_edges", {"xA per 90": ("m_xa", "m_minutes"),
                                       "FPL assists per 90": ("g_fpl_assists", "g_minutes")})}


def season_to_date(t: dict, season: str, prem: str) -> pd.DataFrame:
    """Per player, sums over the season's complete Premier League matches in the read
    (`m_`: match minutes, xG, xA) and its FPL gameweek rows (`g_`: FPL minutes, goals,
    assists)."""
    fx = t["fact_fixture"]
    done = fx.match_id[(fx.season == season) & (fx.tournament == prem) & fx.stats_complete]
    pm = t["fact_player_match"]
    a = pm[pm.match_id.isin(set(done))].groupby("player_id")[["minutes", "xg", "xa"]].sum()
    pg = t["fact_player_gw"]
    b = pg[pg.season == season].groupby("player_id")[["minutes", "fpl_goals",
                                                      "fpl_assists"]].sum()
    return a.add_prefix("m_").join(b.add_prefix("g_"), how="outer").fillna(0.0)


def pen_group(dim: pd.DataFrame) -> pd.Series:
    """Per player: "top listed" if he is his club's highest-listed penalty taker (FPL doesn't
    renumber `pen_order`, brief 6.3), "other listed", or "not listed"."""
    top = dim.pen_order.eq(dim.groupby("team_id").pen_order.transform("min"))
    grp = np.where(dim.pen_order.isna(), "not listed",
                   np.where(top.fillna(False), "top listed", "other listed"))
    return pd.Series(grp, index=dim.player_id.to_numpy(), name="pens")


def enrich(rows: pd.DataFrame, outcome: str, frame: pd.DataFrame, t: dict, mins: pd.DataFrame,
           std: pd.DataFrame) -> pd.DataFrame:
    """`player_rows` output with position, penalty group, `exp_minutes` and the baselines."""
    out = rows.merge(frame[["player_id", "position"]], on="player_id", how="left")
    out = out.assign(pens=out.player_id.map(pen_group(t["dim_player"])).fillna("not listed"))
    out = out.merge(mins[[*KEYS, "exp_minutes"]], on=KEYS, how="left")
    if out.exp_minutes.isna().any():
        raise HarnessError("an attack row has no minutes row (the hand-off says same keys)")
    s = std.reindex(out.player_id).fillna(0.0).reset_index(drop=True)
    for name, (num, den) in SPEC[outcome][2].items():
        per_minute = np.where(s[den] > 0, s[num] / s[den].where(s[den] > 0, 1.0), 0.0)
        out[name] = per_minute * out.exp_minutes.to_numpy()  # = per-90 rate x minutes / 90
    return out


def scores(p: pd.Series, y: pd.Series) -> dict:
    """Totals, MAE, RMSE, Brier of P(1+) = 1 - e^-p against y >= 1 (Poisson), and the mean
    Poisson log-loss with p floored at FLOOR (`zero_hits`: rows below it that returned)."""
    p, y = p.to_numpy(float), y.to_numpy(float)
    pf = np.maximum(p, FLOOR)
    ll = pf - y * np.log(pf) + np.array([math.lgamma(v + 1) for v in y])
    return {"n": len(p), "pred": p.sum(), "actual": y.sum(),
            "mae": np.abs(p - y).mean(), "rmse": np.sqrt(((p - y) ** 2).mean()),
            "brier": (((1 - np.exp(-p)) - (y >= 1)) ** 2).mean(), "logloss": ll.mean(),
            "zero_hits": int(((p < FLOOR) & (y > 0)).sum())}


def collect(s: dict, pcfg: dict) -> dict:
    """Walk forward over the development seasons; player rows per outcome and club-fixture
    totals."""
    held = {x for x, _, _ in _seasons(s)} & set(s["holdout_seasons"])
    if held:
        raise HarnessError(f"attack_check never reads a holdout season: {sorted(held)}")
    comps, mode, prem = s["components"], s["mode"], pcfg["premier_league_tag"]
    attack, minutes = resolve(comps["attack"]["callable"]), resolve(comps["minutes"]["callable"])
    team_goals = resolve(comps["team_goals"]["callable"])
    skips = SkipLog(expected_skips(s))
    rows = {"goals": [], "assists": []}
    clubs, skipped = [], []
    for season, lo, hi in _seasons(s):
        final = read(season, hi, mode)
        europe = _europe(final, s["diagnostics"]["europe_tournaments"])
        pm = final["fact_player_match"]
        complete = set(final["fact_fixture"].match_id[final["fact_fixture"].stats_complete])
        actual_club = (pm[pm.match_id.isin(complete)].groupby(["team_id", "match_id"])
                       [["goals", "assists"]].sum().reset_index())
        for g in range(lo, hi + 1):
            out = skips.call("attack", attack, season, g - 1, mode)
            tg = skips.call("team_goals", team_goals, season, g - 1, mode)
            if out is None or tg is None:
                skipped.append(g)
                continue
            frame = baselines(season, g - 1, mode, s=s, prem=prem)
            scored, _ = evaluation_rows(frame, actuals(final, g))
            t = read(season, g - 1, mode)
            mins = minutes(season, g - 1, mode)
            std = season_to_date(t, season, prem)
            for outcome, (col, _, _) in SPEC.items():
                r = player_rows(out, g, scored, final, col, outcome, europe, long_min_minutes())
                rows[outcome].append(enrich(r, outcome, frame, t, mins, std).assign(
                    season=season))
            per = out[out.gw == g].groupby(["team_id", "match_id"])[["xg", "xa"]].sum()
            c = (per.reset_index()
                 .merge(tg[tg.gw == g][["team_id", "match_id", "lambda_for", "lambda_pen"]],
                        on=["team_id", "match_id"], how="left")
                 .merge(actual_club, on=["team_id", "match_id"], how="inner")
                 .merge(_goals_against(final["fact_fixture"]), on=["team_id", "match_id"],
                        how="inner"))
            clubs.append(c.assign(season=season, gw=g))
    return {"rows": {k: pd.concat(v, ignore_index=True) for k, v in rows.items()},
            "clubs": pd.concat(clubs, ignore_index=True), "skipped": skipped,
            "skips": skips}


def _score_table(df: pd.DataFrame, by: str | None, col: str, names: list[str]) -> str:
    head = ["Group", "Predictor", "Rows", "Predicted", "Actual", "MAE", "RMSE",
            "Brier P(1+)", "Log-loss", "Zero-hits"]
    out = []
    groups = [("all", df)] if by is None else list(df.groupby(by, sort=True))
    for g, part in groups:
        for name in ["pred", *names]:
            sc = scores(part[name], part.outcome)
            label = f"model `{col}`" if name == "pred" else name
            out.append([g, label, sc["n"], sc["pred"], sc["actual"], sc["mae"], sc["rmse"],
                        sc["brier"], sc["logloss"], sc["zero_hits"]])
    return table(head, out, nd=4)


def _bins(df: pd.DataFrame, edges: list[float]) -> str:
    b = bin_table(df.pred, df.outcome, edges)
    return table(["Bin", "Count", "Mean predicted", "Mean actual", "Actual - predicted"],
                 b.values.tolist(), nd=4)


def render(res: dict, s: dict, info: dict) -> str:
    """The report's tables (flags are added by hand underneath)."""
    d = s["diagnostics"]
    parts = [f"# Attack diagnostics, {info['date']}", "",
             "Phase 2 task 7: the attack component's `xg` and `xa` on the development window "
             "(2025/26), as-of g-1 -> gameweek g. No pass mark.", "", "## Code under test", "",
             table(["Item", "Value"], [[k, v] for k, v in info.items()]), "",
             "## Setup", "",
             f"- Target gameweeks without attack rows (attack or team goals raise by design at "
             f"as-of g-1): {res['skipped']}.",
             "- Rows: the evaluation set's players (played in g, or started one of the club's "
             "previous 3 matches), one row per fixture. *Outcome-free* rows are those that "
             "entered by a recent start; the rest are selected on having played in g.",
             "- Goals: the player's goals in the match, complete matches only. FPL assists: "
             "FPL's count for a club's only fixture; in a double, the match's assists "
             "(complete matches only).",
             "- Baselines: season-to-date per-90 rate x the minutes component's `exp_minutes` "
             "/ 90 (rate 0 with no minutes yet). Raw xA is not mapped to FPL assists.",
             f"- Brier: P(1+) = 1 - e^-pred (Poisson) against outcome >= 1. Log-loss: mean "
             f"Poisson negative log-likelihood, predictions floored at {FLOOR}; *Zero-hits* "
             "counts rows predicted below the floor that returned. MAE on counts this rare is "
             "lowest for a prediction of 0, so it rewards under-prediction: read Brier and "
             "log-loss first.", ""]
    for outcome, (col, edges, base) in SPEC.items():
        df = res["rows"][outcome]
        free = df[df.started]
        names = list(base)
        df = df.assign(window=np.where(df.gw <= s["early_season_gws"][1], "GW<=5", "GW6+"))
        parts += [f"## `{col}` against {outcome}", "",
                  "### Scores, all rows and outcome-free rows", "",
                  _score_table(df, None, col, names), "",
                  _score_table(free, None, col, names), "",
                  "### Calibration by bin of the prediction, all rows", "",
                  _bins(df, d[edges]), "", "Outcome-free rows:", "", _bins(free, d[edges]), "",
                  "### By position", "", _score_table(df, "position", col, names), "",
                  "### By penalty duty (club's highest-listed `pen_order` at as-of g-1)", "",
                  _score_table(df, "pens", col, names), "",
                  "### By window", "", _score_table(df, "window", col, names), ""]
    c = res["clubs"]
    tot = [["all club-fixtures", len(c), c.lambda_for.sum(), c.lambda_pen.sum(), c.xg.sum(),
            c.goals.sum(), c.gf.sum(), c.xa.sum(), c.assists.sum()]]
    by = c.groupby("team_id")[["lambda_for", "lambda_pen", "xg", "goals", "gf", "xa",
                               "assists"]].sum()
    tot += [[f"team {k}", int((c.team_id == k).sum()), *v] for k, v in
            zip(by.index, by.values.tolist(), strict=True)]
    parts += ["## Club-fixture totals, every player (outcome-free)", "",
              "Σ over all the club's attack rows per complete fixture, against the club's "
              "player goals and match assists (`fact_player_match`) and its goals (incl. own "
              "goals for it).", "",
              table(["Club", "Fixtures", "Σ lambda_for", "Σ lambda_pen", "Σ xg",
                     "Player goals", "Club goals", "Σ xa", "Match assists"], tot, nd=1), ""]
    return "\n".join(parts)


def main(argv: list[str] | None = None) -> int:
    """Run on the configured upstream data and write `backtest/reports/{date}-attack.md`;
    `--rows DIR` also saves the scored rows there (parquet), for follow-up checks."""
    ap = argparse.ArgumentParser(prog="python -m backtest.attack_check", description=__doc__)
    ap.add_argument("--rows", help="folder for the scored rows (outside the repo)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    start = time.monotonic()
    s = load_settings()["xp_backtest"]
    pcfg = load_config(ROOT / "config" / "pipeline.yaml")
    info = run_info(pcfg) | config_hashes() | {"date": f"{datetime.now(UTC):%Y-%m-%d}"}
    res = collect(s, pcfg)
    out = report_path(ROOT / "backtest" / "reports", f"{info['date']}-attack")
    if args.rows:
        for name, df in [*res["rows"].items(), ("clubs", res["clubs"])]:
            df.to_parquet(Path(args.rows) / f"attack_{name}.parquet")
    out.write_text(render(res, s, info), encoding="utf-8")
    log.info("report %s; %.0f s", out, time.monotonic() - start)
    return 0


if __name__ == "__main__":
    sys.exit(main())
