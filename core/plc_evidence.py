"""Inventory evidence never constitutes authorization for a change."""
from enum import IntEnum


class Level(IntEnum):
    L0 = 0
    L1 = 1
    L2 = 2
    L3 = 3
    L4 = 4


ROLES = ("primary_read", "primary_write", "safety", "notification",
         "dynamic_lower", "dynamic_upper", "index")


def references(fields):
    result = []
    for role in ROLES:
        address = fields.get(role + "_address")
        device = fields.get(role + "_device")
        if address and (role == "primary_read" or role == "primary_write" and not fields.get("separate_write")):
            device = fields.get("device")
        result.append(dict(role=role, state=fields.get(role, "unknown"), device=device, address=address))
    return result


def level(*, candidate=False, verified=False, known=False, safe=False,
          operation_verified=False, fast_calibrated=False, first_checked=False):
    if not candidate:
        return Level.L0
    if not verified or not known:
        return Level.L1
    if not safe or not operation_verified:
        return Level.L2
    return Level.L4 if fast_calibrated and first_checked else Level.L3
