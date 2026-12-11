"""Unified CLI Entrypoint for JLC-DesignGate (`python -m jlc_design_gate ...`)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .cli_bridge import LcedaBridge
from .firmware_crosscheck import run_firmware_crosscheck
from .netlist_audit import audit_jlceda_netlist, render_board_pins_header, run_live_sch_audit
from .pcb_gate import run_live_pcb_audit
from .redraw import check as check_redraw


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    args_list = list(sys.argv[1:] if argv is None else argv)
    if args_list and args_list[0] == "cli":
        bridge = LcedaBridge()
        proc = bridge.run_raw(args_list[1:] or ["--help"])
        if proc.stdout:
            sys.stdout.write(proc.stdout if proc.stdout.endswith("\n") else proc.stdout + "\n")
        if proc.stderr:
            sys.stderr.write(proc.stderr if proc.stderr.endswith("\n") else proc.stderr + "\n")
        return proc.returncode

    parser = argparse.ArgumentParser(
        prog="jlc-design-gate",
        description="Datasheet-gated zero-collision PCB auditor, schematic electrical reviewer & firmware cross-checker for EasyEDA CLI.",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    redraw = sub.add_parser("sch-redraw-check", help="Preflight an existing-page redraw plan")
    redraw.add_argument("--plan", required=True, type=Path)
    redraw.add_argument("--after", type=Path, help="Optional independently re-read snapshot")

    p_cli = sub.add_parser("cli", help="Transparent Windows-safe proxy to `lceda-pro` / `easyeda-pro` CLI")
    p_cli.add_argument("cli_args", nargs=argparse.REMAINDER)

    p_sch = sub.add_parser("sch-audit", help="Extract live or offline JLCEDA netlist & run quantitative electrical review")
    p_sch.add_argument("--session", help="Live EasyEDA session ID")
    p_sch.add_argument("--netlist-file", type=Path, help="Offline JLCEDA raw netlist JSON path")
    p_sch.add_argument("--output", type=Path, help="Write full audit & netlist JSON report")
    p_sch.add_argument("--header", type=Path, help="Generate C firmware `board_pins.h` manifest")

    p_pcb = sub.add_parser("pcb-audit", help="Run 2D collision, IC datasheet loop/EPAD gate, 135-deg, via-in-pad, silkscreen & SVG audit")
    p_pcb.add_argument("--session", required=True, help="Live EasyEDA session ID")
    p_pcb.add_argument("--repour", action="store_true", help="Rebuild all copper pours before native DRC")
    p_pcb.add_argument("--auto-fix-silkscreen", action="store_true", help="Automatically move overlapping silkscreen labels via `.toAsync()`")
    p_pcb.add_argument("--output", type=Path, help="Write JSON audit report")
    p_pcb.add_argument("--svg", type=Path, help="Write 2-face Top/Bottom SVG layout preview")

    p_fw = sub.add_parser("fw-check", help="Cross-check schematic `netlist.json` against embedded C firmware (`.h`/`.c`)")
    p_fw.add_argument("--netlist", type=Path, required=True, help="Path to `sch-audit --output netlist.json`")
    p_fw.add_argument("--firmware-dir", type=Path, required=True, help="Directory containing embedded C `.h`/`.c` sources")
    p_fw.add_argument("--output", type=Path, help="Write JSON cross-check report")

    ns = parser.parse_args(args_list)
    if ns.cmd == "sch-redraw-check":
        try:
            plan = json.loads(ns.plan.read_text(encoding="utf-8-sig"))
            after = json.loads(ns.after.read_text(encoding="utf-8-sig")) if ns.after else None
            if ns.after and not isinstance(after, dict):
                raise ValueError("expected an object for the after snapshot")
            report = check_redraw(plan, after)
        except (OSError, ValueError) as exc:
            report = {"passed": False, "error": str(exc)}
        print(json.dumps(report, ensure_ascii=False))
        return 0 if report["passed"] else 2

    if ns.cmd == "sch-audit":
        if ns.netlist_file:
            raw = json.loads(ns.netlist_file.read_text(encoding="utf-8"))
            rep = audit_jlceda_netlist(raw)
            if ns.output:
                ns.output.parent.mkdir(parents=True, exist_ok=True)
                ns.output.write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
            if ns.header:
                ns.header.parent.mkdir(parents=True, exist_ok=True)
                ns.header.write_text(render_board_pins_header(rep), encoding="utf-8")
        elif ns.session:
            rep = run_live_sch_audit(LcedaBridge(), ns.session, output_json=ns.output, header_path=ns.header)
        else:
            parser.error("Provide either `--session` or `--netlist-file`.")
            return 2
        print(json.dumps({"passed": rep["passed"], "summary": rep["summary"], "findings": rep["findings"]}, ensure_ascii=False, indent=2))
        return 0 if rep["passed"] else 2

    if ns.cmd == "pcb-audit":
        rep = run_live_pcb_audit(
            LcedaBridge(),
            ns.session,
            repour=ns.repour,
            auto_fix_silkscreen=ns.auto_fix_silkscreen,
            output_json=ns.output,
            svg_path=ns.svg,
        )
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0 if rep["signoff_passed"] else 2

    if ns.cmd == "fw-check":
        nl_rep = json.loads(ns.netlist.read_text(encoding="utf-8"))
        rep = run_firmware_crosscheck(nl_rep, ns.firmware_dir, output_json=ns.output)
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0 if rep["passed"] else 2

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
