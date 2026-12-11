"""Schematic Netlist Extractor & Quantitative Electrical Auditor for EasyEDA (嘉立创EDA专业版).

Capabilities:
1. Extracts live schematic pin-level netlist via `SCH_Netlist.getNetlist('JLCEDA')` after flushing
   `SCH_Document.waitForAllDocsConsistent`.
2. Structural ERC checks: duplicate designators, single-pin nets (net-label typos), unconnected pins.
3. Quantitative Hardware Design Checks:
   - Power-rail voltage inference & MLCC capacitor voltage derating (<= 70% rated voltage);
   - High-side P-MOSFET (`>= 5V` source rail) driven directly by `3.3V` MCU GPIO (`Vgs_off` latch-on trap);
   - USB Type-C `CC1`/`CC2` independent `5.1 kOhm` pull-down resistor verification;
   - LDO thermal junction temperature budget (`Tj = Ta + (Vin - Vout) * Iload * RthetaJA <= 105 C`).
4. Exports unified `netlist.json` and optional `board_pins.h` C header manifest.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from .cli_bridge import LcedaBridge

SCH_EXTRACT_JS = r"""
let project = await eda.dmt_Project.getCurrentProjectInfo();
for (let i = 0; i < 25 && !project; i++) {
  await new Promise(r => setTimeout(r, 300));
  project = await eda.dmt_Project.getCurrentProjectInfo();
}
if (!project) {
  throw new Error('No project is open in this session.');
}
if (eda.dmt_Project?.waitForReady) {
  await eda.dmt_Project.waitForReady(project.uuid, 30000);
}
let doc = await eda.dmt_SelectControl.getCurrentDocumentInfo();
if (doc?.documentType !== EDMT_EditorDocumentType.SCHEMATIC_PAGE) {
  let pages = (await eda.dmt_Schematic.getAllSchematicPagesInfo()) || [];
  for (let i = 0; i < 15 && pages.length === 0; i++) {
    await new Promise(r => setTimeout(r, 300));
    pages = (await eda.dmt_Schematic.getAllSchematicPagesInfo()) || [];
  }
  const boards = (await eda.dmt_Board.getAllBoardsInfo()) || [];
  const targetSchUuid = boards[0]?.schematic?.uuid;
  const pageObj = (targetSchUuid && pages.find(p => p.parentSchematicUuid === targetSchUuid)) || pages[0];
  const pageUuid = pageObj?.uuid || boards[0]?.schematic?.page?.[0]?.uuid;
  if (pageUuid) {
    const tabId = await eda.dmt_EditorControl.openDocument(pageUuid);
    if (tabId && eda.dmt_EditorControl?.activateDocument) {
      try { await eda.dmt_EditorControl.activateDocument(tabId); } catch {}
    }
    if (eda.dmt_EditorControl?.waitForDocumentReady) {
      await eda.dmt_EditorControl.waitForDocumentReady(tabId || pageUuid, 30000);
    }
    doc = await eda.dmt_SelectControl.getCurrentDocumentInfo();
  }
}
if (doc?.documentType === EDMT_EditorDocumentType.SCHEMATIC_PAGE && eda.sch_Document?.waitForAllDocsConsistent) {
  await eda.sch_Document.waitForAllDocsConsistent({ timeoutMs: 30000 });
}
let schDrc = null;
if (doc?.documentType === EDMT_EditorDocumentType.SCHEMATIC_PAGE && eda.sch_Drc?.check) {
  try {
    schDrc = await eda.sch_Drc.check(true, false, true);
  } catch {
    schDrc = null;
  }
}
let rawNetlist = '';
for (let attempt = 0; attempt < 10; attempt++) {
  rawNetlist = (await eda.sch_Netlist.getNetlist('JLCEDA')) || '';
  if (rawNetlist.includes('"Designator"')) break;
  await new Promise(r => setTimeout(r, 400));
}

// Extract Schematic Visual Layout (symbols, pin zones, sheet border & title block, inline wire net labels)
let visualLayout = null;
if (doc?.documentType === EDMT_EditorDocumentType.SCHEMATIC_PAGE) {
  const boards = (await eda.dmt_Board.getAllBoardsInfo()) || [];
  const pages = (await eda.dmt_Schematic.getAllSchematicPagesInfo()) || [];
  const schs = (await eda.dmt_Schematic.getAllSchematicsInfo()) || [];
  const curPage = pages.find(p => p.uuid === doc.uuid) || pages[0];
  const curSch = schs.find(s => s.uuid === curPage?.parentSchematicUuid) || boards[0]?.schematic || schs[0];
  if (curPage && curSch) {
    const identity = { projectId: project.uuid, schematicName: curSch.name, pageName: curPage.name };
    const tb = curPage.titleBlockData || {};
    const pageWidth = Number(tb?.Width?.value || 1170);
    const pageHeight = Number(tb?.Height?.value || 825);
    const showTitleBlock = Boolean(curPage.showTitleBlock ?? true);

    const sComps = (await eda.sch_PrimitiveComponent.getAll()) || [];
    const visComps = [];
    for (const sc of sComps) {
      const des = String(sc.getState_Designator?.() || '').trim();
      const pid = sc.getState_PrimitiveId?.();
      if (!des || !pid) continue;
      let pins = [];
      let bodyBBox = null;
      if (eda.sch_SourcePin?.getGeometry) {
        try {
          const gr = await eda.sch_SourcePin.getGeometry({ ...identity, primitiveId: pid });
          if (gr?.ok) {
            const plist = Array.isArray(gr.value) ? gr.value : (gr.value?.pins || []);
            pins = plist.map(p => ({ num: String(p.pinNumber), name: String(p.pinName || ''), x: Number(p.x), y: Number(p.y), side: String(p.side || '') }));
            if (plist[0]?.bodyBBox) bodyBBox = plist[0].bodyBBox;
          }
        } catch {}
      }
      visComps.push({
        id: pid,
        designator: des,
        x: Number(sc.getState_X?.() || 0),
        y: Number(sc.getState_Y?.() || 0),
        bodyBBox,
        pins,
      });
    }

    const sWires = (await eda.sch_PrimitiveWire.getAll()) || [];
    const visWires = sWires.map(w => ({
      id: w.getState_PrimitiveId?.(),
      net: String(w.getState_Net?.() || ''),
      line: w.getState_Line?.() || [],
    }));
    const wireNetSet = new Set(visWires.map(w => w.net).filter(Boolean));

    const netLabels = [];
    if (eda.sch_PrimitiveAttribute?.getAll) {
      const sAttrs = (await eda.sch_PrimitiveAttribute.getAll()) || [];
      const seenLabelKeys = new Set();
      for (const a of sAttrs) {
        const key = String(a.getState_Key?.() || '');
        const val = String(a.getState_Value?.() || '').trim();
        const ax = a.getState_X?.();
        const ay = a.getState_Y?.();
        if (ax === null || ax === undefined || ay === null || ay === undefined || !val) continue;
        if ((key === 'Name' || key === 'Global Net Name') && wireNetSet.has(val)) {
          const dedup = `${val}@${Number(ax).toFixed(1)},${Number(ay).toFixed(1)}`;
          if (!seenLabelKeys.has(dedup)) {
            seenLabelKeys.add(dedup);
            netLabels.push({
              id: a.getState_PrimitiveId?.(),
              key,
              net: val,
              x: Number(ax),
              y: Number(ay),
              rotation: Number(a.getState_Rotation?.() || 0),
            });
          }
        }
      }
    }

    visualLayout = { pageWidth, pageHeight, showTitleBlock, components: visComps, wires: visWires, netLabels };
  }
}

return {
  project: {
    uuid: project.uuid,
    name: project.name,
    friendlyName: project.friendlyName,
  },
  schDrc,
  rawNetlist,
  visualLayout,
};
"""

PACKAGE_RTHETA_JA: dict[str, float] = {
    "SOT-23": 200.0,
    "SOT-89": 110.0,
    "SOT-223": 65.0,
    "ESOP-8": 55.0,
    "SOP-8": 115.0,
    "TO-252": 45.0,
}

PMOS_KEYWORDS = ("PMOS", "P-CHANNEL", "AO3401", "SI2301", "CJ3401", "CJ2301", "DMP20", "IRLML640")
MCU_KEYWORDS = ("STM32", "GD32", "ESP32", "CH32", "NRF52", "FR30", "AT32", "APM32", "RP2040")
LDO_KEYWORDS = ("AMS1117", "AP7361", "ME6211", "XC6206", "HT7333", "RT9013", "TLV1117", "LDL1117", "MIC5205")


SIGNAL_NET_EXCLUSIONS = (
    "ADC", "SENSE", "SNS", "MON", "DET", "DIV", "FB",
    "EN", "CTRL", "PWM", "LED", "CHRG", "PROG", "FAULT", "INT", "RST",
)


def infer_rail_voltage(net_name: str, overrides: dict[str, float] | None = None) -> float | None:
    if overrides and net_name in overrides:
        return overrides[net_name]
    u = net_name.upper()
    if u in ("GND", "AGND", "PGND", "DGND", "VSS"):
        return 0.0
    tokens = [t for t in re.split(r"[^A-Z0-9]+", u) if t]
    if any(tok in SIGNAL_NET_EXCLUSIONS for tok in tokens):
        return None
    if "VBUS" in tokens or u in ("5V", "+5V", "VCC_5V", "VDD_5V", "5V0"):
        return 5.0
    if "3V3" in tokens or "3.3V" in u or u in ("VCC_3V3", "VDD_3V3", "+3V3"):
        return 3.3
    if u in ("VBAT", "+VBAT", "VCC_BAT", "LI_ION", "BAT+", "BAT"):
        return 4.2
    m_v = re.search(r"(?:^|[_+])(\d+)V(\d)?(?:$|_)", u)
    if m_v:
        whole = float(m_v.group(1))
        frac = float(f"0.{m_v.group(2)}") if m_v.group(2) else 0.0
        return whole + frac
    return None


def parse_voltage_rating_v(props: dict[str, Any]) -> float | None:
    for key in ("Voltage Rated", "Rated Voltage", "Voltage - Rated", "Voltage Rating", "Value", "Description"):
        txt = str(props.get(key) or "")
        m = re.search(r"(\d+(?:\.\d+)?)\s*V(?:DC|\b)", txt, re.IGNORECASE)
        if m:
            val = float(m.group(1))
            if 1.0 <= val <= 2000.0:
                return val
    return None


def parse_resistance_ohm(text: str) -> float | None:
    s = text.strip().upper().replace("Ω", "").replace("OHM", "").strip()
    m_rk = re.fullmatch(r"(\d+)([RKM])(\d+)", s)
    if m_rk:
        mult = {"R": 1.0, "K": 1e3, "M": 1e6}[m_rk.group(2)]
        return (float(m_rk.group(1)) + float(f"0.{m_rk.group(3)}")) * mult
    m = re.search(r"(\d+(?:\.\d+)?)\s*([KMR]?)(?:$|\s)", s)
    if m:
        num = float(m.group(1))
        unit = m.group(2)
        if unit == "K":
            return num * 1e3
        if unit == "M":
            return num * 1e6
        return num
    return None


def _boxes_overlap(a: tuple[float, float, float, float], b: tuple[float, float, float, float], margin: float = 0.0) -> bool:
    return not (
        a[2] + margin <= b[0]
        or b[2] + margin <= a[0]
        or a[3] + margin <= b[1]
        or b[3] + margin <= a[1]
    )


def audit_schematic_visual_layout(visual_layout: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Check schematic sheet border, A4 title-block collisions, symbol overlaps, and wire-label text overlaps."""
    if not visual_layout:
        return []
    findings: list[dict[str, Any]] = []
    pw = float(visual_layout.get("pageWidth") or 1170.0)
    ph = float(visual_layout.get("pageHeight") or 825.0)
    show_tb = bool(visual_layout.get("showTitleBlock", True))
    # EasyEDA A4 bottom-right title block occupies roughly X:[pw-790 .. pw], Y:[0 .. 225]
    tb_box = (max(pw - 790.0, 360.0), 0.0, pw, 225.0)

    comp_boxes: list[tuple[str, tuple[float, float, float, float], tuple[float, float, float, float]]] = []
    for comp in visual_layout.get("components", []):
        des = comp.get("designator") or comp.get("id")
        bb = comp.get("bodyBBox")
        cx, cy = float(comp.get("x") or 0.0), float(comp.get("y") or 0.0)
        if isinstance(bb, dict):
            bx0, by0, bx1, by1 = float(bb["minX"]), float(bb["minY"]), float(bb["maxX"]), float(bb["maxY"])
        else:
            bx0, by0, bx1, by1 = cx - 15.0, cy - 10.0, cx + 15.0, cy + 10.0
        xs = [bx0, bx1, *[float(p["x"]) for p in comp.get("pins", [])]]
        ys = [by0, by1, *[float(p["y"]) for p in comp.get("pins", [])]]
        full_box = (min(xs), min(ys), max(xs), max(ys))
        body_box = (bx0, by0, bx1, by1)
        comp_boxes.append((des, body_box, full_box))

        if full_box[0] < 20.0 or full_box[1] < 20.0 or full_box[2] > pw - 20.0 or full_box[3] > ph - 20.0:
            findings.append({
                "severity": "P1_MAJOR",
                "rule": "SCH_OUT_OF_SHEET_BOUNDS",
                "target": des,
                "message": f"Schematic symbol `{des}` ({full_box}) extends outside sheet safe border [20..{pw-20:.0f}, 20..{ph-20:.0f}].",
            })
        elif show_tb and _boxes_overlap(full_box, tb_box, margin=5.0):
            findings.append({
                "severity": "P1_MAJOR",
                "rule": "SCH_TITLE_BLOCK_COLLISION",
                "target": des,
                "message": f"Schematic symbol `{des}` ({full_box}) overlaps the bottom-right sheet Title Block {tb_box}!",
            })

    # Pairwise symbol collision check
    for i in range(len(comp_boxes)):
        da, _, fa = comp_boxes[i]
        for j in range(i + 1, len(comp_boxes)):
            db, _, fb = comp_boxes[j]
            if _boxes_overlap(fa, fb, margin=6.0):
                findings.append({
                    "severity": "P0_BLOCKER",
                    "rule": "SCH_SYMBOL_OVERLAP",
                    "target": f"{da}<->{db}",
                    "message": f"Schematic symbols `{da}` and `{db}` overlap or touch ({fa} vs {fb}).",
                })

    # Net-label / power-flag text overlap against component bodies & pin-number zones!
    explicit_labels = visual_layout.get("netLabels")
    if isinstance(explicit_labels, list):
        for nl in explicit_labels:
            net = (nl.get("net") or "").strip()
            if not net:
                continue
            lx, ly = float(nl.get("x") or 0.0), float(nl.get("y") or 0.0)
            text_len = max(len(net) * 6.8, 16.0)
            is_global_flag = nl.get("key") == "Global Net Name"
            if is_global_flag:
                label_box = (lx - text_len / 2.0, ly - 4.0, lx + text_len / 2.0, ly + 5.0)
            else:
                label_box = (lx, ly + 1.0, lx + text_len, ly + 10.0)
            for des, body_box, full_box in comp_boxes:
                pin_zone = (full_box[0] + 2.0, full_box[1] + 2.0, full_box[2] - 2.0, full_box[3] - 2.0)
                if _boxes_overlap(label_box, body_box) or _boxes_overlap(label_box, pin_zone):
                    findings.append({
                        "severity": "P1_MAJOR",
                        "rule": "SCH_WIRE_LABEL_OVERLAP",
                        "target": f"{net}@{des}",
                        "message": (
                            f"Net label `{net}` at ({lx:.0f},{ly:.0f}) overlaps `{des}` pin numbers or symbol body!"
                        ),
                    })
                    break
    else:
        for w in visual_layout.get("wires", []):
            net = (w.get("net") or "").strip()
            pts = w.get("line") or []
            if not net or len(pts) < 2:
                continue
            norm_pts: list[tuple[float, float]] = []
            if isinstance(pts[0], (list, tuple)):
                norm_pts = [(float(p[0]), float(p[1])) for p in pts if len(p) >= 2]
            else:
                nums = [float(v) for v in pts if isinstance(v, (int, float))]
                norm_pts = [(nums[k], nums[k + 1]) for k in range(0, len(nums) - 1, 2)]
            if len(norm_pts) < 2:
                continue

            (x1, y1), (x2, y2) = norm_pts[0], norm_pts[1]
            mx, my = (x1 + x2) / 2.0, (y1 + y2) / 2.0
            text_len = max(len(net) * 6.8, 16.0)
            if abs(x2 - x1) >= abs(y2 - y1):
                label_box = (mx, my + 1.0, mx + text_len, my + 10.0)
            else:
                label_box = (mx - 10.0, my, mx - 1.0, my + text_len)

            for des, body_box, full_box in comp_boxes:
                pin_zone = (full_box[0] + 2.0, full_box[1] + 2.0, full_box[2] - 2.0, full_box[3] - 2.0)
                if _boxes_overlap(label_box, body_box) or _boxes_overlap(label_box, pin_zone):
                    findings.append({
                        "severity": "P1_MAJOR",
                        "rule": "SCH_WIRE_LABEL_OVERLAP",
                        "target": f"{net}@{des}",
                        "message": (
                            f"Inline wire net label `{net}` at ({mx:.0f},{my:.0f}) overlaps `{des}` pin numbers or symbol body! "
                            "Use Power/Ground flags, direct wires without inline `net`, or longer horizontal stubs with outer net labels."
                        ),
                    })
                    break

    return findings


def audit_jlceda_netlist(
    jlceda_netlist: dict[str, Any],
    project_meta: dict[str, Any] | None = None,
    rail_overrides: dict[str, float] | None = None,
    ldo_loads_ma: dict[str, float] | None = None,
    ambient_c: float = 40.0,
    visual_layout: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Parse JLCEDA JSON netlist and run structural + quantitative electrical checks."""
    comps_raw = jlceda_netlist.get("components") or {}
    comp_items = comps_raw.values() if isinstance(comps_raw, dict) else comps_raw

    components: list[dict[str, Any]] = []
    nets: dict[str, list[dict[str, str]]] = defaultdict(list)
    des_counts: dict[str, int] = defaultdict(int)
    unconnected_pins: list[str] = []

    for c in comp_items:
        if not isinstance(c, dict):
            continue
        props = c.get("props") or c.get("properties") or c
        des = str(props.get("Designator") or c.get("designator") or "")
        raw_val = str(props.get("Value") or "")
        mpn = str(props.get("Manufacturer Part") or props.get("DeviceName") or "")
        val = raw_val if (raw_val and not raw_val.startswith("=")) else (mpn or str(props.get("Name") or ""))
        fp = str(props.get("FootprintName") or props.get("Footprint") or "")
        lcsc = str(props.get("Supplier Part") or props.get("LCSC Part Name") or props.get("supplierId") or "")
        desc = str(props.get("Description") or "")
        datasheet = str(props.get("Datasheet") or "")
        rated_v = parse_voltage_rating_v(props)

        if des:
            des_counts[des] += 1

        pins_raw = c.get("pinInfoMap") or c.get("pins") or {}
        pin_iter = pins_raw.items() if isinstance(pins_raw, dict) else enumerate(pins_raw)
        comp_pins: list[dict[str, str]] = []
        for k, pinfo in pin_iter:
            if isinstance(pinfo, dict):
                pnum = str(pinfo.get("number") or pinfo.get("pinNumber") or k)
                pname = str(pinfo.get("name") or pinfo.get("pinName") or "")
                pnet = str(pinfo.get("net") or "")
            else:
                pnum = str(k)
                pname = ""
                pnet = str(pinfo or "")
            comp_pins.append({"pin": pnum, "name": pname, "net": pnet})
            if pnet:
                nets[pnet].append({"designator": des, "pin": pnum, "name": pname})
            else:
                unconnected_pins.append(f"{des}.{pnum}({pname})")

        components.append({
            "designator": des,
            "value": val,
            "mpn": mpn,
            "footprint": fp,
            "lcsc": lcsc,
            "rated_voltage_v": rated_v,
            "description": desc,
            "datasheet": datasheet,
            "pins": comp_pins,
        })

    components.sort(key=lambda item: item["designator"])
    comp_by_des = {c["designator"]: c for c in components}

    findings: list[dict[str, Any]] = []

    # 1. Structural ERC checks
    duplicate_designators = sorted([d for d, cnt in des_counts.items() if cnt > 1])
    for dup in duplicate_designators:
        findings.append({
            "severity": "P0_BLOCKER",
            "rule": "DUPLICATE_DESIGNATOR",
            "target": dup,
            "message": f"Duplicate component designator `{dup}` detected in schematic.",
        })

    single_pin_nets = sorted([n for n, members in nets.items() if len(members) == 1])
    for spn in single_pin_nets:
        m = nets[spn][0]
        findings.append({
            "severity": "P1_MAJOR",
            "rule": "SINGLE_PIN_NET",
            "target": spn,
            "message": f"Net `{spn}` is only connected to `{m['designator']}.{m['pin']}` (possible net-label typo or dangling wire).",
        })

    # Collect rail voltages & MCU signal nets
    rail_voltages: dict[str, float] = {}
    for net_name in nets:
        v = infer_rail_voltage(net_name, rail_overrides)
        if v is not None:
            rail_voltages[net_name] = v

    mcu_designators = {
        c["designator"]
        for c in components
        if any(kw in f"{c['value']} {c['mpn']} {c['description']}".upper() for kw in MCU_KEYWORDS)
    }
    mcu_driven_nets = {
        net_name
        for net_name, members in nets.items()
        if net_name not in rail_voltages and any(m["designator"] in mcu_designators for m in members)
    }

    # 2. MLCC Voltage Derating Audit (<= 70% of rated voltage recommended)
    for c in components:
        if not c["designator"].startswith("C") or c["rated_voltage_v"] is None:
            continue
        pin_nets = [p["net"] for p in c["pins"] if p["net"]]
        if len(pin_nets) == 2:
            v0 = rail_voltages.get(pin_nets[0])
            v1 = rail_voltages.get(pin_nets[1])
            if v0 is not None and v1 is not None:
                v_across = abs(v0 - v1)
                rated = c["rated_voltage_v"]
                ratio = v_across / rated if rated > 0 else 999.0
                if v_across > rated:
                    findings.append({
                        "severity": "P0_BLOCKER",
                        "rule": "CAP_OVERVOLTAGE",
                        "target": c["designator"],
                        "message": f"{c['designator']} ({c['value']}, rated {rated}V) sees {v_across:.2f}V across `{pin_nets[0]}`/`{pin_nets[1]}` ({ratio*100:.1f}% > 100%).",
                    })
                elif ratio > 0.70:
                    findings.append({
                        "severity": "P1_MAJOR",
                        "rule": "CAP_DERATING_HIGH",
                        "target": c["designator"],
                        "message": f"{c['designator']} ({c['value']}, rated {rated}V) operates at {ratio*100:.1f}% of rating ({v_across:.2f}V > 70% MLCC DC-bias limit).",
                    })

    # 3. High-Side PMOS Direct 3.3V MCU Gate Drive Trap Audit
    for c in components:
        if not c["designator"].startswith("Q"):
            continue
        ident = f"{c['value']} {c['mpn']} {c['description']}".upper()
        if not any(kw in ident for kw in PMOS_KEYWORDS):
            continue
        pin_by_role: dict[str, str] = {}
        for p in c["pins"]:
            pn = p["name"].upper()
            if pn in ("G", "GATE") or (not pn and p["pin"] == "1"):
                pin_by_role["G"] = p["net"]
            elif pn in ("S", "SOURCE") or (not pn and p["pin"] == "2"):
                pin_by_role["S"] = p["net"]
            elif pn in ("D", "DRAIN") or (not pn and p["pin"] == "3"):
                pin_by_role["D"] = p["net"]
        s_net = pin_by_role.get("S", "")
        g_net = pin_by_role.get("G", "")
        v_source = rail_voltages.get(s_net)
        if v_source is not None and v_source >= 4.8 and g_net in mcu_driven_nets:
            vgs_off = 3.3 - v_source
            findings.append({
                "severity": "P0_BLOCKER",
                "rule": "PMOS_HIGHSIDE_3V3_DIRECT_DRIVE",
                "target": c["designator"],
                "message": (
                    f"High-side PMOS `{c['designator']}` has Source on `{s_net}` ({v_source:.1f}V) "
                    f"and Gate `{g_net}` driven directly by 3.3V MCU (`Vgs_off = {vgs_off:.1f}V`, never turns OFF! Add NPN/NMOS pre-driver)."
                ),
            })

    # 4. USB Type-C Sink CC1 / CC2 5.1 kOhm Pull-Down Check
    for c in components:
        ident = f"{c['designator']} {c['value']} {c['mpn']} {c['footprint']}".upper()
        if "TYPE-C" not in ident and "USB-C" not in ident:
            continue
        cc_pins = [p for p in c["pins"] if p["name"].upper() in ("CC1", "CC2")]
        if not cc_pins:
            continue
        cc_nets = {p["name"].upper(): p["net"] for p in cc_pins}
        if len(set(cc_nets.values())) < len(cc_pins) and len(cc_pins) >= 2:
            findings.append({
                "severity": "P1_MAJOR",
                "rule": "USBC_CC_SHARED_OR_OPEN",
                "target": c["designator"],
                "message": f"`{c['designator']}` CC1/CC2 must use two independent 5.1k pull-down nets to GND (got {cc_nets}).",
            })
        for cc_name, cc_net in cc_nets.items():
            if not cc_net:
                findings.append({
                    "severity": "P1_MAJOR",
                    "rule": "USBC_CC_MISSING_PULLDOWN",
                    "target": f"{c['designator']}.{cc_name}",
                    "message": f"`{c['designator']}.{cc_name}` is left floating; USB-C PD chargers will not supply VBUS without 5.1k pull-down.",
                })
                continue
            has_5k1_gnd = False
            for peer in nets.get(cc_net, []):
                pcomp = comp_by_des.get(peer["designator"])
                if not pcomp or not pcomp["designator"].startswith("R"):
                    continue
                rohm = parse_resistance_ohm(pcomp["value"])
                other_nets = [x["net"] for x in pcomp["pins"] if x["net"] != cc_net]
                if other_nets and rail_voltages.get(other_nets[0]) == 0.0 and (rohm is None or 4500.0 <= rohm <= 5700.0):
                    has_5k1_gnd = True
            if not has_5k1_gnd:
                findings.append({
                    "severity": "P1_MAJOR",
                    "rule": "USBC_CC_INVALID_PULLDOWN",
                    "target": f"{c['designator']}.{cc_name}",
                    "message": f"`{c['designator']}.{cc_name}` on `{cc_net}` lacks a 5.1k resistor to GND.",
                })

    # 5. LDO Thermal Junction Temperature Audit
    for c in components:
        ident = f"{c['value']} {c['mpn']}".upper()
        if not any(kw in ident for kw in LDO_KEYWORDS):
            continue
        vin_v = None
        vout_v = None
        for p in c["pins"]:
            pn = p["name"].upper()
            nv = rail_voltages.get(p["net"])
            if nv is None or nv == 0.0:
                continue
            if any(k in pn for k in ("IN", "VIN", "VCC", "VDD")):
                vin_v = nv
            elif any(k in pn for k in ("OUT", "VOUT")):
                vout_v = nv
        if vin_v is not None and vout_v is not None and vin_v > vout_v:
            i_ma = (ldo_loads_ma or {}).get(c["designator"], 250.0)
            rtheta = 110.0
            for pkg_key, rval in PACKAGE_RTHETA_JA.items():
                if pkg_key in c["footprint"].upper():
                    rtheta = rval
                    break
            pd_w = (vin_v - vout_v) * (i_ma / 1000.0)
            tj_c = ambient_c + pd_w * rtheta
            if tj_c > 105.0:
                findings.append({
                    "severity": "P1_MAJOR" if tj_c <= 125.0 else "P0_BLOCKER",
                    "rule": "LDO_THERMAL_OVERBUDGET",
                    "target": c["designator"],
                    "message": (
                        f"LDO `{c['designator']}` ({vin_v:.1f}V -> {vout_v:.1f}V @ {i_ma:.0f}mA, RthetaJA={rtheta:.0f}C/W) "
                        f"dissipates {pd_w:.2f}W -> Tj={tj_c:.1f}C > 105C derated limit."
                    ),
                })

    findings.extend(audit_schematic_visual_layout(visual_layout))

    blockers = sum(1 for f in findings if f["severity"] == "P0_BLOCKER")
    majors = sum(1 for f in findings if f["severity"] == "P1_MAJOR")

    return {
        "project": project_meta or {"projectId": jlceda_netlist.get("projectId")},
        "passed": blockers == 0 and majors == 0,
        "summary": {
            "component_count": len(components),
            "net_count": len(nets),
            "power_rails": {k: v for k, v in sorted(rail_voltages.items())},
            "duplicate_designators": duplicate_designators,
            "single_pin_nets": single_pin_nets,
            "unconnected_pin_count": len(unconnected_pins),
            "p0_blockers": blockers,
            "p1_majors": majors,
        },
        "findings": findings,
        "unconnected_pins": unconnected_pins,
        "components": components,
        "nets": {k: v for k, v in sorted(nets.items())},
    }


def render_board_pins_header(audit_report: dict[str, Any]) -> str:
    lines = [
        "/* Auto-generated Board Pin & Net Manifest from EasyEDA Schematic */",
        "#ifndef BOARD_PINS_AUTOGEN_H",
        "#define BOARD_PINS_AUTOGEN_H",
        "",
    ]
    power_set = set(audit_report["summary"]["power_rails"].keys())
    for comp in audit_report.get("components", []):
        if comp["designator"].startswith(("U", "USB", "J")):
            lines.append(f"/* {comp['designator']} ({comp['value']} | {comp['footprint']}) */")
            seen_macros: set[str] = set()
            for p in comp["pins"]:
                if p["net"] and p["net"] not in power_set:
                    base = re.sub(r"[^A-Z0-9_]", "_", f"{comp['designator']}_{p['net']}".upper())
                    macro = f"PIN_{base}_{re.sub(r'[^A-Z0-9_]', '_', p['pin'].upper())}"
                    if macro not in seen_macros:
                        seen_macros.add(macro)
                        lines.append(f"#define {macro}  \"{p['pin']}\"  /* {p['name']} -> {p['net']} */")
            lines.append("")
    lines.append("#endif /* BOARD_PINS_AUTOGEN_H */\n")
    return "\n".join(lines)


def run_live_sch_audit(
    bridge: LcedaBridge,
    session_id: str,
    output_json: Path | None = None,
    header_path: Path | None = None,
) -> dict[str, Any]:
    res = bridge.invoke_js(session_id, SCH_EXTRACT_JS)
    raw_str = res.get("rawNetlist") or "{}"
    nl_obj = json.loads(raw_str) if raw_str.strip().startswith("{") else {}
    report = audit_jlceda_netlist(nl_obj, project_meta=res.get("project"), visual_layout=res.get("visualLayout"))
    sch_drc = res.get("schDrc")
    if isinstance(sch_drc, list):
        for item in sch_drc:
            if isinstance(item, dict) and item.get("rule") == "NETOBJECTONGRID":
                report["findings"].append({
                    "severity": "P1_MAJOR",
                    "rule": "SCH_OFF_GRID_OBJECT",
                    "target": str(item.get("primitives", "")),
                    "message": f"Schematic object is off the 10-mil standard grid (`NETOBJECTONGRID`): {item.get('primitives')}",
                })
        blockers = sum(1 for f in report["findings"] if f["severity"] == "P0_BLOCKER")
        majors = sum(1 for f in report["findings"] if f["severity"] == "P1_MAJOR")
        report["summary"]["p0_blockers"] = blockers
        report["summary"]["p1_majors"] = majors
        report["passed"] = blockers == 0 and majors == 0
    report["summary"]["sch_drc"] = sch_drc
    if output_json:
        output_json.parent.mkdir(parents=True, exist_ok=True)
        output_json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if header_path:
        header_path.parent.mkdir(parents=True, exist_ok=True)
        header_path.write_text(render_board_pins_header(report), encoding="utf-8")
    return report
