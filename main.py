"""EE471 load flow tool - entry point.

    python main.py                       start the graphical user interface
    python main.py case.json             open a case in the GUI
    python main.py --cli case.json [--method nr|fdlf|dc] [--tol 1e-8] [--max-iter 20] [--qlim]
                                         solve without the GUI and print the results
"""

from __future__ import annotations

import argparse
import sys


def run_cli(args) -> int:
    from loadflow import SolverOptions, load_case, run_load_flow
    from loadflow.analysis import METHODS
    from loadflow.case_io import CaseError

    try:
        case = load_case(args.case)
    except CaseError as exc:
        print(exc)
        return 2
    opt = SolverOptions(
        method=args.method,
        tolerance=args.tol,
        max_iter=args.max_iter or SolverOptions.default_max_iter(args.method),
        init=args.init,
        enforce_q_limits=args.qlim,
    )
    try:
        res = run_load_flow(case, opt)
    except CaseError as exc:  # wrong data: the messages say what to fix
        print(exc)
        return 2
    print(f"Case: {case.name}   Method: {METHODS[res.method]}")
    print(f"{'Converged' if res.converged else 'NOT converged'}: {res.message} ({res.time_s * 1000:.1f} ms)")
    if not res.converged:  # the last iterate is not a solution
        print("No results.")
        for line in res.warnings + res.hints:
            print(line)
        return 1
    print()
    print(f"{'Bus':>10} {'V (pu)':>10} {'angle (deg)':>12}")
    for r in res.tables["Result_Node"]:
        print(f"{r['node']:>10} {r['vm_pu']:10.6f} {r['va_degree']:12.6f}")
    s = res.summary
    print()
    print(f"Total active power loss  : {s['p_loss_mw']:.6f} MW")
    print(f"Total reactive power loss: {s['q_loss_mvar']:.6f} MVAR")
    for w in res.warnings:
        print(w)
    return 0


def run_gui(path: str | None) -> int:
    from PySide6.QtWidgets import QApplication

    from gui.main_window import MainWindow
    from gui.style import apply_style

    app = QApplication(sys.argv)
    apply_style()
    win = MainWindow()
    win.show()
    if path:
        win.open_case(path, confirm=False)
    return app.exec()


def main() -> int:
    p = argparse.ArgumentParser(description="EE471 Newton-Raphson load flow tool")
    p.add_argument("case", nargs="?", help="case file (.json or .xlsx)")
    p.add_argument("--cli", action="store_true", help="solve in the console, no GUI")
    p.add_argument("--method", default="nr", choices=["nr", "fdlf", "dc"])
    p.add_argument("--tol", type=float, default=1e-8, help="tolerance on max |mismatch| (pu)")
    p.add_argument("--max-iter", type=int, default=0)
    p.add_argument("--init", default="flat", choices=["flat", "dc"])
    p.add_argument("--qlim", action="store_true", help="enforce generator Q limits")
    args = p.parse_args()
    if args.cli:
        if not args.case:
            p.error("--cli needs a case file")
        return run_cli(args)
    return run_gui(args.case)


if __name__ == "__main__":
    sys.exit(main())
