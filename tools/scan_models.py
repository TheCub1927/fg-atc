"""Report what each AI model can animate, and how far to raise it so its wheels touch the ground.

Run from the project folder:  python -m tools.scan_models [FlightGear data folder]
"""
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

from config import BASE_DIR, cfg

FT = 3.28084


def lowest_in_ac(path: Path) -> float:
    """Lowest vertex in metres (AC3D files have y pointing up)."""
    lines = iter(path.read_text(errors="ignore").splitlines())
    low = float("inf")

    def read_object(parent_rot, parent_pos):
        nonlocal low
        rot, loc, verts = (1, 0, 0, 0, 1, 0, 0, 0, 1), (0, 0, 0), []
        for line in lines:
            p = line.split()
            if not p:
                continue
            if p[0] == "loc":
                loc = tuple(map(float, p[1:4]))
            elif p[0] == "rot":
                rot = tuple(map(float, p[1:10]))
            elif p[0] == "data":
                next(lines, None)
            elif p[0] == "numvert":
                verts = [tuple(map(float, next(lines).split()[:3])) for _ in range(int(p[1]))]
            elif p[0] == "kids":
                # apply the parent's rotation (rows are the images of the local axes)
                apply = lambda m, v: tuple(sum(v[i] * m[i * 3 + j] for i in range(3)) for j in range(3))
                pos = tuple(a + b for a, b in zip(parent_pos, apply(parent_rot, loc)))
                full = tuple(x for row in range(3) for x in apply(parent_rot, rot[row * 3:row * 3 + 3]))
                for v in verts:
                    low = min(low, pos[1] + apply(full, v)[1])
                for _ in range(int(p[1])):
                    for child in lines:
                        if child.startswith("OBJECT"):
                            break
                    read_object(full, pos)
                return

    for line in lines:
        if line.startswith("OBJECT"):
            read_object((1, 0, 0, 0, 1, 0, 0, 0, 1), (0, 0, 0))
    return low


def scan(path: Path, root: Path, z: float = 0.0, depth: int = 0):
    """(lowest point in metres, properties the model reacts to, warnings)"""
    if path.suffix == ".ac":
        return lowest_in_ac(path) + z, set(), []
    tree = ET.parse(path).getroot()
    props = {p.text.strip() for a in tree.iter("animation") for p in a.iter("property") if p.text}
    low, notes = float("inf"), []
    z += float(tree.findtext("offsets/z-m") or 0)          # the file moves itself up or down
    if any(float(tree.findtext(f"offsets/{axis}") or 0) for axis in ("pitch-deg", "roll-deg")):
        notes.append("is tilted by its offsets, check by eye")
    parts = [(tree.findtext("path"), z)]
    parts += [(m.findtext("path"), z + float(m.findtext("offsets/z-m") or 0)) for m in tree.findall("model")]
    for name, height in parts:
        if not name or depth > 4:
            continue
        name = name.strip()
        target = root / name if name.startswith(("AI/", "Aircraft/", "Models/")) else path.parent / name
        if not target.exists():
            target = path.parent / name
        try:
            sub_low, sub_props, sub_notes = scan(target, root, height, depth + 1)
        except (OSError, ET.ParseError, ValueError) as e:
            notes.append(f"could not read {name}: {e}")
            continue
        low, props, notes = min(low, sub_low), props | sub_props, notes + sub_notes
    return low, props, notes


# Set by eye, in feet. Full aircraft carry hidden parts (skis, floats, ropes) that fool the scan.
MANUAL = {"Aircraft/c172p/Models/c172p.xml": 4.0}


def main():
    root = Path(sys.argv[1] if len(sys.argv) > 1 else "/usr/share/flightgear/data")
    offsets = {}
    for model in cfg.traffic.ai_models:
        try:
            low, props, notes = scan(root / model, root)
        except (OSError, ET.ParseError, ValueError) as e:
            print(f"SKIP {model}: {e}")
            continue
        if low == float("inf"):
            print(f"SKIP {model}: no geometry found")
            continue
        raise_ft = round(-low * FT, 1)
        if model in MANUAL:
            raise_ft, notes = MANUAL[model], ["set by hand"]
        elif not model.startswith("AI/"):
            raise_ft, notes = 0.0, ["full aircraft: add it to MANUAL"]
        if abs(raise_ft) > 0.5:
            offsets[model] = raise_ft
        shown = sorted(props)[:8]
        more = f" (+{len(props) - 8} more)" if len(props) > 8 else ""
        print(f"{model}\n    raise {raise_ft} ft; reacts to: {', '.join(shown) or 'nothing'}{more}")
        for note in dict.fromkeys(notes):
            print(f"    note: {note}")
    (BASE_DIR / "gear_offsets.json").write_text(json.dumps(offsets, indent=2))
    print(f"\n{len(offsets)} offsets written to gear_offsets.json")


if __name__ == "__main__":
    main()
