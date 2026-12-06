# The plans wait for the real beamline to settle (bps.sleep: the mirror and the EPU, the valves, the end of a ramp), about a minute in
# xas_edge_ascan. With IOS_SIM_FLY_SPEEDUP above 1 the simulated mono's fly is shorter by that factor (sim/run_iocs.py); the waits
# are made as much shorter here, so that a development run ends soon. Without it (or at 1) nothing changes.
import os

import bluesky.plan_stubs as _bps

_speedup = max(float(os.environ.get("IOS_SIM_FLY_SPEEDUP", "1")), 1.0)
if _speedup > 1.0 and not getattr(_bps.sleep, "_sim_speedup", None):
    _real_sleep = _bps.sleep

    def _sleep(time):
        """`bps.sleep`, IOS_SIM_FLY_SPEEDUP times shorter."""
        return (yield from _real_sleep(time / _speedup))

    _sleep._sim_speedup = _speedup
    _bps.sleep = _sleep
