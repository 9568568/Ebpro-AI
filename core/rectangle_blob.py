"""Encode the sampled EBPro Rectangle drawing."""
if __package__:
    from .drawing_blob import CORNER_RADII, patch_drawing, shape_capabilities
else:
    from drawing_blob import CORNER_RADII, patch_drawing, shape_capabilities


TEMPLATE_HASH = "72999ef99d3f0f5f1da83ee4716e6074d2a39f67e2b440a2612cd0307f3a4189"
def capabilities():
    result = shape_capabilities()
    result["blob_properties"]["corner_radius"] = list(CORNER_RADII)
    return result


def patch_properties(raw, geometry, widget, *, bitmap_reference=None):
    return patch_drawing(raw, geometry, widget, TEMPLATE_HASH, bitmap_reference, rounded=True)
