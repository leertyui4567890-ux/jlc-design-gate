"""PCB 2D Zero-Collision, IC Datasheet Placement Gate, DFM Auditor, Silkscreen Auto-Fixer & SVG Renderer.

Implements:
1. Same-side 2D Component Envelope & Pad Collision check (catches same-net overlaps missed by native DRC);
2. Board-Outline containment check (accounting for EasyEDA `['R', x, y, w, h]` TOP-LEFT `[y-h .. y]` rule);
3. IC Datasheet Placement Gate (`>= 85%` score & `0` critical failures across 2-pin closed return loops
   and QFN/ESOP thermal EPAD `GND` via arrays);
4. Copper Track Turn Angle Audit (`< 85 deg` acute acid traps & `90 deg` orthogonal turns -> enforces `135 deg`);
5. IPC-4761 Via-in-SMD-Pad check (blocks vias in regular SMD pads while permitting thermal EPAD vias);
6. Silkscreen-over-Pad detector + bounded 8-direction collision-free translation planner & live `.toAsync()` fixer;
7. 2-Face (`TOP VIEW` + `BOTTOM VIEW`) vector SVG preview generator.
"""

from __future__ import annotations

import html
import json
import math
from collections import defaultdict
from pathlib import Path
from typing import Any

from .cli_bridge import LcedaBridge

MIL_TO_MM = 0.0254
LAYER_TOP = 1
LAYER_BOTTOM = 2
LAYER_TOP_SILK = 3
LAYER_BOT_SILK = 4
LAYER_OUTLINE = 11
LAYER_MULTI = 12

DEFAULT_PROFILE_DIR = Path(__file__).resolve().parents[2] / "datasheet_profiles"

PCB_SNAPSHOT_JS = r"""
const opts = __CLI__.args || {};
let project = await eda.dmt_Project.getCurrentProjectInfo();
for (let i = 0; i < 25 && !project; i++) {
  await new Promise(r => setTimeout(r, 300));
  project = await eda.dmt_Project.getCurrentProjectInfo();
}
if (!project) throw new Error('No project is open in this session.');
if (eda.dmt_Project?.waitForReady) {
  await eda.dmt_Project.waitForReady(project.uuid, 30000);
}

let doc = await eda.dmt_SelectControl.getCurrentDocumentInfo();
if (doc?.documentType !== EDMT_EditorDocumentType.PCB) {
  const boards = (await eda.dmt_Board.getAllBoardsInfo()) || [];
  const pcbUuid = boards[0]?.pcb?.uuid || ((await eda.dmt_Pcb.getAllPcbsInfo()) || [])[0]?.uuid;
  if (!pcbUuid) throw new Error('No PCB document found in current project.');
  const tabId = await eda.dmt_EditorControl.openDocument(pcbUuid);
  if (tabId && eda.dmt_EditorControl?.activateDocument) {
    try { await eda.dmt_EditorControl.activateDocument(tabId); } catch {}
  }
  if (eda.dmt_EditorControl?.waitForDocumentReady) {
    await eda.dmt_EditorControl.waitForDocumentReady(tabId || pcbUuid, 30000);
  }
  await new Promise(r => setTimeout(r, 300));
  doc = await eda.dmt_SelectControl.getCurrentDocumentInfo();
}

const pours = (await eda.pcb_PrimitivePour.getAll()) || [];
if (opts.repour) {
  for (const p of pours) {
    if (typeof p.rebuildCopperRegion === 'function') await p.rebuildCopperRegion();
  }
}

const safe = (obj, fn) => {
  try { return typeof obj?.[fn] === 'function' ? obj[fn]() : null; } catch { return null; }
};

const serPad = (p, owner = null) => ({
  id: safe(p, 'getState_PrimitiveId'),
  owner,
  padNumber: String(safe(p, 'getState_PadNumber') ?? ''),
  net: String(safe(p, 'getState_Net') ?? ''),
  layer: safe(p, 'getState_Layer'),
  x: Number(safe(p, 'getState_X') ?? 0),
  y: Number(safe(p, 'getState_Y') ?? 0),
  rotation: Number(safe(p, 'getState_Rotation') ?? 0),
  padShape: safe(p, 'getState_Pad'),
  hole: safe(p, 'getState_Hole'),
});

const rawComps = (await eda.pcb_PrimitiveComponent.getAll()) || [];
const components = [];
const ownedPadIds = new Set();
const fpGeomCache = {};

for (const c of rawComps) {
  const cid = safe(c, 'getState_PrimitiveId');
  const des = String(safe(c, 'getState_Designator') ?? '');
  let cPads = [];
  try {
    cPads = (await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(cid)) || [];
  } catch {
    try { cPads = (await c.getAllPins()) || []; } catch { cPads = []; }
  }
  const padsData = cPads.map(p => {
    const sp = serPad(p, des);
    if (sp.id) ownedPadIds.add(sp.id);
    return sp;
  });
  let fpBodyBBox = null;
  const fpObj = safe(c, 'getState_Footprint');
  if (fpObj?.uuid && eda.lib_Footprint?.getGeometry) {
    if (!(fpObj.uuid in fpGeomCache)) {
      let g = null;
      try { g = await eda.lib_Footprint.getGeometry(fpObj.uuid, fpObj.libraryUuid || 'project'); } catch {}
      if (!g) {
        try { g = await eda.lib_Footprint.getGeometry(fpObj.uuid, 'project'); } catch {}
      }
      fpGeomCache[fpObj.uuid] = g?.bodyBBox || g?.fullBBox || null;
    }
    fpBodyBBox = fpGeomCache[fpObj.uuid];
  }
  const otherProp = safe(c, 'getState_OtherProperty') || {};
  components.push({
    id: cid,
    designator: des,
    name: String(safe(c, 'getState_Name') ?? ''),
    mpn: String(safe(c, 'getState_ManufacturerId') || otherProp['Manufacturer Part'] || otherProp['DeviceName'] || ''),
    layer: safe(c, 'getState_Layer'),
    x: Number(safe(c, 'getState_X') ?? 0),
    y: Number(safe(c, 'getState_Y') ?? 0),
    rotation: Number(safe(c, 'getState_Rotation') ?? 0),
    locked: Boolean(safe(c, 'getState_PrimitiveLock')),
    fpBodyBBox,
    pads: padsData,
  });
}

const freePads = [];
for (const p of (await eda.pcb_PrimitivePad.getAll()) || []) {
  const pid = safe(p, 'getState_PrimitiveId');
  if (!ownedPadIds.has(pid)) freePads.push(serPad(p, null));
}

const lines = ((await eda.pcb_PrimitiveLine.getAll()) || []).map(l => ({
  id: safe(l, 'getState_PrimitiveId'),
  net: String(safe(l, 'getState_Net') ?? ''),
  layer: safe(l, 'getState_Layer'),
  x1: Number(safe(l, 'getState_StartX') ?? 0),
  y1: Number(safe(l, 'getState_StartY') ?? 0),
  x2: Number(safe(l, 'getState_EndX') ?? 0),
  y2: Number(safe(l, 'getState_EndY') ?? 0),
  width: Number(safe(l, 'getState_LineWidth') ?? 0),
}));

let polylines = [];
if (eda.pcb_PrimitivePolyline?.getAll) {
  polylines = ((await eda.pcb_PrimitivePolyline.getAll()) || []).map(pl => {
    const polyObj = safe(pl, 'getState_Polygon');
    return {
      id: safe(pl, 'getState_PrimitiveId'),
      net: String(safe(pl, 'getState_Net') ?? ''),
      layer: safe(pl, 'getState_Layer'),
      width: Number(safe(pl, 'getState_LineWidth') ?? 0),
      source: safe(polyObj, 'getSource') ?? polyObj,
    };
  });
}

const vias = ((await eda.pcb_PrimitiveVia.getAll()) || []).map(v => ({
  id: safe(v, 'getState_PrimitiveId'),
  net: String(safe(v, 'getState_Net') ?? ''),
  x: Number(safe(v, 'getState_X') ?? 0),
  y: Number(safe(v, 'getState_Y') ?? 0),
  hole: Number(safe(v, 'getState_HoleDiameter') ?? 0),
  diameter: Number(safe(v, 'getState_Diameter') ?? 0),
}));

let strings = [];
if (eda.pcb_PrimitiveString?.getAll) {
  strings = ((await eda.pcb_PrimitiveString.getAll()) || []).map(s => ({
    id: safe(s, 'getState_PrimitiveId'),
    kind: 'string',
    text: String(safe(s, 'getState_Text') ?? ''),
    layer: safe(s, 'getState_Layer'),
    x: Number(safe(s, 'getState_X') ?? 0),
    y: Number(safe(s, 'getState_Y') ?? 0),
    fontSize: Number(safe(s, 'getState_FontSize') ?? 32),
    lineWidth: Number(safe(s, 'getState_LineWidth') ?? 5),
    rotation: Number(safe(s, 'getState_Rotation') ?? 0),
  }));
}
if (eda.pcb_PrimitiveAttribute?.getAllPrimitiveId) {
  const attrIds = (await eda.pcb_PrimitiveAttribute.getAllPrimitiveId()) || [];
  if (attrIds.length > 0) {
    const attrs = (await eda.pcb_PrimitiveAttribute.get(attrIds)) || [];
    const attrArr = Array.isArray(attrs) ? attrs : [attrs];
    for (const a of attrArr) {
      if (!a || !safe(a, 'getState_ValueVisible')) continue;
      const val = String(safe(a, 'getState_Value') ?? '').trim();
      if (!val) continue;
      strings.push({
        id: safe(a, 'getState_PrimitiveId'),
        kind: 'attribute',
        text: val,
        layer: safe(a, 'getState_Layer'),
        x: Number(safe(a, 'getState_X') ?? 0),
        y: Number(safe(a, 'getState_Y') ?? 0),
        fontSize: Number(safe(a, 'getState_FontSize') ?? 32),
        lineWidth: Number(safe(a, 'getState_LineWidth') ?? 5),
        rotation: Number(safe(a, 'getState_Rotation') ?? 0),
      });
    }
  }
}

// CRITICAL: pcb_Drc.check(true, false, true) returns an Array of violation groups (empty array = passed)!
// Boolean([]) and Boolean([err]) are BOTH true in JS, so check length === 0!
const drcRaw = await eda.pcb_Drc.check(true, false, true);
const drcViolations = Array.isArray(drcRaw) ? drcRaw : [];
const drcPassed = Array.isArray(drcRaw) ? drcRaw.length === 0 : Boolean(drcRaw);
let ratlines = [];
try {
  const rl = await eda.pcb_Document.getRatlines();
  ratlines = Array.isArray(rl) ? rl : (rl?.items || rl?.list || []);
} catch { ratlines = []; }

return {
  project: { uuid: project.uuid, name: project.name, friendlyName: project.friendlyName },
  drcPassed,
  drcViolations,
  ratlineCount: Array.isArray(ratlines) ? ratlines.length : 0,
  ratlines: Array.isArray(ratlines) ? ratlines.slice(0, 50) : [],
  pourCount: pours.length,
  components,
  freePads,
  lines,
  polylines,
  vias,
  strings,
};
"""

APPLY_SILK_FIXES_JS = r"""
const moves = (__CLI__.args || {}).moves || [];
let applied = 0;
for (const m of moves) {
  let obj = null;
  if (m.kind === 'attribute' && eda.pcb_PrimitiveAttribute?.get) {
    obj = await eda.pcb_PrimitiveAttribute.get(m.id);
  } else if (eda.pcb_PrimitiveString?.get) {
    obj = await eda.pcb_PrimitiveString.get(m.id);
  }
  if (!obj && eda.pcb_PrimitiveAttribute?.get) {
    obj = await eda.pcb_PrimitiveAttribute.get(m.id);
  }
  if (obj) {
    const as = obj.toAsync();
    as.setState_X(m.x);
    as.setState_Y(m.y);
    if (typeof as.setState_Rotation === 'function') as.setState_Rotation(0);
    await as.done();
    applied++;
  }
}
if (applied > 0) await eda.pcb_Document.save();
return { applied };
"""


def parse_pad_bbox_mil(pad: dict[str, Any]) -> tuple[float, float, float, float, float, float]:
    shape = pad.get("padShape")
    w, h = 40.0, 40.0
    if isinstance(shape, list) and len(shape) >= 2:
        stype = str(shape[0]).upper()
        if "REGULAR_POLYGON" in stype or stype == "2":
            w = h = float(shape[1] or 40.0)
        elif len(shape) >= 3 and isinstance(shape[1], (int, float)) and isinstance(shape[2], (int, float)):
            w, h = float(shape[1]), float(shape[2])
    rot_rad = math.radians(float(pad.get("rotation") or 0.0) % 360.0)
    c, s = abs(math.cos(rot_rad)), abs(math.sin(rot_rad))
    w_rot = w * c + h * s
    h_rot = w * s + h * c
    cx, cy = float(pad["x"]), float(pad["y"])
    return (cx - w_rot / 2.0, cy - h_rot / 2.0, cx + w_rot / 2.0, cy + h_rot / 2.0, w_rot, h_rot)


def extract_outline_bbox_mil(lines: list[dict[str, Any]], polylines: list[dict[str, Any]]) -> tuple[float, float, float, float] | None:
    xs: list[float] = []
    ys: list[float] = []
    for ln in lines:
        if ln.get("layer") == LAYER_OUTLINE:
            xs.extend([ln["x1"], ln["x2"]])
            ys.extend([ln["y1"], ln["y2"]])
    for pl in polylines:
        if pl.get("layer") == LAYER_OUTLINE:
            src = pl.get("source")
            if isinstance(src, list) and len(src) >= 5 and src[0] == "R":
                rx, ry, rw, rh = float(src[1]), float(src[2]), float(src[3]), float(src[4])
                xs.extend([rx, rx + rw])
                ys.extend([ry - rh, ry])
            elif isinstance(src, list):
                nums = [float(v) for v in src if isinstance(v, (int, float))]
                for i in range(0, len(nums) - 1, 2):
                    xs.append(nums[i])
                    ys.append(nums[i + 1])
    return (min(xs), min(ys), max(xs), max(ys)) if (xs and ys) else None


def bboxes_gap_mil(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    dx = max(a[0] - b[2], b[0] - a[2], 0.0)
    dy = max(a[1] - b[3], b[1] - a[3], 0.0)
    if dx > 0.0 or dy > 0.0:
        return math.hypot(dx, dy)
    return -min(min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1]))


def pad_sides(layer_id: Any) -> set[str]:
    if layer_id == LAYER_TOP:
        return {"TOP"}
    if layer_id == LAYER_BOTTOM:
        return {"BOTTOM"}
    if layer_id == LAYER_MULTI:
        return {"TOP", "BOTTOM"}
    return set()


def transform_local_bbox_mil(
    fp_bbox: dict[str, Any],
    cx: float,
    cy: float,
    rotation_deg: float,
    is_bottom: bool = False,
) -> tuple[float, float, float, float]:
    """Transform footprint-local `bodyBBox` (`minX, minY, maxX, maxY`) to world PCB mil bbox."""
    x0, y0 = float(fp_bbox["minX"]), float(fp_bbox["minY"])
    x1, y1 = float(fp_bbox["maxX"]), float(fp_bbox["maxY"])
    corners = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    rad = math.radians(rotation_deg % 360.0)
    cos_a, sin_a = math.cos(rad), math.sin(rad)
    wx_list: list[float] = []
    wy_list: list[float] = []
    for lx, ly in corners:
        if is_bottom:
            lx = -lx
        rx = lx * cos_a - ly * sin_a
        ry = lx * sin_a + ly * cos_a
        wx_list.append(cx + rx)
        wy_list.append(cy + ry)
    return (min(wx_list), min(wy_list), max(wx_list), max(wy_list))


def point_to_segment_dist(px: float, py: float, x1: float, y1: float, x2: float, y2: float) -> float:
    dx, dy = x2 - x1, y2 - y1
    l2 = dx * dx + dy * dy
    if l2 <= 1e-9:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / l2))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


def _segments_intersect(ax1: float, ay1: float, ax2: float, ay2: float, bx1: float, by1: float, bx2: float, by2: float) -> bool:
    def ccw(px1: float, py1: float, px2: float, py2: float, px3: float, py3: float) -> float:
        return (px2 - px1) * (py3 - py1) - (py2 - py1) * (px3 - px1)

    d1 = ccw(ax1, ay1, ax2, ay2, bx1, by1)
    d2 = ccw(ax1, ay1, ax2, ay2, bx2, by2)
    d3 = ccw(bx1, by1, bx2, by2, ax1, ay1)
    d4 = ccw(bx1, by1, bx2, by2, ax2, ay2)
    if ((d1 > 0 and d2 < 0) or (d1 < 0 and d2 > 0)) and ((d3 > 0 and d4 < 0) or (d3 < 0 and d4 > 0)):
        return True
    return False


def segment_to_segment_dist(ax1: float, ay1: float, ax2: float, ay2: float, bx1: float, by1: float, bx2: float, by2: float) -> float:
    if _segments_intersect(ax1, ay1, ax2, ay2, bx1, by1, bx2, by2):
        return 0.0
    return min(
        point_to_segment_dist(ax1, ay1, bx1, by1, bx2, by2),
        point_to_segment_dist(ax2, ay2, bx1, by1, bx2, by2),
        point_to_segment_dist(bx1, by1, ax1, ay1, ax2, ay2),
        point_to_segment_dist(bx2, by2, ax1, ay1, ax2, ay2),
    )


def segment_to_rect_dist(x1: float, y1: float, x2: float, y2: float, rect: tuple[float, float, float, float]) -> float:
    rx0, ry0, rx1, ry1 = rect
    if (rx0 <= x1 <= rx1 and ry0 <= y1 <= ry1) or (rx0 <= x2 <= rx1 and ry0 <= y2 <= ry1):
        return 0.0
    edges = [
        (rx0, ry0, rx1, ry0),
        (rx1, ry0, rx1, ry1),
        (rx1, ry1, rx0, ry1),
        (rx0, ry1, rx0, ry0),
    ]
    return min(segment_to_segment_dist(x1, y1, x2, y2, ex1, ey1, ex2, ey2) for ex1, ey1, ex2, ey2 in edges)


def audit_copper_clearances(
    copper_lines: list[dict[str, Any]],
    all_pads: list[dict[str, Any]],
    vias: list[dict[str, Any]],
    min_clearance_mil: float = 5.8,
) -> list[dict[str, Any]]:
    """Verify exact copper-to-copper spacing for Track-to-Pad (incl. unconnected pads!), Track-to-Track & Track-to-Via."""
    violations: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str, str]] = set()

    for idx, ln in enumerate(copper_lines):
        llayer = ln.get("layer")
        if llayer not in (LAYER_TOP, LAYER_BOTTOM):
            continue
        lside = "TOP" if llayer == LAYER_TOP else "BOTTOM"
        lnet = (ln.get("net") or "").strip()
        half_w = max(float(ln.get("width") or 6.0) / 2.0, 1.0)
        x1, y1, x2, y2 = float(ln["x1"]), float(ln["y1"]), float(ln["x2"]), float(ln["y2"])

        # 1. Track vs Foreign / Unconnected (`net == ""`) Pad (catches USB_CC1 touching USB1.B8!)
        for p in all_pads:
            if lside not in pad_sides(p.get("layer")):
                continue
            pnet = (p.get("net") or "").strip()
            if lnet and pnet and lnet == pnet:
                continue
            gap_mil = segment_to_rect_dist(x1, y1, x2, y2, p["_bbox"]) - half_w
            if gap_mil < min_clearance_mil:
                pad_tag = f"{p.get('owner') or 'FREE'}.{p.get('padNumber')}({pnet or 'UNCONNECTED'})"
                dedup = ("TRACK_TO_PAD", lnet or "NO_NET", pad_tag)
                if dedup not in seen_keys:
                    seen_keys.add(dedup)
                    violations.append({
                        "severity": "CRITICAL",
                        "type": "TRACK_TO_PAD_SHORT" if gap_mil <= 0.0 else "TRACK_TO_PAD_CLEARANCE",
                        "track_net": lnet,
                        "layer": lside,
                        "pad": pad_tag,
                        "gap_mil": round(gap_mil, 2),
                        "gap_mm": round(gap_mil * MIL_TO_MM, 3),
                    })

        # 2. Track vs Foreign Via
        for v in vias:
            vnet = (v.get("net") or "").strip()
            if lnet and vnet and lnet == vnet:
                continue
            vr = max(float(v.get("diameter") or 24.0) / 2.0, 4.0)
            gap_mil = point_to_segment_dist(float(v["x"]), float(v["y"]), x1, y1, x2, y2) - vr - half_w
            if gap_mil < min_clearance_mil:
                vtag = f"VIA({vnet or 'NO_NET'}@{v['x']:.0f},{v['y']:.0f})"
                dedup = ("TRACK_TO_VIA", lnet or "NO_NET", vtag)
                if dedup not in seen_keys:
                    seen_keys.add(dedup)
                    violations.append({
                        "severity": "CRITICAL",
                        "type": "TRACK_TO_VIA_SHORT" if gap_mil <= 0.0 else "TRACK_TO_VIA_CLEARANCE",
                        "track_net": lnet,
                        "layer": lside,
                        "via": vtag,
                        "gap_mil": round(gap_mil, 2),
                        "gap_mm": round(gap_mil * MIL_TO_MM, 3),
                    })

        # 3. Track vs Foreign Track on same layer
        for j in range(idx + 1, len(copper_lines)):
            ln2 = copper_lines[j]
            if ln2.get("layer") != llayer:
                continue
            lnet2 = (ln2.get("net") or "").strip()
            if lnet and lnet2 and lnet == lnet2:
                continue
            half_w2 = max(float(ln2.get("width") or 6.0) / 2.0, 1.0)
            gap_mil = segment_to_segment_dist(
                x1, y1, x2, y2,
                float(ln2["x1"]), float(ln2["y1"]), float(ln2["x2"]), float(ln2["y2"]),
            ) - half_w - half_w2
            if gap_mil < min_clearance_mil:
                pair = tuple(sorted([lnet or "NO_NET", lnet2 or "NO_NET"]))
                dedup = ("TRACK_TO_TRACK", pair[0], f"{pair[1]}@{lside}")
                if dedup not in seen_keys:
                    seen_keys.add(dedup)
                    violations.append({
                        "severity": "CRITICAL",
                        "type": "TRACK_TO_TRACK_SHORT" if gap_mil <= 0.0 else "TRACK_TO_TRACK_CLEARANCE",
                        "nets": list(pair),
                        "layer": lside,
                        "gap_mil": round(gap_mil, 2),
                        "gap_mm": round(gap_mil * MIL_TO_MM, 3),
                    })

    return violations


def string_bbox_mil(st: dict[str, Any], x_override: float | None = None, y_override: float | None = None) -> tuple[float, float, float, float]:
    txt = (st.get("text") or "").strip()
    fh = max(float(st.get("fontSize") or 32.0), 18.0)
    fw = max(len(txt) * fh * 0.62, fh)
    rot_rad = math.radians(float(st.get("rotation") or 0.0) % 360.0)
    c, s = abs(math.cos(rot_rad)), abs(math.sin(rot_rad))
    wr, hr = fw * c + fh * s, fw * s + fh * c
    sx = float(st["x"] if x_override is None else x_override)
    sy = float(st["y"] if y_override is None else y_override)
    return (sx, sy - hr, sx + wr, sy)


def load_datasheet_profiles(profile_dir: Path | None = None) -> list[dict[str, Any]]:
    pdir = profile_dir or DEFAULT_PROFILE_DIR
    if not pdir.is_dir():
        return []
    profiles = []
    for f in sorted(pdir.glob("*.json")):
        try:
            profiles.append(json.loads(f.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            continue
    return profiles


def evaluate_datasheet_gates(
    components: list[dict[str, Any]],
    vias: list[dict[str, Any]],
    profiles: list[dict[str, Any]],
) -> dict[str, Any]:
    """Evaluate matched ICs against cached JSON datasheet closed-loop & thermal EPAD rules."""
    checks: list[dict[str, Any]] = []
    critical_failures = 0

    for comp in components:
        ident = f"{comp.get('name', '')} {comp.get('mpn', '')}".upper()
        matched_prof = next(
            (pr for pr in profiles if any(kw.upper() in ident for kw in pr.get("match_keywords", []))),
            None,
        )
        if not matched_prof:
            continue

        pad_by_num = {str(p["padNumber"]): p for p in comp.get("pads", [])}

        # 1. Closed 2-pin capacitor return loop checks
        for rule in matched_prof.get("pin_pair_loops", []):
            p_pwr = pad_by_num.get(str(rule["ic_power_pin"]))
            p_ret = pad_by_num.get(str(rule["ic_return_pin"]))
            if not p_pwr or not p_ret or not p_pwr.get("net") or not p_ret.get("net"):
                continue
            pwr_net, ret_net = p_pwr["net"], p_ret["net"]
            prefix = str(rule.get("cap_prefix") or "C")

            best_loop_mm = float("inf")
            best_cap = None
            for cand in components:
                if not str(cand.get("designator", "")).startswith(prefix):
                    continue
                cpads = cand.get("pads", [])
                c_pwr = next((cp for cp in cpads if cp.get("net") == pwr_net), None)
                c_ret = next((cp for cp in cpads if cp.get("net") == ret_net), None)
                if c_pwr and c_ret:
                    d1 = math.hypot(p_pwr["x"] - c_pwr["x"], p_pwr["y"] - c_pwr["y"])
                    d2 = math.hypot(c_ret["x"] - p_ret["x"], c_ret["y"] - p_ret["y"])
                    d_cap = math.hypot(c_pwr["x"] - c_ret["x"], c_pwr["y"] - c_ret["y"])
                    loop_mm = (d1 + d_cap + d2) * MIL_TO_MM
                    if loop_mm < best_loop_mm:
                        best_loop_mm = loop_mm
                        best_cap = cand["designator"]

            max_mm = float(rule["max_loop_mm"])
            passed = best_cap is not None and best_loop_mm <= max_mm
            if not passed and rule.get("critical", True):
                critical_failures += 1
            checks.append({
                "ic": comp["designator"],
                "profile": matched_prof["profile_id"],
                "rule": rule["name"],
                "capacitor": best_cap,
                "loop_mm": round(best_loop_mm, 2) if best_cap else None,
                "limit_mm": max_mm,
                "critical": bool(rule.get("critical", True)),
                "passed": passed,
            })

        # 2. Thermal EPAD GND via array check
        epad_rule = matched_prof.get("epad_thermal_vias")
        if epad_rule:
            ep_pad = pad_by_num.get(str(epad_rule["epad_pin"]))
            if ep_pad and "_bbox" in ep_pad:
                bx0, by0, bx1, by1 = ep_pad["_bbox"]
                req_net = str(epad_rule.get("net") or "GND")
                inside_vias = [
                    v for v in vias
                    if v.get("net") == req_net and bx0 <= v["x"] <= bx1 and by0 <= v["y"] <= by1
                ]
                min_vias = int(epad_rule.get("min_vias", 2))
                passed = len(inside_vias) >= min_vias
                if not passed and epad_rule.get("critical", True):
                    critical_failures += 1
                checks.append({
                    "ic": comp["designator"],
                    "profile": matched_prof["profile_id"],
                    "rule": "EPAD_THERMAL_VIA_ARRAY",
                    "via_count": len(inside_vias),
                    "min_vias": min_vias,
                    "critical": bool(epad_rule.get("critical", True)),
                    "passed": passed,
                })

    if not checks:
        score_pct = 100.0
    else:
        score_pct = round(100.0 * sum(1 for c in checks if c["passed"]) / len(checks), 1)

    return {
        "gate_passed": critical_failures == 0 and score_pct >= 85.0,
        "score_pct": score_pct,
        "critical_failures": critical_failures,
        "checks": checks,
    }


def plan_silkscreen_fixes(
    strings: list[dict[str, Any]],
    all_pads: list[dict[str, Any]],
    vias: list[dict[str, Any]],
    outline_bbox: tuple[float, float, float, float] | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Detect silkscreen-over-pad and silkscreen-over-via overlaps and compute collision-free moves."""
    overlaps: list[dict[str, Any]] = []
    planned_moves: list[dict[str, Any]] = []
    placed_text_boxes: list[tuple[str, str, tuple[float, float, float, float]]] = []

    via_boxes = [
        (
            f"VIA({v.get('net') or ''}@{v['x']:.0f},{v['y']:.0f})",
            (
                float(v["x"]) - float(v.get("diameter") or 24.0) / 2.0,
                float(v["y"]) - float(v.get("diameter") or 24.0) / 2.0,
                float(v["x"]) + float(v.get("diameter") or 24.0) / 2.0,
                float(v["y"]) + float(v.get("diameter") or 24.0) / 2.0,
            ),
        )
        for v in vias
    ]

    directions = [(0, 1), (0, -1), (1, 0), (-1, 0), (1, 1), (-1, 1), (1, -1), (-1, -1)]
    radii_mil = [30.0, 50.0, 75.0, 105.0, 140.0, 180.0]

    for st in strings:
        slayer = st.get("layer")
        if slayer not in (LAYER_TOP_SILK, LAYER_BOT_SILK):
            continue
        txt = (st.get("text") or "").strip()
        if not txt:
            continue
        side = "TOP" if slayer == LAYER_TOP_SILK else "BOTTOM"
        sbbox = string_bbox_mil(st)

        hit_pad = next(
            (p for p in all_pads if side in pad_sides(p.get("layer")) and bboxes_gap_mil(sbbox, p["_bbox"]) < 2.0),
            None,
        )
        hit_via = None if hit_pad else next((vtag for vtag, vbox in via_boxes if bboxes_gap_mil(sbbox, vbox) < 2.0), None)
        if not hit_pad and not hit_via:
            placed_text_boxes.append((st.get("id") or "", side, sbbox))
            continue

        overlaps.append({
            "text_id": st.get("id"),
            "text": txt,
            "side": side,
            "obstacle": f"{hit_pad.get('owner') or 'FREE'}.{hit_pad.get('padNumber')}" if hit_pad else hit_via,
        })

        # Search bounded 8-direction candidate positions clear of pads, vias, and other labels
        found_move = None
        for r in radii_mil:
            for dx_u, dy_u in directions:
                nx = round(float(st["x"]) + dx_u * r, 1)
                ny = round(float(st["y"]) + dy_u * r, 1)
                cand_box = string_bbox_mil(st, nx, ny)
                if outline_bbox:
                    ox0, oy0, ox1, oy1 = outline_bbox
                    if cand_box[0] < ox0 + 8.0 or cand_box[1] < oy0 + 8.0 or cand_box[2] > ox1 - 8.0 or cand_box[3] > oy1 - 8.0:
                        continue
                if any(side in pad_sides(p.get("layer")) and bboxes_gap_mil(cand_box, p["_bbox"]) < 6.0 for p in all_pads):
                    continue
                if any(bboxes_gap_mil(cand_box, vbox) < 6.0 for _, vbox in via_boxes):
                    continue
                if any(tside == side and bboxes_gap_mil(cand_box, tbox) < 4.0 for _, tside, tbox in placed_text_boxes):
                    continue
                found_move = {"id": st.get("id"), "kind": st.get("kind", "string"), "text": txt, "from": [st["x"], st["y"]], "x": nx, "y": ny}
                placed_text_boxes.append((st.get("id") or "", side, cand_box))
                break
            if found_move:
                break
        if found_move:
            planned_moves.append(found_move)
        else:
            placed_text_boxes.append((st.get("id") or "", side, sbbox))

    return overlaps, planned_moves


def audit_pcb_snapshot(
    snapshot: dict[str, Any],
    min_comp_gap_mm: float = 0.15,
    body_margin_mm: float = 0.20,
    profile_dir: Path | None = None,
) -> dict[str, Any]:
    min_comp_gap_mil = min_comp_gap_mm / MIL_TO_MM
    body_margin_mil = body_margin_mm / MIL_TO_MM
    min_foreign_pad_gap_mil = 5.0

    comp_envelopes: list[dict[str, Any]] = []
    all_pads: list[dict[str, Any]] = []

    for comp in snapshot.get("components", []):
        des = comp.get("designator") or comp.get("id")
        side = "BOTTOM" if comp.get("layer") == LAYER_BOTTOM else "TOP"
        cx, cy = float(comp["x"]), float(comp["y"])
        rot = float(comp.get("rotation") or 0.0)
        pads = comp.get("pads", [])
        px0, py0, px1, py1 = [], [], [], []
        for p in pads:
            bx0, by0, bx1, by1, wr, hr = parse_pad_bbox_mil(p)
            p["_bbox"] = (bx0, by0, bx1, by1)
            p["_size"] = (wr, hr)
            all_pads.append(p)
            px0.append(bx0)
            py0.append(by0)
            px1.append(bx1)
            py1.append(by1)

        fp_bb = comp.get("fpBodyBBox")
        if isinstance(fp_bb, dict) and all(k in fp_bb for k in ("minX", "minY", "maxX", "maxY")):
            fx0, fy0, fx1, fy1 = transform_local_bbox_mil(fp_bb, cx, cy, rot, is_bottom=(side == "BOTTOM"))
            if px0:
                env_bbox = (min(fx0, *px0), min(fy0, *py0), max(fx1, *px1), max(fy1, *py1))
            else:
                env_bbox = (fx0, fy0, fx1, fy1)
        elif px0:
            env_bbox = (min(px0) - body_margin_mil, min(py0) - body_margin_mil, max(px1) + body_margin_mil, max(py1) + body_margin_mil)
        else:
            env_bbox = (cx - 20.0, cy - 20.0, cx + 20.0, cy + 20.0)
        comp_envelopes.append({
            "designator": des,
            "name": comp.get("name", ""),
            "mpn": comp.get("mpn", ""),
            "side": side,
            "x_mm": round(cx * MIL_TO_MM, 3),
            "y_mm": round(cy * MIL_TO_MM, 3),
            "rotation": rot,
            "bbox_mil": env_bbox,
            "pads": pads,
        })

    for fp in snapshot.get("freePads", []):
        bx0, by0, bx1, by1, wr, hr = parse_pad_bbox_mil(fp)
        fp["_bbox"] = (bx0, by0, bx1, by1)
        fp["_size"] = (wr, hr)
        all_pads.append(fp)

    # 1. 2D Component & Pad Collision Gate
    component_overlaps: list[dict[str, Any]] = []
    for i in range(len(comp_envelopes)):
        ca = comp_envelopes[i]
        for j in range(i + 1, len(comp_envelopes)):
            cb = comp_envelopes[j]
            worst_pad_gap = float("inf")
            colliding_pads = None
            for pa in ca["pads"]:
                sa = pad_sides(pa.get("layer"))
                for pb in cb["pads"]:
                    if not (sa & pad_sides(pb.get("layer"))):
                        continue
                    g = bboxes_gap_mil(pa["_bbox"], pb["_bbox"])
                    if g < worst_pad_gap:
                        worst_pad_gap = g
                        colliding_pads = (pa.get("padNumber"), pb.get("padNumber"))

            same_side = ca["side"] == cb["side"]
            env_gap = bboxes_gap_mil(ca["bbox_mil"], cb["bbox_mil"]) if same_side else float("inf")

            if worst_pad_gap < min_foreign_pad_gap_mil:
                component_overlaps.append({
                    "severity": "CRITICAL",
                    "type": "PAD_COLLISION",
                    "pair": [ca["designator"], cb["designator"]],
                    "pads": f"{ca['designator']}.{colliding_pads[0]} <-> {cb['designator']}.{colliding_pads[1]}",
                    "gap_mm": round(worst_pad_gap * MIL_TO_MM, 3),
                })
            elif same_side and env_gap < min_comp_gap_mil:
                component_overlaps.append({
                    "severity": "CRITICAL" if env_gap < 0 else "WARNING",
                    "type": "BODY_ENVELOPE_OVERLAP" if env_gap < 0 else "TIGHT_COURTYARD",
                    "pair": [ca["designator"], cb["designator"]],
                    "side": ca["side"],
                    "gap_mm": round(env_gap * MIL_TO_MM, 3),
                })

    # 2. Board Outline Gate
    outline_bbox = extract_outline_bbox_mil(snapshot.get("lines", []), snapshot.get("polylines", []))
    outline_violations: list[dict[str, Any]] = []
    if outline_bbox:
        ox0, oy0, ox1, oy1 = outline_bbox
        for ca in comp_envelopes:
            for p in ca["pads"]:
                bx0, by0, bx1, by1 = p["_bbox"]
                if bx0 < ox0 - 2.0 or by0 < oy0 - 2.0 or bx1 > ox1 + 2.0 or by1 > oy1 + 2.0:
                    outline_violations.append({
                        "designator": ca["designator"],
                        "pad": p.get("padNumber"),
                        "pad_center_mm": [round(p["x"] * MIL_TO_MM, 3), round(p["y"] * MIL_TO_MM, 3)],
                    })

    # 3. Copper Track Acute & Orthogonal Turn Gate
    copper_lines = [
        ln for ln in snapshot.get("lines", [])
        if ln.get("layer") not in (LAYER_OUTLINE, LAYER_TOP_SILK, LAYER_BOT_SILK)
        and math.hypot(ln["x2"] - ln["x1"], ln["y2"] - ln["y1"]) > 1.0
    ]
    vertex_map: dict[tuple[Any, str, int, int], list[tuple[float, float]]] = defaultdict(list)
    for ln in copper_lines:
        vertex_map[(ln.get("layer"), ln.get("net", ""), round(ln["x1"]), round(ln["y1"]))].append((ln["x2"] - ln["x1"], ln["y2"] - ln["y1"]))
        vertex_map[(ln.get("layer"), ln.get("net", ""), round(ln["x2"]), round(ln["y2"]))].append((ln["x1"] - ln["x2"], ln["y1"] - ln["y2"]))

    angle_findings: list[dict[str, Any]] = []
    for (layer, net, vx, vy), vecs in vertex_map.items():
        for i in range(len(vecs)):
            for j in range(i + 1, len(vecs)):
                v1x, v1y = vecs[i]
                v2x, v2y = vecs[j]
                l1, l2 = math.hypot(v1x, v1y), math.hypot(v2x, v2y)
                if l1 < 1e-6 or l2 < 1e-6:
                    continue
                deg = math.degrees(math.acos(max(-1.0, min(1.0, (v1x * v2x + v1y * v2y) / (l1 * l2)))))
                if deg < 85.0:
                    angle_findings.append({
                        "severity": "ERROR",
                        "type": "ACUTE_ACID_TRAP",
                        "net": net,
                        "layer": layer,
                        "angle_deg": round(deg, 1),
                        "at_mm": [round(vx * MIL_TO_MM, 3), round(vy * MIL_TO_MM, 3)],
                    })
                elif 85.0 <= deg <= 95.0:
                    angle_findings.append({
                        "severity": "WARNING",
                        "type": "ORTHOGONAL_90_TURN",
                        "net": net,
                        "layer": layer,
                        "angle_deg": round(deg, 1),
                        "at_mm": [round(vx * MIL_TO_MM, 3), round(vy * MIL_TO_MM, 3)],
                    })

    # 4. IPC-4761 Via-in-SMD-Pad Gate
    via_in_pad_findings: list[dict[str, Any]] = []
    for v in snapshot.get("vias", []):
        vr = float(v.get("diameter") or 24.0) / 2.0
        vbbox = (v["x"] - vr, v["y"] - vr, v["x"] + vr, v["y"] + vr)
        for p in all_pads:
            if p.get("hole") is not None or p.get("layer") not in (LAYER_TOP, LAYER_BOTTOM):
                continue
            pw, ph = p["_size"]
            is_epad = (pw >= 75.0 and ph >= 75.0) or str(p.get("padNumber")).upper() in ("EP", "EPAD", "0", "GND")
            if bboxes_gap_mil(vbbox, p["_bbox"]) < 0.0 and not is_epad:
                via_in_pad_findings.append({
                    "via_id": v.get("id"),
                    "via_net": v.get("net"),
                    "at_mm": [round(v["x"] * MIL_TO_MM, 3), round(v["y"] * MIL_TO_MM, 3)],
                    "pad": f"{p.get('owner') or 'FREE'}.{p.get('padNumber')}",
                })

    # 5. Exact Copper Track-to-Pad / Track-to-Via / Track-to-Track Clearance Gate
    copper_clearance_errors = audit_copper_clearances(copper_lines, all_pads, snapshot.get("vias", []))

    # 6. Silkscreen Overlap Gate & Auto-Fix Plan (against both pads & vias)
    silk_overlaps, silk_fix_plan = plan_silkscreen_fixes(
        snapshot.get("strings", []),
        all_pads,
        snapshot.get("vias", []),
        outline_bbox,
    )

    # 7. IC Datasheet Placement Gate
    profiles = load_datasheet_profiles(profile_dir)
    datasheet_gate = evaluate_datasheet_gates(snapshot.get("components", []), snapshot.get("vias", []), profiles)

    raw_drc_groups = snapshot.get("drcViolations") or []
    critical_overlaps = [c for c in component_overlaps if c["severity"] == "CRITICAL"]
    acute_errors = [a for a in angle_findings if a["severity"] == "ERROR"]
    native_drc_ok = bool(snapshot.get("drcPassed")) and len(raw_drc_groups) == 0
    signoff_passed = (
        native_drc_ok
        and int(snapshot.get("ratlineCount", 0)) == 0
        and len(critical_overlaps) == 0
        and len(copper_clearance_errors) == 0
        and len(via_in_pad_findings) == 0
        and len(acute_errors) == 0
        and datasheet_gate["gate_passed"]
    )

    return {
        "project": snapshot.get("project"),
        "signoff_passed": signoff_passed,
        "datasheet_gate": datasheet_gate,
        "summary": {
            "native_drc_passed": native_drc_ok,
            "native_drc_group_count": len(raw_drc_groups),
            "ratline_count": int(snapshot.get("ratlineCount", 0)),
            "datasheet_gate_passed": datasheet_gate["gate_passed"],
            "datasheet_score_pct": datasheet_gate["score_pct"],
            "component_count": len(comp_envelopes),
            "copper_segment_count": len(copper_lines),
            "via_count": len(snapshot.get("vias", [])),
            "pour_count": int(snapshot.get("pourCount", 0)),
            "critical_component_overlaps": len(critical_overlaps),
            "courtyard_warnings": len(component_overlaps) - len(critical_overlaps),
            "copper_clearance_errors": len(copper_clearance_errors),
            "outline_violations": len(outline_violations),
            "acute_angle_errors": len(acute_errors),
            "orthogonal_90_warnings": len(angle_findings) - len(acute_errors),
            "via_in_smd_pad_errors": len(via_in_pad_findings),
            "silkscreen_pad_overlaps": len(silk_overlaps),
            "board_outline_mm": (
                [round((outline_bbox[2] - outline_bbox[0]) * MIL_TO_MM, 2), round((outline_bbox[3] - outline_bbox[1]) * MIL_TO_MM, 2)]
                if outline_bbox
                else None
            ),
        },
        "findings": {
            "native_drc_violations": raw_drc_groups,
            "component_overlaps": component_overlaps,
            "copper_clearance_errors": copper_clearance_errors,
            "outline_violations": outline_violations,
            "angle_findings": angle_findings,
            "via_in_smd_pad": via_in_pad_findings,
            "silkscreen_pad_overlaps": silk_overlaps,
            "silkscreen_fix_plan": silk_fix_plan,
            "unrouted_ratlines": snapshot.get("ratlines", []),
        },
        "_render": {
            "outline_bbox": outline_bbox,
            "comp_envelopes": comp_envelopes,
            "all_pads": all_pads,
            "copper_lines": copper_lines,
            "vias": snapshot.get("vias", []),
        },
    }


def render_pcb_svg(audit: dict[str, Any], out_path: Path) -> None:
    r = audit["_render"]
    bbox = r["outline_bbox"]
    if not bbox:
        xs = [p["x"] for p in r["all_pads"]] or [0.0, 1000.0]
        ys = [p["y"] for p in r["all_pads"]] or [0.0, 1000.0]
        bbox = (min(xs) - 100.0, min(ys) - 100.0, max(xs) + 100.0, max(ys) + 100.0)

    x0, y0, x1, y1 = bbox
    margin = 80.0
    bw = max(x1 - x0, 200.0) + 2 * margin
    bh = max(y1 - y0, 200.0) + 2 * margin

    def sy(y_mil: float) -> float:
        return (y1 + margin) - y_mil

    def sx_top(x_mil: float) -> float:
        return (x_mil - x0) + margin

    def sx_bot(x_mil: float) -> float:
        return bw + 60.0 + (x_mil - x0) + margin

    colliding_des = {d for item in audit["findings"]["component_overlaps"] if item["severity"] == "CRITICAL" for d in item["pair"]}
    s = audit["summary"]

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {(bw * 2 + 60):.1f} {(bh + 70):.1f}" width="1100" style="background:#0f172a;font-family:monospace">',
        f'<text x="20" y="32" fill="#f8fafc" font-size="22" font-weight="bold">JLC-DesignGate 2-Face PCB Audit — Signoff: {"PASS" if audit["signoff_passed"] else "FAIL"}</text>',
        f'<text x="20" y="56" fill="#94a3b8" font-size="15">DRC={s["native_drc_passed"]} | Ratlines={s["ratline_count"]} | Datasheet={s["datasheet_score_pct"]}% | Overlaps={s["critical_component_overlaps"]} | Acute={s["acute_angle_errors"]} | ViaInPad={s["via_in_smd_pad_errors"]}</text>',
        '<g transform="translate(0, 70)">',
    ]

    for side_name, x_fn, layer_id in (("TOP VIEW", sx_top, LAYER_TOP), ("BOTTOM VIEW", sx_bot, LAYER_BOTTOM)):
        ox, oy = x_fn(x0), sy(y1)
        parts.append(f'<text x="{ox:.1f}" y="{max(oy - 14, 16):.1f}" fill="#38bdf8" font-size="18" font-weight="bold">{side_name}</text>')
        parts.append(f'<rect x="{ox:.1f}" y="{oy:.1f}" width="{(x1 - x0):.1f}" height="{(y1 - y0):.1f}" fill="#1e293b" stroke="#facc15" stroke-width="4"/>')

        for ln in r["copper_lines"]:
            if ln.get("layer") == layer_id:
                color = "#ef4444" if layer_id == LAYER_TOP else "#3b82f6"
                parts.append(
                    f'<line x1="{x_fn(ln["x1"]):.1f}" y1="{sy(ln["y1"]):.1f}" x2="{x_fn(ln["x2"]):.1f}" y2="{sy(ln["y2"]):.1f}" '
                    f'stroke="{color}" stroke-width="{max(float(ln.get("width") or 8.0), 3.0):.1f}" stroke-linecap="round" opacity="0.85"/>'
                )

        for p in r["all_pads"]:
            if (side_name.startswith("TOP") and "TOP" not in pad_sides(p.get("layer"))) or (side_name.startswith("BOTTOM") and "BOTTOM" not in pad_sides(p.get("layer"))):
                continue
            bx0, by0, bx1, by1 = p["_bbox"]
            pcolor = "#eab308" if p.get("layer") == LAYER_MULTI else ("#f87171" if layer_id == LAYER_TOP else "#60a5fa")
            parts.append(f'<rect x="{x_fn(bx0):.1f}" y="{sy(by1):.1f}" width="{max(bx1 - bx0, 2):.1f}" height="{max(by1 - by0, 2):.1f}" fill="{pcolor}" opacity="0.9"/>')

        for v in r["vias"]:
            vr = max(float(v.get("diameter") or 24.0) / 2.0, 4.0)
            hr = max(float(v.get("hole") or 12.0) / 2.0, 2.0)
            parts.append(f'<circle cx="{x_fn(v["x"]):.1f}" cy="{sy(v["y"]):.1f}" r="{vr:.1f}" fill="#cbd5e1"/>')
            parts.append(f'<circle cx="{x_fn(v["x"]):.1f}" cy="{sy(v["y"]):.1f}" r="{hr:.1f}" fill="#0f172a"/>')

        for comp in r["comp_envelopes"]:
            if (side_name.startswith("TOP") and comp["side"] != "TOP") or (side_name.startswith("BOTTOM") and comp["side"] != "BOTTOM"):
                continue
            bx0, by0, bx1, by1 = comp["bbox_mil"]
            bad = comp["designator"] in colliding_des
            parts.append(
                f'<rect x="{x_fn(bx0):.1f}" y="{sy(by1):.1f}" width="{max(bx1 - bx0, 4):.1f}" height="{max(by1 - by0, 4):.1f}" '
                f'fill="{"rgba(255,0,85,0.22)" if bad else "none"}" stroke="{"#ff0055" if bad else "#22c55e"}" stroke-width="{5 if bad else 2}" stroke-dasharray="{"none" if bad else "6,4"}"/>'
            )
            parts.append(
                f'<text x="{x_fn((bx0 + bx1) / 2):.1f}" y="{sy((by0 + by1) / 2):.1f}" fill="#ffffff" font-size="16" font-weight="bold" text-anchor="middle" dominant-baseline="central">'
                f'{html.escape(str(comp["designator"]))}</text>'
            )

    parts.append("</g></svg>")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(parts), encoding="utf-8")


def run_live_pcb_audit(
    bridge: LcedaBridge,
    session_id: str,
    repour: bool = True,
    auto_fix_silkscreen: bool = False,
    output_json: Path | None = None,
    svg_path: Path | None = None,
) -> dict[str, Any]:
    snapshot = bridge.invoke_js(session_id, PCB_SNAPSHOT_JS, {"repour": repour})
    audit = audit_pcb_snapshot(snapshot)

    if auto_fix_silkscreen and audit["findings"]["silkscreen_fix_plan"]:
        bridge.invoke_js(session_id, APPLY_SILK_FIXES_JS, {"moves": audit["findings"]["silkscreen_fix_plan"]})
        snapshot = bridge.invoke_js(session_id, PCB_SNAPSHOT_JS, {"repour": False})
        audit = audit_pcb_snapshot(snapshot)

    if svg_path:
        render_pcb_svg(audit, svg_path)
    public_report = {k: v for k, v in audit.items() if k != "_render"}
    if output_json:
        output_json.parent.mkdir(parents=True, exist_ok=True)
        output_json.write_text(json.dumps(public_report, ensure_ascii=False, indent=2), encoding="utf-8")
    return public_report
