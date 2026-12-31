"""Research Atlas — Non-destructive scientific workspace & cross-agent knowledge index."""

import os

# Prevent OpenBLAS / OMP from pre-committing ~740 MB of Windows pagefile virtual memory per helper/server process
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")
os.environ.setdefault("NUMEXPR_NUM_THREADS", "1")

__version__ = "0.1.0"
__all__ = ["__version__"]
