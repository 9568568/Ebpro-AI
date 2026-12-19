"""Direct window, verified on EasyBuilder Pro V6.10.02.421s."""
import struct
if __package__:
    from .window_control_fields import address_description, boolean, checked
else:
    from window_control_fields import address_description, boolean, checked

TEMPLATE_HASH = "fef57d7392752f70cb03e6b04d1020605d63d4144915e8acccbca789f35bef49"


def capabilities():
    return {"geometry": ["x", "y", "width", "height"],
            "widget_fields": {"address": "本机位地址", "description": "单行描述"},
            "blob_properties": {"window_no": "3–1999，目标须为工程中可嵌入的窗口",
                                "trigger_state": ["ON", "OFF"], "show_control_bar": "boolean"}}


def patch_properties(raw, geometry, widget, *, bitmap_reference=None):
    props = checked(raw, geometry, TEMPLATE_HASH, widget, capabilities()["blob_properties"], bitmap_reference)
    number = props.get("window_no", 3)
    trigger = props.get("trigger_state", "ON")
    if type(number) is not int or not 3 <= number <= 1999 or trigger not in ("ON", "OFF"):
        raise ValueError("目标窗口号须为 3–1999，触发状态须为 ON 或 OFF。")
    buf = bytearray(geometry)
    buf[251] = boolean(props, "show_control_bar")
    buf[254] = int(trigger == "OFF")
    struct.pack_into("<H", buf, 377, number | (0x8000 if trigger == "OFF" else 0))
    return address_description(buf, widget, bit=True)
