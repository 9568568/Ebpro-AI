"""Read-only addressing rules. Never resolve executable names from JSON."""
from functools import lru_cache
from hashlib import sha256
import json
import os
import stat
from pathlib import Path
from types import MappingProxyType


def _freeze(value):
    if isinstance(value, dict):
        return MappingProxyType({k: _freeze(v) for k, v in value.items()})
    return tuple(_freeze(v) for v in value) if isinstance(value, list) else value


ROOT = Path(__file__).resolve().parents[1] / "knowledge"


def registry():
    """Never keep using a cached grant after a resource disappears."""
    try:
        return _load((ROOT / "plc_drivers.json").read_bytes())
    except (OSError, KeyError, AttributeError, TypeError, ValueError) as exc:
        raise ValueError("PLC 驱动规则缺失或损坏，已禁止外部写入。") from exc


@lru_cache(maxsize=192)
def _parse_profile(raw):
    # Only the immutable parse is reused. The live bytes, manifest and signature
    # must still pass verification every time checked_profiles is called.
    return _freeze(json.loads(raw))


def _qualified_shape(profile, rule):
    import re
    part = profile["shape"]["part"]
    kind = profile["kind"]
    props = profile["properties"]
    area = profile["area"]
    writable = part in (25, 29)
    if writable and area in rule["read_only"]:
        return False
    if kind == "numeric":
        if part not in (29, 30) or props.get("一般属性", {}).get("1206") is not writable:
            return False
        display = props.get("格式", {}).get("1952")
        if display not in ("16-bit Signed", "32-bit Float", "32-bit Signed"):
            return False
        fmt = {"1952": display}
        if writable:
            fmt.update({"1200": "0", "1203": "9999"})
        required = {"格式": fmt, "一般属性": {"1206": writable}}
        bits = 16 if display == "16-bit Signed" else 32
    elif (kind, part) in {("bit_lamp", 23), ("bit_switch", 25)}:
        action = props.get("一般属性", {}).get("1151")
        if writable and action not in ("复归型", "切换开关"):
            return False
        required = {"一般属性": {"1151": action}} if writable else {}
        bits = 1
    else:
        return False
    shape = profile["shape"]
    rect = shape["rect"]
    if type(rect) is not int or rect < 0 or rect > 4096:
        return False
    if bits == 1:
        if shape["anchor"] is not None or shape.get("state_anchors") != (rect+76, rect+104):
            return False
    elif "state_anchors" in shape or type(shape["anchor"]) is not int or shape["anchor"] < rect+16:
        return False
    packed = area in ("DBn", "DBDn", "DBnBit")
    if ("block" in profile or profile.get("blocks", ()) != ((1, 2, 10, 100) if packed else ())
            or "blocks" in profile and not packed):
        return False
    ranges = profile["ranges"]
    if not ranges or any(type(n) is not int or not 0 <= n <= 99999 for pair in ranges for n in pair):
        return False
    end = -1
    for lo, hi in ranges:
        if not end < lo <= hi:
            return False
        end = hi
    radix = rule.get("radix_by_area", {}).get(area, 10)
    width = len(format(end, {8: "o", 10: "d", 16: "X"}[radix]))
    first = 6 if area == "DBnBit" else 5 if packed else 1
    if profile["offset_digits"] != tuple(range(first, first+3 if packed else width+1)):
        return False
    # Every boundary and DB grant must occur in the reopened record set.
    spellings = profile["verified_offsets"]
    if not spellings or len(set(spellings)) != len(spellings):
        return False
    values = set()
    blocks = set()
    for offset in spellings:
        if (not isinstance(offset, str) or len(offset) not in profile["offset_digits"]
                or not re.fullmatch({8: "[0-7]+", 10: "[0-9]+", 16: "[0-9A-F]+"}[radix], offset)
                or len(offset) > 1 and offset[0] == "0"):
            return False
        value = int(offset, radix)
        if packed:
            block, value = divmod(value, 100000 if area == "DBnBit" else 10000)
            blocks.add(block)
        if not any(lo <= value <= hi for lo, hi in ranges):
            return False
        values.add(value)
    if blocks != set(profile.get("blocks", ())) or any(n not in values for pair in ranges for n in pair):
        return False
    return (props == required and profile["bits"] == bits and profile["alignment"] == min(16, bits)
            and profile.get("merge_counts", ()) == ((50,) if profile["driver"] == "s7"
                and area == "MW" and part == 30 and bits == 16 else ())
            and all(type(e["errors"]) is int and all(re.fullmatch("[0-9a-f]{64}", e[k])
                for k in ("sample", "blind")) for e in profile["evidence"]))


def checked_profiles():
    from .plc_devices import _SIGNATURES
    drivers, fingerprint = registry()
    try:
        folder = ROOT / "plc_profiles"
        # One enumeration per check. Each entry must be a regular file
        # directly in this directory, never a link, junction or subfolder.
        if folder.is_symlink() or getattr(folder.stat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError
        files = {}
        with os.scandir(folder) as entries:
            for entry in entries:
                metadata = entry.stat(follow_symlinks=False)
                if (not stat.S_ISREG(metadata.st_mode)
                        or getattr(metadata, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                    raise ValueError
                if entry.name.lower().endswith(".json"):
                    files[entry.name] = entry.path, metadata.st_size
        seen, identities, profiles = set(), set(), []
        for key, rule in drivers.items():
            for item in rule.get("profiles", ()):
                name = item["file"]
                if not isinstance(name, str) or Path(name).name != name or name in seen:
                    raise ValueError
                seen.add(name)
                # Always hash the live bytes, even with unchanged size/mtime.
                # Bound the read to a single small profile.
                path, size = files[name]
                if not 0 < size <= 65536:
                    raise ValueError
                fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0))
                try:
                    data = os.read(fd, size + 1)
                finally:
                    os.close(fd)
                if len(data) != size or not name.endswith(".json") or sha256(data).hexdigest() != item["sha256"]:
                    raise ValueError
                profile = _parse_profile(data)
                shape = profile["shape"]
                sig = bytes.fromhex(shape["signature"])
                identity = sig, shape["protected"], shape["part"]
                if ("style" in profile or identity in identities or _SIGNATURES.get(sig) != key
                        or not _qualified_shape(profile, rule)
                        or profile["driver"] != key or profile["schema"] != 2 or profile["editor"] != "421s"
                        or rule.get("preview_only") or (profile["bits"] if key == "s7" else min(profile["bits"], 16))
                        != rule["areas"][profile["area"]]
                        or profile["alignment"] not in (1, 16)
                        or len(profile["evidence"]) != 2
                        or any(e["errors"] != 0 for e in profile["evidence"])
                        or len({e["sample"] for e in profile["evidence"]}) != 2
                        or len({e["blind"] for e in profile["evidence"]}) != 1):
                    raise ValueError
                identities.add(identity)
                for style in profile.get("styles", ()):
                    from .plc_styled import validate
                    validate(profile, style)
                    identity = sig, style["protected"], shape["part"]
                    if identity in identities:
                        raise ValueError
                    identities.add(identity)
                profiles.append(profile)
        if seen != files.keys():
            raise ValueError
    except (OSError, KeyError, AttributeError, TypeError, ValueError) as exc:
        raise ValueError("PLC 标定资源缺失或不匹配，已禁止外部写入。") from exc
    return tuple(profiles), fingerprint


def check_resources():
    return checked_profiles()[1]


@lru_cache(maxsize=2)
def _load(raw):
    doc = json.loads(raw)
    expected = {"s7": "s7_absolute", "h3u": "h3u", "modbus_tcp": "modbus_one_based",
                "twincat": "symbol", "codesys": "symbol", "omron": "symbol", "s7commplus": "symbol",
                **dict.fromkeys(("h5u", "fx3u", "q", "dvp", "xc", "xd"), "md_decimal")}
    drivers = doc["drivers"]
    if (doc["schema"] != 1 or not expected.keys() <= drivers.keys() or any(
        d["version"] != 1 or d["codec"] != expected.get(name)
        or d["codec"] != "symbol" and not d["areas"]
        or d["codec"] == "md_decimal" and not (
            d.get("preview_only") is True or d.get("profile_only") is True and d.get("profiles"))
        or name in ("fx3u", "q", "dvp", "xc", "xd") and (
            d.get("radix_by_area") != dict.fromkeys(("X", "Y"), 16 if name == "q" else 8)
            or d["read_only"] != ["X"] or d["areas"].get("X") != 1 or d["areas"].get("Y") != 1)
        or name == "h5u" and set(d.get("preview_areas", ())) != {"M", "D"}
        or any(n not in (1, 8, 16, 32) for n in d["areas"].values())
        for name, d in drivers.items()
    )):
        raise ValueError("未知 PLC 规则版本或编码器")
    return _freeze(doc["drivers"]), sha256(raw).hexdigest()


def driver_key(driver):
    from .plc_devices import _DRIVERS
    key = driver.strip().casefold()
    return _DRIVERS.get(key, key)


def rule_for(driver):
    return registry()[0].get(driver_key(driver))
