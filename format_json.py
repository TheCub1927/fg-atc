import json
from pathlib import Path
from typing import Any


def dumps_compact_lists(
    obj: Any,
    indent: int = 2,
    max_inline_items: int = 12,
    max_inline_len: int = 100,
    force_inline_lists: bool = False,
    sort_keys: bool = False,
    _level: int = 0,
) -> str:
    """
    Formats JSON with standard indentation for dicts, while keeping lists of
    primitives on a single line. Set `force_inline_lists=True` to never wrap lists.
    """
    pad = " " * (indent * _level)
    next_pad = " " * (indent * (_level + 1))

    if isinstance(obj, dict):
        if not obj:
            return "{}"
        items = sorted(obj.items()) if sort_keys else obj.items()
        lines = []
        for k, v in items:
            key_str = json.dumps(str(k), ensure_ascii=False)
            val_str = dumps_compact_lists(
                v,
                indent,
                max_inline_items,
                max_inline_len,
                force_inline_lists,
                sort_keys,
                _level + 1,
            )
            lines.append(f"{next_pad}{key_str}: {val_str}")
        return "{\n" + ",\n".join(lines) + f"\n{pad}}}"

    if isinstance(obj, list):
        if not obj:
            return "[]"

        if force_inline_lists:
            return "[" + ", ".join(json.dumps(x, ensure_ascii=False) for x in obj) + "]"

        is_flat = all(
            isinstance(x, (str, int, float, bool))
            or x is None
            or (
                isinstance(x, list)
                and len(x) <= 3
                and all(isinstance(y, (str, int, float, bool, type(None))) for y in x)
            )
            for x in obj
        )
        if is_flat and len(obj) <= max_inline_items:
            inline = "[" + ", ".join(json.dumps(x, ensure_ascii=False) for x in obj) + "]"
            if len(inline) <= max_inline_len:
                return inline

        lines = [
            f"{next_pad}{dumps_compact_lists(x, indent, max_inline_items, max_inline_len, force_inline_lists, sort_keys, _level + 1)}"
            for x in obj
        ]
        return "[\n" + ",\n".join(lines) + f"\n{pad}]"

    return json.dumps(obj, ensure_ascii=False)


def format_json_file(path: str | Path, **kwargs) -> None:
    p = Path(path)
    data = json.loads(p.read_text(encoding="utf-8"))
    p.write_text(dumps_compact_lists(data, **kwargs) + "\n", encoding="utf-8")


if __name__ == "__main__":
    import sys

    targets = sys.argv[1:] or [
        "icao_to_tail_prefixes.json",
        "icao_country_airlines.json",
        "icao_neighbours.json",
        "icao_neighbors.json",
        "liveries.json",
    ]
    for target in targets:
        p = Path(target)
        if p.exists():
            is_neighbors = p.stem in ("icao_neighbours", "icao_neighbors")
            format_json_file(p, force_inline_lists=is_neighbors)
            print(f"Formatted {p.name} (force_inline={is_neighbors})")
