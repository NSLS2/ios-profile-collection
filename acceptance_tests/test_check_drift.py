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


def _report():
    report = check_drift.DriftReport()
    report.counts = dict.fromkeys(
        ("profile_pvs", "sim_pvs", "inventory_pvs", "missing_from_sim", "not_simulated", "extra_in_sim",
         "extra_in_sim_non_allowlisted", "inventory_missing", "inventory_extra"), 0)
    return report


def _main_with(module, argv, **replacements):
    saved = {name: getattr(module, name) for name in replacements}
    saved_argv = sys.argv
    try:
        for name, value in replacements.items():
            setattr(module, name, value)
        sys.argv = ["prog", *argv]
        return module.main()
    finally:
        sys.argv = saved_argv
        for name, value in saved.items():
            setattr(module, name, value)


def test_write_does_not_replace_the_inventory_when_a_device_file_failed_to_load():
    import tempfile

    report = _report()
    report.load_warnings = ["startup/10-optics.py: NameError: boom"]
    report.add_fail("load_failed", report.load_warnings[0])
    result = (report, {"only_device": {"X:PV"}}, set(), set())
    with tempfile.TemporaryDirectory() as tmp:
        inventory = pathlib.Path(tmp) / "pv_inventory.py"
        inventory.write_text("# the inventory as it was\n")
        code = _main_with(check_drift, ["--write", "--inv-path", str(inventory)], run_drift_check=lambda **kw: result)
        assert code == 1
        assert inventory.read_text() == "# the inventory as it was\n"  # not replaced, not even appended to


def test_write_still_repairs_drift_when_every_file_loaded():
    import tempfile

    report = _report()
    report.add_warn("inventory_missing", "X:PV")  # drift of the inventory is what --write is for
    result = (report, {"only_device": {"X:PV"}}, {"X:PV"}, {"X:PV"})
    with tempfile.TemporaryDirectory() as tmp:
        inventory = pathlib.Path(tmp) / "pv_inventory.py"
        inventory.write_text("# the inventory as it was\n")
        saved = check_drift._REPO
        try:
            check_drift._REPO = pathlib.Path(tmp)  # the message names the file relative to the repository
            _main_with(check_drift, ["--write", "--inv-path", str(inventory)], run_drift_check=lambda **kw: result)
        finally:
            check_drift._REPO = saved
        assert "'X:PV'" in inventory.read_text()


def test_the_happi_check_fails_when_a_profile_file_failed_to_load():
    import tempfile

    from sim import check_happi

    clean = {"match": ["a"], "differs": {}, "profile_only": [], "happi_only": [], "happi_errors": {},
             "not_served": {}, "profile_load_warnings": []}
    with tempfile.TemporaryDirectory() as tmp:
        database = pathlib.Path(tmp) / "happi_db.json"
        database.write_text("{}")
        assert _main_with(check_happi, ["--happi", str(database)], compare=lambda path: dict(clean)) == 0
        broken = dict(clean, profile_load_warnings=["startup/10-optics.py: NameError: boom"])
        assert _main_with(check_happi, ["--happi", str(database)], compare=lambda path: broken) == 1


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
