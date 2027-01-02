"""Run optional FPDB probes with their own interpreter and without coverage hooks."""

import os
import sys


def fpdb_python(source_variable: str = "FPDB_SOURCE") -> str:
    if source_variable == "FPDB_COMPAT_SOURCE":
        return os.environ.get("FPDB_COMPAT_PYTHON", sys.executable)
    return os.environ.get("FPDB_PYTHON", sys.executable)


def fpdb_environment() -> dict[str, str]:
    # FPDB is a separate checkout with its own coverage configuration.
    env = {key: value for key, value in os.environ.items() if not key.startswith(("COV_CORE_", "COVERAGE_"))}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env
