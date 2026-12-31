# Independent verification of K-RCRP solutions

[Download the verification package (.zip)](./Independent_Verification_Redacted.zip?raw=true)

The package contains the road network data, repair plans, archived Gurobi logs and Python code needed to check solution feasibility and recalculate total team time (TC) for selected K-RCRP instances. The archive preserves the directory structure used by the scripts.

## Run the checks

1. Download and extract the linked ZIP file.
2. Open a terminal in the extracted `Independent_Verification` folder.
3. Run the following command with Python 3.10 or later.

```sh
python independent_objective_check.py
```

The scripts use only the Python standard library. No Gurobi installation or license is required. See `readme.txt` inside the archive for the instance list, file formats and instructions for selecting individual cases.

## What the program checks

The default run evaluates 37 solutions across 7 network instances and 3 team counts per instance. It checks the feasibility of each supplied plan and recalculates TC under two numerical precision conventions while keeping the routes and repair assignments fixed.

| Method | Solutions checked |
| --- | ---: |
| Dynamic GAT-DRL-GA | 21 |
| Pure GA | 15 |
| Dynamic GAT-DRL | 1 |

For instance `MPC-10-20-18-8` with four teams, both Dynamic GAT-DRL and Dynamic GAT-DRL-GA yield a TC of 5.06 at the original precision and 5.08 at the precision used in the revised results.

The program reads the E-K-RCRP and R-K-RCRP benchmark objectives and gaps from the archived solver logs. It does not rerun the solver or the heuristics. License numbers and registered email addresses have been redacted from the logs. All numerical results are unchanged.
