---
name: jlc-design-gate
description: >-
  Datasheet-gated zero-collision PCB design, quantitative schematic review, and embedded C
  firmware cross-check skill for EasyEDA / 嘉立创EDA专业版 (v4.1.118+). Combines native `lceda-pro`
  CLI/MCP execution (`SCH_Source*` + wait barriers + `PCB_Primitive*`) with deterministic Python
  verification gates: LDO thermal & MLCC voltage derating, high-side MOSFET Vgs safety, 2D
  component/pad collision detection, IC datasheet loop & EPAD thermal-via scoring, 135-degree
  obtuse routing & IPC-4761 via-in-pad audit, automatic silkscreen overlap repair, 2-face SVG
  layout preview, and MCU schematic-to-C-firmware pin/polarity/ADC cross-checking.
---

# JLC-DesignGate Skill (嘉立创EDA 工程门禁与软硬协同签核)

Always pair LLM circuit/layout generation with deterministic `jlc_design_gate` CLI verification gates before declaring any schematic or PCB task complete.

## 1. Mandatory Closed-Loop Workflow

1. **Probe & Session Safety (`cli-proxy`)**:
   - Run `PYTHONPATH=src python -m jlc_design_gate cli doctor` and `cli session list`.
   - Never steal user GUI focus (`activate` is forbidden unless requested) and never close `"origin": "user"` windows. Use `open --headless true` for background automated builds/tests.
   - Always check `lib_Symbol.getGeometry` / `sch_SourcePin.getGeometry` before wiring symbols (never guess pin numbers or polarity).
2. **Schematic Quantitative Gate (`sch-audit`)**:
   - After `SCH_Source*` edits, await `SCH_Document.waitForAllDocsConsistent` and `SCH_SourceDocument.waitForPersistReady`.
   - Run `PYTHONPATH=src python -m jlc_design_gate sch-audit --session <SID> --output netlist.json --header board_pins.h`.
   - Confirm `0` duplicate designators, `0` single-pin nets, `0` critical derating/MOSFET-drive errors.
3. **PCB Datasheet, Zero-Collision & DFM Gate (`pcb-audit`)**:
   - Remember EasyEDA `pcb_MathPolygon.createPolygon(['R', x, y, w, h, 0, 0])` treats `(x, y)` as **TOP-LEFT** (`Y` spans `[y - h .. y]`)!
   - Native `pcb_Drc.check` returning `true` does **NOT** catch same-net physical component overlaps, `45°` acute acid traps, or vias in regular SMD pads.
   - Run `PYTHONPATH=src python -m jlc_design_gate pcb-audit --session <SID> --repour --auto-fix-silkscreen --svg pcb_preview.svg --output pcb_audit.json`.
   - Confirm `signoff_passed: true` (`native_drc_passed == true`, `ratline_count == 0`, `critical_component_overlaps == 0`, `acute_angle_errors == 0`, `via_in_smd_pad_errors == 0`, `datasheet_gate_passed == true`).
4. **Firmware ↔ Schematic Cross-Check (`fw-check`)**:
   - When an embedded C firmware folder (`.h` / `.c`) is present, run:
     `PYTHONPATH=src python -m jlc_design_gate fw-check --netlist netlist.json --firmware-dir <path/to/fw> --output fw_report.json`
   - Fix any physical pin mismatch, UART `TX-to-TX` swap, BJT/MOSFET active-level inversion, ADC voltage-divider ratio mismatch, or sleep pull-conflict leakage.

## 原页重绘

在发送写入前执行 `sch-redraw-check --plan plan.json`；原页原地清理，保留页 UUID、原名及图框。重开后加 `--after reopened.json`；完整格式见仓库 README 的“原页重绘预检”。
