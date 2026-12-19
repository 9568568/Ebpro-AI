"""Plan external HMI pages or the explicit four-page demo."""
from decimal import Decimal
import re
import unicodedata

from .asset_themes import get_theme
from .hmi_blocks import _button, _fit, _plate, _text, _widget, expand_hmi_blocks
from .numeric_blob import DECIMAL_DISPLAY_FORMATS, INTEGER_DIGITS, integer_display_slots, numeric_preview
from .plc_tags import bind_plc_tags, tag_access


_THEME = get_theme("dark_hmi")
_PAGES = (("overview", "设备总览"), ("manual", "手动控制"), ("settings", "参数设定"),
          ("history", "趋势与报警"))


def _matches(point, chinese, english):
    source = unicodedata.normalize("NFKC", point["name"] + " " + point.get("comment", ""))
    source = re.sub(r"([A-Z])([A-Z][a-z])", r"\1 \2", source)
    source = re.sub(r"([a-z])([A-Z])", r"\1 \2", source)
    return any(word in source for word in chinese.split()) or bool(
        set(re.findall(r"[a-z]+", source.casefold())).intersection(english.split()))


def _roles(points):
    buckets = {key: [] for key in ("metrics", "status", "commands", "parameters", "alarms")}
    for point in points:
        access = tag_access(point)
        if point["kind"] == "word":
            setting = _matches(point, "设定 设置 目标 上限 下限 延时 延迟 阈值 给定",
                               "sp sv setpoint setpoints set target limit limits delay threshold preset setting")
            role = "parameters" if access == "write_only" or setting and access != "read_only" else "metrics"
        elif point["kind"] == "bit":
            alarm = _matches(point, "报警 告警 故障 警报 超限 急停", "alarm fault error trip estop emergency")
            command = _matches(point, "启动 停止 启停 复位 手动 阀 泵 电机 命令 开关",
                               "start stop reset cmd command manual valve pump motor switch open close")
            feedback = _matches(point, "反馈 状态 就绪 运行中 到位",
                                "feedback fb ready status running active signal")
            if alarm:
                if access == "write_only":
                    continue
                role = "alarms"
            elif access != "read_only" and (access == "write_only" or command and not feedback):
                role = "commands"
            else:
                role = "status"
        else:
            continue
        buckets[role].append(point)
    # Prefer named process measurements over unrelated counters; maintain file
    # order between equally strong candidates so channel one is reproducible.
    buckets["metrics"].sort(key=lambda p: not _matches(
        p, "实时 实测 温度 压力 流量 液位 浓度 转速 电流",
        "pv actual measured temperature temp pressure flow level speed current"))
    return buckets


def _label(point):
    comment = " ".join(point.get("comment", "").split())
    return comment if 0 < len(comment) <= 22 else point["name"]


def _short(text, maximum):
    return text if len(text) <= maximum else text[:maximum - 1] + "…"


def _caption(box, text, color=None, size=14):
    return _text(box, _short(text, 90), color or _THEME.primary, size)


def _bound(widget, point):
    return dict(widget, tag=point["name"], description=point["name"])


def _chrome(index, numbers, table, status):
    name = _PAGES[index][1]
    header = dict(type="header_bar", x=0, y=0, width=1024, height=64,
                  title=name, subtitle=_short(table["name"], 48),
                  status_label=_short(_label(status), 4) if status else "状态")
    widgets = expand_hmi_blocks([header], theme="dark_hmi")
    lamp = next(w for w in widgets if w["type"] == "bit_lamp")
    if status:
        lamp.pop("address")
        lamp.update(tag=status["name"], description=status["name"])
        lamp["blob_properties"].update(image="none", label_color=_THEME.secondary,
                                       label_color_state_1="#5BE7AC")
    else:
        widgets.remove(lamp)
    nav = dict(type="nav_bar", x=0, y=544, width=1024, height=56, active=index,
               items=[dict(label=title, window_no=n) for (_, title), n in zip(_PAGES, numbers)])
    widgets.extend(expand_hmi_blocks([nav], theme="dark_hmi"))
    return widgets


def _limit(points, n, section, warnings):
    if len(points) > n:
        warnings.append(f"{section}可显示 {n} 项，未排入本页：" + "、".join(p["name"] for p in points[n:]))
    return points[:n]


def _numeric(box, point, editable, size, warnings):
    fmt = point["data_type"]
    places = point.get("decimals", 1 if fmt == "32-bit Float" else 0)
    if fmt == "32-bit Float":
        # A float has no fixed decimal-point position. Use the supplied process
        # range when known; otherwise keep room for a signed six-digit reading.
        limits = [point[k] for k in ("min", "max") if k in point]
        digits = max((integer_display_slots(v, 0) for v in limits), default=7)
    else:
        lower, upper = DECIMAL_DISPLAY_FORMATS[fmt]
        scale = 10 ** places
        values = [Decimal(str(point[k])) * scale if k in point else default
                  for k, default in (("min", lower), ("max", upper))]
        digits = max(integer_display_slots(v, places) for v in values)
    if digits > max(INTEGER_DIGITS):
        warnings.append(f"点位「{point['name']}」的完整量程需要 {digits} 位，数值框最多显示 8 位整数。")
        digits = max(INTEGER_DIGITS)
    props = dict(data_format=fmt, integer_digits=digits, decimal_places=places, input_enabled=editable,
                 horizontal_position="left", vertical_position="center", font_family="Arial",
                 font_color=_THEME.primary if editable else _THEME.clock, use_vector=False,
                 draw_interior=editable, draw_frame=editable)
    if editable:
        props.update(interior_color=_THEME.preview, frame_color=_THEME.edge)
    preview, font, _ = numeric_preview(props)
    props["font_size"] = _fit(preview, font, box, size, padding=6)
    return _bound(_widget("numeric", box, **props), point)


def _state(box, point, is_alarm=False):
    x, y, w, h = box
    return [_plate(box, _THEME, radius=8),
            _caption((x + 12, y + 4, w - 78, h - 8), _short(_label(point), 15), size=14),
            _bound(_widget("bit_lamp", (x + w - 61, y + 4, 53, h - 8), label="OFF", image="none",
                           label_font="黑体", label_size=16, label_state_1="ON",
                           label_color=_THEME.secondary, label_color_state_1="#FFA69B" if is_alarm else "#5BE7AC"), point)]


def _overview(roles, states, warnings):
    widgets = [_caption((20, 75, 490, 30), "过程量", size=16)]
    metrics = _limit(roles["metrics"], 6, "总览指标区", warnings)
    for i, point in enumerate(metrics):
        x, y, w = 20 + i % 3 * 332, 111 + i // 3 * 111, 320
        unit = _short(point.get("unit", ""), 12)
        widgets.extend([_plate((x, y, w, 100), _THEME, radius=8),
                        _caption((x + 14, y + 6, w - 28, 30), _short(_label(point), 28), _THEME.secondary),
                        _numeric((x + 13, y + 38, w - (100 if unit else 27), 51), point, False, 28, warnings)])
        if unit:
            widgets.append(_caption((x + w - 78, y + 40, 64, 49), unit, _THEME.secondary, 13))
    if not metrics:
        widgets.append(_caption((32, 120, 700, 44), "暂无可读取的模拟量", _THEME.secondary))
    widgets.append(_caption((20, 342, 490, 32), "运行状态", size=16))
    states = _limit(states, 8, "总览状态区", warnings)
    alarm_names = {p["name"] for p in roles["alarms"]}
    for i, point in enumerate(states):
        widgets.extend(_state((20 + i % 4 * 249, 384 + i // 4 * 72, 237, 62),
                              point, point["name"] in alarm_names))
    if not states:
        widgets.append(_caption((32, 389, 700, 44), "暂无可读取的状态位", _THEME.secondary))
    return widgets


def _empty(message, table):
    count = len(table["tags"])
    bits = sum(p["kind"] == "bit" for p in table["tags"])
    return [_plate((20, 115, 984, 170), _THEME, radius=8),
            _caption((44, 135, 906, 44), message, size=20),
            _caption((44, 194, 906, 34), f"当前点表共 {count} 点，其中 {bits} 个位点。", _THEME.secondary)]


def _manual(table, roles, warnings):
    available = _limit(roles["commands"], 12, "手动控制页", warnings)
    if not available:
        return _empty("暂无可用的手动控制点", table)
    widgets = [_caption((20, 75, 490, 30), "控制点", size=16)]
    for i, point in enumerate(available):
        x, y = 20 + i % 3 * 332, 111 + i // 3 * 104
        momentary = _matches(point, "启动 停止 启停 启泵 停泵 复位", "start stop reset")
        box = (x + 12, y + 5, 296, 46)
        btn = _button("bit_switch", box, _short(_label(point), 22), _THEME,
                      mode="复归型" if momentary else "切换开关")
        widgets.extend([_plate((x, y, 320, 93), _THEME, radius=8), _bound(btn, point),
                        _caption((x + 16, y + 56, 286, 29), point["address"], _THEME.secondary, 12)])
    return widgets


def _settings(table, roles, warnings):
    available = _limit(roles["parameters"], 10, "参数设定页", warnings)
    if not available:
        return _empty("暂无可写的设定参数", table)
    widgets = [_caption((20, 75, 490, 30), "设定值", size=16)]
    for i, point in enumerate(available):
        x, y = 20 + i % 2 * 498, 110 + i // 2 * 84
        w = 486
        widgets.extend([_plate((x, y, w, 75), _THEME, radius=8),
                        _caption((x + 14, y + 4, 220, 33), _short(_label(point), 22), size=16),
                        _numeric((x + 244, y + 11, 164, 51), point, True, 18, warnings)])
        limits = [str(point[k]) for k in ("min", "max") if k in point]
        if len(limits) == 2:
            detail = " ~ ".join(limits)
        elif limits:
            detail = ("下限 " if "min" in point else "上限 ") + limits[0]
        else:
            detail = point["address"]
        widgets.append(_caption((x + 14, y + 38, 220, 30), detail, _THEME.secondary, 12))
        if unit := point.get("unit"):
            widgets.append(_caption((x + 415, y + 11, 62, 51), _short(unit, 12), _THEME.secondary, 12))
    return widgets


def _history(roles):
    widgets = [_plate((20, 82, 553, 443), _THEME, radius=8), _plate((585, 82, 419, 443), _THEME, radius=8),
               _caption((36, 90, 513, 36), "实时趋势", size=17),
               _caption((601, 90, 380, 36), "事件报警", size=17)]
    if roles["metrics"]:
        point = roles["metrics"][0]
        widgets.append(_caption((36, 134, 512, 31), _short(_label(point), 34), _THEME.secondary))
        low, high = point.get("min", 0), point.get("max", 100)
        if low >= high:
            low, high = min(0, low - 1), max(100, high + 1)
        trend = _widget("trend_display", (36, 177, 521, 331), sampling_index=1, x_axis_mode="pixel",
                        distance=24, channel_1_width=2, channel_1_min=low, channel_1_max=high,
                        show_scroll_buttons=False, show_date=False, show_grid=True, use_vector=False, transparent=True)
        trend["description"] = point["name"]
        widgets.append(trend)
    else:
        widgets.append(_caption((36, 184, 513, 40), "暂无可取样的模拟量", _THEME.secondary))
    if roles["alarms"]:
        # The default event text is black. Preserve event definitions when reusing a table.
        widgets.append(_widget("alarm_table", (601, 142, 387, 365), font_size=16, sort_order="逆序",
                               use_vector=False, transparent=False, draw_interior=True))
    else:
        widgets.append(_caption((601, 184, 380, 40), "点表未配置报警位", _THEME.secondary))
    return widgets


def _demo_project(table, start_window_no=10):
    """以点表顺序规划四页，保留点位绑定、未展示项和原始页编号。"""
    if type(start_window_no) is not int or not 10 <= start_window_no <= 1996:
        raise ValueError("四页起始窗口编号须为 10–1996。")
    points = table["tags"]
    roles = _roles(points)
    warnings, pages, bindings = [], [], []
    numbers = list(range(start_window_no, start_window_no + 4))
    states = roles["status"] + roles["alarms"]
    unsupported = [p["name"] for p in states if not p["weintek_address"].startswith("LB-")]
    if unsupported:
        warnings.append("当前状态灯支持 LB 位地址，未生成下列指示灯：" + "、".join(unsupported))
    states = [p for p in states if p["weintek_address"].startswith("LB-")]
    strings = [p["name"] for p in points if p["kind"] == "string"]
    if strings:
        warnings.append("四页布局未设置字符串区，以下点位保留在点表中：" + "、".join(strings))
    used_names = {p["name"] for group in roles.values() for p in group}
    unreadable = [p["name"] for p in points if p["kind"] == "bit" and p["name"] not in used_names]
    if unreadable:
        warnings.append("只写报警位无法读取触发状态，未生成报警：" + "、".join(unreadable))
    state_names = {p["name"] for p in roles["status"]}
    status = next((p for p in states if p["name"] in state_names), None)
    bodies = (_overview(roles, states, warnings), _manual(table, roles, warnings),
              _settings(table, roles, warnings), _history(roles))
    for i, ((role, name), body) in enumerate(zip(_PAGES, bodies)):
        items = _chrome(i, numbers, table, status) + body
        # Subsystem records use the demo mapping. Keep all four pages on the
        # same addresses, including when a point also has an external device.
        bound = bind_plc_tags(items, table=table, local_demo=True)
        pages.append(dict(role=role, name=name, window_no=numbers[i], background_color=_THEME.preview,
                          widgets=bound["widgets"]))
        bindings.extend(dict(item, window_no=numbers[i]) for item in bound["tag_bindings"])
    return dict(pages=pages, roles=roles, warnings=warnings, tag_bindings=bindings)


def _external_role(p):
    """An inferred label alone can never authorize an input."""
    if p["kind"] not in {"bit", "word"}:
        raise ValueError("暂不支持此外部控件类型")
    if p.get("access") == "write_only":
        raise ValueError("只写点无法核实反馈，禁止自动生成控制控件")
    if p.get("mode") and p["kind"] != "bit":
        raise ValueError("非位点不能设置开关动作")
    if p["kind"] == "bit" and p.get("mode"):
        if p["mode"] not in {"复归型", "切换开关"} or p.get("access") != "read_write":
            raise ValueError("开关必须明确 RW 与复归型或切换开关动作")
        return "commands"
    role = next((k for k, bucket in _roles([p]).items() if bucket), None)
    if role == "commands":
        raise ValueError("控制意图不明确，须显式填写 RW 和开关动作")
    if role == "parameters":
        if (p.get("access") != "read_write" or "min" not in p or "max" not in p
                or p["min"] >= p["max"]):
            raise ValueError("设定值须明确 RW 及有效上下限")
    return role


def _external_control(point, role, box, profiles=()):
    widget = dict(zip(("x", "y", "width", "height"), box))
    widget.update(device=point["device"], address=point["resolved_address"])
    if role in {"metrics", "parameters"}:
        editable = role == "parameters"
        fmt = {"1952": point["data_type"]}
        if "decimals" in point:
            fmt["1197"] = str(point["decimals"])
        if editable:
            fmt.update({"1200": str(point["min"]), "1203": str(point["max"])})
        widget.update(type="numeric", properties={"格式": fmt, "一般属性": {"1206": editable}})
    elif role == "commands":
        widget.update(type="bit_switch", properties={"一般属性": {"1151": point["mode"]}})
        # The caption above each cell already identifies the command. A
        # second embedded label would change the qualified switch style.
        from .plc_profile import match
        if not match(widget, [p for p in profiles if p["driver"] == point.get("driver")]):
            widget["label"] = _short(_label(point), 10)
    else:
        widget["type"] = "bit_lamp"
    return widget


def plan_tag_project(table, start_window_no=10, *, binding_mode="external_pages_only",
                     devices=None, target_device=None, connections=None, width=1024, height=600,
                     reserved=()):
    """Allocate only free slots. Every row has a binding or a blocking diagnostic."""
    from .plc_project import resolve_table
    if binding_mode == "local_demo":
        return _demo_project(table, start_window_no)
    if binding_mode != "external_pages_only":
        raise ValueError("未知点表生成模式")
    if type(start_window_no) is not int or not 10 <= start_window_no <= 1999:
        raise ValueError("新增页起始编号须为 10–1999")
    if type(width) is not int or type(height) is not int or width < 480 or height < 272:
        raise ValueError("需要可验证的屏幕尺寸，最小 480×272")
    points, blockers = resolve_table(table, devices or {}, target_device, connections)
    roles = {"metrics": "实时数值", "status": "运行状态", "commands": "手动控制",
             "parameters": "参数设定", "alarms": "报警状态"}
    groups = {}
    destinations = []
    for point in points:
        entry = dict(row=point["row"], tag_name=point["name"], device=point.get("device"),
                     plc_address=point["original_address"], address=point.get("resolved_address"),
                     window_no=None, canvas_index=None, control=None)
        destinations.append(entry)
        try:
            role = _external_role(point)
        except ValueError as exc:
            blockers.append(f"点位 {point['row']}「{point['name']}」{exc}")
            continue
        if not entry["address"]:
            # Blocked previews show original text, never a calculated local address.
            point["resolved_address"] = point["original_address"]
            point["device"] = point.get("device") or "待匹配设备"
            entry["preview_only"] = True
        groups.setdefault(point["device"], {}).setdefault(role, []).append(point)

    cols = min(6, max(1, (width-24)//300))
    rows = min(16, (height-120)//82)
    capacity = cols * rows
    chunks = [(device, role, group[i:i+capacity]) for device, by_role in groups.items()
              for role in roles for group in [by_role.get(role, ())]
              for i in range(0, len(group), capacity)]
    excluded = set(reserved)
    numbers = [n for n in range(start_window_no, 2000) if n not in excluded][:len(chunks)]
    if len(numbers) != len(chunks):
        raise ValueError(f"新增页容量不足，需 {len(chunks)} 页，只有 {len(numbers)} 个可用页号")
    pages = []
    from .plc_driver_registry import checked_profiles
    profiles, _ = checked_profiles()
    cell = (width-24)//cols
    for index, (device, role, group) in enumerate(chunks):
        number = numbers[index]
        title = f"{_short(device, 16)} · {roles[role]}  {index+1}/{len(numbers)}"
        widgets = [_caption((16, 10, width-32, 36), title, size=18)]
        for pos, point in enumerate(group):
            x, y = 12 + pos % cols * cell, 56 + pos // cols * 82
            label = _label(point)
            if point.get("unit"):
                label += "  " + point["unit"]
            widgets.extend([_plate((x, y, cell-8, 28), _THEME, radius=8),
                            _caption((x+8, y+3, cell-24, 24), _short(label, 19), size=14),
                            _caption((x+8, y+33, cell-176, 32), _short(point["resolved_address"], 12), size=12)])
            control = _external_control(point, role, (x+cell-162, y+30, 144, 39), profiles)
            # Address/type/access were validated against the selected driver
            # in resolve_table. A missing profile only prevents acceleration.
            widgets.append(control)
            destinations[point["row"]-1].update(window_no=number, canvas_index=len(widgets),
                                                control=control["type"], role=role)
        for slot, (label, other) in enumerate((("上一页", index-1), ("首页", 0), ("下一页", index+1))):
            if 0 <= other < len(numbers) and index != other and not (index == 1 and slot == 1):
                widgets.append(_button("function_key", (16+slot*144, height-54, 128, 42),
                                       label, _THEME, mode="切换基本窗口", window_no=numbers[other]))
        pages.append(dict(name=f"PLC {number} {roles[role]}", window_no=number, widgets=widgets,
                          width=width, height=height, background_color=_THEME.preview))
    return dict(pages=pages, first_window_no=numbers[0] if numbers else None, tag_bindings=destinations,
                blockers=blockers, warnings=[], binding_mode=binding_mode)
