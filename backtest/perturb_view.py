"""The perturbation of a data copy's pre-deadline view (docs/data_contract.md, "Point-in-time
loader").

A backtest read at as-of g takes `dim_player` from the copy's view of GW g + 1
(`{copy}/pre_deadline/{season}.parquet`, put there by `perturb.copy_data`). The rows of later
gameweeks describe later deadlines, so they are dated after the as-of like every later folder:
`corrupt_view_after` gives every non-key cell of them, club included, another value. The
control, `corrupt_view_up_to`, does the same to the rows up to GW g + 1 instead, except the
club columns. The keys, the deadline and the commit columns are kept, so the loader's own
checks of the rows it reads still hold, and the table keeps its column types. Both refuse a
copy with no view.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

import numpy as np
import pandas as pd

from backtest.elo_data import HarnessError
from backtest.perturb_files import FileRule
from fpl.deadline_view import COPY_VIEW_DIR, view_paths

log = logging.getLogger(__name__)


def view_table(data_dir: Path, season: str) -> Path:
    """The copy's view table for `season`."""
    return view_paths(Path(data_dir) / COPY_VIEW_DIR, season)[0]


def require_view(data_dir: Path, season: str) -> Path:
    """The copy's view table for `season`; raises `HarnessError` if the copy has none, as a
    copy made with `perturb.copy_upstream` alone hasn't."""
    path = view_table(data_dir, season)
    if not path.exists():
        raise HarnessError(f"the data copy {data_dir} has no pre-deadline view of {season} "
                           f"({path}), so a view rule can't corrupt it: make the copy with "
                           "perturb.copy_data")
    return path


def _same(a: object, b: object) -> np.ndarray:
    """Elementwise equality of two equal-length arrays, a null equal to a null."""
    x, y = pd.Series(a, dtype=object), pd.Series(b, dtype=object)
    return ((x == y).fillna(False).astype(bool) | (x.isna() & y.isna())).to_numpy()


def _shuffle(df: pd.DataFrame, rows: np.ndarray, cols: list[str],
             rng: np.random.Generator) -> int:
    """Give every cell of `rows` in each of `cols` another value, in place and keeping the
    column's type: shuffle the column among `rows`, then draw each cell still equal to its old
    value (a null equal to a null) from the column's other values, as
    `perturb_files._scramble` does. A column with a single value throughout can't change and
    is left alone. Returns the cells changed."""
    cells = 0
    for col in cols:
        arr = df[col].array.copy()
        pool = pd.unique(arr)
        if len(pool) < 2 or len(rows) == 0:
            continue
        old = arr[rows]
        new = old[rng.permutation(len(rows))]
        stuck = np.flatnonzero(_same(new, old))
        codes, values = pd.factorize(pd.Series(old[stuck], dtype=object),
                                     use_na_sentinel=False)
        for k, value in enumerate(values):
            others = pool[~_same(pool, [value] * len(pool))]
            at = stuck[codes == k]
            new[at] = others.take(rng.integers(len(others), size=len(at)))
        arr[rows] = new
        df[col] = pd.Series(arr, index=df.index, name=col)
        cells += int((~_same(new, old)).sum())
    return cells


def _corrupt(data_dir: Path, season: str, pick: Callable[[pd.DataFrame], pd.Series],
             keep: frozenset[str], rng: np.random.Generator) -> int:
    """Corrupt the view rows `pick` selects, every column but `keep`; the cells changed."""
    path = require_view(data_dir, season)
    df = pd.read_parquet(path)
    rows = np.flatnonzero(pick(df).to_numpy())
    if len(rows) == 0:
        return 0
    cells = _shuffle(df, rows, [c for c in df.columns if c not in keep], rng)
    df.to_parquet(path, index=False)
    return cells


def corrupt_view_after(data_dir: Path, season: str, as_of: int, rng: np.random.Generator,
                       rule: FileRule) -> int:
    """Corrupt the copy's view rows of every gameweek after `as_of` + 1 (club columns
    included); returns the cells changed. Raises `HarnessError` if the copy has no view."""
    cells = _corrupt(data_dir, season, lambda df: df.gw > as_of + 1, rule.keys, rng)
    log.info("%s: corrupted %d view cells after as-of %d", season, cells, as_of)
    return cells


def corrupt_view_up_to(data_dir: Path, season: str, as_of: int, rng: np.random.Generator,
                       rule: FileRule) -> int:
    """The control: corrupt the copy's view rows up to gameweek `as_of` + 1, except the
    club columns; returns the cells changed. Raises `HarnessError` if the copy has no view."""
    return _corrupt(data_dir, season, lambda df: df.gw <= as_of + 1, rule.keys | rule.club, rng)
