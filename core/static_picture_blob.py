"""Encode a native EBPro Picture using a registered project bitmap group."""
import hashlib
import struct

if __package__:
    from .numeric_blob import USER_CATEGORIES
else:
    from numeric_blob import USER_CATEGORIES


TEMPLATE_HASH = "e86060953bdba7ad7fbd7ffcc6ef2b8b906b318a54bd84e3248c94dbd26a80e8"
_FIELDS = {"image_asset_id", "frame", "user_category"}


def capabilities():
    return {
        "geometry": ["x", "y", "width", "height"],
        "widget_fields": {},
        "blob_properties": {
            "image_asset_id": "import_bit_lamp_asset 返回的当前工程图片素材 ID",
            "frame": [0, 1],
            "user_category": list(USER_CATEGORIES),
        },
        "limitations": ["图片原尺寸是 EBPro 编辑动作；使用 width、height 指定实际像素尺寸。"],
    }


def validate_fields(widget):
    for key in ("label", "mode", "address", "description"):
        if widget.get(key):
            raise ValueError(f"picture 控件不支持顶层字段 {key}，请移除该字段。")
    props = widget["blob_properties"]
    if unknown := props.keys() - _FIELDS:
        raise ValueError(f"图片尚无对应 Blob 写入规则：{', '.join(sorted(unknown))}。")
    if not isinstance(props.get("image_asset_id"), str) or not props["image_asset_id"].strip():
        raise ValueError("picture 控件须提供非空的 image_asset_id。")
    frame = props.get("frame", 0)
    if type(frame) is not int or frame not in (0, 1):
        raise ValueError("frame 支持 0、1。")
    category = props.get("user_category", "none")
    if not isinstance(category, str) or category not in USER_CATEGORIES:
        raise ValueError("user_category 支持 none、A–L、Administrator。")
    return frame, category


def patch_properties(raw, geometry, widget, *, native_picture=None):
    if hashlib.sha256(raw).hexdigest() != TEMPLATE_HASH or len(raw) != len(geometry):
        raise ValueError("图片模板指纹不匹配。")
    frame, category = validate_fields(widget)
    if native_picture is None:
        raise ValueError("图片须提供已在当前工程登记的 image_asset_id。")

    block = native_picture.picture_block
    if (len(block) != 166 or not block.startswith(raw[0x28:0x5F])
            or struct.unpack_from("<I", block, 0x5F - 0x28)[0] != 2
            or block[-16:] != native_picture.reference):
        raise ValueError("图片素材与实测的两帧图片组格式不符。")
    buf = bytearray(geometry)
    buf[0x178] = frame
    buf[0x1CB] = (buf[0x1CB] & 0xF0) | USER_CATEGORIES[category]
    buf[0x277:0x287] = native_picture.reference
    buf[0x28:0xAC] = block
    return bytes(buf)
