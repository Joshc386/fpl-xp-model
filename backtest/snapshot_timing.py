"""Read timing (brief section 7, "Known limitation (snapshot timing)").

A backtest read at as-of g-1 predicts gameweek g, and its `dim_player` (club, position,
status, chance of playing, price, ownership, `ep_next`) must be what a live run would have
seen before the GW g deadline. Since phase 2 task 3 the loader takes it from the pre-deadline
view; this audit checks that independently of the view's builder. For each target gameweek
it takes the last commit on the checkout's first-parent line before the deadline that changed
the season's master `playerstats.csv`, `players.csv` or `teams.csv`, and compares the read
with those files as they stood at that commit:

* `playerstats.csv`, each player's newest row (highest `gw`): `ep_next`, `now_cost`, `status`,
  `chance_of_playing_next_round`, `selected_by_percent`;
* `players.csv`: `team_code` (as `teams.csv`'s `id` at the same commit, the read's `team_id`)
  and `position` (Goalkeeper, Defender, Midfielder, Forward as GKP, DEF, MID, FWD).

* **late:** no version before the deadline, or more than `late_share` of the players in both
  differ in any compared field;
* **not upstream:** players in the read that the version lacks (counted, not compared).

Values are compared as the loader reads them: prices in £m (a version written in tenths is
converted), a blank chance of playing as 100. The deadline is the earlier of the derived one
(first Premier League kickoff minus the offset) and FPL's `deadline_time` in the checkout's
`gameweek_summaries.csv`, the rule the view uses (docs/data_contract.md, "Point-in-time
loader"). This audit reads git and the checkout outside the loader; it is a check, never a
predictor input, and no predictor may import it.
"""

from __future__ import annotations

import io
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path

import numpy as np
import pandas as pd

# The read's dim_player column for each compared upstream field.
READ_COLUMNS = {"ep_next": "ep_next", "now_cost": "price_tenths", "status": "status",
                "chance_of_playing_next_round": "chance_next",
                "selected_by_percent": "selected_pct", "team_code": "team_id",
                "position": "position"}
# The fields read from players.csv (the rest are playerstats.csv's).
PLAYER_FIELDS = ("team_code", "position")
POSITIONS = {"Goalkeeper": "GKP", "Defender": "DEF", "Midfielder": "MID", "Forward": "FWD"}
FILES = ("playerstats.csv", "players.csv", "teams.csv")


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=True)
    return res.stdout.decode("utf-8")


def deadlines(fx: pd.DataFrame, prem: str, offset_minutes: int,
              fpl: pd.Series | None = None) -> pd.Series:
    """Each gameweek's deadline: its first Premier League kickoff minus the offset (as the
    loader derives it, data contract "Point-in-time loader"), or FPL's (`fpl`, by gameweek)
    where that is earlier."""
    league = fx[fx.tournament == prem]
    first = pd.to_datetime(league.kickoff_utc, utc=True).groupby(league.gw).min()
    derived = first - pd.Timedelta(minutes=offset_minutes)
    if fpl is None:
        return derived
    return pd.concat([derived, fpl], axis=1).min(axis=1)


def fpl_deadlines(repo: Path, data_dir: str, season: str) -> pd.Series:
    """FPL's `deadline_time` by gameweek, from the checkout's own
    `{data_dir}/{season}/gameweek_summaries.csv`."""
    df = pd.read_csv(repo / data_dir / season / "gameweek_summaries.csv",
                     usecols=["id", "deadline_time"])
    return pd.Series(pd.to_datetime(df.deadline_time, utc=True).to_numpy(),
                     index=df.id.astype("int64"))


def _versions(repo: Path, rels: Sequence[str]) -> list[tuple[str, pd.Timestamp]]:
    """(commit, commit time) of every commit changing any of `rels` on HEAD's first-parent
    line, newest first in history order (two commits can share a second, so times don't
    order them)."""
    lines = _git(repo, "log", "--first-parent", "--format=%H %cI", "--", *rels).splitlines()
    return [(h, pd.Timestamp(t).tz_convert("UTC")) for h, t in (ln.split() for ln in lines)]


def _normalise(field: str, values: pd.Series) -> np.ndarray:
    """An upstream column (text) as the loader reads it: a price in £m (a value written in
    tenths is converted), a blank chance of playing as 100."""
    if field == "status":
        return values.to_numpy(dtype=str)
    if field == "position":
        return values.map(POSITIONS).fillna(values).to_numpy(dtype=str)
    v = pd.to_numeric(values.replace("", None), errors="coerce").to_numpy(dtype="float64")
    if field == "now_cost":
        return np.round(np.where(v > 30, v / 10, v), 1)
    if field == "chance_of_playing_next_round":
        return np.where(np.isnan(v), 100.0, v)
    return v


def _show(repo: Path, commit: str, rel: str) -> pd.DataFrame:
    return pd.read_csv(io.StringIO(_git(repo, "show", f"{commit}:{rel}")), dtype=str,
                       keep_default_na=False)


def _upstream(repo: Path, commit: str, folder: str, fields: Sequence[str]) -> pd.DataFrame:
    """The version's fields by player id: playerstats.csv's from each player's newest row,
    players.csv's with `team_code` as teams.csv's `id`."""
    df = _show(repo, commit, f"{folder}/playerstats.csv")
    df = df.assign(_gw=pd.to_numeric(df.gw)).sort_values("_gw", kind="stable")
    df = df.drop_duplicates("id", keep="last")
    out = pd.DataFrame(index=pd.Index(pd.to_numeric(df.id).astype("int64"), name="id"))
    for f in fields:
        if f not in PLAYER_FIELDS:
            out[f] = _normalise(f, df[f].reset_index(drop=True))
    wanted = [f for f in fields if f in PLAYER_FIELDS]
    if wanted:
        pl = _show(repo, commit, f"{folder}/players.csv")
        pl.index = pd.Index(pd.to_numeric(pl.player_id).astype("int64"), name="id")
        teams = _show(repo, commit, f"{folder}/teams.csv").set_index("code").id
        pl = pl.assign(team_code=pd.to_numeric(pl.team_code.map(teams), errors="coerce"),
                       position=_normalise("position", pl.position))
        out = out.join(pl[wanted], how="outer")
    return out


def _from_read(read: pd.DataFrame, fields: Sequence[str]) -> pd.DataFrame:
    """The read's fields by player id, on the upstream scale."""
    out = pd.DataFrame(index=pd.Index(read.player_id.astype("int64"), name="id"))
    for f in fields:
        col = read[READ_COLUMNS[f]]
        if f == "now_cost":
            out[f] = (col.astype("float64") / 10).round(1).to_numpy()
        elif f == "chance_of_playing_next_round":
            out[f] = col.astype("Float64").fillna(100.0).astype("float64").to_numpy()
        elif f in ("status", "position"):
            out[f] = col.astype(str).to_numpy()
        else:
            out[f] = col.astype("float64").to_numpy()
    return out


def _differs(a: pd.Series, b: pd.Series) -> pd.Series:
    if not (pd.api.types.is_numeric_dtype(a) and pd.api.types.is_numeric_dtype(b)):
        return a.astype(str) != b.astype(str)
    both_nan = a.isna() & b.isna()
    return ~(np.isclose(a, b, rtol=0, atol=1e-9) | both_nan)


def read_timing(repo: Path, data_dir: str, season: str, deadline: pd.Series,
                reads: Mapping[int, pd.DataFrame], fields: Sequence[str],
                late_share: float) -> pd.DataFrame:
    """One row per target gameweek g in `reads` (g -> the as-of g-1 read's `dim_player`): the
    deadline, the upstream version compared (`version`, `commit`), `players` and
    `not_upstream` counts, the share of players whose each field differs (`changed_{field}`),
    `late` and a `note`. `repo` is the upstream checkout."""
    folder = f"{data_dir}/{season}"
    versions = _versions(repo, [f"{folder}/{f}" for f in FILES])
    rows = []
    for g, read in sorted(reads.items()):
        now = _from_read(read, fields)
        row = {"target": g, "deadline": deadline.get(g), "version": None, "commit": "",
               "players": len(now), "not_upstream": 0, "note": ""}
        pre = next((v for v in versions if v[1] < deadline[g]), None) \
            if g in deadline.index else None
        if pre is None:
            rows.append(row | {"late": True, "note": "no version before the deadline"})
            continue
        before = _upstream(repo, pre[0], folder, fields)
        ids = now.index.intersection(before.index)
        share = {f: float(_differs(now.loc[ids, f], before.loc[ids, f]).mean()) if len(ids)
                 else 0.0 for f in fields}
        rows.append(row | {"version": pre[1], "commit": pre[0][:7],
                           "not_upstream": int(len(now) - len(ids)),
                           **{f"changed_{f}": v for f, v in share.items()},
                           "late": max(share.values()) > late_share})
    return pd.DataFrame(rows)
