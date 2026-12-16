"""
sim/run_tests.py
-----------------
Acceptance test runner for the IOS sim stack.

Exercises the sim IOC with the same operations the real beamline profile
performs, verifying that:

  1. All device families connect (scaler, motors, shutters, EPU, PGM, mirrors,
     Vortex MCA, SPECS, Xspress3).
  2. The existing acceptance test passes: ``count([sclr], num=5)``.
  3. A short motor scan completes: ``scan([sclr], appes_x, 0, 1, 3)``.

Usage (requires the sim IOC to already be running, on a port that is not 5064)::

    IOS_SIM_CA_PORT=5864 python sim/run_tests.py

The tests write to PVs with the names of the real beamline's. Before anything is imported or created,
sim/qs/guard.py confines the process to 127.0.0.1 and the port of IOS_SIM_CA_PORT (which must be
set, and not 5064, where a real IOC answers), clears any CA or PVA gateway, and checks that the
simulation's sentinel PV answers: otherwise nothing runs.

Or via pixi::

    pixi run sim-test   # starts IOC + runs tests automatically

Exit code: 0 on all-pass, 1 on any failure.
"""

from __future__ import annotations

import os
import pathlib
import sys
import time
import logging

# Repo root on path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

# Confine the process to the simulation (loopback, its port, no gateway, its sentinel PV), then apply the
# service stubs, before any ophyd import or device
from sim.qs import guard  # noqa: E402

guard.enforce(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

# Set ophyd defaults before any device is instantiated
try:
    from ophyd.signal import EpicsSignalBase as _ESB
except ImportError:
    from ophyd import EpicsSignal as _ESB
_ESB.set_defaults(timeout=10, connection_timeout=10)

logging.basicConfig(
    level=logging.WARNING,
    format="%(asctime)s %(name)s %(levelname)s %(message)s",
)
log = logging.getLogger("ios.sim.tests")

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

passed: list[str] = []
failed: list[str] = []

def ok(name: str) -> None:
    passed.append(name)
    print(f"  PASS  {name}")

def fail(name: str, reason: str = "") -> None:
    failed.append(name)
    print(f"  FAIL  {name}{': ' + reason if reason else ''}")

def expect_near(name: str, got, want, tol=0.1) -> bool:
    try:
        if abs(float(got) - float(want)) <= tol:
            ok(name)
            return True
        else:
            fail(name, f"got {got}, expected ~{want}")
            return False
    except Exception as exc:
        fail(name, str(exc))
        return False

# ---------------------------------------------------------------------------
# Test 1: low-level CA connectivity (caproto sync client)
# ---------------------------------------------------------------------------

def test_ca_connectivity() -> None:
    print("\n── CA connectivity ─────────────────────────────────────────")
    from caproto.sync.client import read

    checks = [
        ("scaler.TP",        "XF:23ID2-ES{Sclr:1}.TP",               "float",  1.0),
        ("scaler.S2",        "XF:23ID2-ES{Sclr:1}.S2",               "any",    None),
        ("slt2.DMOV",        "XF:23ID2-OP{Slt:2-Ax:Y}Mtr.DMOV",     "int",    1),
        ("fe_shutter.Pos",   "XF:23ID-PPS{Sh:FE}Pos-Sts",            "any",    None),
        ("ring_curr",        "XF:23ID-SR{}I-I",                       "float",  400.0),
        ("epu1.gap.Pos-I",   "XF:23ID-ID{EPU:1-Ax:Gap}Pos-I",        "any",    None),
        ("pgm.energy-I",     "XF:23ID2-OP{Mono}Enrgy-I",             "float",  400.0),
        ("m1a.pit.MON",      "XF:23IDA-OP:1{Mir:1-Ax:Pit}Mtr_MON",  "any",    None),
        ("vortex.ACQG",      "XF:23ID2-ES{Vortex}mca1.ACQG",        "any",    None),
        ("specs.acquire",    "XF:23ID2-ES{SPECS}cam1:Acquire",       "any",    None),
        ("xs3.roi1.name",    "XF:23ID2-ES{Xsp:1}:MCA1ROI:1:Name",     "any",  None),
    ]

    for name, pvname, kind, expected in checks:
        try:
            r = read(pvname, timeout=5)
            data = r.data
            if kind == "float" and expected is not None:
                val = float(data[0]) if data is not None and len(data) > 0 else None
                expect_near(name, val, expected, tol=1.0)
            elif kind == "int" and expected is not None:
                val = int(data[0]) if data is not None and len(data) > 0 else None
                if val == int(expected):
                    ok(name)
                else:
                    fail(name, f"got {val}, expected {expected}")
            else:
                # Any non-None response is a pass
                if data is not None:
                    ok(name)
                else:
                    fail(name, "no data returned")
        except Exception as exc:
            fail(name, str(exc))

# ---------------------------------------------------------------------------
# Test 2: ophyd device connect
# ---------------------------------------------------------------------------

def test_ophyd_connect() -> None:
    print("\n── ophyd device connect ────────────────────────────────────")
    from ophyd import EpicsMotor, EpicsSignal

    devs = {
        "slt2":       EpicsMotor("XF:23ID2-OP{Slt:2-Ax:Y}Mtr",    name="slt2"),
        "appes_x":    EpicsMotor("XF:23ID2-ES{APPES:1-Ax:X}Mtr",  name="appes_x"),
        "ring_curr":  EpicsSignal("XF:23ID-SR{}I-I",                name="ring_curr"),
    }

    for name, dev in devs.items():
        try:
            status = dev.wait_for_connection(timeout=5)
            ok(f"ophyd.{name}")
        except Exception as exc:
            fail(f"ophyd.{name}", str(exc))

    return devs

# ---------------------------------------------------------------------------
# Test 3: existing acceptance test — count([sclr], num=5)
# ---------------------------------------------------------------------------

def test_count_sclr() -> None:
    print("\n── count([sclr], num=5)  [existing acceptance test] ────────")
    try:
        from ophyd import EpicsScaler as _Scaler

        sclr = _Scaler("XF:23ID2-ES{Sclr:1}", name="sclr")
        sclr.wait_for_connection(timeout=10)

        import bluesky
        from bluesky import RunEngine
        from bluesky.plans import count

        RE = RunEngine({})
        docs = []
        RE.subscribe(lambda name, doc: docs.append(name))

        RE(count([sclr], num=5))

        events = [d for d in docs if d == "event"]
        if len(events) == 5:
            ok("count([sclr], num=5) — 5 events")
        else:
            fail("count([sclr], num=5)", f"expected 5 events, got {len(events)}")
    except Exception as exc:
        fail("count([sclr], num=5)", str(exc))

# ---------------------------------------------------------------------------
# Test 4: motor scan smoke test — scan([sclr], appes_x, 0, 1, 3)
# ---------------------------------------------------------------------------

def test_motor_scan() -> None:
    print("\n── scan([sclr], appes_x, 0, 1, 3)  [smoke test] ───────────")
    try:
        from ophyd import EpicsMotor
        from ophyd import EpicsScaler as _Scaler

        sclr = _Scaler("XF:23ID2-ES{Sclr:1}", name="sclr")
        appes_x = EpicsMotor("XF:23ID2-ES{APPES:1-Ax:X}Mtr", name="appes_x")
        for dev in (sclr, appes_x):
            dev.wait_for_connection(timeout=10)

        from bluesky import RunEngine
        from bluesky.plans import scan

        RE = RunEngine({})
        docs = []
        RE.subscribe(lambda name, doc: docs.append(name))

        RE(scan([sclr], appes_x, 0, 1, 3))

        events = [d for d in docs if d == "event"]
        if len(events) == 3:
            ok("scan([sclr], appes_x, 0→1, 3pts) — 3 events")
        else:
            fail("scan([sclr], appes_x, 0→1, 3pts)",
                 f"expected 3 events, got {len(events)}")
    except Exception as exc:
        fail("scan motor", str(exc))

# ---------------------------------------------------------------------------
# Test 5: the Xspress3 stages, triggers, reads and unstages, and its file can be read
# ---------------------------------------------------------------------------

def test_xspress3() -> None:
    """Stage, trigger and read the profile's Xspress3 against the simulated IOC.

    The ROI totals follow the ROI windows, and the file that the run names is a link to the shared
    simulated file below IOS_SIM_DATA_DIR (the IOC must have been started with that variable).
    """
    print("\n── Xspress3: stage, trigger, read, unstage ─────────────────")
    import pathlib
    import tempfile

    data_dir = pathlib.Path(os.environ.get("IOS_SIM_DATA_DIR", ""))
    if not data_dir.is_dir():
        fail("xs3", "set IOS_SIM_DATA_DIR to the directory the IOC was started with")
        return
    try:
        from bluesky import RunEngine
        from bluesky.plans import count
        from ophyd import Component as Cpt
        from ophyd.areadetector import Xspress3Detector
        from nslsii.areadetector.xspress3 import (
            Xspress3HDF5Plugin,
            Xspress3Trigger,
            build_xspress3_class,
        )

        cls = build_xspress3_class(
            channel_numbers=(1,),
            mcaroi_numbers=(1, 2, 3, 4),
            image_data_key="data",
            xspress3_parent_classes=(Xspress3Detector, Xspress3Trigger),
            extra_class_members={
                "hdf5plugin": Cpt(
                    Xspress3HDF5Plugin, "HDF1:", name="h5p", root_path=str(data_dir.resolve()),
                    path_template=str(data_dir.resolve() / "%Y/%m/%d"), resource_kwargs={},
                ),
            },
        )
        xs3 = cls(prefix="XF:23ID2-ES{Xsp:1}:", name="xs3")
        xs3.wait_for_connection(timeout=10)
        for roi, (low, size) in {1: (400, 100), 2: (0, 10), 3: (900, 50), 4: (400, 100)}.items():
            roi_dev = getattr(xs3.channel01, f"mcaroi{roi:02d}")
            roi_dev.min_x.put(low)
            roi_dev.size_x.put(size)
        xs3.cam.acquire_time.put(0.2)
        for channel in xs3.iterate_channels():  # as startup/22-xspress3.py does
            channel.kind = "normal"
            for mcaroi in channel.iterate_mcarois():
                mcaroi.kind = "hinted"
                mcaroi.total_rbv.kind = "hinted"

        RE = RunEngine({})
        docs = []
        RE.subscribe(lambda name, doc: docs.append((name, doc)))
        RE(count([xs3], num=2))

        events = [doc for name, doc in docs if name == "event"]
        resources = [doc for name, doc in docs if name == "resource"]
        if len(events) == 2:
            ok("count([xs3], num=2) — 2 events")
        else:
            fail("count([xs3])", f"expected 2 events, got {len(events)}")
        totals = {k: v for k, v in events[-1]["data"].items() if "total_rbv" in k or "roi" in k.lower()}
        by_roi = [v for k, v in sorted(totals.items()) if isinstance(v, (int, float))]
        # ROI 1 and 4 cover the line at bin 450, ROI 2 (bins 0-10) and ROI 3 (900-950) do not
        if len(by_roi) == 4 and by_roi[0] > 10 * by_roi[1] and by_roi[0] > 10 * by_roi[2]:
            ok(f"the ROI totals follow the windows ({by_roi})")
        else:
            fail("xs3 ROI totals", f"{totals}")
        # the files that the resource documents of this run name (the directory may hold the links of earlier
        # runs, which prove nothing about this one)
        links = sorted({pathlib.Path(r["root"]) / r["resource_path"] for r in resources})
        shared = [p for p in data_dir.rglob("xspress3-sim.h5") if not p.is_symlink()]
        if resources and links and shared and all(p.is_symlink() and p.resolve() == shared[0].resolve() for p in links):
            ok(f"the run's file ({links[-1].name}) is a link to the shared file")
        else:
            fail("xs3 file", f"resources={len(resources)} links={links} shared={shared}")
            return
        import h5py

        with h5py.File(links[-1], "r") as handle:
            frame = handle["entry/instrument/detector/data"][0, 0, :]
        if frame.shape == (4096,) and frame.sum() > 0:
            ok("a frame of the file can be read (4096 bins)")
        else:
            fail("xs3 frame", f"shape {frame.shape} sum {frame.sum()}")
    except Exception as exc:
        fail("xs3", f"{type(exc).__name__}: {exc}")

# ---------------------------------------------------------------------------
# Test 6: a simulated shutter shows the labels that the profile's TwoButtonShutter waits for
# ---------------------------------------------------------------------------

def _profile_shutter_labels() -> dict:
    """open_val and close_val of TwoButtonShutter in startup/11-valves.py, read from the file (it is not
    run: it defines the real shutters too)."""
    import ast
    import pathlib

    path = pathlib.Path(__file__).resolve().parents[1] / "startup" / "11-valves.py"
    node = next(n for n in ast.parse(path.read_text()).body
                if isinstance(n, ast.ClassDef) and n.name == "TwoButtonShutter")
    return {t.id: ast.literal_eval(n.value) for n in node.body if isinstance(n, ast.Assign)
            for t in n.targets if isinstance(t, ast.Name) and t.id in ("open_val", "close_val")}


def test_shutter() -> None:
    print("\n── Shutter: the status after an open and a close  [profile labels] ──")
    try:
        from ophyd import EpicsSignal, EpicsSignalRO

        labels = _profile_shutter_labels()
        status = EpicsSignalRO("XF:23ID-PPS{Sh:FE}Pos-Sts", name="status", string=True)
        open_cmd = EpicsSignal("XF:23ID-PPS{Sh:FE}Cmd:Opn-Cmd", name="open_cmd")
        close_cmd = EpicsSignal("XF:23ID-PPS{Sh:FE}Cmd:Cls-Cmd", name="close_cmd")
        for signal in (status, open_cmd, close_cmd):
            signal.wait_for_connection(timeout=10)
        # TwoButtonShutter.set() waits for the status to read open_val after an open and close_val after a
        # close; the commands are the enum indexes 1 (Open) and 2 (Close)
        for name, command, wanted in (("Close", close_cmd, labels["close_val"]),
                                      ("Open", open_cmd, labels["open_val"])):
            command.put(1 if name == "Open" else 2, wait=True)
            time.sleep(0.5)
            if status.get() != wanted:
                fail(f"shutter {name}", f"status {status.get()!r}, the profile waits for {wanted!r}")
                return
        ok(f"fe_shutter: Close reads {labels['close_val']!r}, Open reads {labels['open_val']!r}")
    except Exception as exc:
        fail("shutter", f"{type(exc).__name__}: {exc}")

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> int:
    print("=" * 60)
    print("IOS Sim Acceptance Tests")
    print("=" * 60)

    test_ca_connectivity()
    test_ophyd_connect()
    test_count_sclr()
    test_motor_scan()
    test_xspress3()
    test_shutter()

    print(f"\n{'=' * 60}")
    print(f"Results: {len(passed)} passed, {len(failed)} failed")
    if failed:
        print("Failed:")
        for f in failed:
            print(f"  - {f}")
    print("=" * 60)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
