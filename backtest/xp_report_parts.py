"""Sections of the xP backtest report that describe the method and the leakage evidence."""

from __future__ import annotations

import pandas as pd

from backtest.elo_data import Skip
from backtest.md import fmt, table

DEFINITIONS = """\
How each predictor is built for target gameweek g, from the as-of g-1 read only (the GW g-1
snapshot and earlier, `load_as_of(season, g-1, "backtest")`, whose `dim_player` is the
pre-deadline view for g: upstream's master player files at its last commit before the g
deadline):

- **ep_next:** `dim_player.ep_next` at as-of g-1, FPL's own figure as published before the g
  deadline (it already covers a blank or a double). A null counts as 0.
- **last-5 average:** the player's FPL points per club fixture over his last 5 gameweeks up to
  g-1 in which his club (that gameweek's `fact_player_gw.team_id`) had a Premier League
  fixture, played or not. A blank gameweek is skipped; a double counts as one of the 5, with
  both fixtures in the denominator. Times his club's fixtures in g, so 0 in a blank and doubled
  in a double. 0 with no such gameweek.
- **season PPG:** players.csv `ppg` at as-of g-1 (season points over appearances, FPL's
  definition), times his club's fixtures in g.
- **model:** the configured `xp_backtest.model` callable at as-of g-1, its `xp_total` summed
  over the player's rows for g; no row means 0 only if his club has no fixture in g.

**Evaluation set** (brief section 7, as written): players with FPL minutes > 0 in g, or who
started one of their club's previous 3 finished Premier League matches before g (club: the
pre-deadline view's; starts: `fact_player_gw` rows at that club; a double gameweek cut by the
window is resolved from match minutes, and what stays unresolved counts as started and is
counted). It uses no model's output, so every predictor is scored on identical rows. Members
missing from the read's players (the pre-deadline view), and members with no `fact_player_gw`
row for g, can't be scored by anyone and are counted. GW1 can't be predicted: there is no
snapshot before it.
"""

CHECKLIST = [
    ("Features for gameweek g use nothing timestamped after the g deadline", "perturbation"),
    ("Rolling windows exclude the target gameweek", "perturbation"),
    ("Team ratings are refitted per target gameweek, not fitted once on the full season",
     "refit"),
    ("Price, status and ownership come from the pre-deadline view for g, never from today's "
     "master files or a snapshot rewritten after the g deadline", "static"),
    ("Shrinkage priors are computed from training data only", "perturbation"),
]

EVIDENCE = {
    "perturbation": "every row dated after the as-of snapshot is corrupted in every file the "
                    "loader reads (GW g's folder included) and every honest output must stay "
                    "the same; the planted leak must be caught (perturbation table below)",
    "refit": "consecutive as-of reads of the model must not give identical forecasts for the "
             "gameweeks they share (the Elo goals refit is checked in the Elo component check)",
    "static": "the harness reads these only through `xp_inputs.pre_deadline_view`, the "
              "backtest read's `dim_player`, which the loader takes from the pre-deadline view "
              "(refusing a missing or stale one); the read-timing audit below checks every "
              "scored read's fields against upstream's git history; model sources must name no "
              "reader that bypasses `load_as_of` (static reads below); the scratch copy has no "
              "master files, so a master read fails the clean run",
}


def counts_table(counts: pd.DataFrame) -> str:
    """Evaluation-set counts summed over the target gameweeks."""
    cols = ["in_set", "scored", "not_in_snapshot", "no_actual_row", "ambiguous", "ep_next_null"]
    totals = counts[cols].sum()
    return table(["Evaluation set", *cols], [["all target gameweeks", *totals.tolist()]])


def checklist(met: dict[str, bool], has_model: bool, late: list[str]) -> str:
    """The section 7 checklist with its evidence. `late` names the target gameweeks whose
    read held player fields that differ from upstream's last version before the deadline (the
    read-timing audit)."""
    rows = []
    for item, key in CHECKLIST:
        ok = met[key] and (met["planted_leak_caught"] and met["copy_reached"]
                           if key == "perturbation" else True)
        if item.startswith("Price, status"):
            ok = ok and met["pre_deadline_view"]
        note = EVIDENCE[key]
        if key == "refit" and not has_model:
            note = "no model under test; " + note
        if item.startswith("Price, status") and late:
            note += (f". Except: {len(late)} late reads ({', '.join(late)}) hold player fields "
                     "that differ from upstream's last version before the deadline, which "
                     "fails `pre_deadline_view` (read timing, below)")
        rows.append([item, ok, note])
    return table(["Checklist item", "Result", "Evidence"], rows)


def perturbation_table(cases: list[dict]) -> str:
    rows = []
    for c in cases:
        cells = sum(c["corrupted_cells"].values())
        for name, v in c["functions"].items():
            ctl = c["control"].get(name, {})
            skip, ctl_skip = v.get("skipped"), ctl.get("skipped")
            rows.append([c["season"], c["as_of"], cells, name, v["rows"],
                         "skipped" if skip else fmt(v["changed"]),
                         "skipped" if ctl_skip else fmt(ctl.get("changed")),
                         "skipped" if ctl_skip else ctl.get("by") or "-",
                         f"skipped by design: {skip}" if skip else v["error"] or "",
                         ctl.get("error") or ""])
    return table(["Season", "As-of", "Cells corrupted", "Function", "Rows", "Changed",
                  "Control changed", "Control changed by", "Error", "Control error"], rows)


def control_summary(cases: list[dict]) -> str:
    """How the controls changed: by value, by error (failing only on the corrupted copy), or
    not at all (the function never read the copy)."""
    ran = [v for c in cases for v in c["control"].values() if not v.get("skipped")]
    by = [v.get("by") for v in ran]
    skipped = sum(bool(v.get("skipped")) for c in cases for v in c["control"].values())
    return (f"Controls: {by.count('value')} changed by value, {by.count('error')} by error "
            f"(the loader rejected the corrupted copy), {by.count(None)} not at all; "
            f"{skipped} skipped by design.")


def corrupted_files(cases: list[dict]) -> str:
    files = sorted({f for c in cases for f in c["corrupted_cells"]})
    rows = [[c["season"], c["as_of"], *[c["corrupted_cells"].get(f, 0) for f in files]]
            for c in cases]
    return table(["Season", "As-of", *files], rows)


def timing_table(tm: pd.DataFrame) -> str:
    if tm.empty:
        return "Not run."
    fields = [c for c in tm.columns if c.startswith("changed_")]
    rows = [[r["season"], r["target"], str(r.get("deadline", "")), str(r.get("version", "")),
             r.get("commit", ""), r["players"], r["not_upstream"],
             *[fmt(r.get(f), 3) for f in fields], "late" if r["late"] else "on time",
             r["note"]] for _, r in tm.iterrows()]
    return table(["Season", "Target", "Deadline", "Upstream version", "Commit", "Players",
                  "Not upstream", *[f.removeprefix("changed_") for f in fields], "Timing",
                  "Note"], rows)


def timing_method(offset_minutes: int) -> str:
    """How the read-timing audit works, with the configured deadline offset."""
    return TIMING_METHOD.format(offset=offset_minutes)


TIMING_METHOD = """\
**Read timing method.** For each target gameweek g, the player fields the as-of g-1 read
returned (its `dim_player`, the pre-deadline view) are compared with upstream's master files
at the last commit on the checkout's first-parent line, committed before the GW g deadline,
that changed the season's `playerstats.csv`, `players.csv` or `teams.csv`, from the upstream
checkout's git history. The deadline is the earlier of the first Premier League kickoff
minus {offset} minutes and FPL's `deadline_time` in the checkout's `gameweek_summaries.csv`. This
re-derives what a live run would have read independently of the view's builder. Fields, as
the loader reads them: from `playerstats.csv` (each player's newest row) `ep_next`,
`now_cost` (against `price_tenths`, in £m), `status`, `chance_of_playing_next_round`
(against `chance_next`, a blank as 100) and `selected_by_percent` (against `selected_pct`);
from `players.csv` `team_code` (as `teams.csv`'s `id` at the same commit, against `team_id`)
and `position` (Goalkeeper, Defender, Midfielder, Forward as GKP, DEF, MID, FWD). A read is
**late** when more than `late_share` of players differ in any field, or no version predates
the deadline; any late read fails the `pre_deadline_view` criterion. "Not upstream" counts
read players the version lacks. This is an audit read from git, never a predictor input."""


def _spans(gws: list[int], prefix: str = "") -> str:
    """Gameweeks as runs: [1, 2, 5] -> "1-2, 5" (each with `prefix`)."""
    runs: list[list[int]] = []
    for g in sorted(set(gws)):
        if runs and g == runs[-1][-1] + 1:
            runs[-1].append(g)
        else:
            runs.append([g])
    return ", ".join(f"{prefix}{r[0]}" + (f"-{r[-1]}" if len(r) > 1 else "") for r in runs)


def skips_table(skips: list[Skip]) -> str:
    """The walk-forward's reads that raised by design (the run's `SkipLog.skips`): per
    function, season, exception and message, the target gameweeks (as-of + 1) left without its
    prediction, and what they are left out of. A baselines or model skip leaves the gameweek
    out for every predictor (`run_backtest.collect`); a component skip only its own
    diagnostics. "None." when nothing was skipped."""
    groups: dict[tuple[str, str, str, str], list[int]] = {}
    for x in skips:
        groups.setdefault((x.function, x.season, x.error, x.message), []).append(x.as_of)
    rows = [[fn, season, _spans([a + 1 for a in as_of], "GW"), _spans(as_of), error,
             message.replace("|", r"\|"),
             "every predictor" if fn in ("baselines", "model") else "its own diagnostics"]
            for (fn, season, error, message), as_of in sorted(groups.items())]
    if not rows:
        return "None."
    return table(["Function", "Season", "Target gameweeks", "As-of", "Exception", "Reason",
                  "Left out of"], rows)
