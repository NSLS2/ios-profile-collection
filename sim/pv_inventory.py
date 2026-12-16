"""
sim/pv_inventory.py
-------------------
Walk every ophyd Device defined in the IOS profile collection and collect the
exact set of EPICS PV names that ophyd will request at runtime.  No real EPICS
connections are made — the walk is purely structural.

This module also provides ``get_pv_types()``, which is the function referenced
by the ``pvs`` pixi task::

    pixi run pvs
    # expands to: ipython --profile-dir=. -c 'get_pv_types(); exit()'

Usage (standalone, without the full profile loaded)::

    python sim/pv_inventory.py

Usage from inside an IPython profile session::

    get_pv_types()          # prints a table
    inv = build_inventory() # returns the full dict
"""

from __future__ import annotations

import sys
import os
import types
import importlib.util
from pathlib import Path
from typing import Dict, List, Tuple

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

# ophyd fields that every EpicsMotor subscribes to.  This list is derived from
# ophyd.epics_motor.EpicsMotor's component definitions and covers every PV
# suffix the motor record device requests.
MOTOR_RECORD_SUFFIXES: Tuple[str, ...] = (
    ".VAL",
    ".RBV",
    ".DMOV",
    ".MOVN",
    ".STOP",
    ".SET",
    ".EGU",
    ".DESC",
    ".VELO",
    ".VMAX",
    ".ACCL",
    ".MRES",
    ".RRBV",
    ".RVAL",
    ".STUP",
    ".SPMG",
    ".HLM",
    ".LLM",
    ".HLS",
    ".LLS",
    ".RDBD",
    ".TWF",
    ".TWR",
    ".TWV",
    ".HOMF",
    ".HOMR",
    ".CNEN",
    ".DIR",
    ".OFF",
    ".DHLM",
    ".DLLM",
    ".DVAL",
    ".TDIR",
    ".MIP",
    ".MSTA",
    ".ATHM",
    ".JOGF",
    ".JOGR",
    ".HVEL",
    ".SBAS",
    ".BACC",
    ".ERES",
    ".RRES",
    ".RCNT",
    ".RTRY",
    ".MISS",
    ".UREV",
    ".LOLO",
    ".HIHI",
    ".LOW",
    ".HIGH",
    ".UEIP",
    ".URIP",
    ".SPDB",
    ".PREC",
)

# SynApps scaler-record fields for a single channel index.
def _scaler_channel_suffixes(n: int) -> List[str]:
    return [f".S{n}", f".NM{n}", f".PR{n}", f".G{n}"]

SCALER_TOP_SUFFIXES: Tuple[str, ...] = (
    ".CNT",
    ".CONT",
    ".DLY",
    ".DLY1",
    ".T",
    ".FREQ",
    ".TP",
    ".TP1",
    ".RATE",
    ".RAT1",
    ".EGU",
    "_calc5.VAL",  # norm_ch4 signal
)


# ---------------------------------------------------------------------------
# Core walk: collect (pvname, type_hint) from a Device without connecting
# ---------------------------------------------------------------------------

def _walk_device(device) -> List[Tuple[str, str]]:
    """Recursively walk an ophyd Device and yield (pvname, kind) pairs.

    Works on already-instantiated devices; does NOT connect to EPICS.
    ``kind`` is a rough category string for display purposes.
    """
    results: List[Tuple[str, str]] = []
    # ophyd stores the component instances under the same attr names
    for attr in device.component_names:
        try:
            child = getattr(device, attr)
        except Exception:
            continue
        cls_name = type(child).__name__
        if hasattr(child, "pvname"):
            # It's a signal — has a single PV name
            results.append((child.pvname, cls_name))
        elif hasattr(child, "component_names"):
            # It's a sub-Device — recurse
            results.extend(_walk_device(child))
    return results


def _motor_pvs(prefix: str) -> List[Tuple[str, str]]:
    """Return the full motor-record PV list for an EpicsMotor at *prefix*."""
    return [(prefix + suf, "MotorField") for suf in MOTOR_RECORD_SUFFIXES]


def _scaler_pvs(prefix: str, n_channels: int = 32) -> List[Tuple[str, str]]:
    """Return all scaler-record PV names for a DodgyEpicsScaler at *prefix*."""
    pvs: List[Tuple[str, str]] = []
    for suf in SCALER_TOP_SUFFIXES:
        pvs.append((prefix + suf, "ScalerField"))
    for ch in range(1, n_channels + 1):
        for suf in _scaler_channel_suffixes(ch):
            pvs.append((prefix + suf, "ScalerChannel"))
    return pvs


# ---------------------------------------------------------------------------
# Inventory builder — constructs devices from their prefix strings
# ---------------------------------------------------------------------------

def build_inventory() -> Dict[str, List[Tuple[str, str]]]:
    """Return a dict mapping device name -> list of (pvname, kind) pairs.

    This function constructs lightweight ophyd stubs (or real instances) for
    every device defined in the IOS profile collection and collects the PV set
    without connecting to EPICS.  Import-time blocking calls that would require
    real services (redis, kafka, olog, amostra, xspress3 roi_name.get …) are
    suppressed here.

    The returned mapping is the *single source of truth* used by both:
    - ``get_pv_types()``  (the pixi ``pvs`` task)
    - ``sim/pvgroups/*.py``  (caproto IOC PVGroup definitions)
    """
    import ophyd
    from ophyd import (
        EpicsMotor,
        EpicsSignal,
        EpicsSignalRO,
        Device,
        Component as Cpt,
    )

    inventory: Dict[str, List[Tuple[str, str]]] = {}

    # -- Motors (EpicsMotor) ------------------------------------------------
    # Each EpicsMotor prefix maps to the full motor-record field surface.
    motor_instances = {
        # 10-optics.py (slits, diagnostics, manipulators, KB, BDC, DM)
        "slt2":         "XF:23ID2-OP{Slt:2-Ax:Y}Mtr",
        "diag1_y":      "XF:23ID2-BI{Diag:1-Ax:Y}Mtr",
        "diag3_y":      "XF:23ID2-BI{Diag:3-Ax:Y}Mtr",
        "diag4_y":      "XF:23ID2-BI{Diag:4-Ax:Y}Mtr",
        "au_mesh":      "XF:23ID2-BI{AuMesh:1-Ax:Y}Mtr",
        "ioxas_x":      "XF:23ID2-BI{IOXAS:1-Ax:X}Mtr",
        "vortex_x":     "XF:23ID2-BI{Vortex:1-Ax:X}Mtr",
        "appes_y":      "XF:23ID2-ES{APPES:1-Ax:Y}Mtr",
        "appes_x":      "XF:23ID2-ES{APPES:1-Ax:X}Mtr",
        "appes_z":      "XF:23ID2-ES{APPES:1-Ax:Z}Mtr",
        "appes_t":      "XF:23ID2-ES{APPES:1-Ax:R}Mtr",
        "dm1_x":        "XF:23ID2-OP{DM1-Ax:X}Mtr",
        "dm1_roll":     "XF:23ID2-OP{DM1-Ax:Roll}Mtr",
        "dm1_diag":     "XF:23ID2-OP{DM1:FS-Ax:Y}Mtr",
        "dm1_slt":      "XF:23ID2-OP{DM1:HSlt-Ax:X}Mtr",
        "dm2_us_diag":  "XF:23ID2-OP{DM2:FS-Ax:Y}Mtr",
        "dm2_ds_diag":  "XF:23ID2-OP{DM2:FSPhDiod-Ax:Y}Mtr",
        "dm2_ygap":     "XF:23ID2-OP{DM2:Slt-Ax:YGap}Mtr",
        "dm2_yctr":     "XF:23ID2-OP{DM2:Slt-Ax:YCtr}Mtr",
        "dm2_xgap":     "XF:23ID2-OP{DM2:Slt-Ax:XGap}Mtr",
        "dm2_xctr":     "XF:23ID2-OP{DM2:Slt-Ax:XCtr}Mtr",
        "kb_roll":      "XF:23ID2-OP{KB:base-Ax:Theta}Mtr",
        "kb_yi":        "XF:23ID2-OP{KB:base-Ax:InB}Mtr",
        "kb_yo":        "XF:23ID2-OP{KB:base-Ax:OutB}Mtr",
        "kb_x":         "XF:23ID2-OP{KB:base-Ax:X}Mtr",
        "kb_z":         "XF:23ID2-OP{KB:base-Ax:Z}Mtr",
        "kbph_y":       "XF:23ID2-OP{KB:Pnh-Ax:Y}Mtr",
        "kbph_x":       "XF:23ID2-OP{KB:Pnh-Ax:X}Mtr",
        "kbdiag_y":     "XF:23ID2-OP{KB:Diag-Ax:Z}Mtr",
        "kbdiag_rot":   "XF:23ID2-OP{KB:Diag-Ax:Rot}Mtr",
        "hkb_pitch":    "XF:23ID2-OP{KB:MirH-Ax:Pitch}Mtr",
        "hkb_roll":     "XF:23ID2-OP{KB:MirH-Ax:Roll}Mtr",
        "vkb_pitch":    "XF:23ID2-OP{KB:MirV-Ax:Pitch}Mtr",
        "bdc_x":        "XF:23ID2-OP{IRm-Ax:X}Mtr",
        "bdc_z":        "XF:23ID2-OP{IRm-Ax:Z}Mtr",
        "bdc_y":        "XF:23ID2-OP{IRm-Ax:Y}Mtr",
        # 10-optics.py — SlitsGapCenter (slt1): four motors
        "slt1_xg":      "XF:23ID2-OP{Slt:1-Ax:XGap}Mtr",
        "slt1_xc":      "XF:23ID2-OP{Slt:1-Ax:XCtr}Mtr",
        "slt1_yg":      "XF:23ID2-OP{Slt:1-Ax:YGap}Mtr",
        "slt1_yc":      "XF:23ID2-OP{Slt:1-Ax:YCtr}Mtr",
        # 10-optics.py — PGM motors
        "pgm_pit":      "XF:23ID2-OP{Mono-Ax:MirP}Mtr",
        "pgm_x":        "XF:23ID2-OP{Mono-Ax:MirX}Mtr",
        "pgm_grt_pit":  "XF:23ID2-OP{Mono-Ax:GrtP}Mtr",
        "pgm_grt_x":    "XF:23ID2-OP{Mono-Ax:GrtX}Mtr",
        # 10-optics.py — M3A (MotorMirror)
        "m3a_x":        "XF:23ID2-OP{Mir:3A-Ax:XAvg}Mtr",
        "m3a_pit":      "XF:23ID2-OP{Mir:3A-Ax:P}Mtr",
        "m3a_bdr":      "XF:23ID2-OP{Mir:3A-Ax:Bdr}Mtr",
    }
    for name, prefix in motor_instances.items():
        inventory[f"motor:{name}"] = _motor_pvs(prefix)

    # -- Scaler (DodgyEpicsScaler) ------------------------------------------
    inventory["sclr"] = _scaler_pvs("XF:23ID2-ES{Sclr:1}")

    # -- Standalone EpicsSignal / EpicsSignalRO PVs -------------------------
    # Collected verbatim from 10-machine.py, 10-optics.py, 11-valves.py,
    # 20-detectors.py, 23-devices.py, 99-settings.py, 97-misc.py.
    standalone_pvs: List[Tuple[str, str]] = [
        # 10-optics.py standalone signals
        ("XF:23ID2-OP{Mir:3B-Ax:Pit}Mtr_POS_SP",          "EpicsSignal"),
        ("XF:23ID2-BI{ExitSlt-Cam:1}Stats1:CentroidX_RBV", "EpicsSignalRO"),
        ("XF:23IDA-OP:2{Mir:1A-Ax:FPit}Mtr_POS_SP",        "EpicsSignal"),
        ("XF:23IDA-OP:2{Mir:1A-Ax:FPit}Mtr_MON",           "EpicsSignal"),
        ("XF:23ID2-OP{FBck}PID-SP",                         "EpicsSignal"),
        ("XF:23IDA-OP:2{Mir:1A-Ax:Pit}Mtr_POS_SP",         "EpicsSignal"),
        ("XF:23IDA-OP:2{Mir:1A-Ax:Pit}Mtr_MON",            "EpicsSignal"),
        ("XF:23IDA-OP:2{Mir:1A}MOVE_CMD.PROC",              "EpicsSignal"),
        ("XF:23IDA-OP:2{Mir:1A-Ax:Pit}Mtr_TWN_CMD.PROC",   "EpicsSignal"),
        ("XF:23IDA-OP:2{Mir:1A-Ax:Pit}Mtr_TWP_CMD.PROC",   "EpicsSignal"),
        ("XF:23IDA-OP:2{Mir:1A-Ax:Pit}Mtr_TWV_SP",         "EpicsSignal"),
        # 11-valves.py standalone signals
        ("XF:23ID2-VA{Diag:03-GV:1}Cmd:Opn-Cmd",           "EpicsSignal"),
        ("XF:23ID2-VA{Mir:3-GV:1}Cmd:Opn-Cmd",             "EpicsSignal"),
        ("XF:23ID2-VA{Slt:3-GV:1}Cmd:Opn-Cmd",             "EpicsSignal"),
        ("XF:23ID2-VA{Slt:1-GV:1}Cmd:Opn-Cmd",             "EpicsSignal"),
        ("XF:23ID2-VA{Pmp:Inl:01-GV:1}Cmd:Opn-Cmd",        "EpicsSignal"),
        ("XF:23ID2-VA{Pmp:Inl:02-GV:1}Cmd:Opn-Cmd",        "EpicsSignal"),
        ("XF:23ID2-VA{Mon-GV:1}Cmd:Opn-Cmd",               "EpicsSignal"),
        ("XF:23ID2-VA{Diag:01-GV:1}Cmd:Opn-Cmd",           "EpicsSignal"),
        ("XF:23ID2-VA{Diag:03-GV:1}Cmd:Cls-Cmd",           "EpicsSignal"),
        ("XF:23ID2-VA{Mir:3-GV:1}Cmd:Cls-Cmd",             "EpicsSignal"),
        ("XF:23ID2-VA{Diag:03-GV:1}Cmd:Opn-Cmd",           "EpicsSignal"),  # dup
        ("XF:23ID2-VA{Mir:3-GV:1}Cmd:Opn-Cmd",             "EpicsSignal"),  # dup
        ("XF:23ID2-VA{IOXAS-GV:4}Cmd:Opn-Cmd",             "EpicsSignal"),
        ("XF:23ID2-VA{IOXAS-GV:4}Cmd:Cls-Cmd",             "EpicsSignal"),
        ("XF:23ID2-VA{IOXAS-GV:5}Cmd:Opn-Cmd",             "EpicsSignal"),
        ("XF:23ID2-VA{IOXAS-GV:5}Cmd:Cls-Cmd",             "EpicsSignal"),
        ("XF:23ID2-OP{FBck}Sts:FB-Sel",                    "EpicsSignal"),
        # 20-detectors.py standalone signals
        ("XF:23ID-SR{}I-I",                                 "EpicsSignal"),
        ("XF:23ID2-ES{Sclr:1}_calc5.VAL",                  "EpicsSignal"),
        ("XF:23ID2-ES{Sclr:1}.TP",                         "EpicsSignal"),
        ("XF:23ID2-ES{CurrAmp:3}Gain:Val-SP",               "EpicsSignal"),
        ("XF:23ID2-ES{CurrAmp:3}Gain:Decade-SP",            "EpicsSignal"),
        ("XF:23ID2-ES{CurrAmp:2}Gain:Val-SP",               "EpicsSignal"),
        ("XF:23ID2-ES{CurrAmp:2}Gain:Decade-SP",            "EpicsSignal"),
        ("XF:23ID2-ES{CurrAmp:1}Gain:Val-SP",               "EpicsSignal"),
        ("XF:23ID2-ES{CurrAmp:1}Gain:Decade-SP",            "EpicsSignal"),
        ("XF:23ID-ID{EPU:1}Val:Table-Sel",                  "EpicsSignal"),
        ("XF:23ID-ID{EPU:1-FLT}Val:InpOff1-SP",             "EpicsSignal"),
        ("XF:23ID2-OP{FBck}Sts:FB-Sel",                    "EpicsSignal"),  # dup
        # 23-devices.py
        ("XF:23ID2-ES{SPECS-PS1}Mode:Opr-Sel",              "EpicsSignal"),
        ("XF:23ID2-ES{SPECS-PS1}Cmd:Degas-Cmd",             "EpicsSignal"),
        # 99-settings.py suspenders
        ("XF:23ID-PPS{Sh:FE}Pos-Sts",                      "EpicsSignalRO"),
        ("XF:23ID2-PPS{PSh}Pos-Sts",                       "EpicsSignalRO"),
        # 97-misc.py standalone
        ("XF:23IDA-UT{DI}P:Supply-I",                      "EpicsSignalRO"),
        ("XF:23IDA-UT{DI}P:Return-I",                      "EpicsSignalRO"),
        ("XF:23ID1-OP{TCtrl:1-Chan:A}T-I",                 "EpicsSignalRO"),
        ("XF:23ID1-OP{TCtrl:1-Chan:C}T-I",                 "EpicsSignalRO"),
        ("XF:23ID1-OP{TCtrl:1-Chan:B}T-I",                 "EpicsSignalRO"),
        ("XF:23ID1-OP{TCtrl:1-Chan:D}T-I",                 "EpicsSignalRO"),
        ("XF:23ID1-OP{TCtrl:1-Chan:D5}T-I",                "EpicsSignalRO"),
        ("XF:23ID2-OP{Mon-Mir}T-I",                        "EpicsSignalRO"),
        ("XF:23ID2-OP{Mon-Grt:1}T-I",                      "EpicsSignalRO"),
        ("XF:23ID2-OP{Mon-Grt:2}T-I",                      "EpicsSignalRO"),
        ("XF:23ID2-BI{ExitSlt-Cam:1}Stats1:CentroidX_RBV", "EpicsSignalRO"),  # dup
        # 97-misc.py yag_centroid (module-scope reassignment)
        ("XF:23ID2-BI{ExitSlt-Cam:1}Stats1:CentroidX_RBV", "EpicsSignalRO"),
    ]
    inventory["standalone_signals"] = standalone_pvs

    # -- Valve device (valve_appes) -----------------------------------------
    valve_appes_prefix = "XF:23ID2-VA{APPES-GV:3}"
    inventory["valve_appes"] = [
        (valve_appes_prefix + "Cmd:Opn-Cmd", "EpicsSignal"),
        (valve_appes_prefix + "Cmd:Cls-Cmd", "EpicsSignal"),
        (valve_appes_prefix + "Pos-Sts",     "EpicsSignal"),
    ]

    # -- TwoButtonShutter devices -------------------------------------------
    # fe_shutter, ds_shutter, us_shutter
    shutter_defs = {
        "fe_shutter": "XF:23ID-PPS{Sh:FE}",
        "ds_shutter": "XF:23ID2-PPS{PSh}",
        "us_shutter": "XF:23ID2-PPS:2{PSh}",
    }
    for sname, sprefix in shutter_defs.items():
        inventory[sname] = [
            (sprefix + "Cmd:Opn-Cmd",    "EpicsSignal(enum)"),
            (sprefix + "Cmd:Cls-Cmd",    "EpicsSignal(enum)"),
            (sprefix + "Pos-Sts",        "EpicsSignalRO(enum)"),
            (sprefix + "Sts:FailCls-Sts","EpicsSignalRO(enum)"),
            (sprefix + "Sts:FailOpn-Sts","EpicsSignalRO(enum)"),
        ]

    # -- EPU1 / EPU2 (10-machine.py) ----------------------------------------
    # EPU1: gap, phase, flt (Interpolator), rlt (Interpolator), table
    epu1_prefix = "XF:23ID-ID{EPU:1"
    inventory["epu1"] = [
        # GapMotor1
        (epu1_prefix + "-Ax:Gap}Pos-I",              "EpicsSignalRO"),
        (epu1_prefix + "-Ax:Gap}Pos-SP",             "EpicsSignal"),
        ("SR:C23-ID:G1A{EPU:1-Ax:Gap}-Mtr.STOP",     "EpicsSignal"),
        # PhaseMotor1
        (epu1_prefix + "-Ax:Phase}Pos-I",            "EpicsSignalRO"),
        (epu1_prefix + "-Ax:Phase}Pos-SP",           "EpicsSignal"),
        ("SR:C23-ID:G1A{EPU:1-Ax:Phase}-Mtr.STOP",   "EpicsSignal"),
        # Interpolator flt
        (epu1_prefix + "-FLT}Val:Inp1-SP",           "EpicsSignal"),
        (epu1_prefix + "-FLT}Val:InpOff1-SP",        "EpicsSignal"),
        (epu1_prefix + "-FLT}Enbl:Inp1-Sel",         "EpicsSignal"),
        (epu1_prefix + "-FLT}Val:Inp1-SP.DOL$",      "EpicsSignal"),
        (epu1_prefix + "-FLT}Val:Out1-I",            "EpicsSignalRO"),
        (epu1_prefix + "-FLT}Enbl:Out1-Sel",         "EpicsSignalRO"),
        (epu1_prefix + "-FLT}Calc1.OUT$",            "EpicsSignal"),
        (epu1_prefix + "-FLT}Val:DBand1-SP",         "EpicsSignal"),
        (epu1_prefix + "-FLT}Val:OutDrv1-I",         "EpicsSignalRO"),
        (epu1_prefix + "-FLT}Sts:Interp1-Sts",       "EpicsSignalRO"),
        # Interpolator rlt
        (epu1_prefix + "-RLT}Val:Inp1-SP",           "EpicsSignal"),
        (epu1_prefix + "-RLT}Val:InpOff1-SP",        "EpicsSignal"),
        (epu1_prefix + "-RLT}Enbl:Inp1-Sel",         "EpicsSignal"),
        (epu1_prefix + "-RLT}Val:Inp1-SP.DOL$",      "EpicsSignal"),
        (epu1_prefix + "-RLT}Val:Out1-I",            "EpicsSignalRO"),
        (epu1_prefix + "-RLT}Enbl:Out1-Sel",         "EpicsSignalRO"),
        (epu1_prefix + "-RLT}Calc1.OUT$",            "EpicsSignal"),
        (epu1_prefix + "-RLT}Val:DBand1-SP",         "EpicsSignal"),
        (epu1_prefix + "-RLT}Val:OutDrv1-I",         "EpicsSignalRO"),
        (epu1_prefix + "-RLT}Sts:Interp1-Sts",       "EpicsSignalRO"),
        # Table
        (epu1_prefix + "}Val:Table-Sel",             "EpicsSignal"),
    ]
    epu2_prefix = "XF:23ID-ID{EPU:2"
    inventory["epu2"] = [
        (epu2_prefix + "-Ax:Gap}Pos-I",              "EpicsSignalRO"),
        (epu2_prefix + "-Ax:Gap}Pos-SP",             "EpicsSignal"),
        ("SR:C23-ID:G1A{EPU:2-Ax:Gap}-Mtr.STOP",     "EpicsSignal"),
        (epu2_prefix + "-Ax:Phase}Pos-I",            "EpicsSignalRO"),
        (epu2_prefix + "-Ax:Phase}Pos-SP",           "EpicsSignal"),
        ("SR:C23-ID:G1A{EPU:2-Ax:Phase}-Mtr.STOP",   "EpicsSignal"),
    ]

    # -- Mirror devices (10-optics.py) --------------------------------------
    # MirrorAxis uses Mtr_MON / Mtr_POS_SP per axis,
    # plus parent-level MOVE_CMD.PROC / STOP_CMD.PROC / BUSY_STS.
    def _mirror_pvs(prefix: str, axes=("Z", "Y", "X", "Pit", "Yaw", "Rol")) -> List[Tuple[str, str]]:
        pvs = []
        for ax in axes:
            p = f"{prefix}-Ax:{ax}}}"
            pvs += [
                (f"{p}Mtr_MON",              "EpicsSignalRO"),
                (f"{p}Mtr_POS_SP",           "EpicsSignal"),
            ]
        pvs += [
            (f"{prefix}}}MOVE_CMD.PROC",     "EpicsSignal"),
            (f"{prefix}}}STOP_CMD.PROC",     "EpicsSignal"),
            (f"{prefix}}}BUSY_STS",          "EpicsSignalRO"),
        ]
        return pvs

    inventory["m1a"]  = _mirror_pvs("XF:23IDA-OP:1{Mir:1")
    inventory["m1b1"] = _mirror_pvs("XF:23IDA-OP:2{Mir:1A") + [
        # FeedbackLoop on m1b1
        ("XF:23ID2-OP{FBck}Sts:FB-Sel",   "EpicsSignal"),
        ("XF:23ID2-OP{FBck}PID-SP",        "EpicsSignal"),
        ("XF:23ID2-OP{FBck}PID.VAL",       "EpicsSignalRO"),
        ("XF:23ID2-OP{FBck}PID.CVAL",      "EpicsSignalRO"),
        ("XF:23ID2-OP{FBck}PID.OVAL",      "EpicsSignalRO"),
        ("XF:23ID2-OP{FBck}PID.Err",       "EpicsSignalRO"),
        ("XF:23ID2-OP{FBck}PID.DRVH",      "EpicsSignal"),
        ("XF:23ID2-OP{FBck}PID.DRVL",      "EpicsSignal"),
        ("XF:23ID2-OP{FBck}PID.DT",        "EpicsSignalRO"),
        ("XF:23ID2-OP{FBck}PID.MDT",       "EpicsSignal"),
        ("XF:23ID2-OP{FBck}PID.SCAN",      "EpicsSignal"),
        ("XF:23ID2-OP{FBck}Val:Sbl-SP",    "EpicsSignal"),
    ]
    inventory["m1b2"] = _mirror_pvs("XF:23IDA-OP:2{Mir:1B")
    inventory["m3b"]  = _mirror_pvs("XF:23ID2-OP{Mir:3B")

    # -- PGM (10-optics.py) ------------------------------------------------
    pgm_prefix = "XF:23ID2-OP{Mono"
    inventory["pgm"] = [
        (pgm_prefix + "}Enrgy-I",            "EpicsSignalRO"),
        (pgm_prefix + "}Enrgy-SP",           "EpicsSignal"),
        (pgm_prefix + "}Cmd:Stop-Cmd",       "EpicsSignal"),
        # MonoFly
        (pgm_prefix + "}Enrgy:Start-SP",     "EpicsSignal"),
        (pgm_prefix + "}Enrgy:Stop-SP",      "EpicsSignal"),
        (pgm_prefix + "}Enrgy:FlyVelo-SP",   "EpicsSignal"),
        (pgm_prefix + "}Cmd:FlyStart-Cmd.PROC", "EpicsSignal"),
        (pgm_prefix + "}Cmd:Stop-Cmd.PROC",  "EpicsSignal"),
        (pgm_prefix + "}Sts:Scan-Sts",       "EpicsSignalRO"),
        (pgm_prefix + "}Sts:Move-Sts",       "EpicsSignalRO"),
        # PGM axis motors (EpicsMotor embedded in PGM Device)
    ] + _motor_pvs(pgm_prefix + "-Ax:MirP}Mtr") \
      + _motor_pvs(pgm_prefix + "-Ax:MirX}Mtr") \
      + _motor_pvs(pgm_prefix + "-Ax:GrtP}Mtr") \
      + _motor_pvs(pgm_prefix + "-Ax:GrtX}Mtr")

    # -- Vortex MCA (01-classes.py / 20-detectors.py) ----------------------
    # EpicsMCA (mca1) + EpicsDXP (dxp1:) at XF:23ID2-ES{Vortex}
    vortex_prefix = "XF:23ID2-ES{Vortex}"
    # EpicsMCA fields (from ophyd source, mca1 suffix)
    mca_prefix = vortex_prefix + "mca1"
    dxp_prefix = vortex_prefix + "dxp1:"
    inventory["vortex"] = [
        # EpicsMCA core fields
        (mca_prefix,                                "EpicsMCA.spectrum(waveform)"),
        (mca_prefix + ".ERAS",                     "EpicsMCA.erase"),
        (mca_prefix + ".STRT",                     "EpicsMCA.start"),
        (mca_prefix + ".ERST",                     "EpicsMCA.erase_start"),
        (mca_prefix + ".ACQG",                     "EpicsMCA.acquiring"),
        (mca_prefix + ".PRTM",                     "EpicsMCA.preset_real_time"),
        (mca_prefix + ".PLTM",                     "EpicsMCA.preset_live_time"),
        (mca_prefix + ".ERTM",                     "EpicsMCA.elapsed_real_time"),
        (mca_prefix + ".ELTM",                     "EpicsMCA.elapsed_live_time"),
        (mca_prefix + ".DTIM",                     "EpicsMCA.dead_time"),
        (mca_prefix + ".IDTIM",                    "EpicsMCA.idle_time"),
        (mca_prefix + ".NUSE",                     "EpicsMCA.nuse"),
        # ROIs (roi0..roi31 — but profile uses roi0..roi4)
        *[(f"{mca_prefix}.R{i}",  f"EpicsMCA.roi{i}.count")  for i in range(5)],
        *[(f"{mca_prefix}.R{i}LO", f"EpicsMCA.roi{i}.lo_chan") for i in range(5)],
        *[(f"{mca_prefix}.R{i}HI", f"EpicsMCA.roi{i}.hi_chan") for i in range(5)],
        *[(f"{mca_prefix}.R{i}NM", f"EpicsMCA.roi{i}.name")   for i in range(5)],
        *[(f"{mca_prefix}.R{i}BG", f"EpicsMCA.roi{i}.net_count") for i in range(5)],
        # EpicsDXP fields (subset used by ophyd EpicsDXP)
        (dxp_prefix + "PeakingTime",               "EpicsDXP.peaking_time"),
        (dxp_prefix + "EnergyThreshold",           "EpicsDXP.energy_threshold"),
        (dxp_prefix + "TriggerThreshold",          "EpicsDXP.trigger_threshold"),
        (dxp_prefix + "BaselineThreshold",         "EpicsDXP.baseline_threshold"),
        (dxp_prefix + "MaxWidth",                  "EpicsDXP.max_width"),
    ]

    # -- SPECS Analyzer (21-specs_analyzer.py) -----------------------------
    specs_prefix = "XF:23ID2-ES{SPECS}"
    cam_prefix = specs_prefix + "cam1:"
    inventory["specs"] = [
        # CamBase standard fields
        (cam_prefix + "Acquire",                   "EpicsSignal"),
        (cam_prefix + "AcquireBusy",               "EpicsSignalRO"),
        (cam_prefix + "AcquireTime",               "EpicsSignal"),
        (cam_prefix + "AcquireTime_RBV",           "EpicsSignalRO"),
        (cam_prefix + "AcquirePeriod",             "EpicsSignal"),
        (cam_prefix + "AcquirePeriod_RBV",         "EpicsSignalRO"),
        (cam_prefix + "NumImages",                 "EpicsSignal"),
        (cam_prefix + "NumImages_RBV",             "EpicsSignalRO"),
        (cam_prefix + "NumImagesCounter_RBV",      "EpicsSignalRO"),
        (cam_prefix + "NumExposures",              "EpicsSignal"),
        (cam_prefix + "NumExposures_RBV",          "EpicsSignalRO"),
        (cam_prefix + "ImageMode",                 "EpicsSignal"),
        (cam_prefix + "ImageMode_RBV",             "EpicsSignalRO"),
        (cam_prefix + "TriggerMode",               "EpicsSignal"),
        (cam_prefix + "TriggerMode_RBV",           "EpicsSignalRO"),
        (cam_prefix + "DetectorState_RBV",         "EpicsSignalRO"),
        (cam_prefix + "ArrayRate_RBV",             "EpicsSignalRO"),
        (cam_prefix + "DataType",                  "EpicsSignal"),
        (cam_prefix + "DataType_RBV",              "EpicsSignalRO"),
        (cam_prefix + "ColorMode",                 "EpicsSignal"),
        (cam_prefix + "ColorMode_RBV",             "EpicsSignalRO"),
        (cam_prefix + "ArraySizeX_RBV",            "EpicsSignalRO"),
        (cam_prefix + "ArraySizeY_RBV",            "EpicsSignalRO"),
        (cam_prefix + "ArraySize_RBV",             "EpicsSignalRO"),
        (cam_prefix + "StatusMessage_RBV",         "EpicsSignalRO"),
        (cam_prefix + "StringToServer_RBV",        "EpicsSignalRO"),
        (cam_prefix + "StringFromServer_RBV",      "EpicsSignalRO"),
        (cam_prefix + "ShutterMode",               "EpicsSignal"),
        (cam_prefix + "ShutterMode_RBV",           "EpicsSignalRO"),
        (cam_prefix + "ShutterControl",            "EpicsSignal"),
        (cam_prefix + "ShutterControl_RBV",        "EpicsSignalRO"),
        (cam_prefix + "ShutterStatus_RBV",         "EpicsSignalRO"),
        (cam_prefix + "ShutterOpenDelay",          "EpicsSignal"),
        (cam_prefix + "ShutterOpenDelay_RBV",      "EpicsSignalRO"),
        (cam_prefix + "ShutterCloseDelay",         "EpicsSignal"),
        (cam_prefix + "ShutterCloseDelay_RBV",     "EpicsSignalRO"),
        (cam_prefix + "Temperature",               "EpicsSignal"),
        (cam_prefix + "Temperature_RBV",           "EpicsSignalRO"),
        (cam_prefix + "TemperatureActual",         "EpicsSignalRO"),
        # SpecsDetectorCam custom fields
        (cam_prefix + "CONNECTED_RBV",             "EpicsSignalRO"),
        (cam_prefix + "CONNECT",                   "EpicsSignal"),
        (cam_prefix + "StatusMessage_RBV",         "EpicsSignalRO"),
        (cam_prefix + "SERVER_NAME_RBV",           "EpicsSignalRO"),
        (cam_prefix + "PROTOCOL_VERSION_RBV",      "EpicsSignalRO"),
        (cam_prefix + "PASS_ENERGY",               "EpicsSignal"),
        (cam_prefix + "PASS_ENERGY_RBV",           "EpicsSignalRO"),
        (cam_prefix + "LOW_ENERGY",                "EpicsSignal"),
        (cam_prefix + "LOW_ENERGY_RBV",            "EpicsSignalRO"),
        (cam_prefix + "HIGH_ENERGY",               "EpicsSignal"),
        (cam_prefix + "HIGH_ENERGY_RBV",           "EpicsSignalRO"),
        (cam_prefix + "ENERGY_WIDTH_RBV",          "EpicsSignalRO"),
        (cam_prefix + "KINETIC_ENERGY",            "EpicsSignal"),
        (cam_prefix + "KINETIC_ENERGY_RBV",        "EpicsSignalRO"),
        (cam_prefix + "RETARDING_RATIO",           "EpicsSignal"),
        (cam_prefix + "RETARDING_RATIO_RBV",       "EpicsSignalRO"),
        (cam_prefix + "STEP_SIZE",                 "EpicsSignal"),
        (cam_prefix + "STEP_SIZE_RBV",             "EpicsSignalRO"),
        (cam_prefix + "VALUES",                    "EpicsSignal"),
        (cam_prefix + "VALUES_RBV",                "EpicsSignalRO"),
        (cam_prefix + "SAMPLES",                   "EpicsSignal"),
        (cam_prefix + "SAMPLES_RBV",               "EpicsSignalRO"),
        (cam_prefix + "LENS_MODE",                 "EpicsSignal"),
        (cam_prefix + "LENS_MODE_RBV",             "EpicsSignalRO"),
        (cam_prefix + "SCAN_RANGE",                "EpicsSignal"),
        (cam_prefix + "SCAN_RANGE_RBV",            "EpicsSignalRO"),
        (cam_prefix + "ACQ_MODE",                  "EpicsSignal"),
        (cam_prefix + "ACQ_MODE_RBV",              "EpicsSignalRO"),
        (cam_prefix + "DEFINE_SPECTRUM",           "EpicsSignal"),
        (cam_prefix + "DEFINE_SPECTRUM_RBV",       "EpicsSignalRO"),
        (cam_prefix + "VALIDATE_SPECTRUM",         "EpicsSignal"),
        (cam_prefix + "VALIDATE_SPECTRUM_RBV",     "EpicsSignalRO"),
        (cam_prefix + "SAFE_STATE",                "EpicsSignal"),
        (cam_prefix + "SAFE_STATE_RBV",            "EpicsSignalRO"),
        (cam_prefix + "PAUSE_RBV",                 "EpicsSignal"),
        (cam_prefix + "PAUSE_RBV_RBV",             "EpicsSignalRO"),
        (cam_prefix + "CURRENT_POINT_RBV",         "EpicsSignalRO"),
        (cam_prefix + "CURRENT_CHANNEL_RBV",       "EpicsSignalRO"),
        (cam_prefix + "REGION_TIME_LEFT_RBV",      "EpicsSignalRO"),
        (cam_prefix + "REGION_PROGRESS_RBV",       "EpicsSignalRO"),
        (cam_prefix + "TOTAL_TIME_LEFT_RBV",       "EpicsSignalRO"),
        (cam_prefix + "PROGRESS_RBV",              "EpicsSignalRO"),
        (cam_prefix + "TOTAL_POINTS_ITERTION_RBV", "EpicsSignalRO"),
        (cam_prefix + "TOTAL_POINTS_RBV",          "EpicsSignalRO"),
        # Stats5 plugin (count + count_enable)
        (specs_prefix + "Stats5:Total_RBV",        "EpicsSignalRO"),
        (specs_prefix + "Stats5:EnableCallbacks",  "EpicsSignal"),
        # Stats5 full plugin PVs (needed for plugin to connect)
        (specs_prefix + "Stats5:PortName_RBV",     "EpicsSignalRO"),
        (specs_prefix + "Stats5:NDArrayPort",      "EpicsSignal"),
        (specs_prefix + "Stats5:NDArrayPort_RBV",  "EpicsSignalRO"),
        (specs_prefix + "Stats5:BlockingCallbacks","EpicsSignal"),
        (specs_prefix + "Stats5:MinX_RBV",         "EpicsSignalRO"),
        (specs_prefix + "Stats5:MinY_RBV",         "EpicsSignalRO"),
        (specs_prefix + "Stats5:MaxX_RBV",         "EpicsSignalRO"),
        (specs_prefix + "Stats5:MaxY_RBV",         "EpicsSignalRO"),
        (specs_prefix + "Stats5:MeanValue_RBV",    "EpicsSignalRO"),
        (specs_prefix + "Stats5:Sigma_RBV",        "EpicsSignalRO"),
        (specs_prefix + "Stats5:Net_RBV",          "EpicsSignalRO"),
        (specs_prefix + "Stats5:MinValue_RBV",     "EpicsSignalRO"),
        (specs_prefix + "Stats5:MaxValue_RBV",     "EpicsSignalRO"),
    ]

    # -- Xspress3 (22-xspress3.py) -----------------------------------------
    # build_xspress3_class with channel_numbers=(1,), mcaroi_numbers=(1,2,3,4)
    xs3_prefix = "XF:23ID2-ES{Xsp:1}:"
    inventory["xs3"] = _xspress3_pvs(xs3_prefix, channels=(1,), mcarois=(1, 2, 3, 4))

    return inventory


def _xspress3_pvs(
    prefix: str,
    channels: tuple = (1,),
    mcarois: tuple = (1, 2, 3, 4),
) -> List[Tuple[str, str]]:
    """Return the PV list for the Xspress3 detector as built by nslsii."""
    pvs: List[Tuple[str, str]] = []

    # Detector-level (Xspress3Detector / CamBase)
    det_cam = prefix + "det1:"
    for suffix, kind in [
        ("Acquire",          "EpicsSignal"),
        ("AcquireBusy",      "EpicsSignalRO"),
        ("AcquireTime",      "EpicsSignal"),
        ("AcquireTime_RBV",  "EpicsSignalRO"),
        ("NumImages",        "EpicsSignal"),
        ("NumImages_RBV",    "EpicsSignalRO"),
        ("TriggerMode",      "EpicsSignal"),
        ("TriggerMode_RBV",  "EpicsSignalRO"),
        ("DetectorState_RBV","EpicsSignalRO"),
        ("StatusMessage_RBV","EpicsSignalRO"),
        ("Erase",            "EpicsSignal"),
        ("ERASE",            "EpicsSignal"),
        ("UPDATE",           "EpicsSignal"),
        ("NumChannels",      "EpicsSignal"),
        ("NumChannels_RBV",  "EpicsSignalRO"),
        ("SCA_TimePerPoint", "EpicsSignal"),
        ("CTRL_MCA_ROI",     "EpicsSignal"),
        ("CTRL_DTC",         "EpicsSignal"),
        ("DataType",         "EpicsSignal"),
        ("DataType_RBV",     "EpicsSignalRO"),
        ("ArrayCounter",     "EpicsSignal"),
        ("ArrayCounter_RBV", "EpicsSignalRO"),
        ("ArrayRate_RBV",    "EpicsSignalRO"),
    ]:
        pvs.append((det_cam + suffix, kind))

    # Per-channel PVs
    for ch in channels:
        ch_prefix = prefix + f"C{ch}_"
        for suffix, kind in [
            ("SCA:ArrayData",          "EpicsSignalRO(waveform)"),
            ("MCA:ArrayData",          "EpicsSignalRO(waveform)"),
            ("ROI:ArrayData",          "EpicsSignalRO(waveform)"),
            ("DTC_FLAGS",              "EpicsSignal"),
            ("DTC_AEG",                "EpicsSignal"),
            ("DTC_AEO",                "EpicsSignal"),
            ("DTC_IWG",                "EpicsSignal"),
            ("DTC_IWO",                "EpicsSignal"),
            ("DTC_OWG",                "EpicsSignal"),
            ("DTC_OWO",                "EpicsSignal"),
            ("GNSCA",                  "EpicsSignalRO"),
        ]:
            pvs.append((ch_prefix + suffix, kind))
        # Per mcaroi
        for roi in mcarois:
            roi_prefix = prefix + f"C{ch}_MCA_ROI{roi}_"
            pvs += [
                (roi_prefix + "CallbacksOK_RBV",  "EpicsSignalRO"),
                (roi_prefix + "MinX",              "EpicsSignal"),
                (roi_prefix + "MinX_RBV",          "EpicsSignalRO"),
                (roi_prefix + "SizeX",             "EpicsSignal"),
                (roi_prefix + "SizeX_RBV",         "EpicsSignalRO"),
                (roi_prefix + "Total_RBV",         "EpicsSignalRO"),
                (roi_prefix + "Net_RBV",           "EpicsSignalRO"),
                (roi_prefix + "ROIName",           "EpicsSignal"),    # roi_name (.get() at import)
                (roi_prefix + "ROIName_RBV",       "EpicsSignalRO"),
            ]

    # HDF5 plugin
    hdf_prefix = prefix + "HDF1:"
    for suffix, kind in [
        ("EnableCallbacks",          "EpicsSignal"),
        ("EnableCallbacks_RBV",      "EpicsSignalRO"),
        ("PortName_RBV",             "EpicsSignalRO"),
        ("NDArrayPort",              "EpicsSignal"),
        ("NDArrayPort_RBV",          "EpicsSignalRO"),
        ("BlockingCallbacks",        "EpicsSignal"),
        ("FilePath",                 "EpicsSignal(char_waveform)"),
        ("FilePath_RBV",             "EpicsSignalRO(char_waveform)"),
        ("FilePathExists_RBV",       "EpicsSignalRO"),
        ("FileName",                 "EpicsSignal(char_waveform)"),
        ("FileName_RBV",             "EpicsSignalRO(char_waveform)"),
        ("FileNumber",               "EpicsSignal"),
        ("FileNumber_RBV",           "EpicsSignalRO"),
        ("FileTemplate",             "EpicsSignal(char_waveform)"),
        ("FileTemplate_RBV",         "EpicsSignalRO(char_waveform)"),
        ("FullFileName_RBV",         "EpicsSignalRO(char_waveform)"),
        ("AutoIncrement",            "EpicsSignal"),
        ("AutoIncrement_RBV",        "EpicsSignalRO"),
        ("AutoSave",                 "EpicsSignal"),
        ("AutoSave_RBV",             "EpicsSignalRO"),
        ("FileWriteMode",            "EpicsSignal"),
        ("FileWriteMode_RBV",        "EpicsSignalRO"),
        ("NumCapture",               "EpicsSignal"),
        ("NumCapture_RBV",           "EpicsSignalRO"),
        ("NumCaptured_RBV",          "EpicsSignalRO"),
        ("Capture",                  "EpicsSignal"),
        ("Capture_RBV",              "EpicsSignalRO"),
        ("WriteFile",                "EpicsSignal"),
        ("WriteFile_RBV",            "EpicsSignalRO"),
        ("ReadFile",                 "EpicsSignal"),
        ("ReadFile_RBV",             "EpicsSignalRO"),
        ("CreateDirectory",          "EpicsSignal"),
        ("CreateDirectory_RBV",      "EpicsSignalRO"),
        ("ArrayCounter",             "EpicsSignal"),
        ("ArrayCounter_RBV",         "EpicsSignalRO"),
        ("ArrayRate_RBV",            "EpicsSignalRO"),
        ("Compression",              "EpicsSignal"),
        ("Compression_RBV",          "EpicsSignalRO"),
        ("NumRowChunks",             "EpicsSignal"),
        ("NumRowChunks_RBV",         "EpicsSignalRO"),
        ("NumColChunks",             "EpicsSignal"),
        ("NumColChunks_RBV",         "EpicsSignalRO"),
        ("NumFramesChunks",          "EpicsSignal"),
        ("NumFramesChunks_RBV",      "EpicsSignalRO"),
        ("NDAttributeChunk",         "EpicsSignal"),
        ("NDAttributeChunk_RBV",     "EpicsSignalRO"),
        ("BoundaryAlign",            "EpicsSignal"),
        ("BoundaryAlign_RBV",        "EpicsSignalRO"),
        ("BoundaryThreshold",        "EpicsSignal"),
        ("BoundaryThreshold_RBV",    "EpicsSignalRO"),
        ("IOSpeed",                  "EpicsSignalRO"),
        ("StoreAttr",                "EpicsSignal"),
        ("StoreAttr_RBV",            "EpicsSignalRO"),
        ("StorePerform",             "EpicsSignal"),
        ("StorePerform_RBV",         "EpicsSignalRO"),
        ("WriteStatus",              "EpicsSignalRO"),
        ("WriteMessage",             "EpicsSignalRO(char_waveform)"),
        ("XMLFileName",              "EpicsSignal(char_waveform)"),
        ("XMLFileName_RBV",          "EpicsSignalRO(char_waveform)"),
        ("LazyOpen",                 "EpicsSignal"),
        ("LazyOpen_RBV",             "EpicsSignalRO"),
        ("TempSuffix",               "EpicsSignal(char_waveform)"),
        ("TempSuffix_RBV",           "EpicsSignalRO(char_waveform)"),
    ]:
        pvs.append((hdf_prefix + suffix, kind))

    return pvs


# ---------------------------------------------------------------------------
# get_pv_types() — referenced by pixi 'pvs' task
# ---------------------------------------------------------------------------

def get_pv_types() -> None:
    """Print a table of every EPICS PV the profile connects to, with its type.

    This is the function called by the pixi ``pvs`` task::

        pixi run pvs
        # ipython --profile-dir=. -c 'get_pv_types(); exit()'
    """
    inventory = build_inventory()

    total = 0
    # Count unique PV names (some appear in multiple devices)
    seen: set = set()
    lines = []
    for device_name, pvlist in sorted(inventory.items()):
        for pvname, kind in pvlist:
            unique = pvname not in seen
            seen.add(pvname)
            lines.append((device_name, pvname, kind, unique))
            total += 1

    # Print header
    w_dev  = max(len(r[0]) for r in lines) + 2
    w_pv   = max(len(r[1]) for r in lines) + 2
    w_kind = max(len(r[2]) for r in lines) + 2
    header = f"{'Device':<{w_dev}}{'PV Name':<{w_pv}}{'Type':<{w_kind}}Unique"
    print(header)
    print("-" * len(header))
    for device_name, pvname, kind, unique in lines:
        print(f"{device_name:<{w_dev}}{pvname:<{w_pv}}{kind:<{w_kind}}{'*' if unique else ''}")
    print()
    print(f"Total entries: {total}   Unique PV names: {len(seen)}")


# ---------------------------------------------------------------------------
# Flat PV list helpers for caproto IOC builders
# ---------------------------------------------------------------------------

def all_pvnames() -> List[str]:
    """Return a deduplicated, sorted list of every PV name in the inventory."""
    seen: set = set()
    out: List[str] = []
    for pvlist in build_inventory().values():
        for pvname, _ in pvlist:
            if pvname not in seen:
                seen.add(pvname)
                out.append(pvname)
    return sorted(out)


def pvnames_by_prefix(prefix: str) -> List[str]:
    """Return PV names that start with *prefix* (useful for slicing by IOC)."""
    return [pv for pv in all_pvnames() if pv.startswith(prefix)]


# <<< AUTO-GENERATED by check_drift.py --write — do not edit below >>>

def build_inventory() -> dict:
    """Auto-generated PV inventory.  Regenerate with: pixi run sim-check-drift -- --write"""
    inventory: dict = {}

    # appes_t
    inventory['appes_t'] = [
        ('XF:23ID2-ES{APPES:1-Ax:R}Mtr.ACCL', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:R}Mtr.DIR', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:R}Mtr.DMOV', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:R}Mtr.EGU', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:R}Mtr.FOFF', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:R}Mtr.HLM', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:R}Mtr.HLS', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:R}Mtr.HOMF', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:R}Mtr.HOMR', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:R}Mtr.LLM', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:R}Mtr.LLS', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:R}Mtr.MOVN', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:R}Mtr.OFF', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:R}Mtr.RBV', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:R}Mtr.SET', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:R}Mtr.STOP', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:R}Mtr.TDIR', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:R}Mtr.VAL', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:R}Mtr.VELO', 'auto'),
    ]

    # appes_x
    inventory['appes_x'] = [
        ('XF:23ID2-ES{APPES:1-Ax:X}Mtr.ACCL', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:X}Mtr.DIR', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:X}Mtr.DMOV', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:X}Mtr.EGU', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:X}Mtr.FOFF', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:X}Mtr.HLM', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:X}Mtr.HLS', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:X}Mtr.HOMF', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:X}Mtr.HOMR', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:X}Mtr.LLM', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:X}Mtr.LLS', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:X}Mtr.MOVN', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:X}Mtr.OFF', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:X}Mtr.RBV', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:X}Mtr.SET', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:X}Mtr.STOP', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:X}Mtr.TDIR', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:X}Mtr.VAL', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:X}Mtr.VELO', 'auto'),
    ]

    # appes_y
    inventory['appes_y'] = [
        ('XF:23ID2-ES{APPES:1-Ax:Y}Mtr.ACCL', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:Y}Mtr.DIR', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:Y}Mtr.DMOV', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:Y}Mtr.EGU', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:Y}Mtr.FOFF', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:Y}Mtr.HLM', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:Y}Mtr.HLS', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:Y}Mtr.HOMF', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:Y}Mtr.HOMR', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:Y}Mtr.LLM', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:Y}Mtr.LLS', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:Y}Mtr.MOVN', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:Y}Mtr.OFF', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:Y}Mtr.RBV', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:Y}Mtr.SET', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:Y}Mtr.STOP', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:Y}Mtr.TDIR', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:Y}Mtr.VAL', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:Y}Mtr.VELO', 'auto'),
    ]

    # appes_z
    inventory['appes_z'] = [
        ('XF:23ID2-ES{APPES:1-Ax:Z}Mtr.ACCL', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:Z}Mtr.DIR', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:Z}Mtr.DMOV', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:Z}Mtr.EGU', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:Z}Mtr.FOFF', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:Z}Mtr.HLM', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:Z}Mtr.HLS', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:Z}Mtr.HOMF', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:Z}Mtr.HOMR', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:Z}Mtr.LLM', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:Z}Mtr.LLS', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:Z}Mtr.MOVN', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:Z}Mtr.OFF', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:Z}Mtr.RBV', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:Z}Mtr.SET', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:Z}Mtr.STOP', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:Z}Mtr.TDIR', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:Z}Mtr.VAL', 'auto'),
        ('XF:23ID2-ES{APPES:1-Ax:Z}Mtr.VELO', 'auto'),
    ]

    # au_mesh
    inventory['au_mesh'] = [
        ('XF:23ID2-BI{AuMesh:1-Ax:Y}Mtr.ACCL', 'auto'),
        ('XF:23ID2-BI{AuMesh:1-Ax:Y}Mtr.DIR', 'auto'),
        ('XF:23ID2-BI{AuMesh:1-Ax:Y}Mtr.DMOV', 'auto'),
        ('XF:23ID2-BI{AuMesh:1-Ax:Y}Mtr.EGU', 'auto'),
        ('XF:23ID2-BI{AuMesh:1-Ax:Y}Mtr.FOFF', 'auto'),
        ('XF:23ID2-BI{AuMesh:1-Ax:Y}Mtr.HLM', 'auto'),
        ('XF:23ID2-BI{AuMesh:1-Ax:Y}Mtr.HLS', 'auto'),
        ('XF:23ID2-BI{AuMesh:1-Ax:Y}Mtr.HOMF', 'auto'),
        ('XF:23ID2-BI{AuMesh:1-Ax:Y}Mtr.HOMR', 'auto'),
        ('XF:23ID2-BI{AuMesh:1-Ax:Y}Mtr.LLM', 'auto'),
        ('XF:23ID2-BI{AuMesh:1-Ax:Y}Mtr.LLS', 'auto'),
        ('XF:23ID2-BI{AuMesh:1-Ax:Y}Mtr.MOVN', 'auto'),
        ('XF:23ID2-BI{AuMesh:1-Ax:Y}Mtr.OFF', 'auto'),
        ('XF:23ID2-BI{AuMesh:1-Ax:Y}Mtr.RBV', 'auto'),
        ('XF:23ID2-BI{AuMesh:1-Ax:Y}Mtr.SET', 'auto'),
        ('XF:23ID2-BI{AuMesh:1-Ax:Y}Mtr.STOP', 'auto'),
        ('XF:23ID2-BI{AuMesh:1-Ax:Y}Mtr.TDIR', 'auto'),
        ('XF:23ID2-BI{AuMesh:1-Ax:Y}Mtr.VAL', 'auto'),
        ('XF:23ID2-BI{AuMesh:1-Ax:Y}Mtr.VELO', 'auto'),
    ]

    # aumesh_sclr_decade
    inventory['aumesh_sclr_decade'] = [
        ('XF:23ID2-ES{CurrAmp:2}Gain:Decade-SP', 'auto'),
    ]

    # aumesh_sclr_gain
    inventory['aumesh_sclr_gain'] = [
        ('XF:23ID2-ES{CurrAmp:2}Gain:Val-SP', 'auto'),
    ]

    # bdc_x
    inventory['bdc_x'] = [
        ('XF:23ID2-OP{IRm-Ax:X}Mtr.ACCL', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:X}Mtr.DIR', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:X}Mtr.DMOV', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:X}Mtr.EGU', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:X}Mtr.FOFF', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:X}Mtr.HLM', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:X}Mtr.HLS', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:X}Mtr.HOMF', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:X}Mtr.HOMR', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:X}Mtr.LLM', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:X}Mtr.LLS', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:X}Mtr.MOVN', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:X}Mtr.OFF', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:X}Mtr.RBV', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:X}Mtr.SET', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:X}Mtr.STOP', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:X}Mtr.TDIR', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:X}Mtr.VAL', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:X}Mtr.VELO', 'auto'),
    ]

    # bdc_y
    inventory['bdc_y'] = [
        ('XF:23ID2-OP{IRm-Ax:Y}Mtr.ACCL', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:Y}Mtr.DIR', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:Y}Mtr.DMOV', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:Y}Mtr.EGU', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:Y}Mtr.FOFF', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:Y}Mtr.HLM', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:Y}Mtr.HLS', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:Y}Mtr.HOMF', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:Y}Mtr.HOMR', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:Y}Mtr.LLM', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:Y}Mtr.LLS', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:Y}Mtr.MOVN', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:Y}Mtr.OFF', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:Y}Mtr.RBV', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:Y}Mtr.SET', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:Y}Mtr.STOP', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:Y}Mtr.TDIR', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:Y}Mtr.VAL', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:Y}Mtr.VELO', 'auto'),
    ]

    # bdc_z
    inventory['bdc_z'] = [
        ('XF:23ID2-OP{IRm-Ax:Z}Mtr.ACCL', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:Z}Mtr.DIR', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:Z}Mtr.DMOV', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:Z}Mtr.EGU', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:Z}Mtr.FOFF', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:Z}Mtr.HLM', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:Z}Mtr.HLS', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:Z}Mtr.HOMF', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:Z}Mtr.HOMR', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:Z}Mtr.LLM', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:Z}Mtr.LLS', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:Z}Mtr.MOVN', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:Z}Mtr.OFF', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:Z}Mtr.RBV', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:Z}Mtr.SET', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:Z}Mtr.STOP', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:Z}Mtr.TDIR', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:Z}Mtr.VAL', 'auto'),
        ('XF:23ID2-OP{IRm-Ax:Z}Mtr.VELO', 'auto'),
    ]

    # bt_gv1_close
    inventory['bt_gv1_close'] = [
        ('XF:23ID2-VA{BT-GV:1}Cmd:Cls-Cmd', 'auto'),
    ]

    # bt_gv1_open
    inventory['bt_gv1_open'] = [
        ('XF:23ID2-VA{BT-GV:1}Cmd:Opn-Cmd', 'auto'),
    ]

    # channel
    inventory['channel'] = [
        ('XF:23ID2-ES{Xsp:1}:C1SCA:0:Value_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:C1SCA:10:Value_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:C1SCA:1:Value_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:C1SCA:2:Value_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:C1SCA:3:Value_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:C1SCA:4:Value_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:C1SCA:5:Value_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:C1SCA:6:Value_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:C1SCA:7:Value_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:C1SCA:8:Value_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:C1SCA:9:Value_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:MCA1:ArrayData', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:MCA1:ArrayData.EGU', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:MCA1ROI:1:MinX', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:MCA1ROI:1:Name', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:MCA1ROI:1:SizeX', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:MCA1ROI:1:TSTotal', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:MCA1ROI:1:Total_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:MCA1ROI:1:Use', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:MCA1ROI:1:Use_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:MCA1ROI:2:MinX', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:MCA1ROI:2:Name', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:MCA1ROI:2:SizeX', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:MCA1ROI:2:TSTotal', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:MCA1ROI:2:Total_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:MCA1ROI:2:Use', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:MCA1ROI:2:Use_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:MCA1ROI:3:MinX', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:MCA1ROI:3:Name', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:MCA1ROI:3:SizeX', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:MCA1ROI:3:TSTotal', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:MCA1ROI:3:Total_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:MCA1ROI:3:Use', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:MCA1ROI:3:Use_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:MCA1ROI:4:MinX', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:MCA1ROI:4:Name', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:MCA1ROI:4:SizeX', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:MCA1ROI:4:TSTotal', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:MCA1ROI:4:Total_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:MCA1ROI:4:Use', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:MCA1ROI:4:Use_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:MCA1ROI:TSAcquiring', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:MCA1ROI:TSControl', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:MCA1ROI:TSCurrentPoint', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:MCA1ROI:TSNumPoints', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:MCA1ROI:TSRead', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:MCA1ROI:TSRead.SCAN', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:MCASUM1:ArrayData', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:MCASUM1:ArrayData.EGU', 'auto'),
    ]

    # degas
    inventory['degas'] = [
        ('XF:23ID2-ES{SPECS-PS1}Cmd:Degas-Cmd', 'auto'),
    ]

    # diag1_y
    inventory['diag1_y'] = [
        ('XF:23ID2-BI{Diag:1-Ax:Y}Mtr.ACCL', 'auto'),
        ('XF:23ID2-BI{Diag:1-Ax:Y}Mtr.DIR', 'auto'),
        ('XF:23ID2-BI{Diag:1-Ax:Y}Mtr.DMOV', 'auto'),
        ('XF:23ID2-BI{Diag:1-Ax:Y}Mtr.EGU', 'auto'),
        ('XF:23ID2-BI{Diag:1-Ax:Y}Mtr.FOFF', 'auto'),
        ('XF:23ID2-BI{Diag:1-Ax:Y}Mtr.HLM', 'auto'),
        ('XF:23ID2-BI{Diag:1-Ax:Y}Mtr.HLS', 'auto'),
        ('XF:23ID2-BI{Diag:1-Ax:Y}Mtr.HOMF', 'auto'),
        ('XF:23ID2-BI{Diag:1-Ax:Y}Mtr.HOMR', 'auto'),
        ('XF:23ID2-BI{Diag:1-Ax:Y}Mtr.LLM', 'auto'),
        ('XF:23ID2-BI{Diag:1-Ax:Y}Mtr.LLS', 'auto'),
        ('XF:23ID2-BI{Diag:1-Ax:Y}Mtr.MOVN', 'auto'),
        ('XF:23ID2-BI{Diag:1-Ax:Y}Mtr.OFF', 'auto'),
        ('XF:23ID2-BI{Diag:1-Ax:Y}Mtr.RBV', 'auto'),
        ('XF:23ID2-BI{Diag:1-Ax:Y}Mtr.SET', 'auto'),
        ('XF:23ID2-BI{Diag:1-Ax:Y}Mtr.STOP', 'auto'),
        ('XF:23ID2-BI{Diag:1-Ax:Y}Mtr.TDIR', 'auto'),
        ('XF:23ID2-BI{Diag:1-Ax:Y}Mtr.VAL', 'auto'),
        ('XF:23ID2-BI{Diag:1-Ax:Y}Mtr.VELO', 'auto'),
    ]

    # diag3_y
    inventory['diag3_y'] = [
        ('XF:23ID2-BI{Diag:3-Ax:Y}Mtr.ACCL', 'auto'),
        ('XF:23ID2-BI{Diag:3-Ax:Y}Mtr.DIR', 'auto'),
        ('XF:23ID2-BI{Diag:3-Ax:Y}Mtr.DMOV', 'auto'),
        ('XF:23ID2-BI{Diag:3-Ax:Y}Mtr.EGU', 'auto'),
        ('XF:23ID2-BI{Diag:3-Ax:Y}Mtr.FOFF', 'auto'),
        ('XF:23ID2-BI{Diag:3-Ax:Y}Mtr.HLM', 'auto'),
        ('XF:23ID2-BI{Diag:3-Ax:Y}Mtr.HLS', 'auto'),
        ('XF:23ID2-BI{Diag:3-Ax:Y}Mtr.HOMF', 'auto'),
        ('XF:23ID2-BI{Diag:3-Ax:Y}Mtr.HOMR', 'auto'),
        ('XF:23ID2-BI{Diag:3-Ax:Y}Mtr.LLM', 'auto'),
        ('XF:23ID2-BI{Diag:3-Ax:Y}Mtr.LLS', 'auto'),
        ('XF:23ID2-BI{Diag:3-Ax:Y}Mtr.MOVN', 'auto'),
        ('XF:23ID2-BI{Diag:3-Ax:Y}Mtr.OFF', 'auto'),
        ('XF:23ID2-BI{Diag:3-Ax:Y}Mtr.RBV', 'auto'),
        ('XF:23ID2-BI{Diag:3-Ax:Y}Mtr.SET', 'auto'),
        ('XF:23ID2-BI{Diag:3-Ax:Y}Mtr.STOP', 'auto'),
        ('XF:23ID2-BI{Diag:3-Ax:Y}Mtr.TDIR', 'auto'),
        ('XF:23ID2-BI{Diag:3-Ax:Y}Mtr.VAL', 'auto'),
        ('XF:23ID2-BI{Diag:3-Ax:Y}Mtr.VELO', 'auto'),
    ]

    # diag4_y
    inventory['diag4_y'] = [
        ('XF:23ID2-BI{Diag:4-Ax:Y}Mtr.ACCL', 'auto'),
        ('XF:23ID2-BI{Diag:4-Ax:Y}Mtr.DIR', 'auto'),
        ('XF:23ID2-BI{Diag:4-Ax:Y}Mtr.DMOV', 'auto'),
        ('XF:23ID2-BI{Diag:4-Ax:Y}Mtr.EGU', 'auto'),
        ('XF:23ID2-BI{Diag:4-Ax:Y}Mtr.FOFF', 'auto'),
        ('XF:23ID2-BI{Diag:4-Ax:Y}Mtr.HLM', 'auto'),
        ('XF:23ID2-BI{Diag:4-Ax:Y}Mtr.HLS', 'auto'),
        ('XF:23ID2-BI{Diag:4-Ax:Y}Mtr.HOMF', 'auto'),
        ('XF:23ID2-BI{Diag:4-Ax:Y}Mtr.HOMR', 'auto'),
        ('XF:23ID2-BI{Diag:4-Ax:Y}Mtr.LLM', 'auto'),
        ('XF:23ID2-BI{Diag:4-Ax:Y}Mtr.LLS', 'auto'),
        ('XF:23ID2-BI{Diag:4-Ax:Y}Mtr.MOVN', 'auto'),
        ('XF:23ID2-BI{Diag:4-Ax:Y}Mtr.OFF', 'auto'),
        ('XF:23ID2-BI{Diag:4-Ax:Y}Mtr.RBV', 'auto'),
        ('XF:23ID2-BI{Diag:4-Ax:Y}Mtr.SET', 'auto'),
        ('XF:23ID2-BI{Diag:4-Ax:Y}Mtr.STOP', 'auto'),
        ('XF:23ID2-BI{Diag:4-Ax:Y}Mtr.TDIR', 'auto'),
        ('XF:23ID2-BI{Diag:4-Ax:Y}Mtr.VAL', 'auto'),
        ('XF:23ID2-BI{Diag:4-Ax:Y}Mtr.VELO', 'auto'),
    ]

    # dm1_diag
    inventory['dm1_diag'] = [
        ('XF:23ID2-OP{DM1:FS-Ax:Y}Mtr.ACCL', 'auto'),
        ('XF:23ID2-OP{DM1:FS-Ax:Y}Mtr.DIR', 'auto'),
        ('XF:23ID2-OP{DM1:FS-Ax:Y}Mtr.DMOV', 'auto'),
        ('XF:23ID2-OP{DM1:FS-Ax:Y}Mtr.EGU', 'auto'),
        ('XF:23ID2-OP{DM1:FS-Ax:Y}Mtr.FOFF', 'auto'),
        ('XF:23ID2-OP{DM1:FS-Ax:Y}Mtr.HLM', 'auto'),
        ('XF:23ID2-OP{DM1:FS-Ax:Y}Mtr.HLS', 'auto'),
        ('XF:23ID2-OP{DM1:FS-Ax:Y}Mtr.HOMF', 'auto'),
        ('XF:23ID2-OP{DM1:FS-Ax:Y}Mtr.HOMR', 'auto'),
        ('XF:23ID2-OP{DM1:FS-Ax:Y}Mtr.LLM', 'auto'),
        ('XF:23ID2-OP{DM1:FS-Ax:Y}Mtr.LLS', 'auto'),
        ('XF:23ID2-OP{DM1:FS-Ax:Y}Mtr.MOVN', 'auto'),
        ('XF:23ID2-OP{DM1:FS-Ax:Y}Mtr.OFF', 'auto'),
        ('XF:23ID2-OP{DM1:FS-Ax:Y}Mtr.RBV', 'auto'),
        ('XF:23ID2-OP{DM1:FS-Ax:Y}Mtr.SET', 'auto'),
        ('XF:23ID2-OP{DM1:FS-Ax:Y}Mtr.STOP', 'auto'),
        ('XF:23ID2-OP{DM1:FS-Ax:Y}Mtr.TDIR', 'auto'),
        ('XF:23ID2-OP{DM1:FS-Ax:Y}Mtr.VAL', 'auto'),
        ('XF:23ID2-OP{DM1:FS-Ax:Y}Mtr.VELO', 'auto'),
    ]

    # dm1_gv2_close
    inventory['dm1_gv2_close'] = [
        ('XF:23ID2-VA{DM1-GV:2}Cmd:Cls-Cmd', 'auto'),
    ]

    # dm1_gv2_open
    inventory['dm1_gv2_open'] = [
        ('XF:23ID2-VA{DM1-GV:2}Cmd:Opn-Cmd', 'auto'),
    ]

    # dm1_roll
    inventory['dm1_roll'] = [
        ('XF:23ID2-OP{DM1-Ax:Roll}Mtr.ACCL', 'auto'),
        ('XF:23ID2-OP{DM1-Ax:Roll}Mtr.DIR', 'auto'),
        ('XF:23ID2-OP{DM1-Ax:Roll}Mtr.DMOV', 'auto'),
        ('XF:23ID2-OP{DM1-Ax:Roll}Mtr.EGU', 'auto'),
        ('XF:23ID2-OP{DM1-Ax:Roll}Mtr.FOFF', 'auto'),
        ('XF:23ID2-OP{DM1-Ax:Roll}Mtr.HLM', 'auto'),
        ('XF:23ID2-OP{DM1-Ax:Roll}Mtr.HLS', 'auto'),
        ('XF:23ID2-OP{DM1-Ax:Roll}Mtr.HOMF', 'auto'),
        ('XF:23ID2-OP{DM1-Ax:Roll}Mtr.HOMR', 'auto'),
        ('XF:23ID2-OP{DM1-Ax:Roll}Mtr.LLM', 'auto'),
        ('XF:23ID2-OP{DM1-Ax:Roll}Mtr.LLS', 'auto'),
        ('XF:23ID2-OP{DM1-Ax:Roll}Mtr.MOVN', 'auto'),
        ('XF:23ID2-OP{DM1-Ax:Roll}Mtr.OFF', 'auto'),
        ('XF:23ID2-OP{DM1-Ax:Roll}Mtr.RBV', 'auto'),
        ('XF:23ID2-OP{DM1-Ax:Roll}Mtr.SET', 'auto'),
        ('XF:23ID2-OP{DM1-Ax:Roll}Mtr.STOP', 'auto'),
        ('XF:23ID2-OP{DM1-Ax:Roll}Mtr.TDIR', 'auto'),
        ('XF:23ID2-OP{DM1-Ax:Roll}Mtr.VAL', 'auto'),
        ('XF:23ID2-OP{DM1-Ax:Roll}Mtr.VELO', 'auto'),
    ]

    # dm1_slt
    inventory['dm1_slt'] = [
        ('XF:23ID2-OP{DM1:HSlt-Ax:X}Mtr.ACCL', 'auto'),
        ('XF:23ID2-OP{DM1:HSlt-Ax:X}Mtr.DIR', 'auto'),
        ('XF:23ID2-OP{DM1:HSlt-Ax:X}Mtr.DMOV', 'auto'),
        ('XF:23ID2-OP{DM1:HSlt-Ax:X}Mtr.EGU', 'auto'),
        ('XF:23ID2-OP{DM1:HSlt-Ax:X}Mtr.FOFF', 'auto'),
        ('XF:23ID2-OP{DM1:HSlt-Ax:X}Mtr.HLM', 'auto'),
        ('XF:23ID2-OP{DM1:HSlt-Ax:X}Mtr.HLS', 'auto'),
        ('XF:23ID2-OP{DM1:HSlt-Ax:X}Mtr.HOMF', 'auto'),
        ('XF:23ID2-OP{DM1:HSlt-Ax:X}Mtr.HOMR', 'auto'),
        ('XF:23ID2-OP{DM1:HSlt-Ax:X}Mtr.LLM', 'auto'),
        ('XF:23ID2-OP{DM1:HSlt-Ax:X}Mtr.LLS', 'auto'),
        ('XF:23ID2-OP{DM1:HSlt-Ax:X}Mtr.MOVN', 'auto'),
        ('XF:23ID2-OP{DM1:HSlt-Ax:X}Mtr.OFF', 'auto'),
        ('XF:23ID2-OP{DM1:HSlt-Ax:X}Mtr.RBV', 'auto'),
        ('XF:23ID2-OP{DM1:HSlt-Ax:X}Mtr.SET', 'auto'),
        ('XF:23ID2-OP{DM1:HSlt-Ax:X}Mtr.STOP', 'auto'),
        ('XF:23ID2-OP{DM1:HSlt-Ax:X}Mtr.TDIR', 'auto'),
        ('XF:23ID2-OP{DM1:HSlt-Ax:X}Mtr.VAL', 'auto'),
        ('XF:23ID2-OP{DM1:HSlt-Ax:X}Mtr.VELO', 'auto'),
    ]

    # dm1_x
    inventory['dm1_x'] = [
        ('XF:23ID2-OP{DM1-Ax:X}Mtr.ACCL', 'auto'),
        ('XF:23ID2-OP{DM1-Ax:X}Mtr.DIR', 'auto'),
        ('XF:23ID2-OP{DM1-Ax:X}Mtr.DMOV', 'auto'),
        ('XF:23ID2-OP{DM1-Ax:X}Mtr.EGU', 'auto'),
        ('XF:23ID2-OP{DM1-Ax:X}Mtr.FOFF', 'auto'),
        ('XF:23ID2-OP{DM1-Ax:X}Mtr.HLM', 'auto'),
        ('XF:23ID2-OP{DM1-Ax:X}Mtr.HLS', 'auto'),
        ('XF:23ID2-OP{DM1-Ax:X}Mtr.HOMF', 'auto'),
        ('XF:23ID2-OP{DM1-Ax:X}Mtr.HOMR', 'auto'),
        ('XF:23ID2-OP{DM1-Ax:X}Mtr.LLM', 'auto'),
        ('XF:23ID2-OP{DM1-Ax:X}Mtr.LLS', 'auto'),
        ('XF:23ID2-OP{DM1-Ax:X}Mtr.MOVN', 'auto'),
        ('XF:23ID2-OP{DM1-Ax:X}Mtr.OFF', 'auto'),
        ('XF:23ID2-OP{DM1-Ax:X}Mtr.RBV', 'auto'),
        ('XF:23ID2-OP{DM1-Ax:X}Mtr.SET', 'auto'),
        ('XF:23ID2-OP{DM1-Ax:X}Mtr.STOP', 'auto'),
        ('XF:23ID2-OP{DM1-Ax:X}Mtr.TDIR', 'auto'),
        ('XF:23ID2-OP{DM1-Ax:X}Mtr.VAL', 'auto'),
        ('XF:23ID2-OP{DM1-Ax:X}Mtr.VELO', 'auto'),
    ]

    # dm2_ds_diag
    inventory['dm2_ds_diag'] = [
        ('XF:23ID2-OP{DM2:FSPhDiod-Ax:Y}Mtr.ACCL', 'auto'),
        ('XF:23ID2-OP{DM2:FSPhDiod-Ax:Y}Mtr.DIR', 'auto'),
        ('XF:23ID2-OP{DM2:FSPhDiod-Ax:Y}Mtr.DMOV', 'auto'),
        ('XF:23ID2-OP{DM2:FSPhDiod-Ax:Y}Mtr.EGU', 'auto'),
        ('XF:23ID2-OP{DM2:FSPhDiod-Ax:Y}Mtr.FOFF', 'auto'),
        ('XF:23ID2-OP{DM2:FSPhDiod-Ax:Y}Mtr.HLM', 'auto'),
        ('XF:23ID2-OP{DM2:FSPhDiod-Ax:Y}Mtr.HLS', 'auto'),
        ('XF:23ID2-OP{DM2:FSPhDiod-Ax:Y}Mtr.HOMF', 'auto'),
        ('XF:23ID2-OP{DM2:FSPhDiod-Ax:Y}Mtr.HOMR', 'auto'),
        ('XF:23ID2-OP{DM2:FSPhDiod-Ax:Y}Mtr.LLM', 'auto'),
        ('XF:23ID2-OP{DM2:FSPhDiod-Ax:Y}Mtr.LLS', 'auto'),
        ('XF:23ID2-OP{DM2:FSPhDiod-Ax:Y}Mtr.MOVN', 'auto'),
        ('XF:23ID2-OP{DM2:FSPhDiod-Ax:Y}Mtr.OFF', 'auto'),
        ('XF:23ID2-OP{DM2:FSPhDiod-Ax:Y}Mtr.RBV', 'auto'),
        ('XF:23ID2-OP{DM2:FSPhDiod-Ax:Y}Mtr.SET', 'auto'),
        ('XF:23ID2-OP{DM2:FSPhDiod-Ax:Y}Mtr.STOP', 'auto'),
        ('XF:23ID2-OP{DM2:FSPhDiod-Ax:Y}Mtr.TDIR', 'auto'),
        ('XF:23ID2-OP{DM2:FSPhDiod-Ax:Y}Mtr.VAL', 'auto'),
        ('XF:23ID2-OP{DM2:FSPhDiod-Ax:Y}Mtr.VELO', 'auto'),
    ]

    # dm2_us_diag
    inventory['dm2_us_diag'] = [
        ('XF:23ID2-OP{DM2:FS-Ax:Y}Mtr.ACCL', 'auto'),
        ('XF:23ID2-OP{DM2:FS-Ax:Y}Mtr.DIR', 'auto'),
        ('XF:23ID2-OP{DM2:FS-Ax:Y}Mtr.DMOV', 'auto'),
        ('XF:23ID2-OP{DM2:FS-Ax:Y}Mtr.EGU', 'auto'),
        ('XF:23ID2-OP{DM2:FS-Ax:Y}Mtr.FOFF', 'auto'),
        ('XF:23ID2-OP{DM2:FS-Ax:Y}Mtr.HLM', 'auto'),
        ('XF:23ID2-OP{DM2:FS-Ax:Y}Mtr.HLS', 'auto'),
        ('XF:23ID2-OP{DM2:FS-Ax:Y}Mtr.HOMF', 'auto'),
        ('XF:23ID2-OP{DM2:FS-Ax:Y}Mtr.HOMR', 'auto'),
        ('XF:23ID2-OP{DM2:FS-Ax:Y}Mtr.LLM', 'auto'),
        ('XF:23ID2-OP{DM2:FS-Ax:Y}Mtr.LLS', 'auto'),
        ('XF:23ID2-OP{DM2:FS-Ax:Y}Mtr.MOVN', 'auto'),
        ('XF:23ID2-OP{DM2:FS-Ax:Y}Mtr.OFF', 'auto'),
        ('XF:23ID2-OP{DM2:FS-Ax:Y}Mtr.RBV', 'auto'),
        ('XF:23ID2-OP{DM2:FS-Ax:Y}Mtr.SET', 'auto'),
        ('XF:23ID2-OP{DM2:FS-Ax:Y}Mtr.STOP', 'auto'),
        ('XF:23ID2-OP{DM2:FS-Ax:Y}Mtr.TDIR', 'auto'),
        ('XF:23ID2-OP{DM2:FS-Ax:Y}Mtr.VAL', 'auto'),
        ('XF:23ID2-OP{DM2:FS-Ax:Y}Mtr.VELO', 'auto'),
    ]

    # dm2_xctr
    inventory['dm2_xctr'] = [
        ('XF:23ID2-OP{DM2:Slt-Ax:XCtr}Mtr.ACCL', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:XCtr}Mtr.DIR', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:XCtr}Mtr.DMOV', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:XCtr}Mtr.EGU', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:XCtr}Mtr.FOFF', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:XCtr}Mtr.HLM', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:XCtr}Mtr.HLS', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:XCtr}Mtr.HOMF', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:XCtr}Mtr.HOMR', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:XCtr}Mtr.LLM', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:XCtr}Mtr.LLS', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:XCtr}Mtr.MOVN', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:XCtr}Mtr.OFF', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:XCtr}Mtr.RBV', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:XCtr}Mtr.SET', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:XCtr}Mtr.STOP', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:XCtr}Mtr.TDIR', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:XCtr}Mtr.VAL', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:XCtr}Mtr.VELO', 'auto'),
    ]

    # dm2_xgap
    inventory['dm2_xgap'] = [
        ('XF:23ID2-OP{DM2:Slt-Ax:XGap}Mtr.ACCL', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:XGap}Mtr.DIR', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:XGap}Mtr.DMOV', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:XGap}Mtr.EGU', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:XGap}Mtr.FOFF', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:XGap}Mtr.HLM', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:XGap}Mtr.HLS', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:XGap}Mtr.HOMF', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:XGap}Mtr.HOMR', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:XGap}Mtr.LLM', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:XGap}Mtr.LLS', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:XGap}Mtr.MOVN', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:XGap}Mtr.OFF', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:XGap}Mtr.RBV', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:XGap}Mtr.SET', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:XGap}Mtr.STOP', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:XGap}Mtr.TDIR', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:XGap}Mtr.VAL', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:XGap}Mtr.VELO', 'auto'),
    ]

    # dm2_yctr
    inventory['dm2_yctr'] = [
        ('XF:23ID2-OP{DM2:Slt-Ax:YCtr}Mtr.ACCL', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:YCtr}Mtr.DIR', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:YCtr}Mtr.DMOV', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:YCtr}Mtr.EGU', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:YCtr}Mtr.FOFF', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:YCtr}Mtr.HLM', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:YCtr}Mtr.HLS', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:YCtr}Mtr.HOMF', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:YCtr}Mtr.HOMR', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:YCtr}Mtr.LLM', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:YCtr}Mtr.LLS', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:YCtr}Mtr.MOVN', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:YCtr}Mtr.OFF', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:YCtr}Mtr.RBV', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:YCtr}Mtr.SET', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:YCtr}Mtr.STOP', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:YCtr}Mtr.TDIR', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:YCtr}Mtr.VAL', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:YCtr}Mtr.VELO', 'auto'),
    ]

    # dm2_ygap
    inventory['dm2_ygap'] = [
        ('XF:23ID2-OP{DM2:Slt-Ax:YGap}Mtr.ACCL', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:YGap}Mtr.DIR', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:YGap}Mtr.DMOV', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:YGap}Mtr.EGU', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:YGap}Mtr.FOFF', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:YGap}Mtr.HLM', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:YGap}Mtr.HLS', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:YGap}Mtr.HOMF', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:YGap}Mtr.HOMR', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:YGap}Mtr.LLM', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:YGap}Mtr.LLS', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:YGap}Mtr.MOVN', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:YGap}Mtr.OFF', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:YGap}Mtr.RBV', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:YGap}Mtr.SET', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:YGap}Mtr.STOP', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:YGap}Mtr.TDIR', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:YGap}Mtr.VAL', 'auto'),
        ('XF:23ID2-OP{DM2:Slt-Ax:YGap}Mtr.VELO', 'auto'),
    ]

    # ds_shutter
    inventory['ds_shutter'] = [
        ('XF:23ID2-PPS{PSh}Cmd:Cls-Cmd', 'auto'),
        ('XF:23ID2-PPS{PSh}Cmd:Opn-Cmd', 'auto'),
        ('XF:23ID2-PPS{PSh}Pos-Sts', 'auto'),
        ('XF:23ID2-PPS{PSh}Sts:FailCls-Sts', 'auto'),
        ('XF:23ID2-PPS{PSh}Sts:FailOpn-Sts', 'auto'),
    ]

    # epu1
    inventory['epu1'] = [
        ('SR:C23-ID:G1A{EPU:1-Ax:Gap}-Mtr.STOP', 'auto'),
        ('SR:C23-ID:G1A{EPU:1-Ax:Phase}-Mtr.STOP', 'auto'),
        ('XF:23ID-ID{EPU:1-Ax:Gap}Pos-I', 'auto'),
        ('XF:23ID-ID{EPU:1-Ax:Gap}Pos-SP', 'auto'),
        ('XF:23ID-ID{EPU:1-Ax:Phase}Pos-I', 'auto'),
        ('XF:23ID-ID{EPU:1-Ax:Phase}Pos-SP', 'auto'),
        ('XF:23ID-ID{EPU:1-FLT}Calc1.OUT$', 'auto'),
        ('XF:23ID-ID{EPU:1-FLT}Enbl:Inp1-Sel', 'auto'),
        ('XF:23ID-ID{EPU:1-FLT}Enbl:Out1-Sel', 'auto'),
        ('XF:23ID-ID{EPU:1-FLT}Sts:Interp1-Sts', 'auto'),
        ('XF:23ID-ID{EPU:1-FLT}Val:DBand1-SP', 'auto'),
        ('XF:23ID-ID{EPU:1-FLT}Val:Inp1-SP', 'auto'),
        ('XF:23ID-ID{EPU:1-FLT}Val:Inp1-SP.DOL$', 'auto'),
        ('XF:23ID-ID{EPU:1-FLT}Val:InpOff1-SP', 'auto'),
        ('XF:23ID-ID{EPU:1-FLT}Val:Out1-I', 'auto'),
        ('XF:23ID-ID{EPU:1-FLT}Val:OutDrv1-I', 'auto'),
        ('XF:23ID-ID{EPU:1-RLT}Calc1.OUT$', 'auto'),
        ('XF:23ID-ID{EPU:1-RLT}Enbl:Inp1-Sel', 'auto'),
        ('XF:23ID-ID{EPU:1-RLT}Enbl:Out1-Sel', 'auto'),
        ('XF:23ID-ID{EPU:1-RLT}Sts:Interp1-Sts', 'auto'),
        ('XF:23ID-ID{EPU:1-RLT}Val:DBand1-SP', 'auto'),
        ('XF:23ID-ID{EPU:1-RLT}Val:Inp1-SP', 'auto'),
        ('XF:23ID-ID{EPU:1-RLT}Val:Inp1-SP.DOL$', 'auto'),
        ('XF:23ID-ID{EPU:1-RLT}Val:InpOff1-SP', 'auto'),
        ('XF:23ID-ID{EPU:1-RLT}Val:Out1-I', 'auto'),
        ('XF:23ID-ID{EPU:1-RLT}Val:OutDrv1-I', 'auto'),
        ('XF:23ID-ID{EPU:1}Val:Table-Sel', 'auto'),
    ]

    # epu1offset
    inventory['epu1offset'] = [
        ('XF:23ID-ID{EPU:1-FLT}Val:InpOff1-SP', 'auto'),
    ]

    # epu1table
    inventory['epu1table'] = [
        ('XF:23ID-ID{EPU:1}Val:Table-Sel', 'auto'),
    ]

    # epu2
    inventory['epu2'] = [
        ('SR:C23-ID:G1A{EPU:2-Ax:Gap}-Mtr.STOP', 'auto'),
        ('SR:C23-ID:G1A{EPU:2-Ax:Phase}-Mtr.STOP', 'auto'),
        ('XF:23ID-ID{EPU:2-Ax:Gap}Pos-I', 'auto'),
        ('XF:23ID-ID{EPU:2-Ax:Gap}Pos-SP', 'auto'),
        ('XF:23ID-ID{EPU:2-Ax:Phase}Pos-I', 'auto'),
        ('XF:23ID-ID{EPU:2-Ax:Phase}Pos-SP', 'auto'),
    ]

    # fe_shutter
    inventory['fe_shutter'] = [
        ('XF:23ID-PPS{Sh:FE}Cmd:Cls-Cmd', 'auto'),
        ('XF:23ID-PPS{Sh:FE}Cmd:Opn-Cmd', 'auto'),
        ('XF:23ID-PPS{Sh:FE}Pos-Sts', 'auto'),
        ('XF:23ID-PPS{Sh:FE}Sts:FailCls-Sts', 'auto'),
        ('XF:23ID-PPS{Sh:FE}Sts:FailOpn-Sts', 'auto'),
    ]

    # feedback
    inventory['feedback'] = [
        ('XF:23ID2-OP{FBck}Sts:FB-Sel', 'auto'),
    ]

    # hkb_pitch
    inventory['hkb_pitch'] = [
        ('XF:23ID2-OP{KB:MirH-Ax:Pitch}Mtr.ACCL', 'auto'),
        ('XF:23ID2-OP{KB:MirH-Ax:Pitch}Mtr.DIR', 'auto'),
        ('XF:23ID2-OP{KB:MirH-Ax:Pitch}Mtr.DMOV', 'auto'),
        ('XF:23ID2-OP{KB:MirH-Ax:Pitch}Mtr.EGU', 'auto'),
        ('XF:23ID2-OP{KB:MirH-Ax:Pitch}Mtr.FOFF', 'auto'),
        ('XF:23ID2-OP{KB:MirH-Ax:Pitch}Mtr.HLM', 'auto'),
        ('XF:23ID2-OP{KB:MirH-Ax:Pitch}Mtr.HLS', 'auto'),
        ('XF:23ID2-OP{KB:MirH-Ax:Pitch}Mtr.HOMF', 'auto'),
        ('XF:23ID2-OP{KB:MirH-Ax:Pitch}Mtr.HOMR', 'auto'),
        ('XF:23ID2-OP{KB:MirH-Ax:Pitch}Mtr.LLM', 'auto'),
        ('XF:23ID2-OP{KB:MirH-Ax:Pitch}Mtr.LLS', 'auto'),
        ('XF:23ID2-OP{KB:MirH-Ax:Pitch}Mtr.MOVN', 'auto'),
        ('XF:23ID2-OP{KB:MirH-Ax:Pitch}Mtr.OFF', 'auto'),
        ('XF:23ID2-OP{KB:MirH-Ax:Pitch}Mtr.RBV', 'auto'),
        ('XF:23ID2-OP{KB:MirH-Ax:Pitch}Mtr.SET', 'auto'),
        ('XF:23ID2-OP{KB:MirH-Ax:Pitch}Mtr.STOP', 'auto'),
        ('XF:23ID2-OP{KB:MirH-Ax:Pitch}Mtr.TDIR', 'auto'),
        ('XF:23ID2-OP{KB:MirH-Ax:Pitch}Mtr.VAL', 'auto'),
        ('XF:23ID2-OP{KB:MirH-Ax:Pitch}Mtr.VELO', 'auto'),
    ]

    # hkb_roll
    inventory['hkb_roll'] = [
        ('XF:23ID2-OP{KB:MirH-Ax:Roll}Mtr.ACCL', 'auto'),
        ('XF:23ID2-OP{KB:MirH-Ax:Roll}Mtr.DIR', 'auto'),
        ('XF:23ID2-OP{KB:MirH-Ax:Roll}Mtr.DMOV', 'auto'),
        ('XF:23ID2-OP{KB:MirH-Ax:Roll}Mtr.EGU', 'auto'),
        ('XF:23ID2-OP{KB:MirH-Ax:Roll}Mtr.FOFF', 'auto'),
        ('XF:23ID2-OP{KB:MirH-Ax:Roll}Mtr.HLM', 'auto'),
        ('XF:23ID2-OP{KB:MirH-Ax:Roll}Mtr.HLS', 'auto'),
        ('XF:23ID2-OP{KB:MirH-Ax:Roll}Mtr.HOMF', 'auto'),
        ('XF:23ID2-OP{KB:MirH-Ax:Roll}Mtr.HOMR', 'auto'),
        ('XF:23ID2-OP{KB:MirH-Ax:Roll}Mtr.LLM', 'auto'),
        ('XF:23ID2-OP{KB:MirH-Ax:Roll}Mtr.LLS', 'auto'),
        ('XF:23ID2-OP{KB:MirH-Ax:Roll}Mtr.MOVN', 'auto'),
        ('XF:23ID2-OP{KB:MirH-Ax:Roll}Mtr.OFF', 'auto'),
        ('XF:23ID2-OP{KB:MirH-Ax:Roll}Mtr.RBV', 'auto'),
        ('XF:23ID2-OP{KB:MirH-Ax:Roll}Mtr.SET', 'auto'),
        ('XF:23ID2-OP{KB:MirH-Ax:Roll}Mtr.STOP', 'auto'),
        ('XF:23ID2-OP{KB:MirH-Ax:Roll}Mtr.TDIR', 'auto'),
        ('XF:23ID2-OP{KB:MirH-Ax:Roll}Mtr.VAL', 'auto'),
        ('XF:23ID2-OP{KB:MirH-Ax:Roll}Mtr.VELO', 'auto'),
    ]

    # ioxas_x
    inventory['ioxas_x'] = [
        ('XF:23ID2-BI{IOXAS:1-Ax:X}Mtr.ACCL', 'auto'),
        ('XF:23ID2-BI{IOXAS:1-Ax:X}Mtr.DIR', 'auto'),
        ('XF:23ID2-BI{IOXAS:1-Ax:X}Mtr.DMOV', 'auto'),
        ('XF:23ID2-BI{IOXAS:1-Ax:X}Mtr.EGU', 'auto'),
        ('XF:23ID2-BI{IOXAS:1-Ax:X}Mtr.FOFF', 'auto'),
        ('XF:23ID2-BI{IOXAS:1-Ax:X}Mtr.HLM', 'auto'),
        ('XF:23ID2-BI{IOXAS:1-Ax:X}Mtr.HLS', 'auto'),
        ('XF:23ID2-BI{IOXAS:1-Ax:X}Mtr.HOMF', 'auto'),
        ('XF:23ID2-BI{IOXAS:1-Ax:X}Mtr.HOMR', 'auto'),
        ('XF:23ID2-BI{IOXAS:1-Ax:X}Mtr.LLM', 'auto'),
        ('XF:23ID2-BI{IOXAS:1-Ax:X}Mtr.LLS', 'auto'),
        ('XF:23ID2-BI{IOXAS:1-Ax:X}Mtr.MOVN', 'auto'),
        ('XF:23ID2-BI{IOXAS:1-Ax:X}Mtr.OFF', 'auto'),
        ('XF:23ID2-BI{IOXAS:1-Ax:X}Mtr.RBV', 'auto'),
        ('XF:23ID2-BI{IOXAS:1-Ax:X}Mtr.SET', 'auto'),
        ('XF:23ID2-BI{IOXAS:1-Ax:X}Mtr.STOP', 'auto'),
        ('XF:23ID2-BI{IOXAS:1-Ax:X}Mtr.TDIR', 'auto'),
        ('XF:23ID2-BI{IOXAS:1-Ax:X}Mtr.VAL', 'auto'),
        ('XF:23ID2-BI{IOXAS:1-Ax:X}Mtr.VELO', 'auto'),
    ]

    # kb_roll
    inventory['kb_roll'] = [
        ('XF:23ID2-OP{KB:base-Ax:Theta}Mtr.ACCL', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Theta}Mtr.DIR', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Theta}Mtr.DMOV', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Theta}Mtr.EGU', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Theta}Mtr.FOFF', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Theta}Mtr.HLM', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Theta}Mtr.HLS', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Theta}Mtr.HOMF', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Theta}Mtr.HOMR', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Theta}Mtr.LLM', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Theta}Mtr.LLS', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Theta}Mtr.MOVN', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Theta}Mtr.OFF', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Theta}Mtr.RBV', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Theta}Mtr.SET', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Theta}Mtr.STOP', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Theta}Mtr.TDIR', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Theta}Mtr.VAL', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Theta}Mtr.VELO', 'auto'),
    ]

    # kb_vert
    inventory['kb_vert'] = [
        ('XF:23ID2-OP{KB:base-Ax:Y_prime}Mtr.ACCL', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Y_prime}Mtr.DIR', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Y_prime}Mtr.DMOV', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Y_prime}Mtr.EGU', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Y_prime}Mtr.FOFF', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Y_prime}Mtr.HLM', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Y_prime}Mtr.HLS', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Y_prime}Mtr.HOMF', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Y_prime}Mtr.HOMR', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Y_prime}Mtr.LLM', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Y_prime}Mtr.LLS', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Y_prime}Mtr.MOVN', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Y_prime}Mtr.OFF', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Y_prime}Mtr.RBV', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Y_prime}Mtr.SET', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Y_prime}Mtr.STOP', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Y_prime}Mtr.TDIR', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Y_prime}Mtr.VAL', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Y_prime}Mtr.VELO', 'auto'),
    ]

    # kb_x
    inventory['kb_x'] = [
        ('XF:23ID2-OP{KB:base-Ax:X}Mtr.ACCL', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:X}Mtr.DIR', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:X}Mtr.DMOV', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:X}Mtr.EGU', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:X}Mtr.FOFF', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:X}Mtr.HLM', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:X}Mtr.HLS', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:X}Mtr.HOMF', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:X}Mtr.HOMR', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:X}Mtr.LLM', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:X}Mtr.LLS', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:X}Mtr.MOVN', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:X}Mtr.OFF', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:X}Mtr.RBV', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:X}Mtr.SET', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:X}Mtr.STOP', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:X}Mtr.TDIR', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:X}Mtr.VAL', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:X}Mtr.VELO', 'auto'),
    ]

    # kb_yi
    inventory['kb_yi'] = [
        ('XF:23ID2-OP{KB:base-Ax:InB}Mtr.ACCL', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:InB}Mtr.DIR', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:InB}Mtr.DMOV', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:InB}Mtr.EGU', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:InB}Mtr.FOFF', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:InB}Mtr.HLM', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:InB}Mtr.HLS', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:InB}Mtr.HOMF', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:InB}Mtr.HOMR', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:InB}Mtr.LLM', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:InB}Mtr.LLS', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:InB}Mtr.MOVN', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:InB}Mtr.OFF', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:InB}Mtr.RBV', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:InB}Mtr.SET', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:InB}Mtr.STOP', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:InB}Mtr.TDIR', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:InB}Mtr.VAL', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:InB}Mtr.VELO', 'auto'),
    ]

    # kb_yo
    inventory['kb_yo'] = [
        ('XF:23ID2-OP{KB:base-Ax:OutB}Mtr.ACCL', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:OutB}Mtr.DIR', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:OutB}Mtr.DMOV', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:OutB}Mtr.EGU', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:OutB}Mtr.FOFF', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:OutB}Mtr.HLM', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:OutB}Mtr.HLS', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:OutB}Mtr.HOMF', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:OutB}Mtr.HOMR', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:OutB}Mtr.LLM', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:OutB}Mtr.LLS', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:OutB}Mtr.MOVN', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:OutB}Mtr.OFF', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:OutB}Mtr.RBV', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:OutB}Mtr.SET', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:OutB}Mtr.STOP', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:OutB}Mtr.TDIR', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:OutB}Mtr.VAL', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:OutB}Mtr.VELO', 'auto'),
    ]

    # kb_z
    inventory['kb_z'] = [
        ('XF:23ID2-OP{KB:base-Ax:Z}Mtr.ACCL', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Z}Mtr.DIR', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Z}Mtr.DMOV', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Z}Mtr.EGU', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Z}Mtr.FOFF', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Z}Mtr.HLM', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Z}Mtr.HLS', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Z}Mtr.HOMF', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Z}Mtr.HOMR', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Z}Mtr.LLM', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Z}Mtr.LLS', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Z}Mtr.MOVN', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Z}Mtr.OFF', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Z}Mtr.RBV', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Z}Mtr.SET', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Z}Mtr.STOP', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Z}Mtr.TDIR', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Z}Mtr.VAL', 'auto'),
        ('XF:23ID2-OP{KB:base-Ax:Z}Mtr.VELO', 'auto'),
    ]

    # kbdiag_rot
    inventory['kbdiag_rot'] = [
        ('XF:23ID2-OP{KB:Diag-Ax:Rot}Mtr.ACCL', 'auto'),
        ('XF:23ID2-OP{KB:Diag-Ax:Rot}Mtr.DIR', 'auto'),
        ('XF:23ID2-OP{KB:Diag-Ax:Rot}Mtr.DMOV', 'auto'),
        ('XF:23ID2-OP{KB:Diag-Ax:Rot}Mtr.EGU', 'auto'),
        ('XF:23ID2-OP{KB:Diag-Ax:Rot}Mtr.FOFF', 'auto'),
        ('XF:23ID2-OP{KB:Diag-Ax:Rot}Mtr.HLM', 'auto'),
        ('XF:23ID2-OP{KB:Diag-Ax:Rot}Mtr.HLS', 'auto'),
        ('XF:23ID2-OP{KB:Diag-Ax:Rot}Mtr.HOMF', 'auto'),
        ('XF:23ID2-OP{KB:Diag-Ax:Rot}Mtr.HOMR', 'auto'),
        ('XF:23ID2-OP{KB:Diag-Ax:Rot}Mtr.LLM', 'auto'),
        ('XF:23ID2-OP{KB:Diag-Ax:Rot}Mtr.LLS', 'auto'),
        ('XF:23ID2-OP{KB:Diag-Ax:Rot}Mtr.MOVN', 'auto'),
        ('XF:23ID2-OP{KB:Diag-Ax:Rot}Mtr.OFF', 'auto'),
        ('XF:23ID2-OP{KB:Diag-Ax:Rot}Mtr.RBV', 'auto'),
        ('XF:23ID2-OP{KB:Diag-Ax:Rot}Mtr.SET', 'auto'),
        ('XF:23ID2-OP{KB:Diag-Ax:Rot}Mtr.STOP', 'auto'),
        ('XF:23ID2-OP{KB:Diag-Ax:Rot}Mtr.TDIR', 'auto'),
        ('XF:23ID2-OP{KB:Diag-Ax:Rot}Mtr.VAL', 'auto'),
        ('XF:23ID2-OP{KB:Diag-Ax:Rot}Mtr.VELO', 'auto'),
    ]

    # kbdiag_y
    inventory['kbdiag_y'] = [
        ('XF:23ID2-OP{KB:Diag-Ax:Z}Mtr.ACCL', 'auto'),
        ('XF:23ID2-OP{KB:Diag-Ax:Z}Mtr.DIR', 'auto'),
        ('XF:23ID2-OP{KB:Diag-Ax:Z}Mtr.DMOV', 'auto'),
        ('XF:23ID2-OP{KB:Diag-Ax:Z}Mtr.EGU', 'auto'),
        ('XF:23ID2-OP{KB:Diag-Ax:Z}Mtr.FOFF', 'auto'),
        ('XF:23ID2-OP{KB:Diag-Ax:Z}Mtr.HLM', 'auto'),
        ('XF:23ID2-OP{KB:Diag-Ax:Z}Mtr.HLS', 'auto'),
        ('XF:23ID2-OP{KB:Diag-Ax:Z}Mtr.HOMF', 'auto'),
        ('XF:23ID2-OP{KB:Diag-Ax:Z}Mtr.HOMR', 'auto'),
        ('XF:23ID2-OP{KB:Diag-Ax:Z}Mtr.LLM', 'auto'),
        ('XF:23ID2-OP{KB:Diag-Ax:Z}Mtr.LLS', 'auto'),
        ('XF:23ID2-OP{KB:Diag-Ax:Z}Mtr.MOVN', 'auto'),
        ('XF:23ID2-OP{KB:Diag-Ax:Z}Mtr.OFF', 'auto'),
        ('XF:23ID2-OP{KB:Diag-Ax:Z}Mtr.RBV', 'auto'),
        ('XF:23ID2-OP{KB:Diag-Ax:Z}Mtr.SET', 'auto'),
        ('XF:23ID2-OP{KB:Diag-Ax:Z}Mtr.STOP', 'auto'),
        ('XF:23ID2-OP{KB:Diag-Ax:Z}Mtr.TDIR', 'auto'),
        ('XF:23ID2-OP{KB:Diag-Ax:Z}Mtr.VAL', 'auto'),
        ('XF:23ID2-OP{KB:Diag-Ax:Z}Mtr.VELO', 'auto'),
    ]

    # kbph_x
    inventory['kbph_x'] = [
        ('XF:23ID2-OP{KB:Pnh-Ax:X}Mtr.ACCL', 'auto'),
        ('XF:23ID2-OP{KB:Pnh-Ax:X}Mtr.DIR', 'auto'),
        ('XF:23ID2-OP{KB:Pnh-Ax:X}Mtr.DMOV', 'auto'),
        ('XF:23ID2-OP{KB:Pnh-Ax:X}Mtr.EGU', 'auto'),
        ('XF:23ID2-OP{KB:Pnh-Ax:X}Mtr.FOFF', 'auto'),
        ('XF:23ID2-OP{KB:Pnh-Ax:X}Mtr.HLM', 'auto'),
        ('XF:23ID2-OP{KB:Pnh-Ax:X}Mtr.HLS', 'auto'),
        ('XF:23ID2-OP{KB:Pnh-Ax:X}Mtr.HOMF', 'auto'),
        ('XF:23ID2-OP{KB:Pnh-Ax:X}Mtr.HOMR', 'auto'),
        ('XF:23ID2-OP{KB:Pnh-Ax:X}Mtr.LLM', 'auto'),
        ('XF:23ID2-OP{KB:Pnh-Ax:X}Mtr.LLS', 'auto'),
        ('XF:23ID2-OP{KB:Pnh-Ax:X}Mtr.MOVN', 'auto'),
        ('XF:23ID2-OP{KB:Pnh-Ax:X}Mtr.OFF', 'auto'),
        ('XF:23ID2-OP{KB:Pnh-Ax:X}Mtr.RBV', 'auto'),
        ('XF:23ID2-OP{KB:Pnh-Ax:X}Mtr.SET', 'auto'),
        ('XF:23ID2-OP{KB:Pnh-Ax:X}Mtr.STOP', 'auto'),
        ('XF:23ID2-OP{KB:Pnh-Ax:X}Mtr.TDIR', 'auto'),
        ('XF:23ID2-OP{KB:Pnh-Ax:X}Mtr.VAL', 'auto'),
        ('XF:23ID2-OP{KB:Pnh-Ax:X}Mtr.VELO', 'auto'),
    ]

    # kbph_y
    inventory['kbph_y'] = [
        ('XF:23ID2-OP{KB:Pnh-Ax:Y}Mtr.ACCL', 'auto'),
        ('XF:23ID2-OP{KB:Pnh-Ax:Y}Mtr.DIR', 'auto'),
        ('XF:23ID2-OP{KB:Pnh-Ax:Y}Mtr.DMOV', 'auto'),
        ('XF:23ID2-OP{KB:Pnh-Ax:Y}Mtr.EGU', 'auto'),
        ('XF:23ID2-OP{KB:Pnh-Ax:Y}Mtr.FOFF', 'auto'),
        ('XF:23ID2-OP{KB:Pnh-Ax:Y}Mtr.HLM', 'auto'),
        ('XF:23ID2-OP{KB:Pnh-Ax:Y}Mtr.HLS', 'auto'),
        ('XF:23ID2-OP{KB:Pnh-Ax:Y}Mtr.HOMF', 'auto'),
        ('XF:23ID2-OP{KB:Pnh-Ax:Y}Mtr.HOMR', 'auto'),
        ('XF:23ID2-OP{KB:Pnh-Ax:Y}Mtr.LLM', 'auto'),
        ('XF:23ID2-OP{KB:Pnh-Ax:Y}Mtr.LLS', 'auto'),
        ('XF:23ID2-OP{KB:Pnh-Ax:Y}Mtr.MOVN', 'auto'),
        ('XF:23ID2-OP{KB:Pnh-Ax:Y}Mtr.OFF', 'auto'),
        ('XF:23ID2-OP{KB:Pnh-Ax:Y}Mtr.RBV', 'auto'),
        ('XF:23ID2-OP{KB:Pnh-Ax:Y}Mtr.SET', 'auto'),
        ('XF:23ID2-OP{KB:Pnh-Ax:Y}Mtr.STOP', 'auto'),
        ('XF:23ID2-OP{KB:Pnh-Ax:Y}Mtr.TDIR', 'auto'),
        ('XF:23ID2-OP{KB:Pnh-Ax:Y}Mtr.VAL', 'auto'),
        ('XF:23ID2-OP{KB:Pnh-Ax:Y}Mtr.VELO', 'auto'),
    ]

    # m1a
    inventory['m1a'] = [
        ('XF:23IDA-OP:1{Mir:1-Ax:Pit}Mtr_MON', 'auto'),
        ('XF:23IDA-OP:1{Mir:1-Ax:Pit}Mtr_POS_SP', 'auto'),
        ('XF:23IDA-OP:1{Mir:1-Ax:Rol}Mtr_MON', 'auto'),
        ('XF:23IDA-OP:1{Mir:1-Ax:Rol}Mtr_POS_SP', 'auto'),
        ('XF:23IDA-OP:1{Mir:1-Ax:X}Mtr_MON', 'auto'),
        ('XF:23IDA-OP:1{Mir:1-Ax:X}Mtr_POS_SP', 'auto'),
        ('XF:23IDA-OP:1{Mir:1-Ax:Yaw}Mtr_MON', 'auto'),
        ('XF:23IDA-OP:1{Mir:1-Ax:Yaw}Mtr_POS_SP', 'auto'),
        ('XF:23IDA-OP:1{Mir:1-Ax:Y}Mtr_MON', 'auto'),
        ('XF:23IDA-OP:1{Mir:1-Ax:Y}Mtr_POS_SP', 'auto'),
        ('XF:23IDA-OP:1{Mir:1-Ax:Z}Mtr_MON', 'auto'),
        ('XF:23IDA-OP:1{Mir:1-Ax:Z}Mtr_POS_SP', 'auto'),
        ('XF:23IDA-OP:1{Mir:1}BUSY_STS', 'auto'),
        ('XF:23IDA-OP:1{Mir:1}MOVE_CMD.PROC', 'auto'),
        ('XF:23IDA-OP:1{Mir:1}STOP_CMD.PROC', 'auto'),
    ]

    # m1b1
    inventory['m1b1'] = [
        ('XF:23ID2-OP{FBck}PID-SP', 'auto'),
        ('XF:23ID2-OP{FBck}PID.CVAL', 'auto'),
        ('XF:23ID2-OP{FBck}PID.DRVH', 'auto'),
        ('XF:23ID2-OP{FBck}PID.DRVL', 'auto'),
        ('XF:23ID2-OP{FBck}PID.DT', 'auto'),
        ('XF:23ID2-OP{FBck}PID.Err', 'auto'),
        ('XF:23ID2-OP{FBck}PID.MDT', 'auto'),
        ('XF:23ID2-OP{FBck}PID.OVAL', 'auto'),
        ('XF:23ID2-OP{FBck}PID.SCAN', 'auto'),
        ('XF:23ID2-OP{FBck}PID.VAL', 'auto'),
        ('XF:23ID2-OP{FBck}Sts:FB-Sel', 'auto'),
        ('XF:23ID2-OP{FBck}Val:Sbl-SP', 'auto'),
        ('XF:23IDA-OP:2{Mir:1A-Ax:Pit}Mtr_MON', 'auto'),
        ('XF:23IDA-OP:2{Mir:1A-Ax:Pit}Mtr_POS_SP', 'auto'),
        ('XF:23IDA-OP:2{Mir:1A-Ax:Rol}Mtr_MON', 'auto'),
        ('XF:23IDA-OP:2{Mir:1A-Ax:Rol}Mtr_POS_SP', 'auto'),
        ('XF:23IDA-OP:2{Mir:1A-Ax:X}Mtr_MON', 'auto'),
        ('XF:23IDA-OP:2{Mir:1A-Ax:X}Mtr_POS_SP', 'auto'),
        ('XF:23IDA-OP:2{Mir:1A-Ax:Yaw}Mtr_MON', 'auto'),
        ('XF:23IDA-OP:2{Mir:1A-Ax:Yaw}Mtr_POS_SP', 'auto'),
        ('XF:23IDA-OP:2{Mir:1A-Ax:Y}Mtr_MON', 'auto'),
        ('XF:23IDA-OP:2{Mir:1A-Ax:Y}Mtr_POS_SP', 'auto'),
        ('XF:23IDA-OP:2{Mir:1A-Ax:Z}Mtr_MON', 'auto'),
        ('XF:23IDA-OP:2{Mir:1A-Ax:Z}Mtr_POS_SP', 'auto'),
        ('XF:23IDA-OP:2{Mir:1A}BUSY_STS', 'auto'),
        ('XF:23IDA-OP:2{Mir:1A}MOVE_CMD.PROC', 'auto'),
        ('XF:23IDA-OP:2{Mir:1A}STOP_CMD.PROC', 'auto'),
    ]

    # m1b1_cp
    inventory['m1b1_cp'] = [
        ('XF:23IDA-OP:2{Mir:1A-Ax:Pit}Mtr_POS_SP', 'auto'),
    ]

    # m1b1_cp_jog_ng
    inventory['m1b1_cp_jog_ng'] = [
        ('XF:23IDA-OP:2{Mir:1A-Ax:Pit}Mtr_TWN_CMD.PROC', 'auto'),
    ]

    # m1b1_cp_jog_ps
    inventory['m1b1_cp_jog_ps'] = [
        ('XF:23IDA-OP:2{Mir:1A-Ax:Pit}Mtr_TWP_CMD.PROC', 'auto'),
    ]

    # m1b1_cp_jog_sp
    inventory['m1b1_cp_jog_sp'] = [
        ('XF:23IDA-OP:2{Mir:1A-Ax:Pit}Mtr_TWV_SP', 'auto'),
    ]

    # m1b1_cp_mv
    inventory['m1b1_cp_mv'] = [
        ('XF:23IDA-OP:2{Mir:1A}MOVE_CMD.PROC', 'auto'),
    ]

    # m1b1_cp_rb
    inventory['m1b1_cp_rb'] = [
        ('XF:23IDA-OP:2{Mir:1A-Ax:Pit}Mtr_MON', 'auto'),
    ]

    # m1b1_fp
    inventory['m1b1_fp'] = [
        ('XF:23IDA-OP:2{Mir:1A-Ax:FPit}Mtr_POS_SP', 'auto'),
    ]

    # m1b1_fp_rb
    inventory['m1b1_fp_rb'] = [
        ('XF:23IDA-OP:2{Mir:1A-Ax:FPit}Mtr_MON', 'auto'),
    ]

    # m1b1_setpoint
    inventory['m1b1_setpoint'] = [
        ('XF:23ID2-OP{FBck}PID-SP', 'auto'),
    ]

    # m1b2
    inventory['m1b2'] = [
        ('XF:23IDA-OP:2{Mir:1B-Ax:Pit}Mtr_MON', 'auto'),
        ('XF:23IDA-OP:2{Mir:1B-Ax:Pit}Mtr_POS_SP', 'auto'),
        ('XF:23IDA-OP:2{Mir:1B-Ax:Rol}Mtr_MON', 'auto'),
        ('XF:23IDA-OP:2{Mir:1B-Ax:Rol}Mtr_POS_SP', 'auto'),
        ('XF:23IDA-OP:2{Mir:1B-Ax:X}Mtr_MON', 'auto'),
        ('XF:23IDA-OP:2{Mir:1B-Ax:X}Mtr_POS_SP', 'auto'),
        ('XF:23IDA-OP:2{Mir:1B-Ax:Yaw}Mtr_MON', 'auto'),
        ('XF:23IDA-OP:2{Mir:1B-Ax:Yaw}Mtr_POS_SP', 'auto'),
        ('XF:23IDA-OP:2{Mir:1B-Ax:Y}Mtr_MON', 'auto'),
        ('XF:23IDA-OP:2{Mir:1B-Ax:Y}Mtr_POS_SP', 'auto'),
        ('XF:23IDA-OP:2{Mir:1B-Ax:Z}Mtr_MON', 'auto'),
        ('XF:23IDA-OP:2{Mir:1B-Ax:Z}Mtr_POS_SP', 'auto'),
        ('XF:23IDA-OP:2{Mir:1B}BUSY_STS', 'auto'),
        ('XF:23IDA-OP:2{Mir:1B}MOVE_CMD.PROC', 'auto'),
        ('XF:23IDA-OP:2{Mir:1B}STOP_CMD.PROC', 'auto'),
    ]

    # m3b
    inventory['m3b'] = [
        ('XF:23ID2-OP{Mir:3B-Ax:Pit}Mtr_MON', 'auto'),
        ('XF:23ID2-OP{Mir:3B-Ax:Pit}Mtr_POS_SP', 'auto'),
        ('XF:23ID2-OP{Mir:3B-Ax:Rol}Mtr_MON', 'auto'),
        ('XF:23ID2-OP{Mir:3B-Ax:Rol}Mtr_POS_SP', 'auto'),
        ('XF:23ID2-OP{Mir:3B-Ax:X}Mtr_MON', 'auto'),
        ('XF:23ID2-OP{Mir:3B-Ax:X}Mtr_POS_SP', 'auto'),
        ('XF:23ID2-OP{Mir:3B-Ax:Yaw}Mtr_MON', 'auto'),
        ('XF:23ID2-OP{Mir:3B-Ax:Yaw}Mtr_POS_SP', 'auto'),
        ('XF:23ID2-OP{Mir:3B-Ax:Y}Mtr_MON', 'auto'),
        ('XF:23ID2-OP{Mir:3B-Ax:Y}Mtr_POS_SP', 'auto'),
        ('XF:23ID2-OP{Mir:3B-Ax:Z}Mtr_MON', 'auto'),
        ('XF:23ID2-OP{Mir:3B-Ax:Z}Mtr_POS_SP', 'auto'),
        ('XF:23ID2-OP{Mir:3B}BUSY_STS', 'auto'),
        ('XF:23ID2-OP{Mir:3B}MOVE_CMD.PROC', 'auto'),
        ('XF:23ID2-OP{Mir:3B}STOP_CMD.PROC', 'auto'),
    ]

    # m3b_pitch
    inventory['m3b_pitch'] = [
        ('XF:23ID2-OP{Mir:3B-Ax:Pit}Mtr_POS_SP', 'auto'),
    ]

    # mirror_feedback
    inventory['mirror_feedback'] = [
        ('XF:23ID2-OP{FBck}Sts:FB-Sel', 'auto'),
    ]

    # norm_ch4
    inventory['norm_ch4'] = [
        ('XF:23ID2-ES{Sclr:1}_calc5.VAL', 'auto'),
    ]

    # pd_sclr_decade
    inventory['pd_sclr_decade'] = [
        ('XF:23ID2-ES{CurrAmp:1}Gain:Decade-SP', 'auto'),
    ]

    # pd_sclr_gain
    inventory['pd_sclr_gain'] = [
        ('XF:23ID2-ES{CurrAmp:1}Gain:Val-SP', 'auto'),
    ]

    # pgm
    inventory['pgm'] = [
        ('XF:23ID2-OP{Mono-Ax:GrtP}Mtr.ACCL', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:GrtP}Mtr.DIR', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:GrtP}Mtr.DMOV', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:GrtP}Mtr.EGU', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:GrtP}Mtr.FOFF', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:GrtP}Mtr.HLM', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:GrtP}Mtr.HLS', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:GrtP}Mtr.HOMF', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:GrtP}Mtr.HOMR', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:GrtP}Mtr.LLM', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:GrtP}Mtr.LLS', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:GrtP}Mtr.MOVN', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:GrtP}Mtr.OFF', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:GrtP}Mtr.RBV', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:GrtP}Mtr.SET', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:GrtP}Mtr.STOP', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:GrtP}Mtr.TDIR', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:GrtP}Mtr.VAL', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:GrtP}Mtr.VELO', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:GrtX}Mtr.ACCL', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:GrtX}Mtr.DIR', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:GrtX}Mtr.DMOV', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:GrtX}Mtr.EGU', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:GrtX}Mtr.FOFF', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:GrtX}Mtr.HLM', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:GrtX}Mtr.HLS', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:GrtX}Mtr.HOMF', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:GrtX}Mtr.HOMR', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:GrtX}Mtr.LLM', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:GrtX}Mtr.LLS', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:GrtX}Mtr.MOVN', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:GrtX}Mtr.OFF', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:GrtX}Mtr.RBV', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:GrtX}Mtr.SET', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:GrtX}Mtr.STOP', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:GrtX}Mtr.TDIR', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:GrtX}Mtr.VAL', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:GrtX}Mtr.VELO', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:MirP}Mtr.ACCL', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:MirP}Mtr.DIR', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:MirP}Mtr.DMOV', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:MirP}Mtr.EGU', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:MirP}Mtr.FOFF', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:MirP}Mtr.HLM', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:MirP}Mtr.HLS', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:MirP}Mtr.HOMF', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:MirP}Mtr.HOMR', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:MirP}Mtr.LLM', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:MirP}Mtr.LLS', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:MirP}Mtr.MOVN', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:MirP}Mtr.OFF', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:MirP}Mtr.RBV', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:MirP}Mtr.SET', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:MirP}Mtr.STOP', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:MirP}Mtr.TDIR', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:MirP}Mtr.VAL', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:MirP}Mtr.VELO', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:MirX}Mtr.ACCL', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:MirX}Mtr.DIR', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:MirX}Mtr.DMOV', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:MirX}Mtr.EGU', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:MirX}Mtr.FOFF', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:MirX}Mtr.HLM', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:MirX}Mtr.HLS', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:MirX}Mtr.HOMF', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:MirX}Mtr.HOMR', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:MirX}Mtr.LLM', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:MirX}Mtr.LLS', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:MirX}Mtr.MOVN', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:MirX}Mtr.OFF', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:MirX}Mtr.RBV', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:MirX}Mtr.SET', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:MirX}Mtr.STOP', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:MirX}Mtr.TDIR', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:MirX}Mtr.VAL', 'auto'),
        ('XF:23ID2-OP{Mono-Ax:MirX}Mtr.VELO', 'auto'),
        ('XF:23ID2-OP{Mono}Cmd:FlyStart-Cmd.PROC', 'auto'),
        ('XF:23ID2-OP{Mono}Cmd:Stop-Cmd', 'auto'),
        ('XF:23ID2-OP{Mono}Cmd:Stop-Cmd.PROC', 'auto'),
        ('XF:23ID2-OP{Mono}Enrgy-I', 'auto'),
        ('XF:23ID2-OP{Mono}Enrgy-SP', 'auto'),
        ('XF:23ID2-OP{Mono}Enrgy:FlyVelo-SP', 'auto'),
        ('XF:23ID2-OP{Mono}Enrgy:Start-SP', 'auto'),
        ('XF:23ID2-OP{Mono}Enrgy:Stop-SP', 'auto'),
        ('XF:23ID2-OP{Mono}Sts:Move-Sts', 'auto'),
        ('XF:23ID2-OP{Mono}Sts:Scan-Sts', 'auto'),
    ]

    # ring_curr
    inventory['ring_curr'] = [
        ('XF:23ID-SR{}I-I', 'auto'),
    ]

    # sample_sclr_decade
    inventory['sample_sclr_decade'] = [
        ('XF:23ID2-ES{CurrAmp:3}Gain:Decade-SP', 'auto'),
    ]

    # sample_sclr_gain
    inventory['sample_sclr_gain'] = [
        ('XF:23ID2-ES{CurrAmp:3}Gain:Val-SP', 'auto'),
    ]

    # sclr
    inventory['sclr'] = [
        ('XF:23ID2-ES{Sclr:1}.CNT', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.CONT', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.DLY', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.DLY1', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.EGU', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.FREQ', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.G1', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.G10', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.G11', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.G12', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.G13', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.G14', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.G15', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.G16', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.G17', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.G18', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.G19', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.G2', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.G20', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.G21', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.G22', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.G23', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.G24', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.G25', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.G26', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.G27', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.G28', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.G29', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.G3', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.G30', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.G31', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.G32', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.G4', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.G5', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.G6', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.G7', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.G8', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.G9', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.NM1', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.NM10', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.NM11', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.NM12', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.NM13', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.NM14', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.NM15', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.NM16', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.NM17', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.NM18', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.NM19', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.NM2', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.NM20', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.NM21', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.NM22', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.NM23', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.NM24', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.NM25', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.NM26', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.NM27', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.NM28', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.NM29', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.NM3', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.NM30', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.NM31', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.NM32', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.NM4', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.NM5', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.NM6', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.NM7', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.NM8', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.NM9', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.PR1', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.PR10', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.PR11', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.PR12', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.PR13', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.PR14', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.PR15', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.PR16', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.PR17', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.PR18', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.PR19', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.PR2', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.PR20', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.PR21', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.PR22', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.PR23', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.PR24', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.PR25', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.PR26', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.PR27', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.PR28', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.PR29', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.PR3', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.PR30', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.PR31', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.PR32', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.PR4', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.PR5', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.PR6', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.PR7', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.PR8', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.PR9', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.RAT1', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.RATE', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.S1', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.S10', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.S11', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.S12', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.S13', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.S14', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.S15', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.S16', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.S17', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.S18', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.S19', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.S2', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.S20', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.S21', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.S22', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.S23', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.S24', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.S25', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.S26', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.S27', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.S28', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.S29', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.S3', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.S30', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.S31', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.S32', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.S4', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.S5', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.S6', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.S7', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.S8', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.S9', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.T', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.TP', 'auto'),
        ('XF:23ID2-ES{Sclr:1}.TP1', 'auto'),
    ]

    # sclr_time
    inventory['sclr_time'] = [
        ('XF:23ID2-ES{Sclr:1}.TP', 'auto'),
    ]

    # slt1
    inventory['slt1'] = [
        ('XF:23ID2-OP{Slt:1-Ax:XCtr}Mtr.ACCL', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:XCtr}Mtr.DIR', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:XCtr}Mtr.DMOV', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:XCtr}Mtr.EGU', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:XCtr}Mtr.FOFF', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:XCtr}Mtr.HLM', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:XCtr}Mtr.HLS', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:XCtr}Mtr.HOMF', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:XCtr}Mtr.HOMR', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:XCtr}Mtr.LLM', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:XCtr}Mtr.LLS', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:XCtr}Mtr.MOVN', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:XCtr}Mtr.OFF', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:XCtr}Mtr.RBV', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:XCtr}Mtr.SET', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:XCtr}Mtr.STOP', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:XCtr}Mtr.TDIR', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:XCtr}Mtr.VAL', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:XCtr}Mtr.VELO', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:XGap}Mtr.ACCL', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:XGap}Mtr.DIR', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:XGap}Mtr.DMOV', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:XGap}Mtr.EGU', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:XGap}Mtr.FOFF', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:XGap}Mtr.HLM', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:XGap}Mtr.HLS', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:XGap}Mtr.HOMF', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:XGap}Mtr.HOMR', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:XGap}Mtr.LLM', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:XGap}Mtr.LLS', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:XGap}Mtr.MOVN', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:XGap}Mtr.OFF', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:XGap}Mtr.RBV', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:XGap}Mtr.SET', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:XGap}Mtr.STOP', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:XGap}Mtr.TDIR', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:XGap}Mtr.VAL', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:XGap}Mtr.VELO', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:YCtr}Mtr.ACCL', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:YCtr}Mtr.DIR', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:YCtr}Mtr.DMOV', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:YCtr}Mtr.EGU', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:YCtr}Mtr.FOFF', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:YCtr}Mtr.HLM', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:YCtr}Mtr.HLS', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:YCtr}Mtr.HOMF', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:YCtr}Mtr.HOMR', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:YCtr}Mtr.LLM', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:YCtr}Mtr.LLS', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:YCtr}Mtr.MOVN', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:YCtr}Mtr.OFF', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:YCtr}Mtr.RBV', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:YCtr}Mtr.SET', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:YCtr}Mtr.STOP', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:YCtr}Mtr.TDIR', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:YCtr}Mtr.VAL', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:YCtr}Mtr.VELO', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:YGap}Mtr.ACCL', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:YGap}Mtr.DIR', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:YGap}Mtr.DMOV', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:YGap}Mtr.EGU', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:YGap}Mtr.FOFF', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:YGap}Mtr.HLM', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:YGap}Mtr.HLS', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:YGap}Mtr.HOMF', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:YGap}Mtr.HOMR', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:YGap}Mtr.LLM', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:YGap}Mtr.LLS', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:YGap}Mtr.MOVN', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:YGap}Mtr.OFF', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:YGap}Mtr.RBV', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:YGap}Mtr.SET', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:YGap}Mtr.STOP', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:YGap}Mtr.TDIR', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:YGap}Mtr.VAL', 'auto'),
        ('XF:23ID2-OP{Slt:1-Ax:YGap}Mtr.VELO', 'auto'),
    ]

    # slt2
    inventory['slt2'] = [
        ('XF:23ID2-OP{Slt:2-Ax:Y}Mtr.ACCL', 'auto'),
        ('XF:23ID2-OP{Slt:2-Ax:Y}Mtr.DIR', 'auto'),
        ('XF:23ID2-OP{Slt:2-Ax:Y}Mtr.DMOV', 'auto'),
        ('XF:23ID2-OP{Slt:2-Ax:Y}Mtr.EGU', 'auto'),
        ('XF:23ID2-OP{Slt:2-Ax:Y}Mtr.FOFF', 'auto'),
        ('XF:23ID2-OP{Slt:2-Ax:Y}Mtr.HLM', 'auto'),
        ('XF:23ID2-OP{Slt:2-Ax:Y}Mtr.HLS', 'auto'),
        ('XF:23ID2-OP{Slt:2-Ax:Y}Mtr.HOMF', 'auto'),
        ('XF:23ID2-OP{Slt:2-Ax:Y}Mtr.HOMR', 'auto'),
        ('XF:23ID2-OP{Slt:2-Ax:Y}Mtr.LLM', 'auto'),
        ('XF:23ID2-OP{Slt:2-Ax:Y}Mtr.LLS', 'auto'),
        ('XF:23ID2-OP{Slt:2-Ax:Y}Mtr.MOVN', 'auto'),
        ('XF:23ID2-OP{Slt:2-Ax:Y}Mtr.OFF', 'auto'),
        ('XF:23ID2-OP{Slt:2-Ax:Y}Mtr.RBV', 'auto'),
        ('XF:23ID2-OP{Slt:2-Ax:Y}Mtr.SET', 'auto'),
        ('XF:23ID2-OP{Slt:2-Ax:Y}Mtr.STOP', 'auto'),
        ('XF:23ID2-OP{Slt:2-Ax:Y}Mtr.TDIR', 'auto'),
        ('XF:23ID2-OP{Slt:2-Ax:Y}Mtr.VAL', 'auto'),
        ('XF:23ID2-OP{Slt:2-Ax:Y}Mtr.VELO', 'auto'),
    ]

    # specs
    inventory['specs'] = [
        ('XF:23ID2-ES{SPECS}Stats5:EnableCallbacks', 'auto'),
        ('XF:23ID2-ES{SPECS}Stats5:Total_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:ACQ_MODE', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:ACQ_MODE_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:Acquire', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:AcquirePeriod', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:AcquirePeriod_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:AcquireTime', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:AcquireTime_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:Acquire_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:ArrayCallbacks', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:ArrayCallbacks_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:ArrayCounter', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:ArrayCounter_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:ArrayRate_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:ArraySizeX_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:ArraySizeY_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:ArraySizeZ_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:ArraySize_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:AsynIO', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:BinX', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:BinX_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:BinY', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:BinY_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:CONNECT', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:CONNECTED_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:CURRENT_CHANNEL_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:CURRENT_POINT_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:ColorMode', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:ColorMode_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:DEFINE_SPECTRUM', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:DEFINE_SPECTRUM_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:DataType', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:DataType_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:DataType_RBV.DISA', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:DetectorState_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:ENERGY_WIDTH_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:FrameType', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:FrameType_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:Gain', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:Gain_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:HIGH_ENERGY', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:HIGH_ENERGY_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:ImageMode', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:ImageMode_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:KINETIC_ENERGY', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:KINETIC_ENERGY_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:LENS_MODE', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:LENS_MODE_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:LOW_ENERGY', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:LOW_ENERGY_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:Manufacturer_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:MaxSizeX_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:MaxSizeY_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:MinX', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:MinX_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:MinY', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:MinY_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:Model_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:NDAttributesFile', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:NumExposures', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:NumExposuresCounter_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:NumExposures_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:NumImages', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:NumImagesCounter_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:NumImages_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:PASS_ENERGY', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:PASS_ENERGY_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:PAUSE_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:PAUSE_RBV_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:PROGRESS_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:PROTOCOL_VERSION_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:PoolAllocBuffers', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:PoolFreeBuffers', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:PoolMaxBuffers', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:PoolMaxMem', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:PoolUsedBuffers', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:PoolUsedMem', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:PortName_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:REGION_PROGRESS_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:REGION_TIME_LEFT_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:RETARDING_RATIO', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:RETARDING_RATIO_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:ReadStatus', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:ReverseX', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:ReverseX_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:ReverseY', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:ReverseY_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:SAFE_STATE', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:SAFE_STATE_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:SAMPLES', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:SAMPLES_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:SCAN_RANGE', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:SCAN_RANGE_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:SERVER_NAME_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:STEP_SIZE', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:STEP_SIZE_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:ShutterCloseDelay', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:ShutterCloseDelay_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:ShutterCloseEPICS', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:ShutterControl', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:ShutterControlEPICS', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:ShutterControl_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:ShutterFanout', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:ShutterMode', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:ShutterMode_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:ShutterOpenDelay', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:ShutterOpenDelay_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:ShutterOpenEPICS', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:ShutterStatusEPICS_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:ShutterStatus_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:SizeX', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:SizeX_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:SizeY', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:SizeY_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:StatusMessage_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:StringFromServer_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:StringToServer_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:TOTAL_POINTS_ITERTION_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:TOTAL_POINTS_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:TOTAL_TIME_LEFT_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:Temperature', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:TemperatureActual', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:Temperature_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:TimeRemaining_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:TriggerMode', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:TriggerMode_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:VALIDATE_SPECTRUM', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:VALIDATE_SPECTRUM_RBV', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:VALUES', 'auto'),
        ('XF:23ID2-ES{SPECS}cam1:VALUES_RBV', 'auto'),
    ]

    # sputter
    inventory['sputter'] = [
        ('XF:23ID2-ES{SPECS-PS1}Mode:Opr-Sel', 'auto'),
    ]

    # us_shutter
    inventory['us_shutter'] = [
        ('XF:23ID2-PPS:2{PSh}Cmd:Cls-Cmd', 'auto'),
        ('XF:23ID2-PPS:2{PSh}Cmd:Opn-Cmd', 'auto'),
        ('XF:23ID2-PPS:2{PSh}Pos-Sts', 'auto'),
        ('XF:23ID2-PPS:2{PSh}Sts:FailCls-Sts', 'auto'),
        ('XF:23ID2-PPS:2{PSh}Sts:FailOpn-Sts', 'auto'),
    ]

    # valve_APPES_close
    inventory['valve_APPES_close'] = [
        ('XF:23ID2-VA{IOXAS-GV:5}Cmd:Cls-Cmd', 'auto'),
    ]

    # valve_APPES_open
    inventory['valve_APPES_open'] = [
        ('XF:23ID2-VA{IOXAS-GV:5}Cmd:Opn-Cmd', 'auto'),
    ]

    # valve_IOXAS_LL_close
    inventory['valve_IOXAS_LL_close'] = [
        ('XF:23ID2-VA{IOXAS-GV:4}Cmd:Cls-Cmd', 'auto'),
    ]

    # valve_IOXAS_LL_open
    inventory['valve_IOXAS_LL_open'] = [
        ('XF:23ID2-VA{IOXAS-GV:4}Cmd:Opn-Cmd', 'auto'),
    ]

    # valve_appes
    inventory['valve_appes'] = [
        ('XF:23ID2-VA{APPES-GV:3}Cmd:Cls-Cmd', 'auto'),
        ('XF:23ID2-VA{APPES-GV:3}Cmd:Opn-Cmd', 'auto'),
        ('XF:23ID2-VA{APPES-GV:3}Pos-Sts', 'auto'),
    ]

    # valve_diag1
    inventory['valve_diag1'] = [
        ('XF:23ID2-VA{Diag:01-GV:1}Cmd:Opn-Cmd', 'auto'),
    ]

    # valve_diag3
    inventory['valve_diag3'] = [
        ('XF:23ID2-VA{Diag:03-GV:1}Cmd:Opn-Cmd', 'auto'),
    ]

    # valve_diag3_close
    inventory['valve_diag3_close'] = [
        ('XF:23ID2-VA{Diag:03-GV:1}Cmd:Cls-Cmd', 'auto'),
    ]

    # valve_diag3_open
    inventory['valve_diag3_open'] = [
        ('XF:23ID2-VA{Diag:03-GV:1}Cmd:Opn-Cmd', 'auto'),
    ]

    # valve_mir
    inventory['valve_mir'] = [
        ('XF:23ID2-VA{Mir:3-GV:1}Cmd:Opn-Cmd', 'auto'),
    ]

    # valve_mir3_close
    inventory['valve_mir3_close'] = [
        ('XF:23ID2-VA{Mir:3-GV:1}Cmd:Cls-Cmd', 'auto'),
    ]

    # valve_mir3_open
    inventory['valve_mir3_open'] = [
        ('XF:23ID2-VA{Mir:3-GV:1}Cmd:Opn-Cmd', 'auto'),
    ]

    # valve_mono
    inventory['valve_mono'] = [
        ('XF:23ID2-VA{Mon-GV:1}Cmd:Opn-Cmd', 'auto'),
    ]

    # valve_pmp1
    inventory['valve_pmp1'] = [
        ('XF:23ID2-VA{Pmp:Inl:01-GV:1}Cmd:Opn-Cmd', 'auto'),
    ]

    # valve_pmp2
    inventory['valve_pmp2'] = [
        ('XF:23ID2-VA{Pmp:Inl:02-GV:1}Cmd:Opn-Cmd', 'auto'),
    ]

    # valve_slt1
    inventory['valve_slt1'] = [
        ('XF:23ID2-VA{Slt:1-GV:1}Cmd:Opn-Cmd', 'auto'),
    ]

    # valve_slt3
    inventory['valve_slt3'] = [
        ('XF:23ID2-VA{Slt:3-GV:1}Cmd:Opn-Cmd', 'auto'),
    ]

    # vkb_pitch
    inventory['vkb_pitch'] = [
        ('XF:23ID2-OP{KB:MirV-Ax:Pitch}Mtr.ACCL', 'auto'),
        ('XF:23ID2-OP{KB:MirV-Ax:Pitch}Mtr.DIR', 'auto'),
        ('XF:23ID2-OP{KB:MirV-Ax:Pitch}Mtr.DMOV', 'auto'),
        ('XF:23ID2-OP{KB:MirV-Ax:Pitch}Mtr.EGU', 'auto'),
        ('XF:23ID2-OP{KB:MirV-Ax:Pitch}Mtr.FOFF', 'auto'),
        ('XF:23ID2-OP{KB:MirV-Ax:Pitch}Mtr.HLM', 'auto'),
        ('XF:23ID2-OP{KB:MirV-Ax:Pitch}Mtr.HLS', 'auto'),
        ('XF:23ID2-OP{KB:MirV-Ax:Pitch}Mtr.HOMF', 'auto'),
        ('XF:23ID2-OP{KB:MirV-Ax:Pitch}Mtr.HOMR', 'auto'),
        ('XF:23ID2-OP{KB:MirV-Ax:Pitch}Mtr.LLM', 'auto'),
        ('XF:23ID2-OP{KB:MirV-Ax:Pitch}Mtr.LLS', 'auto'),
        ('XF:23ID2-OP{KB:MirV-Ax:Pitch}Mtr.MOVN', 'auto'),
        ('XF:23ID2-OP{KB:MirV-Ax:Pitch}Mtr.OFF', 'auto'),
        ('XF:23ID2-OP{KB:MirV-Ax:Pitch}Mtr.RBV', 'auto'),
        ('XF:23ID2-OP{KB:MirV-Ax:Pitch}Mtr.SET', 'auto'),
        ('XF:23ID2-OP{KB:MirV-Ax:Pitch}Mtr.STOP', 'auto'),
        ('XF:23ID2-OP{KB:MirV-Ax:Pitch}Mtr.TDIR', 'auto'),
        ('XF:23ID2-OP{KB:MirV-Ax:Pitch}Mtr.VAL', 'auto'),
        ('XF:23ID2-OP{KB:MirV-Ax:Pitch}Mtr.VELO', 'auto'),
    ]

    # vortex
    inventory['vortex'] = [
        ('XF:23ID2-ES{Vortex}dxp1:ADCPercentRule', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:ADCPercentRule_RBV', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:BaselineCutEnable', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:BaselineCutEnable_RBV', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:BaselineCutPercent', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:BaselineCutPercent_RBV', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:BaselineEnergyArray', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:BaselineFilterLength', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:BaselineFilterLength_RBV', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:BaselineHistogram', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:BaselineThreshold', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:BaselineThreshold_RBV', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:CalibrationEnergy_RBV', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:CurrentPixel', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:DecayTime', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:DecayTime_RBV', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:DetectorPolarity', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:DetectorPolarity_RBV', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:DynamicRange_RBV', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:ElapsedLiveTime', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:ElapsedRealTime', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:ElapsedTriggerLiveTime', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:EnergyThreshold', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:EnergyThreshold_RBV', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:Events', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:GapTime', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:GapTime_RBV', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:InputCountRate', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:LiveTimeOutput', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:LiveTimeOutput_RBV', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:MCABinWidth_RBV', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:MaxEnergy', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:MaxEnergy_RBV', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:MaxWidth', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:MaxWidth_RBV', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:OutputCountRate', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:Overflows', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:PeakingTime', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:PeakingTime_RBV', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:PreampGain', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:PreampGain_RBV', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:PresetEvents', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:PresetEvents_RBV', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:PresetMode', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:PresetMode_RBV', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:PresetTriggers', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:PresetTriggers_RBV', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:ResetDelay', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:ResetDelay_RBV', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:TraceData', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:TraceMode', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:TraceMode_RBV', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:TraceTime', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:TraceTimeArray', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:TraceTime_RBV', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:TriggerGapTime', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:TriggerGapTime_RBV', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:TriggerOutput', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:TriggerOutput_RBV', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:TriggerPeakingTime', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:TriggerPeakingTime_RBV', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:TriggerThreshold', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:TriggerThreshold_RBV', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:Triggers', 'auto'),
        ('XF:23ID2-ES{Vortex}dxp1:Underflows', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.BG', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.ELTM', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.ERTM', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.MODE', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.PLTM', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.PRTM', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R0', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R0BG', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R0HI', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R0IP', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R0LO', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R0N', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R0NM', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R0P', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R1', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R10', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R10BG', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R10HI', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R10IP', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R10LO', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R10N', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R10NM', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R10P', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R11', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R11BG', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R11HI', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R11IP', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R11LO', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R11N', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R11NM', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R11P', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R12', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R12BG', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R12HI', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R12IP', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R12LO', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R12N', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R12NM', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R12P', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R13', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R13BG', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R13HI', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R13IP', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R13LO', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R13N', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R13NM', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R13P', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R14', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R14BG', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R14HI', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R14IP', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R14LO', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R14N', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R14NM', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R14P', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R15', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R15BG', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R15HI', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R15IP', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R15LO', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R15N', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R15NM', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R15P', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R16', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R16BG', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R16HI', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R16IP', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R16LO', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R16N', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R16NM', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R16P', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R17', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R17BG', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R17HI', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R17IP', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R17LO', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R17N', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R17NM', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R17P', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R18', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R18BG', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R18HI', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R18IP', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R18LO', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R18N', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R18NM', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R18P', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R19', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R19BG', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R19HI', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R19IP', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R19LO', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R19N', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R19NM', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R19P', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R1BG', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R1HI', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R1IP', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R1LO', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R1N', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R1NM', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R1P', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R2', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R20', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R20BG', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R20HI', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R20IP', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R20LO', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R20N', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R20NM', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R20P', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R21', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R21BG', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R21HI', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R21IP', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R21LO', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R21N', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R21NM', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R21P', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R22', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R22BG', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R22HI', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R22IP', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R22LO', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R22N', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R22NM', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R22P', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R23', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R23BG', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R23HI', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R23IP', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R23LO', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R23N', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R23NM', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R23P', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R24', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R24BG', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R24HI', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R24IP', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R24LO', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R24N', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R24NM', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R24P', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R25', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R25BG', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R25HI', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R25IP', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R25LO', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R25N', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R25NM', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R25P', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R26', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R26BG', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R26HI', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R26IP', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R26LO', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R26N', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R26NM', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R26P', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R27', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R27BG', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R27HI', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R27IP', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R27LO', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R27N', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R27NM', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R27P', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R28', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R28BG', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R28HI', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R28IP', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R28LO', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R28N', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R28NM', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R28P', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R29', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R29BG', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R29HI', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R29IP', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R29LO', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R29N', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R29NM', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R29P', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R2BG', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R2HI', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R2IP', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R2LO', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R2N', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R2NM', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R2P', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R3', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R30', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R30BG', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R30HI', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R30IP', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R30LO', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R30N', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R30NM', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R30P', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R31', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R31BG', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R31HI', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R31IP', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R31LO', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R31N', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R31NM', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R31P', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R3BG', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R3HI', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R3IP', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R3LO', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R3N', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R3NM', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R3P', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R4', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R4BG', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R4HI', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R4IP', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R4LO', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R4N', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R4NM', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R4P', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R5', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R5BG', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R5HI', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R5IP', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R5LO', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R5N', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R5NM', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R5P', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R6', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R6BG', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R6HI', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R6IP', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R6LO', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R6N', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R6NM', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R6P', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R7', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R7BG', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R7HI', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R7IP', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R7LO', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R7N', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R7NM', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R7P', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R8', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R8BG', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R8HI', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R8IP', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R8LO', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R8N', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R8NM', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R8P', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R9', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R9BG', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R9HI', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R9IP', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R9LO', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R9N', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R9NM', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.R9P', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1.VAL', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1CheckACQG', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1ClientWait', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1EnableWait', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1Erase', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1EraseStart', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1Read', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1SetClientWait', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1Start', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1Status', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1Stop', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1WhenAcqStops', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1Why1', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1Why2', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1Why3', 'auto'),
        ('XF:23ID2-ES{Vortex}mca1Why4', 'auto'),
    ]

    # vortex_x
    inventory['vortex_x'] = [
        ('XF:23ID2-BI{Vortex:1-Ax:X}Mtr.ACCL', 'auto'),
        ('XF:23ID2-BI{Vortex:1-Ax:X}Mtr.DIR', 'auto'),
        ('XF:23ID2-BI{Vortex:1-Ax:X}Mtr.DMOV', 'auto'),
        ('XF:23ID2-BI{Vortex:1-Ax:X}Mtr.EGU', 'auto'),
        ('XF:23ID2-BI{Vortex:1-Ax:X}Mtr.FOFF', 'auto'),
        ('XF:23ID2-BI{Vortex:1-Ax:X}Mtr.HLM', 'auto'),
        ('XF:23ID2-BI{Vortex:1-Ax:X}Mtr.HLS', 'auto'),
        ('XF:23ID2-BI{Vortex:1-Ax:X}Mtr.HOMF', 'auto'),
        ('XF:23ID2-BI{Vortex:1-Ax:X}Mtr.HOMR', 'auto'),
        ('XF:23ID2-BI{Vortex:1-Ax:X}Mtr.LLM', 'auto'),
        ('XF:23ID2-BI{Vortex:1-Ax:X}Mtr.LLS', 'auto'),
        ('XF:23ID2-BI{Vortex:1-Ax:X}Mtr.MOVN', 'auto'),
        ('XF:23ID2-BI{Vortex:1-Ax:X}Mtr.OFF', 'auto'),
        ('XF:23ID2-BI{Vortex:1-Ax:X}Mtr.RBV', 'auto'),
        ('XF:23ID2-BI{Vortex:1-Ax:X}Mtr.SET', 'auto'),
        ('XF:23ID2-BI{Vortex:1-Ax:X}Mtr.STOP', 'auto'),
        ('XF:23ID2-BI{Vortex:1-Ax:X}Mtr.TDIR', 'auto'),
        ('XF:23ID2-BI{Vortex:1-Ax:X}Mtr.VAL', 'auto'),
        ('XF:23ID2-BI{Vortex:1-Ax:X}Mtr.VELO', 'auto'),
    ]

    # xs3
    inventory['xs3'] = [
        ('XF:23ID2-ES{Xsp:1}:HDF1:ADCoreVersion_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ArrayCallbacks', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ArrayCallbacks_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ArrayCounter', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ArrayCounter_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ArrayRate_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ArraySize0', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ArraySize0_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ArraySize1', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ArraySize1_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ArraySize2', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ArraySize2_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ArraySize3', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ArraySize3_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ArraySize4', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ArraySize4_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ArraySize5', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ArraySize5_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ArraySize6', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ArraySize6_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ArraySize7', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ArraySize7_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ArraySize8', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ArraySize8_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ArraySize9', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ArraySize9_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ArraySizeX_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ArraySizeY_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ArraySizeZ_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ArraySize_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:AsynIO', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:AutoIncrement', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:AutoIncrement_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:AutoSave', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:AutoSave_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:BayerPattern_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:BlockingCallbacks', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:BlockingCallbacks_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:BloscCompressor', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:BloscCompressor_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:BloscLevel', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:BloscLevel_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:BloscShuffle', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:BloscShuffle_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:BoundaryAlign', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:BoundaryAlign_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:BoundaryThreshold', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:BoundaryThreshold_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:Capture', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:Capture_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ColorMode', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ColorMode_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:Compression', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:Compression_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:CreateDirectory', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:CreateDirectory_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:DataBitsOffset', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:DataBitsOffset_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:DataType', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:DataType_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:DeleteDriverFile', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:DeleteDriverFile_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:Dim0SA', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:Dim0SA_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:Dim1SA', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:Dim1SA_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:Dim2SA', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:Dim2SA_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:Dim3SA', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:Dim3SA_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:Dim4SA', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:Dim4SA_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:Dim5SA', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:Dim5SA_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:Dim6SA', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:Dim6SA_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:Dim7SA', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:Dim7SA_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:Dim8SA', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:Dim8SA_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:Dim9SA', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:Dim9SA_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:DimAttDatasets', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:DimAttDatasets_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:Dimensions', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:Dimensions_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:DisorderedArrays', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:DisorderedArrays_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:DriverVersion_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:DroppedArrays', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:DroppedArrays_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:DroppedOutputArrays', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:DroppedOutputArrays_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:EmptyFreeList', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:EnableCallbacks', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:EnableCallbacks_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:EpicsTSNsec_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:EpicsTSSec_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExecutionTime_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimChunk3', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimChunk3_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimChunk4', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimChunk4_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimChunk5', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimChunk5_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimChunk6', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimChunk6_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimChunk7', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimChunk7_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimChunk8', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimChunk8_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimChunk9', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimChunk9_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimChunkX', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimChunkX_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimChunkY', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimChunkY_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimName3_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimName4_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimName5_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimName6_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimName7_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimName8_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimName9_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimNameN_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimNameX_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimNameY_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimSize3', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimSize3_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimSize4', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimSize4_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimSize5', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimSize5_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimSize6', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimSize6_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimSize7', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimSize7_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimSize8', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimSize8_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimSize9', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimSize9_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimSizeN', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimSizeN_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimSizeX', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimSizeX_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimSizeY', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ExtraDimSizeY_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:FileFormat', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:FileFormat_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:FileName', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:FileName_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:FileNumber', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:FileNumber_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:FilePath', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:FilePathExists_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:FilePath_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:FileTemplate', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:FileTemplate_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:FileWriteMode', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:FileWriteMode_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:FillValue', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:FillValue_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:FullFileName_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:IOSpeed', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:LazyOpen', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:LazyOpen_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:MaxArrayRate', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:MaxArrayRate_COUT', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:MaxArrayRate_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:MaxByteRate', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:MaxByteRate_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:MaxThreads_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:MinCallbackTime', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:MinCallbackTime_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:NDArrayAddress', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:NDArrayAddress_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:NDArrayPort', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:NDArrayPort_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:NDAttributeChunk', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:NDAttributeChunk_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:NDAttributesFile', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:NDAttributesMacros', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:NDAttributesStatus', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:NDimensions', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:NDimensions_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:NumCapture', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:NumCapture_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:NumCaptured_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:NumColChunks', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:NumColChunks_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:NumDataBits', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:NumDataBits_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:NumExtraDims', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:NumExtraDims_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:NumFramesChunks', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:NumFramesChunks_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:NumFramesFlush', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:NumFramesFlush_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:NumQueuedArrays', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:NumRowChunks', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:NumRowChunks_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:NumThreads', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:NumThreads_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PluginType_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PoolAllocBuffers', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PoolFreeBuffers', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PoolMaxMem', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PoolUsedBuffers', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PoolUsedMem', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PortName_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PosIndexDim3', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PosIndexDim3_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PosIndexDim4', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PosIndexDim4_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PosIndexDim5', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PosIndexDim5_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PosIndexDim6', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PosIndexDim6_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PosIndexDim7', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PosIndexDim7_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PosIndexDim8', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PosIndexDim8_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PosIndexDim9', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PosIndexDim9_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PosIndexDimN', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PosIndexDimN_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PosIndexDimX', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PosIndexDimX_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PosIndexDimY', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PosIndexDimY_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PosNameDim3', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PosNameDim3_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PosNameDim4', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PosNameDim4_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PosNameDim5', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PosNameDim5_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PosNameDim6', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PosNameDim6_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PosNameDim7', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PosNameDim7_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PosNameDim8', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PosNameDim8_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PosNameDim9', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PosNameDim9_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PosNameDimN', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PosNameDimN_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PosNameDimX', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PosNameDimX_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PosNameDimY', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PosNameDimY_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PositionMode', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:PositionMode_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ProcessPlugin', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:QueueFree', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:QueueFreeLow', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:QueueSize', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:QueueSize_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:QueueUse', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:QueueUseHIGH', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:QueueUseHIHI', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ReadFile', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ReadFile_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:RunTime', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:SWMRActive_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:SWMRCbCounter_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:SWMRMode', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:SWMRMode_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:SWMRSupported_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:SZipNumPixels', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:SZipNumPixels_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:SortFree', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:SortFreeLow', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:SortMode', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:SortMode_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:SortSize', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:SortSize_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:SortTime', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:SortTime_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:StoreAttr', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:StoreAttr_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:StorePerform', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:StorePerform_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:TempSuffix', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:TempSuffix_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:TimeStamp_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:UniqueId_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:WriteFile', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:WriteFile_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:WriteMessage', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:WriteStatus', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:XMLErrorMsg_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:XMLFileName', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:XMLFileName_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:XMLValid_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ZLevel', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:HDF1:ZLevel_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:Acquire', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:AcquirePeriod', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:AcquirePeriod_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:AcquireTime', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:AcquireTime_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:Acquire_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:ArrayCallbacks', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:ArrayCallbacks_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:ArrayCounter', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:ArrayCounter_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:ArrayRate_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:ArraySizeX_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:ArraySizeY_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:ArraySizeZ_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:ArraySize_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:AsynIO', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:CONFIG_PATH', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:CONFIG_PATH_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:CONFIG_SAVE_PATH', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:CONFIG_SAVE_PATH_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:CONNECT', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:CONNECTED', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:CTRL_DTC', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:CTRL_DTC_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:DEBOUNCE', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:DEBOUNCE_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:DISCONNECT', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:DataType_RBV.DISA', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:DetectorState_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:ERASE', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:FRAME_COUNT_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:FrameType', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:FrameType_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:INVERT_F0', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:INVERT_F0_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:INVERT_VETO', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:INVERT_VETO_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:ImageMode', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:ImageMode_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:MAX_FRAMES_DRIVER_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:MAX_FRAMES_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:MAX_NUM_CHANNELS_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:MAX_SPECTRA', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:MAX_SPECTRA_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:Manufacturer_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:MaxSizeX_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:MaxSizeY_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:Model_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:NAME', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:NDAttributesFile', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:NUM_CARDS_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:NUM_CHANNELS', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:NUM_CHANNELS_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:NUM_FRAMES_CONFIG', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:NUM_FRAMES_CONFIG_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:NumExposures', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:NumExposuresCounter_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:NumExposures_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:NumImages', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:NumImagesCounter_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:NumImages_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:PoolAllocBuffers', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:PoolFreeBuffers', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:PoolMaxBuffers', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:PoolMaxMem', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:PoolUsedBuffers', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:PoolUsedMem', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:PortName_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:RESET', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:RESTORE_SETTINGS', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:RUN_FLAGS', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:RUN_FLAGS_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:ReadStatus', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:SAVE_SETTINGS', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:ShutterCloseDelay', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:ShutterCloseDelay_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:ShutterCloseEPICS', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:ShutterControl', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:ShutterControlEPICS', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:ShutterControl_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:ShutterFanout', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:ShutterMode', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:ShutterMode_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:ShutterOpenDelay', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:ShutterOpenDelay_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:ShutterOpenEPICS', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:ShutterStatusEPICS_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:ShutterStatus_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:StatusMessage_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:StringFromServer_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:StringToServer_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:TRIGGER', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:Temperature', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:TemperatureActual', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:Temperature_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:TimeRemaining_RBV', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:TriggerMode', 'auto'),
        ('XF:23ID2-ES{Xsp:1}:det1:TriggerMode_RBV', 'auto'),
    ]

    # yag_centroid
    inventory['yag_centroid'] = [
        ('XF:23ID2-BI{ExitSlt-Cam:1}Stats1:CentroidX_RBV', 'auto'),
    ]

    return inventory

# <<< END AUTO-GENERATED >>>


# ---------------------------------------------------------------------------
# CLI entry point: after the generated build_inventory() above, which replaces the hand-written one, so
# that a run as a script (python sim/pv_inventory.py) uses the same inventory as an import.
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    get_pv_types()
