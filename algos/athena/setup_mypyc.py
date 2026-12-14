"""In-place mypyc compilation of the SimCore hot-path modules.

Run from algos/athena/:
    python3 setup_mypyc.py build_ext --inplace

This generates `sim/pathfinder.cpython-*.so` (and friends) alongside the
.py files. Python's import system prefers .so over .py, so normal imports
(`from sim.pathfinder import PathFinder`) transparently pick up the
compiled extension.

If you need to go back to pure-Python (e.g. for line-level debugging),
delete the .so files and the `build/` directory.
"""

from mypyc.build import mypycify
from setuptools import setup


TARGETS = [
    "sim/pathfinder.py",
    "sim/state.py",
    "sim/pysim.py",
    "sim/config.py",
]


setup(
    name="simcore_mypyc",
    ext_modules=mypycify(
        TARGETS,
        opt_level="3",
        strict_dunder_typing=False,
    ),
)
