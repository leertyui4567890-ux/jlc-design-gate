"""Offline validation of a structured, in-place schematic redraw plan."""
from __future__ import annotations

import math


def require(condition, message):
    if not condition:
        raise ValueError(message)


def token(value):
    return isinstance(value, str) and bool(value.strip())


def coords(value, count):
    require(isinstance(value, list) and len(value) == count and
            all(type(n) in (int, float) and math.isfinite(n) for n in value),
            f"expected {count} finite coordinates")
    return value


def rectangle(value):
    x, y, right, top = coords(value, 4)
    require(x <= right and y <= top, "unordered bounding box")
    return x, y, right, top


def intersects(a, b):
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


def parts(snapshot):
    result = snapshot["components"]  # {designator: Unique ID}
    require(isinstance(result, dict) and all(token(k) and token(v) for k, v in result.items()),
            "invalid component identity map")
    require(len(set(result.values())) == len(result), "duplicate component Unique ID")
    return result


def check(plan, after=None):
    try:
        before = plan["before"]
        page = before["page"]
        identity_fields = ("projectId", "schematicUuid", "pageUuid", "pageName", "frameId")
        require(all(token(page[k]) for k in identity_fields), "incomplete page or frame identity")
        require(plan["target"] == page, "target differs from original page")
        expected = parts(before).copy()
        objects = before["objects"]
        require(isinstance(objects, dict) and objects[page["frameId"]]["kind"] == "sheet",
                "missing original frame")
        title = rectangle(plan["titleBox"]) if plan["titleBox"] is not None else None
        step, ox, oy = coords(plan["grid"], 3)
        require(step > 0, "grid step must be positive")
        operations = plan["operations"]
        require(isinstance(operations, list), "expected operation list")
        removed = set()
        original_refs = set(expected)
        for index, op in enumerate(operations):
            action = op["op"]
            if action == "remove":
                key = op["id"]
                item = objects[key]
                require(key not in removed and key != page["frameId"], f"protected or duplicate removal: {key}")
                require(item["kind"] in ("wire", "netLabel", "component"), f"protected object: {key}")
                if item["kind"] == "component":
                    ref = item["designator"]
                    require(token(item["componentType"]) and item["componentType"] != "sheet"
                            and item["pcbLinked"] is False and expected[ref] == item["uniqueId"],
                            f"unknown, sheet or PCB-linked component: {ref}")
                    del expected[ref]
                removed.add(key)
            elif action in ("add", "update", "replace"):
                ref = op["designator"]
                require(token(ref), "missing designator")
                if action in ("add", "replace"):
                    require(token(op["name"]) and token(op["libraryUuid"]), f"unresolved device: {ref}")
                if action == "add":
                    require(ref not in expected and ref not in original_refs, f"reused designator: {ref}")
                    expected[ref] = None
                else:
                    require(ref in expected and token(expected[ref]) and op["uniqueId"] == expected[ref],
                            f"identity mismatch: {ref}")
                box = rectangle(op["bbox"])
                require(not title or not intersects(box, title), f"title block overlap: {ref}")
            elif action == "wire":
                points = op["points"]
                require(isinstance(points, list) and len(points) >= 2, "wire needs two points")
                for p in points:
                    x, y = coords(p, 2)
                    for n in ((x-ox)/step, (y-oy)/step):
                        require(abs(n-round(n)) < 1e-7, f"off-grid wire point: {p}")
                for (x, y), (u, v) in zip(points, points[1:]):
                    require((x == u) != (y == v), "diagonal or zero-length wire")
                    box = min(x,u), min(y,v), max(x,u), max(y,v)
                    require(not title or not intersects(box, title), "wire crosses title block")
            elif action in ("netLabel", "netFlag", "noConnect"):
                if action == "noConnect":
                    require(token(op["pinId"]) and token(op["primitiveId"]), "missing NC pin identity")
                else:
                    require(token(op["net"]), "missing net name")
                    box = rectangle(op["bbox"])
                    require(not title or not intersects(box, title), "label overlaps title block")
            else:
                raise ValueError(f"unsupported redraw operation: {action}")
        if after is not None:
            require(after["page"] == page, "page or frame changed after redraw")
            require(after["objects"][page["frameId"]]["kind"] == "sheet", "frame missing after redraw")
            require(not removed.intersection(after["objects"]), "removed object still present")
            actual = parts(after)
            require(expected.keys() == actual.keys(), "component inventory changed unexpectedly")
            for ref, uid in expected.items():
                require(uid is None or actual[ref] == uid, f"Unique ID changed: {ref}")
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        return {"passed": False, "operation_index": locals().get("index") if after is None else None,
                "error": str(exc)}
    return {"passed": True}

