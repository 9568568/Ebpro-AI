"""Indirect window, verified on EasyBuilder Pro V6.10.02.421s."""
if __package__:
    from .window_control_fields import address_description, boolean, checked
else:
    from window_control_fields import address_description, boolean, checked

TEMPLATE_HASH = "ec1e4824e7df6f7bdcef59ed372504c153105afbf4dadb620d42d497bfc3bc10"


def capabilities():
    return {"geometry": ["x", "y", "width", "height"],
            "widget_fields": {"address": "本机字地址，寄存器值选择窗口", "description": "单行描述"},
            "blob_properties": {"show_control_bar": "boolean"}}


def patch_properties(raw, geometry, widget, *, bitmap_reference=None):
    props = checked(raw, geometry, TEMPLATE_HASH, widget, {"show_control_bar"}, bitmap_reference)
    buf = bytearray(geometry)
    buf[251] = boolean(props, "show_control_bar")
    return address_description(buf, widget)
