"""Encode the sampled EBPro Line drawing."""
if __package__:
    from .drawing_blob import LINE_STYLES, WIDTHS, patch_drawing
else:
    from drawing_blob import LINE_STYLES, WIDTHS, patch_drawing


TEMPLATE_HASH = "2bf0de169aa6002a84f793cfa491f50d02bb0eb153a3e49720c39c7c7c621d5b"


def capabilities():
    return {
        "geometry": ["x", "y", "width", "height"],
        "blob_properties": {"line_color": "#RRGGBB", "line_width": list(WIDTHS),
                            "line_style": list(LINE_STYLES), "direction": ["falling", "rising"]},
        "limitations": ["默认从左上到右下，rising 从左下到右上。水平线的 height 为 1，垂直线的 width 为 1。"],
    }


def patch_properties(raw, geometry, widget, *, bitmap_reference=None):
    return patch_drawing(raw, geometry, widget, TEMPLATE_HASH, bitmap_reference, line=True)
