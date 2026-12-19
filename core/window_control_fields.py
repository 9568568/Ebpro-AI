"""Common fields measured independently on the four functional controls."""
import hashlib
import struct

if __package__:
    from .bit_switch_blob import DEFAULT_VECTOR, _local_address, _text
    from .numeric_blob import _word_address
    from .runtime_paths import bundle_root
    from .template_vault import read_template_bytes
    from .template_schema import load_template_schema, patch_schema_format
else:
    from bit_switch_blob import DEFAULT_VECTOR, _local_address, _text
    from numeric_blob import _word_address
    from runtime_paths import bundle_root
    from template_vault import read_template_bytes
    from template_schema import load_template_schema, patch_schema_format


def checked(raw, geometry, digest, widget, allowed, bitmap_reference, *, mode=False, label=False):
    if len(raw) != len(geometry) or hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("控件模板指纹不匹配。")
    props = widget.get("blob_properties", {})
    if not isinstance(props, dict) or set(props).difference(allowed):
        raise ValueError("控件包含不支持的属性。")
    if bitmap_reference is not None or (widget.get("mode") and not mode) or (widget.get("label") and not label):
        raise ValueError("此控件不支持所选的外观或操作属性。")
    return props


def boolean(props, name, default=False):
    value = props.get(name, default)
    if type(value) is not bool:
        raise ValueError(f"{name} 须为布尔值。")
    return value


def address_description(buf, widget, *, bit=False, linked=False):
    address = widget.get("address")
    if address is not None:
        area, digits = (_local_address if bit else _word_address)(address, "address")
        if int(address.partition("-")[2]) > 65535:
            raise ValueError("本机地址超出支持的范围。")
        buf[223] = area
        if linked:
            buf[224] = area
            buf[232:238] = digits
        buf[226:232] = digits
    desc = widget.get("description")
    if desc is not None:
        if not isinstance(desc, str):
            raise ValueError("描述须为单行文本。")
        buf[121:125] = _text(desc, "description")
    return bytes(buf)


def state_geometry(geometry, props, kind, default, variant_hash):
    count = props.get("state_count", default)
    if type(count) is not int or count not in (default, 3):
        raise ValueError(f"状态数支持 {default} 或 3。")
    if count == default:
        return bytearray(geometry), count
    root = bundle_root() / "templates" / "variants"
    name = kind + "_three"
    entry, = load_template_schema(name, root=root)["formats"]
    if entry["sha256"] != variant_hash:
        raise ValueError("三状态样本指纹不匹配。")
    raw = read_template_bytes(f"{name}_{entry['id']}.bin", root)
    x, y, r, b = struct.unpack_from("<4i", geometry, 24)
    return bytearray(patch_schema_format(raw, entry, x, y, r-x+1, b-y+1)), count


def vector(buf, props, picture_at):
    if boolean(props, "use_vector"):
        buf[203:219] = DEFAULT_VECTOR
        buf[picture_at:picture_at+16] = bytes(16)
