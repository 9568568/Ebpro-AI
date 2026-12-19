"""Encode the sampled EBPro Ellipse drawing."""
if __package__:
    from .drawing_blob import patch_drawing, shape_capabilities
else:
    from drawing_blob import patch_drawing, shape_capabilities


TEMPLATE_HASH = "ee2a3d5c814ee1c4bb86ebd900b756f7aaebcda5c79621e5ff1e23f7e61543cd"
capabilities = shape_capabilities


def patch_properties(raw, geometry, widget, *, bitmap_reference=None):
    return patch_drawing(raw, geometry, widget, TEMPLATE_HASH, bitmap_reference)
