"""Preview only. A candidate is never an editor grant."""
from collections import Counter
from hashlib import sha256
import json

from .plc_batch import binding
from .plc_driver_registry import checked_profiles
from .plc_profile import match


def plan_id(project, table, devices, connections, pages, fingerprint):
    document = project, table, devices, connections, pages, fingerprint
    return sha256(json.dumps(document, sort_keys=True, ensure_ascii=False, allow_nan=False,
                             separators=(",", ":")).encode()).hexdigest()


def estimate(pages, devices):
    profiles, _ = checked_profiles()
    fast = total = 0
    coverage = Counter()
    for page in pages:
        eligible = Counter()
        for widget in page["widgets"]:
            name = widget.get("device")
            if not name:
                continue
            total += 1
            driver = devices.get(name, {}).get("driver", "待核实")
            coverage[driver] += 1
            b = binding(widget, profiles)
            if not b:
                continue
            if b.profile_key:
                if not match(widget, [p for p in profiles if p["driver"] == driver]):
                    continue
            elif b.register_area:
                area = b.register_area.lower()
                if area not in {"s7": {"i","q","m","dbnbit"}, "h3u": {"x","y","m"},
                                "modbus_tcp": {"0x","3x","4x"}}.get(driver, set()):
                    continue
            elif driver not in {"twincat", "codesys", "omron"}:
                continue
            eligible[b.group, b.display] += 1
        fast += sum(count-1 for count in eligible.values())
    return dict(drivers=dict(coverage), fast_candidates=fast, dialog_minimum=total-fast,
                dialog_maximum=total, estimate_basis="首件按交互计，未通过时增加交互件数")
