# EE471 Load Flow Tool

EE471 Power System Analysis I (2026–2027 Fall) term project. It is a general-purpose **Newton–Raphson load flow** tool with a graphical user interface, written in Python 3.11+.

The tool reads cases in the course JSON format (or the equivalent Excel workbooks) described in [`docs/EE471_Case_Data_Format.pdf`](docs/EE471_Case_Data_Format.pdf). In the interface you can add, edit, delete and switch off network components, choose a solution method and its parameters, run the analysis and view the results.

## Quick start

**Executable (Windows 11):** double-click `EE471LoadFlow.exe`. It needs no Python installation. The IEEE sample cases are built in (*File → Sample cases*).

**From source:**

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py                         # GUI
.\.venv\Scripts\python.exe main.py cases\json\ieee14.json  # GUI with a case
.\.venv\Scripts\python.exe main.py --cli cases\json\ieee118.json --method nr   # console only
```

## Features

| | |
|---|---|
| Input | Course JSON format and the equivalent Excel workbook (`.json`, `.xlsx`) |
| Editing | One editable table per element type (Node, ExternalGrid, Generator, Load, Shunt, Line, Transformer, Network). Add / duplicate / delete rows (deleting a bus also deletes the elements connected to it), choose bus references from a list, switch elements in and out of service. The bus type (slack / pv / pq) is chosen in the Node table. A pq bus becomes pv when its first generator is added; an external grid does not change the type. |
| Methods | Newton–Raphson (polar), Fast Decoupled (XB), DC load flow |
| Parameters | Tolerance (max. power mismatch, pu), max. iterations, start (flat / DC angles / previous solution), generator Q-limit enforcement (PV→PQ switching) |
| Results | Bus voltage magnitude (pu) and angle (deg), **total active (MW) and reactive (MVAR) losses**, line/transformer flows, losses, currents and loading, generator and slack powers, load and shunt powers, convergence plot. Voltage magnitude and angle of every bus are plotted with the voltage limits; the plots can be saved as an image. Voltage, loading and Q-limit violations are highlighted, and each table can be filtered to show only the rows outside their limits. If the load flow does not converge, no results or plots are shown, only the reason and what to try. |
| Messages | The case data are checked after every edit. The number of errors and warnings is shown above the tables, and a calculation does not start while there are errors. |
| Validation | Automatic comparison with the reference `Result_*` tables stored in the case file |
| Studies | Load/generation scaling, N-1 branch contingency ranking, maximum loadability (load factor λ until the load flow stops converging), timing analysis (calculation time of each method, split into its parts) |
| Output | Save the modified case (JSON/Excel); export all results with a summary sheet (Excel) or as a case file with `Result_*` tables (JSON) |

## Validation

`python -m pytest` runs the test suite in `tests/`. Newton–Raphson and Fast Decoupled reproduce the reference results of all five IEEE cases (14, 30, 57, 118, 300). The largest voltage difference is below 1e-8 pu, and every power differs by less than 1e-3 MW/MVAR.

| Case | P loss (MW) | Q loss (MVAR) | NR iterations |
|---|---:|---:|---:|
| IEEE 14  | 13.3933  | 30.1224   | 4 |
| IEEE 30  | 17.5569  | 32.9833   | 4 |
| IEEE 57  | 30.2902  | 14.5499   | 5 |
| IEEE 118 | 133.1697 | −228.0318 | 4 |
| IEEE 300 | 424.8866 | 577.6828  | 5 |

## Models (summary)

All models follow the data format document. Everything is in per unit on `base_mva` and on each bus's `base_kv`.

* **Line:** π-equivalent, Z = (r + jx)·length, Y = (g + j2πfc)·length split equally between the two ends.
* **Transformer:** an ideal t:1 transformer on the HV side, followed by the T-equivalent (z_k/2 – Y_m – z_k/2). The T-equivalent is converted to a π-circuit with a star–delta transformation. t includes the tap position, the mismatch between rated and base voltages, and the phase shift. The starting angles include the phase shifts, otherwise Newton–Raphson would start too far from the solution.
* **Shunt:** constant admittance Y = conj(sections·(p + jq)) / (V_nom/V_base)².
* **Branch admittances:** Yff = (y_s + y_sh)/|t|², Yft = −y_s/t*, Ytf = −y_s/t, Ytt = y_s + y_sh.
* **In service / out of service**: every element (bus, line, transformer, generator, load, shunt, external grid) has an `in_service` box. Switching off a bus switches out everything connected to it. A pv bus whose generators are all off is solved as pq, and a slack bus whose sources are all off cannot be the slack. The program warns when a change leaves a bus without supply. For generators, loads, shunts and external grids this column is an addition to the course format (missing = in service).
* Buses that are not connected to a slack bus are left out of the solution and reported.
* **Slack bus**: any bus can be the slack, and several are allowed. Separate islands are solved together when each has its own slack. Set points come from the ExternalGrid at the bus, else from its generator. At other buses an ExternalGrid injects its scheduled `p_mw` (and `q_mvar` at a pq bus); a generator at a pq bus uses `q_mvar`. These columns are additions to the course format and default to 0.
* **Total losses** are the sum of the line and transformer losses (data format, "Total losses").

## Speed

Each bus is connected to only a few others, so most elements of Ybus and of the Jacobian are zero (98.7 % of the Jacobian for IEEE 300). The Jacobian is computed from the non-zero elements only; the tests check that it equals the full textbook form. The linear system itself is solved with NumPy's dense LU factorisation, on one CPU core, because sharing matrices of this size between cores made it slower.

*Analysis → Timing analysis* measures the methods on the open case. Example (median, one computer, data check and results included):

| Case | Newton–Raphson | NR, full Jacobian | Fast Decoupled | DC |
|---|---:|---:|---:|---:|
| IEEE 14  | 0.7 ms | 1.0 ms | 0.8 ms | 0.5 ms |
| IEEE 118 | 4.4 ms | 7.5 ms | 4.6 ms | 3.3 ms |
| IEEE 300 | 29 ms  | 51 ms  | 18 ms  | 8.5 ms |

## Project layout

```
main.py               entry point (GUI or --cli)
loadflow/             calculation engine (no GUI code)
  case_io.py          read/write JSON & Excel, table schema, validation
  network.py          per-unit element models, Ybus
  solvers.py          Newton-Raphson, Fast Decoupled, DC
  results.py          flows, losses, Result_* tables, summary, reference comparison
  analysis.py         run_load_flow(): options, starting point, Q-limit loop
  studies.py          scaling, N-1 contingency, maximum loadability, timing
gui/                  PySide6 user interface
tests/                pytest validation against the reference results
cases/, docs/         course cases and documents
build_exe.ps1         builds EE471LoadFlow.exe with PyInstaller
EE471LoadFlow.exe     standalone Windows 11 executable
```

## Building the executable

```powershell
powershell -ExecutionPolicy Bypass -File build_exe.ps1
```

This creates `dist\EE471LoadFlow.exe` and copies it to the repository root.

## AI usage

This project was developed with the help of a generative AI tool, **Claude (Anthropic)**, used through the Claude Code desktop application. In line with the EE471 Generative AI Course Policy:

* **Purpose:** planning the work from the project definition, writing the source code of the solver, the user interface and the tests, building the executable, and drafting this README.
* **Extent:** most of the code was generated with the AI tool. The student directed the work and checked it, in particular:
  * tested the program on the course cases and checked the results against the reference results of all five IEEE cases (`python -m pytest`);
  * tested the Excel input, found that Excel files could not be selected in *File → Open case* (in the executable), and had it fixed;
  * examined the case data: whether PV bus voltages stay at their set points, and why the number of loads and generators differs from the number of buses (buses with both, or with neither);
  * reviewed the user interface and had the hard-to-read `bus_type` column fixed for the dark Windows theme;
  * checked the implementation against the project definition, and decided to remove the Gauss–Seidel method and keep Newton–Raphson, Fast Decoupled and DC load flow;
  * studied the methods and models used (polar Newton–Raphson, islands, N-1 contingency, maximum loadability) to be able to explain them.
* **Responsibility:** the student is responsible for the submitted work and is able to explain and modify it.
