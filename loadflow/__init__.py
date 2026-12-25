"""EE471 load flow package.

Modules
-------
case_io   : read / write case files (JSON and Excel) and the table schema
network   : convert a case into a per-unit network model and build Ybus
solvers   : Newton-Raphson, Fast Decoupled and DC load flow
results   : branch flows, losses and the Result_* tables
analysis  : one-call entry point that ties everything together
studies   : helper studies (load scaling, N-1 contingency)
"""

import os

# The matrices of a load flow are small (IEEE 300: 530 x 530).  Splitting them
# over many CPU cores costs more than it saves, so the linear algebra library
# is told to use one.  Must be set before NumPy is imported.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

from .case_io import Case, load_case, save_case
from .analysis import SolverOptions, run_load_flow, METHODS

__all__ = ["Case", "load_case", "save_case", "SolverOptions", "run_load_flow", "METHODS"]
