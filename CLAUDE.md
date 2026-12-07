# FPL xP Model

A Python pipeline that predicts FPL expected points (xP) for every Premier League player up to 5 gameweeks in advance, recommends transfers and optimal squads, and publishes CSVs that an Excel workbook reads through Power Query. Data comes from the upstream FPL-Core-Insights repo, which refreshes twice daily.

## Sources of truth
* **docs/brief.md** is the spec; read the sections relevant to your task.
* **docs/data_contract.md** defines every table and output schema, and overrides brief section 5.
* **docs/decisions.md** is the dated log of decisions and hand-off notes.
* **docs/known_gaps.md** lists accepted gaps. Add one when a gap is accepted; delete it when fixed.
* If code, an agent file and the brief disagree, the brief wins. Flag the conflict; never resolve it silently.

## How work is organised
The main session orchestrates: it plans, writes each subagent's task, reads every report, and is the only place a contract change is approved. Agents: data-engineer, expected-points-modeller, model-validator, optimiser, excel-builder, plus the global `qa` and `code-reviewer` agents (`~/.claude/agents/`).

* One task of 2–3 items per subagent call. Subagents start cold, so each task message states the task, the phase, the brief sections to read, the files in scope and what "done" means.
* One task per main session. At about 500k context (50% of the 1M window), finish the current step and hand off with `/handoff`: quality drops beyond half the window.
* The main session reads agents' reports, not code, apart from the targeted reads it needs to write exact file:function pointers.
* Long jobs (backtest re-runs, the full suite) run in the main session, in the background. Build and fix tasks end at "the affected tests pass"; verdict tasks still run their own backtest.
* Work in the phase order of brief section 13. A phase starts only after the previous phase's acceptance criteria are checked: by the model-validator for phases 2 and 3, by QA for phases 1, 4 and 5. The agent that did the work never signs off its own phase.
* Never forward the expected-points-modeller's report or reasoning to the model-validator. Give it only its task, the commit to test and the brief.
* Only the excel-builder writes to excel/. The main session owns config/scoring.yaml (fill it from the official 2026/27 FPL rules and cite the source in docs/decisions.md).

**Contract changes:** an agent proposes in its report; the main session approves or rejects; on approval update docs/data_contract.md (and the brief if affected) and log it in docs/decisions.md *before* any code changes; tell dependent agents in their next task message.

## Conventions
* Python 3.13, pandas, pytest. Agents run the tests their task names before reporting done; the main session runs the full suite.
* No hardcoded constants: points values in config/scoring.yaml, model settings in config/model.yaml, optimiser settings in config/optimiser.yaml.
* Money is £0.1m units internally, £m to one decimal place in output. Times are UTC ISO 8601. Columns are snake_case.
* Outside the data-engineer's own code, read data only through `load_as_of` in src/fpl/features.py.
* Never write to outputs/ by hand (only the workflow publishes). Never commit data/.
* Before committing anything under excel/, run the full suite on Windows with Excel installed; CI skips the 8 Excel tests (decided 2026-11-17).
* **Holdout (2026/27):** any command marked HOLDOUT below needs Josh's approval first, logged in docs/decisions.md beforehand. Builders never open the beyondELO reports.
* Small commits, one task each, with a message saying what changed and why.

## Commands
Run Python tools as `.venv/Scripts/python`. Setup: `python -m venv .venv`, then `.venv/Scripts/python -m pip install -r requirements-dev.txt -e .`

* `-m pytest --cov`: all tests. `FPL_FULL_SWEEP=1 ... -m pytest tests/test_loader_real.py`: full leakage sweep of 2025/26.
* `.venv/Scripts/ruff check .`: lint.
* `-m fpl.run_pipeline`: build processed tables in `data/processed/` from `data/raw/upstream/repo` (pull it first).
* `-m fpl.pre_deadline [--checkout DIR] [--out-dir DIR]`: build the pre-deadline `dim_player` view (~30 s, needs a full upstream clone). Backtest reads of as-of 1-37 refuse without a current one, so re-run after every upstream pull. Never run by `run_pipeline` or `update.yml`.
* `-m fpl.publish_decision [--checkout DIR] [--meta FILE]`: prints `publish=true|false` by comparing the checkout commit with `upstream_commit` in `outputs/meta.csv`. Used by `update.yml`.
* `-m fpl.export --out-dir <dir> [--run-utc ISO]`: write the phase 1 outputs after checks pass (~5 s). Never point at `outputs/` by hand.
* `-m fpl.models.elo_tune`, `-m fpl.models.goals_tune` and `-m fpl.models.attack_tune`: re-tune Elo settings, the goals-model prior sd and the attack prior strength k on 2025/26 (logs only; ~20 s, ~1 min and ~40 s).
* `-m fpl.beyondelo`: one-off pull of beyondELO club ratings into `data/external/beyondelo/`. Key from env var `BEYONDELO_API_KEY`, never on the command line. Max 20 requests a run (100/day quota); cached responses are never re-requested.
* `-m backtest.elo_check`: the validator's Elo check; new dated report in `backtest/reports/` (~5 min). **HOLDOUT** (reads 2026/27).
* `-m backtest.beyondelo_check`: our Elo vs beyondELO by log-loss; new `backtest/reports/{date}-beyondelo.md`. **HOLDOUT** for its 2026/27 window.
* `-m backtest.run_backtest [--baselines-only] [--holdout]`: xP walk-forward on 2025/26 (~6 min), new dated report. `--holdout` scores 2026/27: **HOLDOUT**. Run as a module; `python backtest/run_backtest.py` won't import.
* `excel/build_workbook.py [--base-path DIR] [--no-replace]`: build the workbook (Windows with Excel, ~30 s). Checks a new file in `excel/build/`, then replaces `excel/FPL_Model.xlsx`; a local `--base-path` never replaces it, and an open workbook stops the replace with a message.

## Working with Josh
Keep updates short and lead with the result. Raise problems plainly, and if you think the brief is wrong, say so and say why.
