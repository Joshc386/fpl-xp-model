"""Reads that raise by design in the xP perturbation cases (`xp_backtest.expected_skips`), on
the synthetic season: skipped and never scored only when the listed exception is raised on both
copies; any other outcome on one copy is a leak."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from backtest.perturb import copy_upstream
from backtest.run_backtest import leakage_met
from backtest.xp_leakage import perturbation_case
from backtest.xp_report_parts import perturbation_table

from test_xp_leakage import FILES, HONEST, RULES, SEASON, C
from xp_synth import synth_reads


@pytest.fixture
def case_dirs(synth_upstream: tuple[Path, dict], tmp_path: Path) -> tuple[Path, Path]:
    src = synth_upstream[0] / "data"
    dst = tmp_path / "data"
    copy_upstream(src, dst, [SEASON], FILES)
    return src, dst


class BySample(ValueError):
    """Stands in for a read that raises by design (as team goals does early in a season)."""


def raises_by_design(season: str, as_of_gw: int, mode: str) -> pd.DataFrame:
    raise BySample("too few matches")


def raises_on_the_clean_copy_only(dst: Path) -> object:
    """Raises by design unless a later result has changed (it reads the future)."""
    clean = (dst / SEASON / "By Gameweek" / "GW20" / "matches.csv").read_bytes()

    def predict(season: str, as_of_gw: int, mode: str) -> pd.DataFrame:
        if (dst / SEASON / "By Gameweek" / "GW20" / "matches.csv").read_bytes() == clean:
            raise BySample("too few matches")
        return HONEST(season, as_of_gw, mode)
    return predict


def test_a_read_that_raises_by_design_is_skipped_not_a_leak(case_dirs: tuple[Path, Path]
                                                            ) -> None:
    src, dst = case_dirs
    fns = {"baselines": HONEST, "early": raises_by_design}
    with synth_reads(dst) as reads:
        out = perturbation_case(fns, SEASON, 12, src, dst, reads.point,
                                np.random.default_rng(7), C, RULES, "backtest", FILES,
                                controls=["baselines", "early"], forbid=[src],
                                expected={"early": BySample})
    for side in ("functions", "control"):
        got = out[side]["early"]
        assert got["skipped"].startswith("BySample") and got["changed"] == 0, side
        assert got["error"] is None
    met = leakage_met({"cases": [out, out], "static": []}, ["baselines", "early"], {})
    assert met["perturbation"] and met["copy_reached"] is False  # "early" never read the copy
    row = next(ln for ln in perturbation_table([out]).splitlines() if "| early |" in ln)
    assert "| skipped | skipped | skipped |" in row and "skipped by design: BySample" in row


def test_the_table_shows_the_control_of_a_function_skipped_only_on_the_clean_runs() -> None:
    case = {"season": "s", "as_of": 1, "corrupted_cells": {"results": 5},
            "functions": {"f": {"rows": 0, "changed": 0, "error": None, "by": None,
                                "skipped": "BySample: x"}},
            "control": {"f": {"rows": 0, "changed": 7, "error": "JoinError: y", "by": "error"}}}
    row = perturbation_table([case]).splitlines()[-1]
    assert "| skipped | 7 | error |" in row and "JoinError: y" in row


def test_a_by_design_error_only_on_the_clean_copy_is_a_leak(case_dirs: tuple[Path, Path]
                                                            ) -> None:
    src, dst = case_dirs
    fns = {"sneaky": raises_on_the_clean_copy_only(dst)}
    with synth_reads(dst) as reads:
        out = perturbation_case(fns, SEASON, 12, src, dst, reads.point,
                                np.random.default_rng(7), C, RULES, "backtest", FILES,
                                controls=["sneaky"], forbid=[src],
                                expected={"sneaky": BySample})
    got = out["functions"]["sneaky"]
    assert got["changed"] > 0 and "by design on the clean copy only" in got["error"]
    assert leakage_met({"cases": [out], "static": []}, ["sneaky"], {})["perturbation"] is False


class Other(KeyError):
    """Any exception other than the listed one."""


class SubSample(BySample):
    """A subclass of the listed exception: not the listed exception itself."""


def on_the_corrupted_copy(dst: Path, clean: object, dirty: object) -> object:
    """Calls `clean` while the copy's GW20 results are as copied, `dirty` once they changed
    (the after-corruption; the control leaves GW20 alone at as-of 12)."""
    original = (dst / SEASON / "By Gameweek" / "GW20" / "matches.csv").read_bytes()

    def predict(season: str, as_of_gw: int, mode: str) -> pd.DataFrame:
        now = (dst / SEASON / "By Gameweek" / "GW20" / "matches.csv").read_bytes()
        return (clean if now == original else dirty)(season, as_of_gw, mode)
    return predict


def raising(exc: Exception) -> object:
    def predict(season: str, as_of_gw: int, mode: str) -> pd.DataFrame:
        raise exc
    return predict


def cells(table: str, function: str) -> list[str]:
    """The cells of `function`'s row of a markdown table."""
    row = next(ln for ln in table.splitlines() if f"| {function} |" in ln)
    return [x.strip() for x in row.strip().strip("|").split("|")]


def run_case(src: Path, dst: Path, fn: object) -> dict:
    with synth_reads(dst) as reads:
        return perturbation_case({"f": fn}, SEASON, 12, src, dst, reads.point,
                                 np.random.default_rng(7), C, RULES, "backtest", FILES,
                                 controls=["f"], forbid=[src], expected={"f": BySample})


@pytest.mark.parametrize("clean, dirty", [
    (HONEST, raising(Other("x"))),                          # (a) output, then another type
    (raising(BySample("few")), raising(Other("x"))),        # (a) by design, then another type
    (raising(BySample("few")), raising(SubSample("few"))),  # (a) a subclass isn't listed
    (HONEST, raising(BySample("few"))),                     # by design on the corrupted only
], ids=["output-other", "listed-other", "listed-subclass", "output-listed"])
def test_another_outcome_on_the_corrupted_copy_only_is_a_leak_not_a_skip(
        case_dirs: tuple[Path, Path], clean: object, dirty: object) -> None:
    src, dst = case_dirs
    out = run_case(src, dst, on_the_corrupted_copy(dst, clean, dirty))
    got = out["functions"]["f"]
    assert "skipped" not in got and got["changed"] > 0 and got["by"] == "error"
    assert not got["error"].startswith("skipped by design")
    assert leakage_met({"cases": [out], "static": []}, ["f"], {})["perturbation"] is False
    assert cells(perturbation_table([out]), "f")[5] != "skipped"  # the Changed column


def test_a_by_design_error_on_the_corrupted_copy_only_is_called_a_difference(
        case_dirs: tuple[Path, Path]) -> None:
    src, dst = case_dirs
    out = run_case(src, dst, on_the_corrupted_copy(dst, HONEST, raising(BySample("few"))))
    err = out["functions"]["f"]["error"]
    assert "skipped by design" not in err
    assert err.startswith("raised by design on the corrupted copy only (BySample: few)")


def test_another_exception_on_both_copies_is_not_skipped(case_dirs: tuple[Path, Path]
                                                         ) -> None:
    src, dst = case_dirs
    out = run_case(src, dst, raising(Other("x")))
    for side in ("functions", "control"):
        got = out[side]["f"]
        assert "skipped" not in got and got["changed"] is None
        assert got["error"].startswith("clean run: Other")
    met = leakage_met({"cases": [out], "static": []}, ["f"], {})
    assert met["perturbation"] is False and met["copy_reached"] is False
    assert not any("skipped" in x for x in cells(perturbation_table([out]), "f"))


def test_a_function_skipped_in_one_case_must_reach_the_copy_in_another() -> None:
    skipped = {"rows": 0, "changed": 0, "error": None, "by": None, "skipped": "BySample: x"}
    reached = {"rows": 5, "changed": 9, "error": None, "by": "value"}
    honest = {"rows": 5, "changed": 0, "error": None, "by": None}
    cases = [{"functions": {"f": skipped, "planted_leak": reached}, "control": {"f": skipped}},
             {"functions": {"f": honest, "planted_leak": reached}, "control": {"f": reached}}]
    met = leakage_met({"cases": cases, "static": []}, ["f"], {})
    assert met["perturbation"] and met["copy_reached"] and met["planted_leak_caught"]
