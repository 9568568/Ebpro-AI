"""Moving shape, verified on EasyBuilder Pro V6.10.02.421s."""
if __package__:
    from .window_control_fields import address_description, checked, state_geometry, vector
else:
    from window_control_fields import address_description, checked, state_geometry, vector

TEMPLATE_HASH = "25cf52e02763be8a7a5d09ed3aeaaf9a42fe6d15e2c768a03b11e55468233a78"
THREE_HASH = "363418b7b893409ec5ddb45775b9c7a8dbe9ab3a5cb2b276563ac8aacbc4a1a4"


def capabilities():
    return {"geometry": ["x", "y", "width", "height"],
            "widget_fields": {"address": "本机起始字地址", "description": "单行描述"},
            "blob_properties": {"state_count": [1, 3], "use_vector": "boolean"}}


def patch_properties(raw, geometry, widget, *, bitmap_reference=None):
    props = checked(raw, geometry, TEMPLATE_HASH, widget, {"state_count", "use_vector"}, bitmap_reference)
    buf, count = state_geometry(geometry, props, "moving_shape", 1, THREE_HASH)
    vector(buf, props, 1594 if count == 1 else 1654)
    return address_description(buf, widget)
