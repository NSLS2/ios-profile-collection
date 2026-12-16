"""Smoke test of a running mock Queueserver (see sim/qs/run-local.sh and the Ansible role).

It opens the environment, checks the plans that the group may run, queues one ``xas_edge_ascan`` and one
``xas_pd_ascan`` item with ``meta.xas`` (as the XAS experiment model builds them), runs them, and checks
that both completed, that the start document of each run carries the ``xas`` metadata, and that a plan
outside the allowlist is refused, and that a plan that names a device that is not simulated fails at once. With ``--documents`` (the file named by ``IOS_SIM_DOC_LOG``) it reads the
start, stop and resource documents the worker appended; with ``--data-dir`` (which needs ``--documents``) it
also checks that every file that a resource document of those runs names is a link to the shared simulated
file inside that directory, and that the Xspress3 scan made one.

    python sim/qs/smoke.py --url http://127.0.0.1:60612 --api-key KEY \
        --documents /tmp/ios-mock-qs/documents.jsonl --data-dir /tmp/ios-mock-qs/xspress3_data

Exit status 0: all checks passed.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys
import time

EDGE = dict(
    start=700, stop=702, velocity=1.0, deadband=8.0, e_align=709, epu_table=4, epu_offset=-0.2,
    m1b1_sp=386, au_mesh_pos=-130.2, sample_pos=266.7, diag3_pos=49,
    dwell_s=0.2, pfy_min_x=400, pfy_size_x=300, ipfy_min_x=100, ipfy_size_x=200,
)
PD = dict(
    start=700, stop=702, velocity=1.0, deadband=8.0, e_align=709, epu_table=4, epu_offset=-0.2,
    m1b1_sp=386, au_mesh_pos=-130.2, pd_diag3_pos=16.3, sample_out_x=90.0, dwell_s=0.2,
)
ALLOWED = {"xas_edge_ascan", "xas_pd_ascan", "XAS_scan", "PD_scan", "find_sample", "count", "mv"}


class Check:
    def __init__(self) -> None:
        self.failures: list[str] = []

    def __call__(self, ok: bool, what: str) -> None:
        print(("ok    " if ok else "FAIL  ") + what)
        if not ok:
            self.failures.append(what)


def documents(path: pathlib.Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def wait_for_history(RM, count: int, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = RM.status()
        if status["items_in_history"] >= count and status["manager_state"] == "idle":
            return
        time.sleep(1.0)
    raise TimeoutError(f"{count} plans were not finished in {timeout:.0f} s")


def _check_queue(RM, check: Check, timeout: float) -> None:
    """Open the environment, run one item of each XAS plan and try a plan outside the allowlist."""
    from bluesky_queueserver_api.comm_base import RequestFailedError

    if not RM.status()["worker_environment_exists"]:
        RM.environment_open()
        RM.wait_for_idle(timeout=timeout)
    allowed = set(RM.plans_allowed()["plans_allowed"])
    check(allowed == ALLOWED, f"the group may run exactly {sorted(ALLOWED)} (got {sorted(allowed)})")

    before = RM.status()["items_in_history"]
    for name, kwargs, repeat in (("xas_edge_ascan", EDGE, 1), ("xas_pd_ascan", PD, 2)):
        RM.item_add({
            "name": name, "item_type": "plan", "args": [], "kwargs": kwargs,
            "meta": {"xas": {"experiment_id": "smoke", "plan": name, "repeat": repeat}},
        })
    RM.queue_start()
    wait_for_history(RM, before + 2, timeout)
    for item in RM.history_get()["items"][before:]:
        result = item["result"]
        check(result.get("exit_status") == "completed", f"{item['name']} completed ({result.get('msg', '')[:80]})")

    try:
        RM.item_add({"name": "scan", "item_type": "plan", "args": [[], "x", 0, 1, 2]})
        check(False, "a plan outside the allowlist (scan) is refused")
    except RequestFailedError:
        check(True, "a plan outside the allowlist (scan) is refused")


def _check_unsimulated_devices(RM, check: Check, timeout: float = 90.0) -> None:
    """A plan that names a device that is not simulated fails at once; it does not stall the queue.

    The queueserver converts the names of devices that the group may use, so the name of a forbidden device
    stays a string and the plan fails when it starts. A stall would reach the timeout.
    """
    for device in ("specs", "vortex"):
        RM.queue_clear()
        RM.item_add({"name": "count", "item_type": "plan", "args": [[device]]})
        RM.queue_start()
        try:
            RM.wait_for_idle(timeout=timeout)
        except TimeoutError:
            check(False, f"count([{device}]) fails at once, as {device} is not simulated: it stalled the queue")
            return
        result = RM.history_get()["items"][-1].get("result", {})
        check(result.get("exit_status") == "failed",
              f"count([{device}]) fails at once, as {device} is not simulated ({result.get('exit_status')})")
    RM.queue_clear()


def _check_documents(path: pathlib.Path, check: Check) -> None:
    """The start and stop documents of the last two runs."""
    docs = documents(path)
    starts = [d["doc"] for d in docs if d["name"] == "start"][-2:]
    stops = [d["doc"] for d in docs if d["name"] == "stop"][-2:]
    check(len(starts) == 2 and len(stops) == 2, "two runs wrote start and stop documents")
    for start, stop in zip(starts, stops, strict=False):
        name = start.get("xas", {}).get("plan")
        check(start.get("plan_name") == name, f"run of {name}: start document has plan_name and meta.xas")
        check(stop.get("exit_status") == "success", f"run of {name}: exit status success")
        check(stop.get("num_events", {}).get("primary", 0) > 0, f"run of {name}: primary stream has events")
    check(starts[0].get("xas", {}).get("repeat") == 1 and starts[1].get("xas", {}).get("repeat") == 2,
          "meta.xas carries the repeat")


def _check_files(data_dir: pathlib.Path, docs: list[dict], check: Check) -> None:
    """The files that the resource documents of the last two runs name are links to the one shared file.

    Not every link in the directory: the state directory is reused, and the links of earlier runs prove
    nothing about these.
    """
    data_dir = data_dir.resolve()
    shared = (data_dir / ".shared" / "xspress3-sim.h5").resolve()
    starts = [d["doc"] for d in docs if d["name"] == "start"][-2:]
    uids = {start["uid"]: start.get("xas", {}).get("plan") for start in starts}
    resources = [d["doc"] for d in docs if d["name"] == "resource" and d["doc"].get("run_start") in uids]
    paths = [pathlib.Path(r["root"]) / r["resource_path"] for r in resources]
    ok = bool(paths) and all(
        p.is_symlink() and p.resolve() == shared and p.parent.resolve().is_relative_to(data_dir) for p in paths)
    check(ok, f"the files that the resources of the runs name ({len(paths)}) are links to the one shared file "
              f"in the data directory")
    by_run = {uid: [r for r in resources if r["run_start"] == uid] for uid in uids}
    check(all(by_run[uid] for uid, plan in uids.items() if plan == "xas_edge_ascan"),
          "the run of xas_edge_ascan has a resource document for its Xspress3 file")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--url", default="http://127.0.0.1:60612")
    parser.add_argument("--api-key", required=True)
    parser.add_argument("--documents", type=pathlib.Path)
    parser.add_argument("--data-dir", type=pathlib.Path)
    parser.add_argument("--timeout", type=float, default=240.0)
    args = parser.parse_args()
    if args.data_dir and not args.documents:
        parser.error("--data-dir needs --documents: the files to check are those that the resource documents name")

    from bluesky_queueserver_api.http import REManagerAPI

    check = Check()
    RM = REManagerAPI(http_server_uri=args.url)
    RM.set_authorization_key(api_key=args.api_key)
    try:
        _check_queue(RM, check, args.timeout)
        _check_unsimulated_devices(RM, check)  # last: it ends with a failed plan, which stops the queue
    finally:
        RM.close()
    if args.documents:
        _check_documents(args.documents, check)
    if args.data_dir:
        _check_files(args.data_dir, documents(args.documents), check)

    print("all checks passed" if not check.failures else f"{len(check.failures)} check(s) failed")
    return 1 if check.failures else 0


if __name__ == "__main__":
    sys.exit(main())
