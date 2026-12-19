"""Build an offline candidate from independent, explicitly selected 421s bench runs.

The acceptance runner owns the two copies, editor sessions and separate save
and compile actions. This module cannot publish rules or touch an editor.
"""
from dataclasses import dataclass
from .plc_profile import describe, digest, encode, single


@dataclass(frozen=True)
class Sample:
    copy_id: str
    offset: str
    raw: bytes
    frame: bytes


def candidate(samples, *, driver, area, kind, device, bits, alignment, blind, target_frame, blocks=()):
    a, b = samples
    if not a.copy_id or not b.copy_id or a.copy_id == b.copy_id or a.offset == b.offset:
        raise ValueError("需要两份独立副本和不同地址")
    from .plc_devices import _SIGNATURES
    from .plc_address import decode
    offsets = (a.offset, b.offset, blind)
    if blocks:
        divisor = {"DBn": 10000, "DBDn": 10000, "DBnBit": 100000}.get(area)
        if not divisor or any(int(s)//divisor not in blocks for s in offsets):
            raise ValueError("数据块与标定目标不符")
    elif area in ("DBn", "DBDn"):
        # The DB prefix is part of the editor's packed decimal field.
        if len({int(s)//10000 for s in offsets}) != 1:
            raise ValueError("DB 块号必须一致")
        offsets = tuple(str(int(s)%10000) for s in offsets)
    if (blind in (a.offset, b.offset)
            or len(offsets[2]) <= max(len(offsets[0]), len(offsets[1]))
            and not (driver == "xd" and area in ("X", "Y") and len({len(s) for s in offsets}) > 1)):
        raise ValueError("第三地址必须跨进位")
    shapes = [describe(s.raw, s.frame, kind, device, s.offset) for s in samples]
    if shapes[0] != shapes[1] or a.raw[24:40] != b.raw[24:40]:
        raise ValueError("双样本布局、驱动或保护字段不一致")
    if _SIGNATURES.get(bytes.fromhex(shapes[0]["signature"])) != driver:
        raise ValueError("独立样本驱动与标定目标不一致")
    if (kind, shapes[0]["part"]) not in {("bit_lamp", 23), ("bit_switch", 25),
                                         ("numeric", 29), ("numeric", 30)}:
        raise ValueError("属性模板与控件族不符")
    if shapes[0]["part"] in (25, 29) and decode(driver, area+"-"+blind).read_only:
        raise ValueError("只读区禁止可写控件")
    profile = dict(schema=1, editor="421s", driver=driver, area=area, kind=kind,
                   bits=bits, alignment=alignment, shape=shapes[0])
    if blocks:
        profile["blocks"] = list(blocks)
    elif area in ("DBn", "DBDn"):
        profile["block"] = int(blind)//10000
    expected = [encode(profile, s.raw, s.frame, target_frame, device, s.offset, blind) for s in samples]
    if single(expected[0], kind, device)[1] != single(expected[1], kind, device)[1]:
        raise ValueError("第三地址盲测预测不一致")
    return profile, expected


def certify(samples, profile, expected, device, truth, receipts):
    """Require independently observed editor records, including the original sibling."""
    evidence = []
    if len(samples) != 2 or len({s.copy_id for s in samples}) != 2:
        raise ValueError("缺少两份独立副本")
    for s, predicted, receipt in zip(samples, expected, receipts, strict=True):
        baseline = single(s.raw, profile["kind"], device)[1]
        body = single(predicted, profile["kind"], device)[1]
        if (receipt["copy_id"] != s.copy_id or receipt["after"] != [baseline, body]
                or receipt["reopened"] != [baseline, body]
                or not truth or receipt["panel"] != truth or receipt["reopened_panel"] != truth
                or type(receipt["errors"]) is not int or receipt["errors"] != 0
                or type(receipt["compiled_bytes"]) is not int or receipt["compiled_bytes"] <= 0):
            raise ValueError("盲测、属性、保存重开或编译未通过")
        evidence.append(dict(sample=digest(baseline), blind=digest(body), errors=0))
    return dict(profile, evidence=evidence)
