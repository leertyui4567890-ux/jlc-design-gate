"""Schematic Netlist <-> Embedded C Firmware 6-Stage Cross-Checker for EasyEDA Projects.

Verifies schematic ground-truth (`audit_jlceda_netlist` output) against embedded C source files (`.h`/`.c`):
1. MCU GPIO Port/Pin Assignment Match (`#define <NET>_GPIO_Port` + `<NET>_Pin` or `#define PIN_<NET> PAx`);
2. UART / RS485 Same-Sex `TX-to-TX` / `RX-to-RX` Bus Cross-Over Detection;
3. BJT / MOSFET / Active-Low Load Switching Polarity Match (`GPIO_PIN_SET` vs `GPIO_PIN_RESET` for ON);
4. ADC Voltage Divider Ratio `(R_top + R_bot) / R_bot` vs Firmware Scaling Macro + High-Impedance Unfiltered Input Check.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .netlist_audit import MCU_KEYWORDS, PMOS_KEYWORDS, parse_resistance_ohm

NMOS_NPN_KEYWORDS = ("NMOS", "N-CHANNEL", "NPN", "SS8050", "S8050", "2N3904", "2N7002", "AO3400", "SI2302")
PNP_PMOS_KEYWORDS = (*PMOS_KEYWORDS, "PNP", "SS8550", "S8550", "2N3906")


def extract_port_token(pin_name: str) -> str | None:
    """Normalize MCU pin names like `PA9/USART1_TX` -> `PA9` or `IO4` -> `GPIO4`."""
    u = pin_name.upper()
    m_stm = re.search(r"\b(P[A-I]\d{1,2})\b", u)
    if m_stm:
        return m_stm.group(1)
    m_esp = re.search(r"\b(?:GPIO|IO)(\d{1,2})\b", u)
    if m_esp:
        return f"GPIO{m_esp.group(1)}"
    return None


def parse_firmware_c_sources(firmware_dir: Path) -> dict[str, Any]:
    """Scan `.h`/`.c` files for GPIO pin macros, active-level ON macros, and ADC divider ratios."""
    files = sorted([*firmware_dir.rglob("*.h"), *firmware_dir.rglob("*.c")])
    text_blobs: list[tuple[str, str]] = []
    for f in files:
        try:
            text_blobs.append((f.name, f.read_text(encoding="utf-8", errors="ignore")))
        except OSError:
            continue

    gpio_ports: dict[str, str] = {}
    gpio_pins: dict[str, str] = {}
    direct_pins: dict[str, tuple[str, str]] = {}
    on_polarity: dict[str, tuple[str, str]] = {}
    adc_ratios: dict[str, tuple[float, str]] = {}

    for fname, content in text_blobs:
        # 1. STM32 CubeMX style: #define RS485_DE_GPIO_Port GPIOA / #define RS485_DE_Pin GPIO_PIN_8
        for m in re.finditer(r"#define\s+([A-Za-z0-9_]+)_GPIO_Port\s+GPIO([A-I])\b", content):
            gpio_ports[m.group(1).upper()] = m.group(2).upper()
        for m in re.finditer(r"#define\s+([A-Za-z0-9_]+)_Pin\s+GPIO_PIN_(\d{1,2})\b", content):
            gpio_pins[m.group(1).upper()] = m.group(2)

        # 2. Direct port token style: #define PIN_RS485_DE PA8 or #define LED_STATUS_PIN GPIO4
        for m in re.finditer(r"#define\s+(?:PIN_)?([A-Za-z0-9_]+?)(?:_PIN)?\s+(P[A-I]\d{1,2}|GPIO\d{1,2})\b", content):
            sig = m.group(1).upper()
            direct_pins[sig] = (m.group(2).upper(), fname)

        # 3. Active polarity ON macro: #define RELAY_CTRL_ON() HAL_GPIO_WritePin(..., GPIO_PIN_SET|RESET)
        for m in re.finditer(
            r"#define\s+([A-Za-z0-9_]+?)_ON\s*\([^)]*\)\s*[^\n]*?\b(GPIO_PIN_SET|GPIO_PIN_RESET|1|0)\s*\)?",
            content,
        ):
            sig = m.group(1).upper()
            tok = m.group(2).upper()
            level = "HIGH" if tok in ("GPIO_PIN_SET", "1") else "LOW"
            on_polarity[sig] = (level, fname)

        # 4. ADC divider ratio macro: #define VBAT_ADC_DIV_RATIO 11.0f
        for m in re.finditer(r"#define\s+([A-Za-z0-9_]+?)_DIV_RATIO\s+\(?([0-9]+(?:\.[0-9]+)?)[fF]?\)?", content):
            adc_ratios[m.group(1).upper()] = (float(m.group(2)), fname)

    for sig, port_letter in gpio_ports.items():
        if sig in gpio_pins:
            direct_pins[sig] = (f"P{port_letter}{gpio_pins[sig]}", "CubeMX_GPIO")

    return {
        "scanned_files": [f for f, _ in text_blobs],
        "pins": direct_pins,
        "on_polarity": on_polarity,
        "adc_ratios": adc_ratios,
    }


def infer_schematic_stage_polarity(
    net_name: str,
    nets: dict[str, list[dict[str, str]]],
    comp_by_des: dict[str, dict[str, Any]],
    power_rails: dict[str, float],
) -> str | None:
    """Infer whether driving `net_name` HIGH (`HIGH`) or LOW (`LOW`) activates the target load."""
    for member in nets.get(net_name, []):
        comp = comp_by_des.get(member["designator"])
        if not comp:
            continue
        des = comp["designator"]
        ident = f"{comp.get('value', '')} {comp.get('mpn', '')} {comp.get('description', '')}".upper()

        # Direct LED drive
        if des.startswith(("LED", "D")) and len(comp["pins"]) == 2:
            other = next((p for p in comp["pins"] if p["net"] != net_name), None)
            if not other:
                for rpeer in nets.get(net_name, []):
                    rcomp = comp_by_des.get(rpeer["designator"])
                    if rcomp and rcomp["designator"].startswith("R"):
                        pass
            else:
                rv = power_rails.get(other["net"])
                if rv is not None and rv > 0.0:
                    return "LOW"   # Sink drive (cathode towards MCU, anode on VCC)
                if rv == 0.0:
                    return "HIGH"  # Source drive (anode towards MCU, cathode on GND)

        # Transistor / MOSFET gate or base (directly or via series base/gate resistor)
        target_transistors = []
        if des.startswith("Q"):
            target_transistors.append(comp)
        elif des.startswith("R") and len(comp["pins"]) == 2:
            other_net = next((p["net"] for p in comp["pins"] if p["net"] != net_name), "")
            if other_net and other_net not in power_rails:
                for qp in nets.get(other_net, []):
                    qcomp = comp_by_des.get(qp["designator"])
                    if qcomp and qcomp["designator"].startswith("Q"):
                        target_transistors.append(qcomp)

        for qcomp in target_transistors:
            qident = f"{qcomp.get('value', '')} {qcomp.get('mpn', '')} {qcomp.get('description', '')}".upper()
            qpins = qcomp.get("pins", [])
            # Check if pre-driver feeds a second-stage high-side PMOS gate -> two inversions = HIGH!
            out_nets = [
                p["net"] for p in qpins
                if p["name"].upper() in ("C", "D", "COLLECTOR", "DRAIN") and p["net"] not in power_rails
            ]
            drives_second_pmos = False
            for onet in out_nets:
                for peer2 in nets.get(onet, []):
                    c2 = comp_by_des.get(peer2["designator"])
                    if c2 and c2["designator"] != qcomp["designator"] and c2["designator"].startswith("Q"):
                        id2 = f"{c2.get('value', '')} {c2.get('mpn', '')} {c2.get('description', '')}".upper()
                        if any(k in id2 for k in PNP_PMOS_KEYWORDS):
                            drives_second_pmos = True
            if drives_second_pmos:
                return "HIGH"
            if any(k in qident for k in NMOS_NPN_KEYWORDS):
                return "HIGH"
            if any(k in qident for k in PNP_PMOS_KEYWORDS):
                return "LOW"

    return None


def run_firmware_crosscheck(
    netlist_report: dict[str, Any],
    firmware_dir: Path,
    output_json: Path | None = None,
) -> dict[str, Any]:
    """Cross-check schematic `netlist_report` against C firmware directory."""
    fw = parse_firmware_c_sources(firmware_dir)
    components = netlist_report.get("components", [])
    nets: dict[str, list[dict[str, str]]] = netlist_report.get("nets", {})
    power_rails: dict[str, float] = netlist_report.get("summary", {}).get("power_rails", {})
    comp_by_des = {c["designator"]: c for c in components}

    mcus = [
        c for c in components
        if any(kw in f"{c.get('value', '')} {c.get('mpn', '')} {c.get('description', '')}".upper() for kw in MCU_KEYWORDS)
    ]

    sch_net_to_port: dict[str, str] = {}
    matrix: list[dict[str, Any]] = []
    findings: list[dict[str, Any]] = []

    # Stage 1 & 2: MCU Pin Map & UART TX-to-TX Swap Check
    for mcu in mcus:
        for p in mcu.get("pins", []):
            net = p.get("net") or ""
            if not net or net in power_rails:
                continue
            port_tok = extract_port_token(p.get("name", ""))
            if port_tok:
                sch_net_to_port[net.upper()] = port_tok

            # Check UART same-sex TX->TX swap
            pname_u = p.get("name", "").upper()
            is_mcu_tx = any(t in pname_u for t in ("_TX", "TXD")) and "RX" not in pname_u
            if is_mcu_tx:
                for peer in nets.get(net, []):
                    if peer["designator"] == mcu["designator"]:
                        continue
                    peer_pin_u = peer.get("name", "").upper()
                    if peer_pin_u in ("TX", "TXD", "RO", "DOUT"):
                        findings.append({
                            "severity": "P0_BLOCKER",
                            "rule": "UART_TX_TO_TX_SWAP",
                            "net": net,
                            "message": (
                                f"Bus cross-over bug on `{net}`: MCU `{mcu['designator']}.{p['pin']}({p['name']})` (TX) "
                                f"is wired to output pin `{peer['designator']}.{peer['pin']}({peer['name']})` instead of RX/DI!"
                            ),
                        })

    # Compare Firmware Pin Macros vs Schematic MCU Pins
    for net_upper, sch_port in sorted(sch_net_to_port.items()):
        fw_entry = fw["pins"].get(net_upper)
        fw_port = fw_entry[0] if fw_entry else None
        sch_pol = infer_schematic_stage_polarity(net_upper, {k.upper(): v for k, v in nets.items()}, comp_by_des, power_rails)
        fw_pol_entry = fw["on_polarity"].get(net_upper)
        fw_pol = fw_pol_entry[0] if fw_pol_entry else None

        status = "OK"
        if fw_port and fw_port != sch_port:
            status = "PIN_MISMATCH"
            findings.append({
                "severity": "P0_BLOCKER",
                "rule": "FW_PIN_MISMATCH",
                "net": net_upper,
                "message": f"Signal `{net_upper}` is wired to `{sch_port}` in schematic, but firmware `{fw_entry[1]}` defines `{fw_port}`!",
            })

        if sch_pol and fw_pol and sch_pol != fw_pol:
            status = "POLARITY_INVERTED" if status == "OK" else f"{status}+POLARITY_INVERTED"
            findings.append({
                "severity": "P1_MAJOR",
                "rule": "DRIVER_POLARITY_INVERTED",
                "net": net_upper,
                "message": (
                    f"Signal `{net_upper}` schematic driver stage is Active-{sch_pol}, "
                    f"but firmware `{fw_pol_entry[1]}` `{net_upper}_ON()` drives `{fw_pol}`!"
                ),
            })

        matrix.append({
            "net": net_upper,
            "sch_mcu_pin": sch_port,
            "fw_mcu_pin": fw_port,
            "sch_active_polarity": sch_pol,
            "fw_on_polarity": fw_pol,
            "status": status,
        })

    # Stage 5: ADC Voltage Divider Scaling & Source Impedance Audit
    upper_nets = {k.upper(): (k, v) for k, v in nets.items()}
    for net_upper in sch_net_to_port:
        orig_net, members = upper_nets.get(net_upper, (net_upper, []))
        resistors = [comp_by_des[m["designator"]] for m in members if m["designator"] in comp_by_des and m["designator"].startswith("R")]
        has_filter_cap = any(m["designator"].startswith("C") for m in members)
        if len(resistors) == 2:
            r_top = None
            r_bot = None
            for rc in resistors:
                rohm = parse_resistance_ohm(rc.get("value", ""))
                if not rohm:
                    continue
                other_net = next((p["net"] for p in rc["pins"] if p["net"] != orig_net), "")
                rv = power_rails.get(other_net)
                if rv == 0.0:
                    r_bot = rohm
                elif rv is not None and rv > 0.0:
                    r_top = rohm
            if r_top and r_bot:
                sch_ratio = (r_top + r_bot) / r_bot
                r_source_ohm = (r_top * r_bot) / (r_top + r_bot)
                if r_source_ohm > 50_000.0 and not has_filter_cap:
                    findings.append({
                        "severity": "P2_MINOR",
                        "rule": "ADC_HIGH_SOURCE_IMPEDANCE",
                        "net": orig_net,
                        "message": (
                            f"ADC divider `{orig_net}` has high equivalent source impedance Rs={r_source_ohm/1e3:.1f}kOhm (>50kOhm) "
                            "with no parallel filter capacitor (10nF-100nF recommended for S&H charge sharing)."
                        ),
                    })
                fw_ratio_entry = fw["adc_ratios"].get(net_upper)
                if fw_ratio_entry:
                    fw_ratio, fw_file = fw_ratio_entry
                    rel_err = abs(fw_ratio - sch_ratio) / sch_ratio
                    if rel_err > 0.03:
                        findings.append({
                            "severity": "P1_MAJOR",
                            "rule": "ADC_DIVIDER_RATIO_MISMATCH",
                            "net": orig_net,
                            "message": (
                                f"ADC net `{orig_net}` schematic divider `(R_top+R_bot)/R_bot = {sch_ratio:.4f}` "
                                f"(R_top={r_top:g}, R_bot={r_bot:g}), but firmware `{fw_file}` defines `{fw_ratio:.4f}` ({rel_err*100:.1f}% error)!"
                            ),
                        })

    blockers = sum(1 for f in findings if f["severity"] == "P0_BLOCKER")
    majors = sum(1 for f in findings if f["severity"] == "P1_MAJOR")
    report = {
        "passed": blockers == 0 and majors == 0,
        "summary": {
            "scanned_firmware_files": fw["scanned_files"],
            "checked_mcu_signals": len(matrix),
            "p0_blockers": blockers,
            "p1_majors": majors,
            "p2_minors": len(findings) - blockers - majors,
        },
        "matrix": matrix,
        "findings": findings,
    }
    if output_json:
        output_json.parent.mkdir(parents=True, exist_ok=True)
        output_json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report
