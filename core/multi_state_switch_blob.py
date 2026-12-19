"""Multi-state switch with linked read/write addresses and sampled label records."""
import struct

if __package__:
    from .window_control_fields import address_description, boolean, checked, state_geometry, vector
    from .word_lamp_blob import _label_record
else:
    from window_control_fields import address_description, boolean, checked, state_geometry, vector
    from word_lamp_blob import _label_record

TEMPLATE_HASH = "d5df440136f6a0ef4cecbdb12277d2387c3710c4164504f9f550d398ecfa9b26"
THREE_HASH = "35ad4fa2cf90250cb4da4be44e26c66225a87b740085929c1ec4fed21b11a045"
SIZES = (16, 18, 20, 24)


def capabilities():
    props = {"state_count": [2, 3], "cycle": "boolean", "use_vector": "boolean",
             "confirm_before_operation": "boolean", "min_press_ms": [0, 100], "sound_enabled": "boolean"}
    for i in range(3):
        props.update({f"label_state_{i}": "该状态的单行文字", f"label_size_{i}": list(SIZES),
                      f"label_color_{i}": "#RRGGBB"})
    return {"geometry": ["x", "y", "width", "height"],
            "widget_fields": {"address": "本机字地址，读取与写入联动", "description": "单行描述",
                              "mode": ["加", "减"], "label": "状态 0 的标签"}, "blob_properties": props}


def _labels(buf, widget, props, count):
    first = 540 if count == 2 else 546
    cursor = first
    records = []
    for i in range(3):
        fields = {field: props[f"label_{field}_{i}"] for field in ("state", "size", "color")
                  if f"label_{field}_{i}" in props}
        if i == 0 and widget.get("label") is not None:
            fields.setdefault("state", widget["label"])
        if i >= count:
            if fields:
                raise ValueError("标签状态超出所设状态数。")
            continue
        end = cursor + (28 if i < 2 else 24)
        record = bytes(buf[cursor:end])
        if fields:
            text = fields.get("state", "")
            if not isinstance(text, str) or any(ord(c) < 32 for c in text):
                raise ValueError("状态标签须为单行文字。")
            if "size" in fields and (type(fields["size"]) is not int or fields["size"] not in SIZES):
                raise ValueError("标签字号支持 16、18、20、24。")
            buf[250] |= 1
            record = _label_record(record, fields, struct.unpack_from("<4i", buf, 24), 1, 4)
        records.append(record)
        cursor = end
    buf[first:cursor] = b"".join(records)


def patch_properties(raw, geometry, widget, *, bitmap_reference=None):
    props = checked(raw, geometry, TEMPLATE_HASH, widget, capabilities()["blob_properties"],
                    bitmap_reference, mode=True, label=True)
    buf, count = state_geometry(geometry, props, "multi_state_switch", 2, THREE_HASH)
    mode = widget.get("mode") or "减"
    duration = props.get("min_press_ms", 0)
    confirm = boolean(props, "confirm_before_operation")
    if mode not in ("加", "减") or type(duration) is not int or duration not in (0, 100):
        raise ValueError("操作模式支持加、减；最短按压时间支持 0、100 毫秒。")
    if confirm and duration:
        raise ValueError("操作前确认与最短按压时间只能启用一项。")
    buf[258] = int(mode == "减")
    buf[251] = boolean(props, "cycle")
    shift = 6 if count == 3 else 0
    buf[335 + shift] = 247 if duration else 0
    buf[343 + shift] = confirm
    buf[346 + shift] = boolean(props, "sound_enabled")
    vector(buf, props, 596 if count == 2 else 626)
    _labels(buf, widget, props, count)
    return address_description(buf, widget, linked=True)
