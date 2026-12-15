# FPL xP Model

A Python pipeline that predicts FPL expected points (xP) for every Premier League player up to 5 gameweeks in advance, recommends transfers and optimal squads, and publishes CSVs that an Excel workbook reads through Power Query. Data comes from the upstream FPL-Core-Insights repo, which refreshes twice daily.

## Sources of truth
* **docs/brief.md** is the spec; read the sections relevant to your task.
* **docs/data_contract.md** defines every table and output schema, and overrides brief section 5.
* **docs/decisions.md** is the dated log of decisions and hand-off notes.
* **docs/known_gaps.md** lists accepted gaps. Add one when a gap is accepted; delete it when fixed.
* If code, an agent file and the brief disagree, the brief wins. Flag the conflict; never resolve it silently.

## How work is organised
The main session does all the work itself, with no subagents (decided 2026-12-07; the retired agent files are in `.claude/agents-off/`). It plans, builds, tests, runs the backtest and keeps the docs; Josh signs off phases.

* One task per main session. At about 500k context (50% of the 1M window), finish the current step and hand off with `/handoff`: quality drops beyond half the window.
* Tests first. Run the affected tests while building, and the affected tests plus ruff before each commit. Run the full suite once per task, in the background, before the task's last commit (decided 2026-12-12: it takes about 40 minutes).
* Work in the phase order of brief section 13. A phase starts only after Josh signs off the previous one from its report: the backtest report for phases 2 and 3, the acceptance checks for phases 1, 4 and 5. The main session never signs off its own phase.
* Keep the backtest honest: harness changes (`backtest/`) and model changes go in separate commits, and any change to how the harness scores (metrics, evaluation set, gate) is logged in docs/decisions.md before the run that uses it.
* The main session owns config/scoring.yaml (fill it from the official 2026/27 FPL rules and cite the source in docs/decisions.md).

**Contract changes:** update docs/data_contract.md (and the brief if affected) and log the change in docs/decisions.md *before* any code changes.

## Conventions
* Python 3.13, pandas, pytest.
* No hardcoded constants: points values in config/scoring.yaml, model settings in config/model.yaml, optimiser settings in config/optimiser.yaml.
* Money is £0.1m units internally, £m to one decimal place in output. Times are UTC ISO 8601. Columns are snake_case.
* Model and backtest code reads data only through `load_as_of` in src/fpl/features.py, and a prior season (2024/25) only through `load_prior_season` there.
* Never write to outputs/ by hand (only the workflow publishes). Never commit data/.
* Before committing anything under excel/, run the full suite on Windows with Excel installed; CI skips the 8 Excel tests (decided 2026-11-17).
* **Holdout (2026/27):** any command marked HOLDOUT below needs Josh's approval first, logged in docs/decisions.md beforehand. Holdout figures go to Josh; after a look, change nothing it scored without his call, logged in docs/decisions.md. Don't open the beyondELO reports unless Josh asks (they hold holdout figures).
* Small commits, one task each, with a message saying what changed and why.

## Commands
Run Python tools as `.venv/Scripts/python`. Setup: `python -m venv .venv`, then `.venv/Scripts/python -m pip install -r requirements-dev.txt -e .`

* `-m pytest --cov`: all tests. `FPL_FULL_SWEEP=1 ... -m pytest tests/test_loader_real.py`: full leakage sweep of 2025/26.
* `.venv/Scripts/ruff check .`: lint.
* `-m fpl.run_pipeline`: build processed tables in `data/processed/` from `data/raw/upstream/repo` (pull it first).
* `-m fpl.pre_deadline [--checkout DIR] [--out-dir DIR]`: build the pre-deadline `dim_player` view (~30 s, needs a full upstream clone). Backtest reads of as-of 1-37 refuse without a current one, so re-run after every upstream pull. Never run by `run_pipeline` or `update.yml`.
* `-m fpl.publish_decision [--checkout DIR] [--meta FILE]`: prints `publish=true|false` by comparing the checkout commit with `upstream_commit` in `outputs/meta.csv`. Used by `update.yml`.
* `-m fpl.export --out-dir <dir> [--run-utc ISO]`: write the phase 1 outputs after checks pass (~5 s). Never point at `outputs/` by hand.
* `-m fpl.models.elo_tune`, `-m fpl.models.goals_tune`, `-m fpl.models.minutes_tune` and `-m fpl.models.attack_tune`: re-tune Elo settings, the goals-model prior sd, the minutes blend k and the attack blend d with prior strength k on 2025/26 (logs only; ~20 s, ~1 min, ~3 min and ~4 min).
* `-m fpl.prior_season`: build the prior season (2024/25) into `data/prior/` after its three checks pass (a few seconds). Its beyondELO scores come from the cache (about 4 requests if it is missing; key from `BEYONDELO_API_KEY`). `load_prior_season` refuses a build whose upstream files changed, so re-run after a pull that touches 2024/25. Never run by `run_pipeline` or `update.yml`.
* `-m fpl.beyondelo`: one-off pull of beyondELO club ratings into `data/external/beyondelo/`. Key from env var `BEYONDELO_API_KEY`, never on the command line. Max 20 requests a run (100/day quota); cached responses are never re-requested.
* `-m backtest.elo_check`: the validator's Elo check; new dated report in `backtest/reports/` (~5 min). **HOLDOUT** (reads 2026/27).
* `-m backtest.beyondelo_check`: our Elo vs beyondELO by log-loss; new `backtest/reports/{date}-beyondelo.md`. **HOLDOUT** for its 2026/27 window.
* `-m backtest.run_backtest [--baselines-only] [--holdout]`: xP walk-forward on 2025/26 (~6 min), new dated report. `--holdout` scores 2026/27: **HOLDOUT**. Run as a module; `python backtest/run_backtest.py` won't import.
* `excel/build_workbook.py [--base-path DIR] [--no-replace]`: build the workbook (Windows with Excel, ~30 s). Checks a new file in `excel/build/`, then replaces `excel/FPL_Model.xlsx`; a local `--base-path` never replaces it, and an open workbook stops the replace with a message.

## Working with Josh
Keep updates short and lead with the result. Raise problems plainly, and if you think the brief is wrong, say so and say why.
