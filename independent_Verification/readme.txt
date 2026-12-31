K-RCRP: INDEPENDENT OBJECTIVE CALCULATION
======================================

1. How to run
-------------
Python 3.10 or newer is required. Only the Python standard library is used.
No third-party packages or optimization solver are needed.

Extract the archive and run from the independent_Verification folder:

   python independent_objective_check.py

To select instances and numbers of teams (K), edit the two lists in the
if __name__ == "__main__" block of independent_objective_check.py. Example:

   instances = ['MPC-10-20-18-8']
   team_counts = [4]
   main(instances, team_counts)

The function can also be called from another Python file:

   from independent_objective_check import main
   main(['MPC-10-20-18-8'], [4])

The following instance/team-count combinations and methods are evaluated.
The default input lists cover all entries in this table. The program reports
only the listed methods for each selected combination.

  GAT-DRL-GA = Dynamic GAT-DRL-GA
  GAT-DRL    = Dynamic GAT-DRL
  GA         = Pure GA

  Instance             K = 2             K = 3             K = 4
  -------------------  ----------------  ----------------  ----------------------
  MPC-10-20-15-5       GAT-DRL-GA, GA    GAT-DRL-GA        GAT-DRL-GA, GA
  MPC-10-20-16-6       GAT-DRL-GA, GA    GAT-DRL-GA, GA    GAT-DRL-GA, GA
  MPC-10-20-17-7       GAT-DRL-GA, GA    GAT-DRL-GA, GA    GAT-DRL-GA, GA
  MPC-10-20-18-8       GAT-DRL-GA, GA    GAT-DRL-GA, GA    GAT-DRL, GAT-DRL-GA, GA
  MPC-10-20-19-9       GAT-DRL-GA, GA    GAT-DRL-GA        GAT-DRL-GA, GA
  MPC-20-40-32-12      GAT-DRL-GA, GA    GAT-DRL-GA        GAT-DRL-GA, GA
  MPC-30-60-42-12      GAT-DRL-GA        GAT-DRL-GA        GAT-DRL-GA

In total, 7 instances, 21 instance/team-count combinations and 37 supplied
heuristic solutions are evaluated (21 GAT-DRL-GA, 15 GA and 1 GAT-DRL).
For each combination, the program also displays the E-K-RCRP and R-K-RCRP
benchmark TC and Gap from the corresponding solver logs. Other combinations
and methods are not evaluated by default.

2. Input files
--------------
For each instance, the cases/<instance>/ folder contains two data files:

   <instance>-original.txt
   <instance>.txt

The <instance>-original.txt file contains the road-network data at the
original numerical precision. Its section-based format contains:

  Header: instance name, number of nodes, depot, artificial sink and other
          network metadata.
  NODE_COORD_SECTION: node ID and original x and y coordinates.
  LIST_OF_ALL_EDGES_DATA_SECTION: start node, end node and original travel
          time for each road (both directions are listed).
  DAMAGED_EDGES_DATA_SECTION: start node, end node and original repair
          duration for each damaged road (both directions are listed).
  COMPONENTS: initial connected components of the road network.
  TEAMS PER DEPOT: depot ID and maximum number of repair teams.

The travel times and repair durations are stored explicitly, without
additional rounding. For the original-precision calculation, the evaluator
uses these stored times directly, rather than deriving travel times from
node coordinates. Roads not listed as damaged have zero repair duration.
Only the road-network data required for independent evaluation and the
associated descriptive metadata are included.

The <instance>.txt file is the unchanged Gurobi benchmark instance file.
It contains node coordinates, roads, repair durations, initial connected
components, depot, maximum team count and speed. In contrast to the
-original.txt file, its road list contains only the two endpoint IDs.
The evaluator derives Euclidean travel times from the benchmark coordinates
and speed, rounds each road travel time to two decimal places before
schedule construction, and uses the repair durations as stored in the file.

Both files describe the same road-network topology, damaged roads and depot.
They differ in the numerical precision of the coordinates, road travel
times and repair durations used for evaluating a fixed solution. The
selected K is specified by the program input, not by the maximum number
of teams in the data files.

Each numeric team-count subfolder contains the supplied solution files and
archived Gurobi logs. A solution is represented by two variables:
 Routes: the ordered sequence of nodes visited by each repair team.
 repair_owner: the damaged edges assigned to each team for repair.
An idle team has a depot-only route and no repair tasks. The independent
evaluator uses the first traversal of an assigned road by its owner team
as the repair occurrence.

3. Output
---------
TC (original numerical precision):
Calculated using the instance data in <instance>-original.txt.

TC (present numerical precision):
Calculated using the instance data in <instance>.txt.

Both costs are calculated using the same routing and repair task assignments.
TC is the sum of the completion times of all repair teams. The program
reconstructs the earliest feasible schedule for the supplied fixed plan,
including waiting due to repair precedence. The displayed TC values are
rounded to two decimal places only for reporting.

Benchmark TC and Gap (%) are read from the last complete summary in the
archived Gurobi logs. The benchmark TC is the reported incumbent objective;
a nonzero gap does not establish optimality. The code does not rerun the
benchmark solver. It does not compare the calculated costs with historical
manuscript values or establish the provenance or runtime of a supplied plan.

4. Code files
-------------
independent_objective_check.py: selects instances and methods, evaluates
the same supplied plan using the two text files, and prints the results.
k_rcrp_independent_validator.py: independent fixed-plan feasibility checks,
schedule construction, and objective calculation.
verify_mpc_txt_solution.py: reads the two instance data formats.
