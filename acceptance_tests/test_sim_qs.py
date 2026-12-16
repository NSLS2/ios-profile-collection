"""Offline checks of the mock Queueserver's pieces (sim/qs/) and the simulated Xspress3 file.

No IOC, Queueserver or network is needed. The ``qs-sim`` environment has no pytest, so the file also runs as
a script,

    pixi run -e qs-sim python acceptance_tests/test_sim_qs.py

and pytest collects the same functions where it is installed. The end-to-end check against a running mock is
sim/qs/smoke.py.
"""

import contextlib
import io
import os
import pathlib
import runpy
import sys
import tempfile
import traceback

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sim.qs import guard, make_startup_dir  # noqa: E402


def raises(exc, func, *args):
    try:
        func(*args)
    except exc as error:
        return error
    raise AssertionError(f"{func.__name__} did not raise {exc.__name__}")


def test_the_ca_port_must_be_set_and_not_the_default():
    assert guard.ca_port_from_environment({"IOS_SIM_CA_PORT": "5864"}) == 5864
    raises(guard.SimGuardError, guard.ca_port_from_environment, {})
    raises(guard.SimGuardError, guard.ca_port_from_environment, {"IOS_SIM_CA_PORT": "abc"})
    assert "default" in str(raises(guard.SimGuardError, guard.ca_port_from_environment, {"IOS_SIM_CA_PORT": "5064"}))
    raises(guard.SimGuardError, guard.ca_port_from_environment, {"IOS_SIM_CA_PORT": "80"})


def test_the_environment_reaches_only_the_loopback_address():
    env = guard.loopback_environment(5864)
    assert env["EPICS_CA_ADDR_LIST"] == "127.0.0.1" and env["EPICS_CA_AUTO_ADDR_LIST"] == "NO"
    assert env["EPICS_PVA_ADDR_LIST"] == "127.0.0.1" and env["EPICS_PVA_AUTO_ADDR_LIST"] == "NO"
    assert env["EPICS_CA_SERVER_PORT"] == "5864" and env["EPICS_CA_REPEATER_PORT"] == "5865"
    assert env["EPICS_CA_NAME_SERVERS"] == "" and env["EPICS_PVA_NAME_SERVERS"] == ""


def test_a_string_pv_arrives_as_text_whatever_its_form():
    assert guard._as_text([b"ios-sim"]) == "ios-sim"
    assert guard._as_text(["ios-sim"]) == "ios-sim"
    assert guard._as_text(list(b"ios-sim") + [0, 0]) == "ios-sim"


def test_the_guard_refuses_when_the_simulated_ioc_does_not_answer():
    saved = {k: os.environ.get(k) for k in ("EPICS_CA_ADDR_LIST", "EPICS_CA_AUTO_ADDR_LIST", "EPICS_CA_SERVER_PORT")}
    os.environ.update(EPICS_CA_ADDR_LIST="127.0.0.1", EPICS_CA_AUTO_ADDR_LIST="NO", EPICS_CA_SERVER_PORT="59999")
    try:
        error = raises(guard.SimGuardError, guard.check_sentinel, 1.0)
        assert "IOS-SIM:Sentinel" in str(error)
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def test_the_startup_directory_has_the_guard_first_and_the_sim_files_last():
    with tempfile.TemporaryDirectory() as tmp:
        names = make_startup_dir.make_startup_dir(pathlib.Path(tmp))
        assert names[0] == "00-00-sim-guard.py" and names[-4:] == ["zz-sim-paths.py", "zz-sim-speedup.py", "zz-tiled-writer.py", "zz-xs3-trigger.py"]
        assert "47-IOS_gui.py" not in names and "00-startup.py" in names and "99-xas-edge-plans.py" in names
        assert (pathlib.Path(tmp) / "00-startup.py").is_symlink()
        assert (pathlib.Path(tmp) / "user_group_permissions.yaml").is_file()
        # the profile itself is linked, not copied
        assert (pathlib.Path(tmp) / "99-xas-edge-plans.py").resolve() == ROOT / "startup" / "99-xas-edge-plans.py"


def test_the_permissions_allow_exactly_the_plans_of_the_model_and_two_diagnostics():
    import yaml

    groups = yaml.safe_load((ROOT / "sim" / "qs" / "user_group_permissions.yaml").read_text())["user_groups"]
    assert set(groups["primary"]["allowed_plans"]) == {
        "xas_edge_ascan", "xas_pd_ascan", "XAS_scan", "PD_scan", "find_sample", "count", "mv",
    }
    assert all(not name.startswith(":") for name in groups["primary"]["allowed_plans"])


def test_the_shared_xspress3_file_is_small_and_readable_as_the_handler_reads_it():
    import h5py
    import numpy as np

    from sim.pvgroups import xspress3

    with tempfile.TemporaryDirectory() as tmp:
        path = xspress3.ensure_shared_file(pathlib.Path(tmp), frames=1024)
        assert path.stat().st_size < 2_000_000
        with h5py.File(path, "r") as handle:
            data = handle[xspress3.DATASET]
            assert data.shape == (1024, 1, xspress3.N_BINS)
            assert np.array_equal(data[0, 0, :], data[1023, 0, :])  # one spectrum in every frame
            assert data[0, 0, 440:460].sum() > data[0, 0, 0:20].sum()  # with its line at bin 450
        assert xspress3.ensure_shared_file(pathlib.Path(tmp), frames=1024) == path  # not written again


def test_the_xspress3_serves_the_names_of_the_profiles_class_and_only_below_the_data_directory():
    from sim.pvgroups import xspress3

    names = {p.name for p in xspress3.needed_pvs()}
    for pv in ("det1:Acquire_RBV", "MCA1ROI:1:Name", "MCA1ROI:4:MinX", "HDF1:FilePath_RBV", "HDF1:Capture_RBV"):
        assert xspress3.PREFIX + pv in names, pv
    with tempfile.TemporaryDirectory() as tmp:
        directory = pathlib.Path(tmp).resolve()
        assert xspress3._inside(directory, directory / "2026" / "11" / "x.h5")
        assert not xspress3._inside(directory, pathlib.Path("/nsls2/data/ios/legacy/xspress3_data/2026"))
        assert not xspress3._inside(directory, directory / ".." / "elsewhere")


def test_the_shared_file_is_not_made_outside_the_data_directory_through_a_symlink():
    from sim.pvgroups import xspress3

    with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as elsewhere:
        data = pathlib.Path(tmp)
        outside = pathlib.Path(elsewhere)
        (data / ".shared").symlink_to(outside, target_is_directory=True)  # the directory is a link to another
        error = raises(ValueError, xspress3.ensure_shared_file, data, 64)
        assert "outside the data directory" in str(error)
        assert list(outside.iterdir()) == []  # nothing was created there
    with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as elsewhere:
        data = pathlib.Path(tmp)
        target = pathlib.Path(elsewhere) / "other.h5"
        target.write_bytes(b"not mine")
        (data / ".shared").mkdir()
        (data / ".shared" / xspress3.SHARED_NAME).symlink_to(target)  # and so is the file
        raises(ValueError, xspress3.ensure_shared_file, data, 64)
        assert target.read_bytes() == b"not mine"  # not truncated


def test_a_shared_file_with_fewer_than_256_frames_can_be_made():
    import h5py

    from sim.pvgroups import xspress3

    with tempfile.TemporaryDirectory() as tmp:
        path = xspress3.ensure_shared_file(pathlib.Path(tmp), frames=64)  # the chunk is 256 frames otherwise
        with h5py.File(path, "r") as handle:
            assert handle[xspress3.DATASET].shape == (64, 1, xspress3.N_BINS)


def _run_tests_with(extra, drop=()):
    """Run sim/run_tests.py and return its exit status, stdout and stderr.

    The output goes to files, not pipes: a Channel Access client may start a caRepeater that outlives it and
    keeps the pipes open, and then ``communicate`` waits for it (on a CI runner it did, until the timeout).
    """
    import subprocess
    import types

    env = {k: v for k, v in os.environ.items() if k not in drop}
    env.update(extra)
    with tempfile.TemporaryFile("w+") as out, tempfile.TemporaryFile("w+") as err:
        done = subprocess.run([sys.executable, str(ROOT / "sim" / "run_tests.py")], cwd=ROOT, env=env,
                              stdin=subprocess.DEVNULL, stdout=out, stderr=err, timeout=120, start_new_session=True)
        out.seek(0)
        err.seek(0)
        return types.SimpleNamespace(returncode=done.returncode, stdout=out.read(), stderr=err.read())


def test_the_test_runner_refuses_to_run_unless_the_simulation_answers_on_its_own_port():
    # it writes to PVs with production names: no port, the port of the real IOCs, or a port where nothing
    # answers with the sentinel (with a gateway in the environment, as on a beamline workstation) all stop it
    # before any device exists
    done = _run_tests_with({}, drop=("IOS_SIM_CA_PORT",))
    assert done.returncode != 0 and "IOS_SIM_CA_PORT" in done.stderr, done.stderr[-400:]
    done = _run_tests_with({"IOS_SIM_CA_PORT": "5064"})
    assert done.returncode != 0 and "default" in done.stderr, done.stderr[-400:]
    done = _run_tests_with({"IOS_SIM_CA_PORT": "59998", "EPICS_CA_NAME_SERVERS": "gateway.example:5064",
                            "EPICS_CA_ADDR_LIST": "10.1.2.3"})
    assert done.returncode != 0 and "IOS-SIM:Sentinel" in done.stderr, done.stderr[-400:]
    assert "Results:" not in done.stdout  # no test ran


def test_the_test_runner_is_confined_before_it_imports_ophyd():
    import ast

    tree = ast.parse((ROOT / "sim" / "run_tests.py").read_text())
    guarded = imported = None
    for number, node in enumerate(tree.body):
        text = ast.dump(node)
        if guarded is None and "enforce" in text and "guard" in text:
            guarded = number
        if imported is None and isinstance(node, (ast.Import, ast.ImportFrom, ast.Try)) and "ophyd" in text:
            imported = number
    assert guarded is not None and imported is not None and guarded < imported, (guarded, imported)


def test_only_the_guard_and_the_offline_walk_set_the_address_lists_of_a_client():
    allowed = {"guard.py", "check_drift.py"}  # the walk of the profile's devices connects to nothing
    for path in (ROOT / "sim").rglob("*.py"):
        text = path.read_text()
        if path.name not in allowed and ('setdefault("EPICS_CA_ADDR_LIST"' in text or "setdefault('EPICS_CA_ADDR_LIST'" in text):
            raise AssertionError(f"{path.relative_to(ROOT)} lets a variable of the shell decide where its clients connect")


def _fake_repository(tmp):
    root = pathlib.Path(tmp)
    (root / "startup").mkdir()
    (root / "sim" / "qs").mkdir(parents=True)
    for name in ("10-optics.py", "11-valves.py", "helper.py"):
        (root / "startup" / name).write_text(f"# {name}\n")
    for name in ("00-00-sim-guard.py", "zz-sim-paths.py", "zz-xs3-trigger.py", "zz-sim-speedup.py", "zz-tiled-writer.py"):
        (root / "sim" / "qs" / name).write_text(f"# {name}\n")
    (root / "sim" / "qs" / "user_group_permissions.yaml").write_text("user_groups: {}\n")
    return root


def _snapshot(root):
    return {str(p.relative_to(root)): (p.is_symlink(), p.read_text() if p.is_file() and not p.is_symlink() else "")
            for p in sorted(root.rglob("*"))}


def test_the_startup_directory_is_never_made_in_the_directories_of_the_sources():
    with tempfile.TemporaryDirectory() as tmp:
        root = _fake_repository(tmp)
        before = _snapshot(root)
        for source_directory in (root / "startup", root / "sim" / "qs"):
            raises(ValueError, make_startup_dir.make_startup_dir, source_directory, root)
        assert _snapshot(root) == before  # no source file deleted, replaced by a link to itself, or added


def test_a_file_that_is_not_a_link_is_not_replaced_in_the_startup_directory():
    with tempfile.TemporaryDirectory() as tmp:
        root = _fake_repository(tmp)
        target = root / "state" / "startup"
        target.mkdir(parents=True)
        (target / "10-optics.py").write_text("# somebody's own file\n")
        (target / "mine.py").write_text("# and another\n")
        before = _snapshot(target)
        raises(ValueError, make_startup_dir.make_startup_dir, target, root)
        assert _snapshot(target) == before
        (target / "10-optics.py").unlink()
        names = make_startup_dir.make_startup_dir(target, root)  # the rest is refreshed, and a stray link of ours goes
        assert "10-optics.py" in names and (target / "mine.py").read_text() == "# and another\n"


def test_the_devices_that_are_not_simulated_are_forbidden_with_their_subdevices_and_the_rest_stay():
    import copy

    import yaml
    from bluesky_queueserver.manager import profile_ops

    tree = {
        "sclr": {"is_readable": True},
        "xs3": {"is_readable": True, "components": {"cam": {"is_readable": True}}},
        "specs": {"is_readable": True, "components": {"cam": {"is_readable": True, "components": {"acquire": {}}}}},
        "vortex": {"is_readable": True, "components": {"mca": {"is_readable": True}}},
        "vortex_x": {"is_motor": True},  # the motor of the Vortex is simulated
        "specs_not_a_subdevice": {"is_readable": True},  # only specs and what is below it
    }

    def allowed_names(devices, prefix=""):
        names = []
        for name, parameters in devices.items():
            if not parameters.get("excluded"):
                names.append(prefix + name)
            names += allowed_names(parameters.get("components", {}), prefix + name + ".")
        return names

    groups = yaml.safe_load((ROOT / "sim" / "qs" / "user_group_permissions.yaml").read_text())["user_groups"]
    primary = groups["primary"]
    selected = profile_ops._filter_device_tree(  # the queueserver's own filter, as it applies the file
        copy.deepcopy(tree), primary["allowed_devices"], primary["forbidden_devices"])
    names = set(allowed_names(selected))
    assert {"sclr", "xs3", "xs3.cam", "vortex_x", "specs_not_a_subdevice"} <= names, names
    assert not names & {"specs", "specs.cam", "specs.cam.acquire", "vortex", "vortex.mca"}, names
    assert groups["root"]["forbidden_devices"] == [None]  # the queueserver requires every device for root


def _documents(data_dir, root, paths):
    """The start documents of two runs (edge and photodiode) and a resource document for each path."""
    docs = [{"name": "start", "doc": {"uid": "edge", "xas": {"plan": "xas_edge_ascan"}}},
            {"name": "start", "doc": {"uid": "pd", "xas": {"plan": "xas_pd_ascan"}}}]
    docs += [{"name": "resource", "doc": {"run_start": "edge", "root": str(root), "resource_path": path}}
             for path in paths]
    return docs


def test_the_smoke_test_checks_the_files_of_the_runs_and_not_the_links_that_are_left_over():
    from sim.pvgroups import xspress3
    from sim.qs import smoke

    def verdict(data_dir, docs):
        check = smoke.Check()
        with contextlib.redirect_stdout(io.StringIO()):  # the checks print ok/FAIL: not a failure of this test
            smoke._check_files(data_dir, docs, check)
        return check.failures

    with tempfile.TemporaryDirectory() as tmp:
        data = pathlib.Path(tmp).resolve()
        shared = xspress3.ensure_shared_file(data, frames=64)
        (data / "2026" / "12" / "15").mkdir(parents=True)
        (data / "2026" / "12" / "15" / "stale_000000.h5").symlink_to(shared)  # a link of an earlier run
        # this run's resource names a file that was not made, while the old link is there: not enough
        assert verdict(data, _documents(data, data, ["2026/12/16/new_000000.h5"])), "a missing file passed"
        # no resource document at all for the edge scan, with the old link there: not enough either
        assert verdict(data, _documents(data, data, [])), "no resource passed"
        # the file of this run is a link to the shared one: enough
        (data / "2026" / "12" / "16").mkdir()
        (data / "2026" / "12" / "16" / "new_000000.h5").symlink_to(shared)
        assert verdict(data, _documents(data, data, ["2026/12/16/new_000000.h5"])) == []
        # a link to something else, or outside the data directory, is refused
        other = data / "other.h5"
        other.write_bytes(b"x")
        (data / "2026" / "12" / "16" / "wrong_000000.h5").symlink_to(other)
        assert verdict(data, _documents(data, data, ["2026/12/16/wrong_000000.h5"]))
        with tempfile.TemporaryDirectory() as elsewhere:
            outside = pathlib.Path(elsewhere).resolve()
            (outside / "x_000000.h5").symlink_to(shared)
            assert verdict(data, _documents(data, outside, ["x_000000.h5"]))


def test_the_profiles_zmq_publisher_publishes_nothing_unless_a_proxy_for_the_simulation_is_named():
    import bluesky.callbacks.zmq as zmq_callbacks

    from sim.externals import stubs

    real = zmq_callbacks.Publisher
    saved_env = os.environ.pop("IOS_SIM_ZMQ_PROXY", None)
    try:
        stubs._stub_zmq_publisher()
        publisher = zmq_callbacks.Publisher("localhost:5577")  # as startup/00-startup.py asks for it
        assert not isinstance(publisher, real)  # nothing that can connect to the beamline's proxy
        assert publisher("start", {"uid": "x"}) is None
        assert not [name for name in dir(publisher) if "socket" in name.lower()]
        stubs._stub_zmq_publisher()  # applied twice (the guard and the test runner both do): still the stub
        assert not isinstance(zmq_callbacks.Publisher("localhost:5577"), real)
        # a proxy named for the simulation is used, wherever the profile points; the beamline's port is refused
        zmq_callbacks.Publisher = real
        os.environ["IOS_SIM_ZMQ_PROXY"] = "127.0.0.1:59977"
        stubs._stub_zmq_publisher()
        named = zmq_callbacks.Publisher("localhost:5577")
        try:
            assert isinstance(named, real)
            assert "59977" in repr(getattr(named, "_address", getattr(named, "address", "59977")))
        finally:
            getattr(named, "close", lambda: None)()
        for bad in ("localhost:5577", "xf23id-ca.nsls2.bnl.local:59977", "127.0.0.1:abc"):
            os.environ["IOS_SIM_ZMQ_PROXY"] = bad
            raises(ValueError, stubs._stub_zmq_publisher)
    finally:
        zmq_callbacks.Publisher = real
        if hasattr(zmq_callbacks, "_ios_sim_real_publisher"):
            del zmq_callbacks._ios_sim_real_publisher
        os.environ.pop("IOS_SIM_ZMQ_PROXY", None)
        if saved_env is not None:
            os.environ["IOS_SIM_ZMQ_PROXY"] = saved_env


# Every service that startup/ names, and the stub of sim/externals/stubs.py that keeps a simulated run away from it
KNOWN_SERVICES = {
    "xf23id2-ios-redis1.nsls2.bnl.gov": "_patch_configure_base",  # the Redis of nslsii.configure_base
    "localhost:5577": "_stub_zmq_publisher",  # the port of the beamline's bluesky-0MQ-proxy
    "xf23id-ca.nsls2.bnl.local": "_stub_amostra",  # the amostra server
}


def test_every_service_that_the_profile_names_is_stubbed():
    import re

    from sim.externals import stubs

    pattern = re.compile(r"""[\w.-]+\.(?:bnl\.(?:gov|local))|localhost:\d+|https?://[^\s'")]+""")
    found = {}
    for path in sorted((ROOT / "startup").glob("[0-9]*.py")):
        for number, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
            for match in pattern.finditer(line.split("#", 1)[0]):  # not a comment
                found.setdefault(match.group(0), f"{path.name}:{number}")
    unknown = {name: where for name, where in found.items() if name not in KNOWN_SERVICES}
    assert not unknown, (
        f"startup/ names a service that the simulation does not keep a run away from: {unknown}. Stub it in "
        "sim/externals/stubs.py (apply_all) and add it to KNOWN_SERVICES here."
    )
    for name, stub in KNOWN_SERVICES.items():
        assert hasattr(stubs, stub), f"the stub {stub} of {name} is gone"


class _FakeCounter:
    """The image counter of a detector: a readback that can be read and subscribed to."""

    def __init__(self, value=5):
        self.value, self.subs = value, []

    def get(self):
        return self.value

    def subscribe(self, callback, run=True):
        self.subs.append(callback)
        if run:
            callback(value=self.value)

    def clear_sub(self, callback):
        if callback in self.subs:
            self.subs.remove(callback)

    def advance(self):
        self.value += 1
        for callback in list(self.subs):
            callback(value=self.value)


def _fake_detector():
    from types import SimpleNamespace

    from ophyd.status import Status

    detector = SimpleNamespace(cam=SimpleNamespace(array_counter=_FakeCounter()), _acquire_status=None)

    def trigger():
        detector._acquire_status = Status()
        return detector._acquire_status

    detector.trigger = trigger
    return detector


def test_a_trigger_finishes_on_the_image_counter_when_the_readback_edge_is_missed():
    from sim.qs.xs3_trigger import install

    detector = _fake_detector()
    install(detector, grace=0.05)
    status = detector.trigger()
    assert not status.done
    detector.cam.array_counter.advance()  # the acquisition ended; the 1 -> 0 of the readback never comes
    assert not status.done  # the readback has its grace first
    assert status.wait(timeout=2) is None and status.done and status.success
    assert detector._acquire_status is None  # nslsii's callback has nothing left to finish twice
    assert detector.cam.array_counter.subs == []


def test_a_trigger_that_the_readback_finishes_in_time_is_left_alone():
    import time

    from sim.qs.xs3_trigger import install

    detector = _fake_detector()
    install(detector, grace=0.05)
    status = detector.trigger()
    detector.cam.array_counter.advance()  # the counter moves just before the edge, as usual
    status.set_finished()  # nslsii's callback saw the edge
    time.sleep(0.2)  # the grace passes: nothing happens, nothing raises
    assert status.done and status.success
    assert detector.cam.array_counter.subs == []


def test_a_trigger_does_not_finish_before_the_counter_moves():
    import time

    from sim.qs.xs3_trigger import install

    detector = _fake_detector()
    install(detector, grace=0.05)
    status = detector.trigger()
    time.sleep(0.2)
    assert not status.done
    assert len(detector.cam.array_counter.subs) == 1


def test_the_trigger_writes_with_put_completion_and_finishes_from_it():
    from types import SimpleNamespace

    from ophyd.status import Status

    from sim.qs.xs3_trigger import install_put_completion

    calls = []

    class FakeAcquire:
        def put(self, value, **kwargs):
            calls.append((value, kwargs))

    detector = SimpleNamespace(cam=SimpleNamespace(acquire=FakeAcquire()), _acquire_status=Status())
    status = detector._acquire_status
    install_put_completion(detector)
    detector.cam.acquire.put(1, wait=False)  # what nslsii's trigger does
    value, kwargs = calls[-1]
    assert value == 1 and kwargs["use_complete"] is True and "wait" in kwargs
    assert not status.done
    kwargs["callback"]()  # the IOC's reply: the acquisition has ended, and the readback edge was not seen
    assert status.done and status.success and detector._acquire_status is None
    # another kind of write is passed on as it is
    detector.cam.acquire.put(0)
    assert calls[-1] == (0, {})
    # and a status that the edge finished first is left alone
    detector._acquire_status = Status()
    first = detector._acquire_status
    detector.cam.acquire.put(1, wait=False)
    first.set_finished()
    calls[-1][1]["callback"]()  # must not raise


def test_a_trigger_that_ended_before_it_returns_still_returns_its_status():
    from types import SimpleNamespace

    from ophyd.status import Status

    from sim.qs.xs3_trigger import install_put_completion

    calls = []

    class FakeAcquire:
        def put(self, value, **kwargs):
            calls.append(kwargs)
            if "callback" in kwargs:
                kwargs["callback"]()  # the acquisition is over before the write returns

    detector = SimpleNamespace(cam=SimpleNamespace(acquire=FakeAcquire()), _acquire_status=None)

    def new_acquire_status():
        return Status()

    detector.new_acquire_status = new_acquire_status

    def trigger():  # nslsii's, in short
        detector._acquire_status = detector.new_acquire_status()
        detector.cam.acquire.put(1, wait=False)
        return detector._acquire_status

    detector.trigger = trigger
    install_put_completion(detector)
    status = detector.trigger()
    assert status is not None and status.done and status.success
    assert detector._acquire_status is None
    install_put_completion(detector)  # a second install does not wrap again
    assert detector.trigger() is not None


def test_the_readback_edge_of_nslsiis_trigger_is_switched_off_when_put_completion_is_used():
    from types import SimpleNamespace

    from sim.qs.xs3_trigger import _ignore_the_edge, install_put_completion

    def make():
        detector = SimpleNamespace(cam=SimpleNamespace(acquire=SimpleNamespace(put=lambda *a, **k: None)))
        detector._acquire_changed = lambda value=None, old_value=None, **kw: calls.append((old_value, value))
        return detector

    calls = []
    detector = make()
    install_put_completion(detector)
    assert detector._acquire_changed is _ignore_the_edge
    detector._acquire_changed(value=0, old_value=1)
    assert calls == []  # the edge no longer finishes anything

    kept = make()
    original = kept._acquire_changed
    install_put_completion(kept, keep_edge=True)
    assert kept._acquire_changed is original


def test_the_waits_of_the_plans_are_as_much_shorter_as_the_speedup_says_and_unchanged_without_it():
    import runpy

    import bluesky.plan_stubs as bps

    original = bps.sleep
    saved = os.environ.get("IOS_SIM_FLY_SPEEDUP")

    def wait_of(seconds):
        return next(bps.sleep(seconds)).args[0]

    try:
        os.environ["IOS_SIM_FLY_SPEEDUP"] = "1"
        runpy.run_path(str(ROOT / "sim" / "qs" / "zz-sim-speedup.py"))
        assert bps.sleep is original and wait_of(30) == 30
        os.environ["IOS_SIM_FLY_SPEEDUP"] = "10"
        runpy.run_path(str(ROOT / "sim" / "qs" / "zz-sim-speedup.py"))
        assert wait_of(30) == 3
        runpy.run_path(str(ROOT / "sim" / "qs" / "zz-sim-speedup.py"))  # loading it twice does not shorten the waits twice
        assert wait_of(30) == 3
    finally:
        bps.sleep = original
        if saved is None:
            os.environ.pop("IOS_SIM_FLY_SPEEDUP", None)
        else:
            os.environ["IOS_SIM_FLY_SPEEDUP"] = saved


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
