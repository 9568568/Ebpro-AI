"""Current-project evidence for external bindings within one placement operation."""
from collections import defaultdict
from dataclasses import dataclass
import re
import time

from comtypes import COMError

from . import external_plc_blob as plc_blob
from .inspect_all_tabs import read_value
from .plc_symbolic import is_symbolic_address
from .template_schema import load_template_schema

_NUMERIC_DISPLAYS = {"INT": "16-bit Signed", "DINT": "32-bit Signed", "REAL": "32-bit Float"}


@dataclass(frozen=True)
class Binding:
    kind: str
    device: str
    address: str
    security_device: str | None
    security_address: str | None
    display: str | None = None
    register_area: str | None = None
    profile_key: str | None = None

    @property
    def group(self):
        base = self.kind, self.device, self.security_device, self.register_area
        return (*base, self.profile_key) if self.profile_key else base


def binding(widget, profiles=()):
    kind = widget["type"]
    if profiles and widget.get("device") and widget.get("blob_properties") is not None:
        from .plc_profile import match
        p = match(widget, profiles)
        if p and "style" in p:
            return Binding(kind, widget["device"], widget["address"], None, None,
                           p["properties"].get("格式", {}).get("1952"), p["area"], p["style"]["protected"])
        return None
    if (not widget.get("device")
            or widget.get("description") is not None or widget.get("label") is not None
            or any(widget.get(key) for key in ("mode", "label_tag", "blob_properties"))):
        return None
    address = widget.get("address")
    properties = widget.get("properties") or {}
    safety = properties.get("安全") or {}
    numeric_format = properties.get("格式") or {}
    display = numeric_format.get("1952")
    if profiles:
        from .plc_profile import candidates
        if candidates(widget, profiles):
            # A batch key expresses requested properties, never driver authority.
            area = address.partition("-")[0]
            return Binding(kind, widget["device"], address, None, None, display, area,
                           repr(sorted((tab, sorted(values.items())) for tab, values in properties.items())))
    register = plc_blob.register_target(kind, address, data_format=display)
    if profiles and register and register[0] == "dbnbit":
        # The legacy lamp codec accepts the entire editor DB syntax. It may
        # retain its other lamp sizes, but cannot bypass the DB block grant.
        from .plc_profile import checked_offset
        lamp = next((p for p in profiles if p["driver"] == "s7" and p["area"] == "DBnBit"), None)
        if not lamp:
            return None
        try:
            checked_offset(lamp, address.partition("-")[2])
        except ValueError:
            return None
    if register and not widget["device"].isascii():
        return None
    if not register and (kind not in plc_blob.QUALIFIED_TYPES or not is_symbolic_address(address)):
        return None
    if (set(properties) - {"安全", "格式"} or set(safety) - {"device", "address", "使用寄存器状态/数值"}
            or numeric_format and (kind != "numeric" or set(numeric_format) != {"1952"}
                                   or not register and display not in _NUMERIC_DISPLAYS.values())):
        return None
    if register and kind == "numeric" and not display:
        display = plc_blob.DEFAULT_REGISTER_NUMERIC_FORMAT
    safety_device = safety.get("device")
    safety_address = safety.get("address")
    if safety:
        if safety_device != widget["device"]:
            return None
        if register:
            guard = plc_blob.register_target(kind, safety_address)
            if kind not in plc_blob.QUALIFIED_REGISTER_SECURITY or not guard or guard[0] != register[0]:
                return None
        elif kind not in plc_blob.QUALIFIED_SECURITY or not is_symbolic_address(safety_address):
            return None
    return Binding(kind, widget["device"], address, safety_device, safety_address, display,
                   register[0] if register else None)


def verify_fast_bindings(widgets, archive, *, batch=None):
    """Match each newly pasted PLC object to one observed box in the target canvas."""
    from .canvas_changes import geometry
    from .ebpro_canvas_reader import parse_clipboard_objects

    observed = defaultdict(list)
    for item in parse_clipboard_objects(archive, fields=True)["widgets"]:
        observed[geometry(item)].append(item)
    for widget in widgets:
        matches = observed[geometry(widget)]
        expected = binding({**widget, "label_tag": None}, batch.profiles if batch else ())
        if expected and expected.profile_key and len(batch.seeds.get(batch.seed_key(expected), ())) == 2:
            # A prior qualified lamp codec may own this M area. It must
            # still pass the same register readback as an ordinary batch.
            expected = binding(widget)
        if expected and expected.profile_key:
            body = batch.predictions.get(geometry(widget))
            if not body or archive.count(body) != 1:
                raise RuntimeError("高速外部控件正文与写前预测不符，请核对现场")
        if len(matches) != 1 or not expected:
            raise RuntimeError(f"外部 PLC 控件 {geometry(widget)} 未验证，无法唯一定位，已停止。")
        actual = matches[0]
        if expected.profile_key:
            from .plc_profile import single
            _, seed, _, profile = batch.seeds[batch.seed_key(expected)]
            from .plc_devices import project_devices
            table = project_devices(archive, sum(len(v) for v in observed.values()))
            if not table or table.get(expected.device, {}).get("signature") != single(seed, expected.kind, expected.device)[0]:
                raise RuntimeError("高速写入驱动回读不一致")
            if expected.kind == "bit_switch" and actual.get("mode") != profile["properties"]["一般属性"]["1151"]:
                raise RuntimeError("高速开关动作不一致")
            if expected.kind == "numeric" and actual.get("blob_properties", {}).get("input_enabled") is not (
                    profile["shape"]["part"] == 29):
                raise RuntimeError("高速数值框输入权限不一致")
        for key in ("device", "address", "security_device", "security_address", "display"):
            value = getattr(expected, key)
            if key == "display":
                if value is None:
                    continue
                found = actual.get("blob_properties", {}).get("data_format")
            else:
                found = actual.get(key)
            if key in ("address", "security_address") and expected.register_area and value and found:
                target = plc_blob.register_target(expected.kind, value, data_format=expected.display)
                if target and target == plc_blob.register_target(expected.kind, found, data_format=expected.display):
                    continue
            if value != found:
                reason = "未验证" if found is None else "不一致"
                raise RuntimeError(f"外部 PLC 控件 {geometry(widget)} 的 {key} {reason}，"
                                   f"预期 {value!r}，回读 {found!r}。已停止，请勿重复粘贴。")


class ExternalBatch:
    def __init__(self, widgets):
        from .plc_driver_registry import checked_profiles
        self.profiles, self.fingerprint = checked_profiles()
        self.predictions = {}
        self.groups = {}
        for widget in widgets:
            if b := binding(widget, self.profiles):
                self.groups.setdefault(b.group, []).append(b)
        self.groups = {key: value for key, value in self.groups.items() if len(value) > 1}
        self.current = None
        self.scope = None
        self.catalogs = {}
        self.security_page = False
        self.seeds = {}
        self.sampled = set()
        self.inspected = set()

    def begin(self, widget, scope):
        if scope != self.scope:
            self.catalogs.clear()
            self.seeds.clear()
            self.predictions.clear()
            self.sampled.clear()
            self.inspected.clear()
            self.scope = scope
        b = binding(widget, self.profiles)
        self.current = b if scope is not None and b and b.group in self.groups else None

    @property
    def types(self):
        if not self.current:
            return {}
        return self.catalogs.setdefault((self.current.group, self.security_page), {})

    def pending_tags(self, device, primary):
        b = self.current
        if not b:
            return ()
        tags = []
        for candidate in self.groups[b.group]:
            if not self.security_page and (device, primary) == (b.device, b.address):
                tags.append(candidate.address)
            if self.security_page and (device, primary) == (b.security_device, b.security_address):
                tags.append(candidate.security_address)
        return tuple(t for t in dict.fromkeys(tags) if t != primary and (device, t) not in self.types)

    def seed_key(self, b):
        if b.register_area:
            return (*b.group, b.display)
        plc_type = self.catalogs.get((b.group, False), {}).get((b.device, b.address))
        if plc_type not in plc_blob.QUALIFIED_TYPES.get(b.kind, ()):
            return None
        if b.display and _NUMERIC_DISPLAYS.get(plc_type) != b.display:
            return None
        if b.security_device:
            guarded_type = self.catalogs.get((b.group, True), {}).get((b.security_device, b.security_address))
            if guarded_type != "BOOL":
                return None
        return (*b.group, plc_type)

    def needs_sample(self):
        b = self.current
        if not b:
            return False
        key = self.seed_key(b)
        if not key or key in self.sampled:
            return False
        return sum(self.seed_key(candidate) == key for candidate in self.groups[b.group]) > 1

    def remember(self, executor, widget, data, scope):
        b = self.current
        if not b or scope != self.scope or not isinstance(data, bytes):
            return
        key = self.seed_key(b)
        if key:
            self.sampled.add(key)
        if key and b.profile_key:
            from . import plc_profile
            signature = plc_profile.single(data, b.kind, b.device)[0]
            p = plc_profile.match(widget, self.profiles, signature=signature)
            if p:
                source = plc_profile.frame(executor, widget)
                if "style" in p:
                    from .plc_styled import confirm
                    confirm(p, data, source, b.device, b.address.split("-")[1])
                    self.seeds[key] = b, data, source, p
                    return
                shape = plc_profile.describe(data, source, b.kind, b.device, b.address.split("-")[1])
                if shape == p["shape"]:
                    self.seeds[key] = b, data, source, p
                return
            if b.kind != "bit_lamp" or not binding(widget):
                return
            b = binding(widget)
        frame = self.local_frame(executor, widget, b, key[-1]) if key else None
        if frame is None:
            return
        common = dict(seed=data, device=b.device, seed_address=b.address, security_device=b.security_device,
                      seed_security_address=b.security_address)
        if b.register_area:
            matched = plc_blob.matches_register_seed(b.kind, frame, **common, data_format=b.display)
        else:
            matched = plc_blob.matches_seed_frame(b.kind, frame, **common, plc_type=key[-1])
        if matched:
            self.seeds[key] = b, data

    @staticmethod
    def local_frame(executor, widget, b, plc_type):
        formats = load_template_schema(b.kind)["formats"]
        if len(formats) != 1 or formats[0].get("sha256") != plc_blob.QUALIFIED_TEMPLATE_HASHES[b.kind]:
            return None
        props = {}
        if b.kind == "numeric":
            props["data_format"] = b.display if b.register_area else _NUMERIC_DISPLAYS.get(plc_type)
            if not props["data_format"]:
                return None
        if b.security_device:
            props["security_address"] = "LB-0"
        local = {k: widget[k] for k in ("type", "x", "y", "width", "height")}
        local["address"] = "LB-0" if b.kind in {"bit_switch", "bit_lamp"} else "LW-0"
        # The stock word indicator carries a default description in its template.
        # An empty property map would clear it, unlike the ordinary first placement.
        if b.kind != "word_lamp" or props:
            local["blob_properties"] = props
        payloads = executor._prepare_payloads(local, absolute=True, stamp_clipboard_id=False)
        return payloads[0][1] if len(payloads) == 1 else None

    def encode(self, executor, widget, scope):
        b = binding(widget, self.profiles)
        if not b or scope is None or scope != self.scope:
            return None
        key = self.seed_key(b)
        if key not in self.seeds:
            return None
        if b.profile_key and len(self.seeds[key]) == 4:
            from . import plc_profile
            from .canvas_changes import geometry
            from .plc_driver_registry import check_resources
            if check_resources() != self.fingerprint:
                raise RuntimeError("PLC 高速规则已变化")
            source, seed, first, profile = self.seeds[key]
            if not plc_profile.match(widget, (profile,)):
                return None
            raw = plc_profile.encode(profile, seed, first,
                                     plc_profile.frame(executor, widget), b.device,
                                     source.address.split("-")[1], b.address.split("-")[1])
            self.predictions[geometry(widget)] = plc_profile.single(raw, b.kind, b.device)[1]
            return executor._stamp_unique_clipboard_id(raw)
        source, seed = self.seeds[key]
        plc_type = key[-1]
        frame = self.local_frame(executor, widget, b, plc_type)
        if frame is None:
            return None
        common = dict(seed=seed, device=b.device, seed_address=source.address, address=b.address,
                      security_device=b.security_device, seed_security_address=source.security_address,
                      security_address=b.security_address)
        if b.register_area:
            raw = plc_blob.rebind_register_frame(b.kind, frame, **common, data_format=b.display)
        else:
            raw = plc_blob.rebind_symbolic_frame(b.kind, frame, **common, plc_type=plc_type)
        return executor._stamp_unique_clipboard_id(raw) if raw is not None else None


def _selected_type(table, selected_cell):
    if selected_cell is None:
        return None
    row = selected_cell.BoundingRectangle
    matches = [typ for cell, name, typ in _visible_typed_rows(table)
               if name == selected_cell.Name and cell.BoundingRectangle.top == row.top]
    return matches[0] if len(matches) == 1 else None


def complete_row(bounds, viewport, header):
    # Qt can expose the bottom half-row as onscreen but clicking it leaves Tag empty.
    if not isinstance(getattr(viewport, "top", None), (int, float)) or not isinstance(viewport.bottom, (int, float)):
        return True
    top = max(viewport.top, header.bottom)
    return top <= bounds.top and bounds.bottom <= viewport.bottom


def _visible_typed_rows(table, *, with_path=False):
    children = table.GetChildren()
    viewport = getattr(table, "BoundingRectangle", None)
    headers = {"名称": "name", "名稱": "name", "name": "name", "数据类型": "type",
               "資料類型": "type", "資料型態": "type", "data type": "type"}
    if with_path:
        headers.update({"路径": "path", "路徑": "path", "path": "path"})
    columns = {headers[c.Name.strip().casefold()]: c.BoundingRectangle for c in children
               if c.ControlTypeName == "HeaderControl" and c.Name.strip().casefold() in headers}
    if len(columns) != (3 if with_path else 2):
        return []
    rows = {}
    for c in children:
        if c.ControlTypeName != "DataItemControl" or c.IsOffscreen:
            continue
        bounds = c.BoundingRectangle
        if not complete_row(bounds, viewport, columns["name"]):
            continue
        x, y = (bounds.left + bounds.right) / 2, (bounds.top + bounds.bottom) / 2
        for field, col in columns.items():
            if col.left <= x < col.right:
                rows.setdefault(y, {})[field] = c
                break
    visible = []
    for row in rows.values():
        if len(row) != len(columns):
            continue
        values = (row["name"], row["name"].Name, row["type"].Name.strip().upper())
        if with_path:
            values += (row["path"].Name,)
        visible.append(values)
    return visible


def scope_branches(tree, root):
    """A large tag tree exposes only the roots on its current scroll page."""
    def visible():
        items = [(c, c.Name) for c in tree.GetChildren() if c.ControlTypeName == "TreeItemControl"]
        matches = [c for c, name in items if name == root or name.startswith(root + " (") and name.rstrip().endswith(")")]
        return matches, tuple(n for _, n in items)

    matches, names = visible()
    if matches or not names:
        return matches
    deadline = time.monotonic() + 8
    # Walk to the start, then visit all visible pages. Never send navigation
    # keystrokes to the table: Home there changes the vendor's active directory.
    for scroll, steps in ((tree.WheelUp, 3), (tree.WheelDown, 3)):
        while time.monotonic() < deadline:
            scroll(wheelTimes=steps, interval=.02, waitTime=.1)
            prior = names
            matches, names = visible()
            if matches:
                return matches
            if names == prior:
                break
    return []


def enter_root_row(table, root):
    # The catalog's directory row repeats the exact name in the type column.
    # A scalar child with that name displays its IEC type instead.
    folders = [cell for cell, name, typ in _visible_typed_rows(table) if name == root and typ == root.upper()]
    if len(folders) == 1:
        folders[0].DoubleClick(simulateMove=False, waitTime=.2)


def pick_filtered_tag(executor, picker, selected, confirm, tag, leaf, *, one_page=False):
    """Verify one project-wide result using its distinct parent path and name columns."""
    executor._filter_tag_table(selected, leaf)
    table = picker.TableControl()
    end = time.monotonic() + max(.6, executor.timeout)
    last = None
    while time.monotonic() < end:
        rows = _visible_typed_rows(table, with_path=True)
        if not rows:
            time.sleep(.05)
            continue
        matching = [c for c, name, _, path in rows if name == leaf and path + "." + name == tag]
        if len(matching) > 1:
            return None
        if matching:
            if one_page:
                # An optional bulk witness must see the whole filtered result,
                # including any repeated full path, before accepting this row.
                keys = [(name, typ, path) for _, name, typ, path in rows]
                for scroll in (table.WheelUp, table.WheelDown):
                    scroll(wheelTimes=2, interval=.015, waitTime=.07)
                    page = _visible_typed_rows(table, with_path=True)
                    if [(name, typ, path) for _, name, typ, path in page] != keys:
                        return None
                matching = [c for c, name, _, path in page if name == leaf and path + "." + name == tag]
            cell = matching[0]
            cell.Click(simulateMove=False, waitTime=.1)
            executor._wait_value(selected, "EditControl", tag)
            return cell if confirm.IsEnabled else None
        if one_page:
            return None
        current = [(name, typ, path) for _, name, typ, path in rows]
        if current == last:
            break
        last = current
        table.WheelDown(wheelTimes=3, interval=.02, waitTime=.12)
    return None


def scan_direct_tags(executor, picker, selected, confirm, root, requested):
    """Read direct children on the current editor's virtualized pages under one root."""
    wanted = dict(requested)
    found = {}
    branches = scope_branches(picker.TreeControl(), root)
    if len(branches) != 1:
        return found
    executor._filter_tag_table(selected, "")
    branches[0].Click(simulateMove=False, waitTime=.25)
    table = picker.TableControl()
    # Some project roots first bring their own directory row into view.
    # Opening that row shows its direct children, including short duplicate names.
    enter_root_row(table, root)
    deadline = time.monotonic() + max(8, min(60, 5 + len(wanted) * 1.2))
    prior = None
    while wanted and time.monotonic() < deadline:
        try:
            rows = _visible_typed_rows(table)
        except (COMError, OSError, RuntimeError, ValueError):
            break
        names = tuple((name, typ) for _, name, typ in rows)
        if not names or names == prior:
            break
        for cell, name, typ in rows:
            tag = wanted.get(name)
            if not tag:
                continue
            try:
                cell.Click(simulateMove=False, waitTime=.07)
                matches = confirm.IsEnabled and read_value(selected, "EditControl")[0] == tag
                settle = time.monotonic() + .25
                while not matches and time.monotonic() < settle:
                    time.sleep(.03)
                    matches = confirm.IsEnabled and read_value(selected, "EditControl")[0] == tag
            except (COMError, OSError, RuntimeError, ValueError):
                continue
            if matches:
                found[tag] = (cell, typ)
                del wanted[name]
                if not wanted:
                    break
        if wanted:
            prior = names
            try:
                table.WheelDown(wheelTimes=3, interval=.02, waitTime=.12)
            except (COMError, OSError, RuntimeError, ValueError):
                break
    return found


def witness_picker(executor, batch, device, picker, selected, confirm, primary, cell):
    table = picker.TableControl()
    def record(tag, name_cell):
        if confirm.IsEnabled and read_value(selected, "EditControl")[0] == tag:
            typ = _selected_type(table, name_cell)
            if typ:
                batch.types[device, tag] = typ

    try:
        record(primary, cell)
    except (COMError, OSError, RuntimeError, ValueError):
        return
    scope = (batch.current.group, batch.security_page, device)
    tags = [tag for tag in batch.pending_tags(device, primary) if (*scope, tag) not in batch.inspected]
    if not tags:
        return
    directories, other = {}, []
    for tag in tags:
        parts = re.fullmatch(r'([^."\[\]]+)\.([^."\[\]]+)', tag)
        if parts and len(tags) > 2:
            directories.setdefault(parts[1], {})[parts[2]] = tag
        else:
            other.append(tag)
    try:
        for root, requested in directories.items():
            batch.inspected.update((*scope, tag) for tag in requested.values())
            try:
                matches = scan_direct_tags(executor, picker, selected, confirm, root, requested)
            except (COMError, OSError, RuntimeError, ValueError):
                matches = {}
            for tag, (_, typ) in matches.items():
                batch.types[device, tag] = typ
            for leaf, tag in requested.items():
                if tag in matches:
                    continue
                try:
                    exact = pick_filtered_tag(executor, picker, selected, confirm, tag, leaf, one_page=True)
                    if exact is not None:
                        record(tag, exact)
                except (COMError, OSError, RuntimeError, ValueError):
                    continue
        for tag in other:
            batch.inspected.add((*scope, tag))
            try:
                executor._filter_tag_table(selected, "")
                record(tag, executor._pick_tag_path(picker, selected, tag))
            except (COMError, OSError, RuntimeError, ValueError):
                continue
    finally:
        executor._filter_tag_table(selected, "")
        executor._pick_tag_path(picker, selected, primary)
