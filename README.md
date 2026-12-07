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
| Editing | One editable table per element type (Node, ExternalGrid, Generator, Load, Shunt, Line, Transformer, Network). Add / duplicate / delete rows, choose bus references from a list, switch elements in and out of service. The bus type (slack / pv / pq) follows the connected elements automatically. |
| Methods | Newton–Raphson (polar), Fast Decoupled (XB), DC load flow |
| Parameters | Tolerance (max. power mismatch, pu), max. iterations, start (flat / DC angles / previous solution), generator Q-limit enforcement (PV→PQ switching) |
| Results | Bus voltage magnitude (pu) and angle (deg), **total active (MW) and reactive (MVAR) losses**, line/transformer flows, losses, currents and loading, generator and slack powers, load and shunt powers, convergence plot. Voltage, loading and Q-limit violations are highlighted. |
| Validation | Automatic comparison with the reference `Result_*` tables stored in the case file |
| Studies | Load/generation scaling, N-1 branch contingency ranking, maximum loadability (load factor λ until the load flow stops converging) |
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
* **Transformer:** an ideal t:1 transformer on the HV side, followed by the T-equivalent (z_k/2 – Y_m – z_k/2). The T-equivalent is converted to a π-circuit with a star–delta transformation. t includes the tap position, the mismatch between rated and base voltages, and the phase shift.
* **Shunt:** constant admittance Y = conj(sections·(p + jq)) / (V_nom/V_base)².
* **Branch admittances:** Yff = (y_s + y_sh)/|t|², Yft = −y_s/t*, Ytf = −y_s/t, Ytt = y_s + y_sh.
* **Out-of-service elements** are ignored. Buses that are not connected to the slack bus are left out of the solution and reported.
* **Total losses** are the sum of the line and transformer losses (data format, "Total losses").

## Project layout

```
main.py               entry point (GUI or --cli)
loadflow/             calculation engine (no GUI code)
  case_io.py          read/write JSON & Excel, table schema, validation
  network.py          per-unit element models, Ybus
  solvers.py          Newton-Raphson, Fast Decoupled, DC
  results.py          flows, losses, Result_* tables, summary, reference comparison
  analysis.py         run_load_flow(): options, starting point, Q-limit loop
  studies.py          scaling, N-1 contingency, maximum loadability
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
