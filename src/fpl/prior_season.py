"""The prior-season build (docs/data_contract.md, "Prior seasons"): 2024/25's match-level tables,
read only as 2025/26's last season, for player priors. Never Elo, team goals or the league
rates, and never through `load_as_of`.

`python -m fpl.prior_season` reads upstream's season folder, builds the four tables, runs the
three checks in `fpl.prior_checks` (pulling beyondELO's scores once; cached after that) and
writes `data/prior/{season}/` with `build.json`. Nothing is written when a check fails.

A row's club: upstream gives each player only his end-of-season club E. A mover has rows in
matches without E; his old club O is the one club common to them, and his rows up to and
including the last of them go to O, later ones to E. With two common clubs (one such match),
O is the club with 10 settled starters in his latest such match, which needs him to have
started it. Rows left without a club are dropped and counted.

A match with a score correction takes its team xG from its player rows, since upstream's
match row for it is not final.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from fpl.beyondelo import settings_from
from fpl.beyondelo_api import Client, pull
from fpl.beyondelo_build import add_team_ids, find_unmapped, matches_frame
from fpl.corrections import apply_score_corrections
from fpl.frames import CleanError, checked_merge, map_codes, normalise_kickoff, to_int
from fpl.ingest import ROOT, load_config, read_upstream_commit, upstream_data_dir
from fpl.prior_checks import run_checks
from fpl.schema import PRIOR_SCHEMA, check_schema, fill_sources

log = logging.getLogger(__name__)

PRIOR_TABLES = ("dim_team", "dim_player", "fact_fixture", "fact_player_match")
MANAGER = "Unknown"  # players.csv position of FPL's 2024/25 managers


class PriorSeasonError(RuntimeError):
    """A prior-season build is missing, stale, or failed its checks."""


@dataclass(frozen=True)
class PriorRaw:
    """Upstream's season files, with matches and playermatchstats over every GW folder."""

    matches: pd.DataFrame
    pms: pd.DataFrame
    players: pd.DataFrame
    teams: pd.DataFrame
    playerstats: pd.DataFrame


@dataclass(frozen=True)
class PriorBuild:
    """The four tables, the rows dropped by reason, each mover's clubs, and the matches whose
    team xG came from player rows."""

    tables: dict[str, pd.DataFrame]
    dropped: dict[str, int]
    movers: list[dict]
    xg_from_players: list[str]


def read_raw(season_dir: Path) -> PriorRaw:
    """Upstream's files for one prior season (layout in the contract's "Sources")."""

    def every_gw(name: str) -> pd.DataFrame:
        files = sorted(season_dir.glob(f"{name}/GW*/{name}.csv"))
        if not files:
            raise PriorSeasonError(f"no {name} files under {season_dir}")
        return pd.concat([pd.read_csv(f) for f in files], ignore_index=True)

    return PriorRaw(
        every_gw("matches"),
        every_gw("playermatchstats"),
        *(pd.read_csv(season_dir / n / f"{n}.csv") for n in ("players", "teams", "playerstats")),
    )


def input_hash(season_dir: Path) -> str:
    """SHA-256 over every file under `season_dir`: relative path and bytes, in path order."""
    h = hashlib.sha256()
    for f in sorted(p for p in season_dir.rglob("*") if p.is_file()):
        h.update(f.relative_to(season_dir).as_posix().encode() + b"\0")
        h.update(f.read_bytes() + b"\0")
    return h.hexdigest()


def build_dim_team(teams: pd.DataFrame) -> pd.DataFrame:
    """dim_team from teams.csv."""
    return pd.DataFrame(
        {
            "team_id": to_int(teams.id, "teams.id"),
            "team_code": to_int(teams.code, "teams.code"),
            "name": teams.name.astype("str"),
            "short_name": teams.short_name.astype("str"),
        }
    )


def build_dim_player(
    players: pd.DataFrame,
    playerstats: pd.DataFrame,
    teams: pd.DataFrame,
    position_map: dict[str, str],
) -> tuple[pd.DataFrame, int]:
    """dim_player from the end-of-season players.csv, and the number of managers dropped.

    `first_gw` is the player's first gameweek in playerstats.csv, when FPL first listed him
    (null with no row): the early-season blend's rate denominators start there.
    """
    managers = players.position == MANAGER
    df = players[~managers].reset_index(drop=True)
    position = df.position.map(position_map)
    if position.isna().any():
        raise CleanError(f"unknown position(s): {sorted(df.position[position.isna()].unique())}")
    team = map_codes(df.team_code, teams, "prior dim_player team")
    if team.isna().any():
        raise CleanError("prior dim_player: a player's team_code is not in teams")
    out = pd.DataFrame(
        {
            "player_id": to_int(df.player_id, "player_id"),
            "player_code": to_int(df.player_code, "player_code"),
            "web_name": df.web_name.astype("str"),
            "team_id": team.astype("int64"),
            "position": position.astype("str"),
        }
    )
    first_gw = playerstats.groupby(to_int(playerstats.id, "playerstats.id")).gw.min()
    out["first_gw"] = out.player_id.map(first_gw).astype("Int64")
    return out, int(managers.sum())


def player_rows(raw: PriorRaw) -> pd.DataFrame:
    """playermatchstats with each match's kickoff and club codes, the player's end-of-season
    club (`end_club`) and `started`. Raises on rows for an unknown match or player, or a
    manager."""
    m = raw.matches[["match_id", "home_team", "away_team"]].assign(
        kickoff_utc=normalise_kickoff(raw.matches.kickoff_time)
    )
    df = checked_merge(
        raw.pms,
        m,
        on="match_id",
        how="left",
        validate="many_to_one",
        name="playermatchstats -> matches",
    )
    if df.kickoff_utc.isna().any():
        raise CleanError(f"{int(df.kickoff_utc.isna().sum())} player rows for unknown matches")
    who = raw.players[["player_id", "team_code", "position"]].rename(
        columns={"team_code": "end_club"}
    )
    df = checked_merge(
        df,
        who,
        on="player_id",
        how="left",
        validate="many_to_one",
        name="playermatchstats -> players",
    )
    if df.end_club.isna().any():
        raise CleanError(
            f"{int(df.end_club.isna().sum())} player rows for players not in players.csv"
        )
    if (df.position == MANAGER).any():
        raise CleanError(
            f"a manager has match rows: {sorted(df.player_id[df.position == MANAGER].unique())}"
        )
    return df.assign(started=df.start_min == 0).reset_index(drop=True)


def _settle(rows: pd.DataFrame, club: pd.Series, pid: int, old: float | None, last: str) -> None:
    """Give `pid`'s rows up to `last` to `old` (none where `old` is missing or not in the match)."""
    mine = rows.index[(rows.player_id == pid) & (rows.kickoff_utc <= last)]
    in_match = (rows.home_team[mine] == old) | (rows.away_team[mine] == old)
    club[mine] = np.where(in_match, old, np.nan) if old is not None else np.nan


def _by_starters(
    rows: pd.DataFrame, club: pd.Series, off: pd.Series, common: set[float]
) -> float | None:
    """Of two candidate clubs, the one with 10 settled starters in `off`'s match besides him."""
    if not off.started:
        return None
    here = (rows.match_id == off.match_id) & rows.started & (rows.player_id != off.player_id)
    ten = [c for c in common if int((here & (club == c)).sum()) == 10]
    return ten[0] if len(ten) == 1 else None


def assign_clubs(rows: pd.DataFrame) -> tuple[pd.Series, list[dict]]:
    """Each row's club code (NaN where none is found) and each mover's codes (module docstring).

    Non-movers and movers with one common club are settled first, so the starters count for
    a two-club case counts only settled rows.
    """
    club = rows.end_club.astype("float64").copy()
    off = (rows.end_club != rows.home_team) & (rows.end_club != rows.away_team)
    plans = {}
    for pid, offs in rows[off].sort_values("kickoff_utc").groupby("player_id"):
        common = set.intersection(
            *({float(h), float(a)} for h, a in zip(offs.home_team, offs.away_team, strict=True))
        )
        plans[pid] = (common, offs.kickoff_utc.iloc[-1], offs.iloc[-1])
    olds = {pid: next(iter(c)) for pid, (c, _, _) in plans.items() if len(c) == 1}
    for pid, (_, last, _) in plans.items():
        _settle(rows, club, pid, olds.get(pid), last)
    for pid, (common, last, latest) in plans.items():
        if len(common) == 2:
            olds[pid] = _by_starters(rows, club, latest, common)
            _settle(rows, club, pid, olds[pid], last)
    movers = [
        {
            "player_id": int(pid),
            "old_club": olds.get(pid),
            "new_club": float(latest.end_club),
            "last_old_kickoff": last,
        }
        for pid, (_, last, latest) in plans.items()
    ]
    return club, movers


def complete_flags(matches: pd.DataFrame, rows: pd.DataFrame) -> pd.Series:
    """Finished, both team xG values, and player rows (with a club) for both clubs."""
    sides = set(zip(rows.match_id, rows.club, strict=True))
    both = pd.Series(
        [
            (m, float(h)) in sides and (m, float(a)) in sides
            for m, h, a in zip(matches.match_id, matches.home_team, matches.away_team, strict=True)
        ],
        index=matches.index,
    )
    xg = matches.home_expected_goals_xg.notna() & matches.away_expected_goals_xg.notna()
    return matches.finished.fillna(False).astype(bool) & xg & both


def build_fact_fixture(
    matches: pd.DataFrame, teams: pd.DataFrame, season: str, cfg: dict, complete: pd.Series
) -> pd.DataFrame:
    """fact_fixture: scores for finished matches, xG for complete ones, corrections applied."""
    home, away = (
        map_codes(matches[f"{s}_team"], teams, f"prior fact_fixture {s} team")
        for s in ("home", "away")
    )
    if home.isna().any() or away.isna().any():
        raise CleanError("prior fact_fixture: a match has a team not in teams")
    finished = matches.finished.fillna(False).astype(bool)
    out = pd.DataFrame(
        {
            "match_id": matches.match_id.astype("str"),
            "season": season,
            "gw": to_int(matches.gameweek, "gameweek"),
            "kickoff_utc": normalise_kickoff(matches.kickoff_time),
            "tournament": cfg["premier_league_tag"],
            "home_team_id": home.astype("Int64"),
            "away_team_id": away.astype("Int64"),
            "finished": finished,
            "stats_complete": complete.astype(bool),
            "home_xg": matches.home_expected_goals_xg.where(complete).astype("float64"),
            "away_xg": matches.away_expected_goals_xg.where(complete).astype("float64"),
            "home_npxg": matches.home_non_penalty_xg.where(complete).astype("float64"),
            "away_npxg": matches.away_non_penalty_xg.where(complete).astype("float64"),
            "home_goals": to_int(matches.home_score.where(finished), "home_score", nullable=True),
            "away_goals": to_int(matches.away_score.where(finished), "away_score", nullable=True),
        }
    ).reset_index(drop=True)
    return apply_score_corrections(out, cfg["score_corrections"], season)


def shape_player_match(
    rows: pd.DataFrame, teams: pd.DataFrame, tackles_column: str
) -> pd.DataFrame:
    """fact_player_match from rows with a `club` code; every listed column must be populated."""
    out = pd.DataFrame(
        {
            "player_id": to_int(rows.player_id, "player_id"),
            "team_id": map_codes(rows.club, teams, "prior fact_player_match team").astype("int64"),
            "match_id": rows.match_id.astype("str"),
            "minutes": to_int(rows.minutes_played, "minutes_played"),
            "started": rows.started.astype(bool),
        }
    )
    for col, src in fill_sources(tackles_column).items():
        out[col] = rows[src].astype("float64") if col in ("xg", "xa") else to_int(rows[src], src)
    return out.reset_index(drop=True)


def xg_from_players(
    fixture: pd.DataFrame, pm: pd.DataFrame, match_ids: list[str], penalty_xg: float
) -> tuple[pd.DataFrame, list[str]]:
    """`fixture` with the team xG of the complete matches in `match_ids` taken from `pm`
    (contract, "Team xG of a corrected match"), and the matches changed."""
    out = fixture.copy()
    side = pm.assign(pens=pm.pens_scored + pm.pens_missed).groupby(["match_id", "team_id"])
    sums = side[["xg", "pens"]].sum()
    done = []
    for i in out.index[out.match_id.isin(match_ids) & out.stats_complete]:
        for s in ("home", "away"):
            xg, pens = sums.loc[(out.at[i, "match_id"], out.at[i, f"{s}_team_id"])]
            out.at[i, f"{s}_xg"], out.at[i, f"{s}_npxg"] = xg, xg - pens * penalty_xg
        done.append(out.at[i, "match_id"])
    return out, done


def build(
    raw: PriorRaw, season: str, cfg: dict, tackles_column: str, penalty_xg: float
) -> PriorBuild:
    """The four tables of one prior season (contract, "Prior seasons"); raises `CleanError`."""
    prem = cfg["premier_league_tag"]
    other = ~raw.matches.match_id.str.contains(f"-{prem}-", regex=False)
    if other.any():
        raise CleanError(
            f"{int(other.sum())} matches are not {prem!r} matches: "
            f"{raw.matches.match_id[other].tolist()[:5]}"
        )
    dim_player, managers = build_dim_player(
        raw.players, raw.playerstats, raw.teams, cfg["position_map"]
    )
    rows = player_rows(raw)
    club, movers = assign_clubs(rows)
    rows = rows.assign(club=club)
    settled = rows.club.notna()
    complete = complete_flags(raw.matches, rows[settled])
    in_complete = rows.match_id.isin(raw.matches.match_id[complete])
    pm = shape_player_match(rows[settled & in_complete], raw.teams, tackles_column)
    corrected = [e["match_id"] for e in cfg["score_corrections"] if e["season"] == season]
    fixture, from_players = xg_from_players(
        build_fact_fixture(raw.matches, raw.teams, season, cfg, complete),
        pm,
        corrected,
        penalty_xg,
    )
    tables = {
        "dim_team": build_dim_team(raw.teams),
        "dim_player": dim_player,
        "fact_fixture": fixture,
        "fact_player_match": pm,
    }
    problems = [p for n, t in tables.items() for p in check_schema(t, n, PRIOR_SCHEMA[n])]
    if problems:
        raise CleanError("; ".join(problems))
    ids = dict(zip(raw.teams.code.astype("float64"), raw.teams.id.astype(int), strict=True))
    for m in movers:
        m["old_club"], m["new_club"] = ids.get(m["old_club"]), ids[m["new_club"]]
    dropped = {
        "managers": managers,
        "club_unresolved": int((~settled).sum()),
        "match_not_complete": int((settled & ~in_complete).sum()),
    }
    log.info(
        "%s prior season: %s rows, dropped %s, %d movers, team xG from player rows in %s",
        season,
        {n: len(t) for n, t in tables.items()},
        dropped,
        len(movers),
        from_players,
    )
    return PriorBuild(tables, dropped, movers, from_players)


def write_build(built: PriorBuild, folder: Path, record: dict) -> None:
    """Write the tables and `build.json` (record plus row counts, drops and movers). The old
    record goes first, so a crash leaves the build missing rather than mismatched."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "build.json").unlink(missing_ok=True)
    for name, table in built.tables.items():
        table.to_parquet(folder / f"{name}.parquet", index=False)
    full = record | {
        "rows": {n: len(t) for n, t in built.tables.items()},
        "dropped": built.dropped,
        "movers": built.movers,
        "xg_from_players": built.xg_from_players,
    }
    (folder / "build.json").write_text(json.dumps(full, indent=2), encoding="utf-8")


def beyondelo_scores(
    cfg: dict,
    root: Path,
    season: str,
    dim_team: pd.DataFrame,
    n_matches: int,
    client: Client | None,
) -> pd.DataFrame:
    """beyondELO's matches for `season` with our team ids, from the cache or one pull."""
    bcfg = cfg["beyondelo"]
    client = client or Client(settings_from(bcfg, root))
    records = pull(client, {season: n_matches})[season]
    log.info("beyondELO requests this run: %d", client.requests_made)
    frame = matches_frame(records, bcfg["max_wrong_direction_share"])
    aliases = bcfg.get("club_aliases") or {}
    unmapped = find_unmapped(frame, dim_team, aliases)
    if unmapped:
        raise PriorSeasonError(
            f"beyondELO clubs not in {season}'s dim_team: {unmapped}; "
            "add them to beyondelo.club_aliases"
        )
    return add_team_ids(frame, dim_team, aliases).astype(
        {"home_team_id": "int64", "away_team_id": "int64"}
    )


def run(cfg: dict, root: Path = ROOT, client: Client | None = None) -> dict[str, Path]:
    """Build, check and write every prior season; returns each season's folder."""
    out = {}
    penalty_xg = load_config(root / "config" / "model.yaml")["attack"]["penalty_xg"]
    for scfg in cfg["prior_seasons"]:
        season = scfg["id"]
        season_dir = upstream_data_dir(cfg, root) / season
        raw = read_raw(season_dir)
        built = build(raw, season, cfg, scfg["tackles_column"], penalty_xg)
        beyond = beyondelo_scores(
            cfg, root, season, built.tables["dim_team"], len(built.tables["fact_fixture"]), client
        )
        problems, figures = run_checks(built.tables, beyond, raw.playerstats, cfg["prior_checks"])
        log.info("%s checks: %s", season, figures)
        if problems:
            raise PriorSeasonError(
                f"{season} failed its checks, nothing written: " + "; ".join(problems)
            )
        record = {
            "season": season,
            "upstream_commit": read_upstream_commit(root / cfg["upstream"]["checkout_path"]),
            "inputs_sha256": input_hash(season_dir),
            "checks": figures,
        }
        out[season] = root / cfg["paths"]["prior_dir"] / season
        write_build(built, out[season], record)
    return out


def main(argv: list[str] | None = None) -> None:
    """`python -m fpl.prior_season [--config FILE]`."""
    ap = argparse.ArgumentParser(prog="python -m fpl.prior_season", description=__doc__)
    ap.add_argument("--config", default=str(ROOT / "config" / "pipeline.yaml"))
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    for season, folder in run(load_config(args.config)).items():
        log.info("%s written to %s", season, folder)


if __name__ == "__main__":
    main()
