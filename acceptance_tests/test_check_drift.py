"""Offline checks of sim/check_drift.py and sim/pv_inventory.py.

No IOC or network is needed. The ``qs-sim`` environment has no pytest, so the file also runs as a script,

    pixi run -e qs-sim python acceptance_tests/test_check_drift.py

and pytest collects the same functions where it is installed. The check itself (every PV the profile
needs, against what the sim serves) is ``pixi run sim-check-drift``.
"""

import ast
import os
import pathlib
import sys
import traceback

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("EPICS_CA_ADDR_LIST", "127.0.0.1")
os.environ.setdefault("EPICS_CA_AUTO_ADDR_LIST", "NO")

from sim import check_drift  # noqa: E402


class _Signal:
    def __init__(self, pvname, setpoint_pvname=None):
        self.pvname = pvname
        if setpoint_pvname is not None:
            self.setpoint_pvname = setpoint_pvname


class _Device:
    component_names = ("read_only", "written", "child")

    def __init__(self):
        self.read_only = _Signal("X:Sts-I")
        self.written = _Signal("X:Acquire_RBV", "X:Acquire")
        self.child = _Inner()


class _Inner:
    component_names = ("shared",)

    def __init__(self):
        self.shared = _Signal("X:Same", "X:Same")  # read and write PV are one: counted once


def test_the_walk_collects_the_write_pv_of_a_signal_that_has_one():
    pvs = check_drift._walk_pvs(_Device())
    assert pvs == {"X:Sts-I", "X:Acquire_RBV", "X:Acquire", "X:Same"}, pvs


def test_the_walk_of_an_ophyd_signal_with_a_write_pv_has_both():
    from ophyd import EpicsSignal, EpicsSignalRO

    pvs = check_drift._walk_pvs(EpicsSignal("T:rbv", write_pv="T:val", name="t"))
    assert pvs == {"T:rbv", "T:val"}, pvs
    assert check_drift._walk_pvs(EpicsSignalRO("T:ro", name="ro")) == {"T:ro"}


def test_the_entry_point_of_the_inventory_follows_the_generated_builder():
    source = (ROOT / "sim" / "pv_inventory.py").read_text()
    assert source.index('if __name__ == "__main__"') > source.index(check_drift._AUTOGEN_MARKER_END)
    tree = ast.parse(source)
    builders = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "build_inventory"]
    assert builders[-1].lineno > source[: source.index(check_drift._AUTOGEN_MARKER_START)].count("\n")


if __name__ == "__main__":
    failed = 0
    for name, func in sorted(globals().items()):
        if name.startswith("test_") and callable(func):
            try:
                func()
                print(f"PASS  {name}")
            except Exception:
                failed += 1
                print(f"FAIL  {name}")
                traceback.print_exc()
    sys.exit(1 if failed else 0)
