"""Shared HMI catalog and workspace favorites."""
from __future__ import annotations

from copy import deepcopy
import base64
import hashlib
from functools import lru_cache
import os
from pathlib import Path
import re
import threading
import math
from uuid import uuid4

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPainterPath, QPen, QRawFont, QTransform

from .hmi_blocks import _mode_button
from .hmi_ui_art import render_face
from .button_art import render_button_pair
from .asset_providers import (
    BuiltinProvider, LocalPackProvider, Pack, read_json, search_text, write_json,
)
from .ebpro_assets import clipboard_digest, pixel_digest
from .asset_themes import DEFAULT_THEME, THEMES, get_theme
from .ebpro_canvas_reader import read_active_canvas
from .ebpro_executor import BLOB_ENCODERS
from .runtime_paths import asset_inbox


CATEGORIES = ("导航", "按钮", "输入", "指示灯", "组合控件", "我的收藏")
_LEGACY = {"复合卡片": "组合控件", "常用控件": "组合控件", "工业设备": "指示灯",
           "组合块": "组合控件", "自定义": "我的收藏"}
PLACEMENT_FIELDS = ("type", "x", "y", "width", "height", "address", "label", "mode", "description",
                    "blob_properties")
_ITEM_ID = re.compile(r"[a-z][a-z0-9_-]{0,79}")
_CATALOG_LOCK = threading.Lock()
_DRAWING = {"rectangle", "ellipse", "line", "polygon"}


def _widget(kind, x, y, width, height, *, label=None, address=None, mode=None, **props):
    item = dict(type=kind, x=x, y=y, width=width, height=height, blob_properties=props)
    item.update({key: value for key, value in dict(label=label, address=address, mode=mode).items()
                 if value is not None})
    return item


def _entry(ident, name, group, widgets, *tags):
    return dict(id=ident, name=name, category=group, tags=list(tags), widgets=widgets,
                width=max(w["x"] + w["width"] for w in widgets),
                height=max(w["y"] + w["height"] for w in widgets),
                badge=widgets[0]["type"] if len(widgets) == 1 else "原生组合")


def _text(label, x, y, width, height, color, size=14):
    return _widget("text", x, y, width, height, label=label, font="黑体",
                   font_size=size, color=color)


def _plate(x, y, width, height, fill, edge, radius=4):
    return _widget("rectangle", x, y, width, height, fill_color=fill, border_color=edge,
                   border_width=1, corner_radius=radius)


def _line(x, y, width, height, color):
    return _widget("line", x, y, width, height, line_color=color,
                   line_width=min(width, height))


def _face(kind, ident, x, y, w, h, address=None, label=None, **props):
    widget = _widget(kind, x, y, w, h, address=address, label=label, **props)
    widget["skin_recipe"] = ("art", ident)
    return widget


def _number(x, y, w, h, address, p, *, digits=4, decimals=0, editable=False, size=18):
    return _widget("numeric", x, y, w, h, address=address, input_enabled=editable,
                   integer_digits=digits, decimal_places=decimals, font_color=p.primary,
                   font_size=size, use_vector=False, draw_interior=False, draw_frame=False)


def _button_props(label, color):
    return dict(label_font="黑体", label_size=16, label_color=color,
                label_state_1=label, label_color_state_1=color)


def _navigation(p, theme):
    selected, ink = ("#163B53", "#70CFFA") if theme == DEFAULT_THEME else (p.header, p.clock)
    header = [_plate(0,0,510,56,p.card,p.edge,0), _plate(12,12,6,32,p.clock,p.clock,0),
              _text("设备运行监控",30,11,215,34,p.primary,20),
              _face("bit_lamp","indicator",264,14,28,28,"LB-904"),
              _text("运行",298,15,54,28,p.secondary,13),
              _widget("date_time",372,12,126,32,font="Arial",font_size=15,color=p.clock,
                      transparent=True,show_time=True,show_date=False,show_weekday=False),
              _line(0,55,510,1,p.divider)]
    yield _entry("header","标准顶栏","导航",header,"标题","时钟")
    entries = (("top-nav-line","顶部导航 · 亮条"),("top-nav-pill","顶部导航 · 胶囊"),
               ("side-nav","侧边导航"),("segmented-tabs","分段页签"),("bottom-fn-keys","底部功能键组"))
    for ident, name in entries:
        vertical = ident == "side-nav"
        width,height = (180,236) if vertical else (448,56)
        base = p.header if ident == "segmented-tabs" else p.card
        widgets = [_plate(0,0,width,height,base,p.edge)]
        for i,label in enumerate(("总览","设备","趋势","设置")):
            x,y,w,h = (8,8+55*i,164,52) if vertical else (6+109*i,6,106,44)
            if ident == "bottom-fn-keys" or i == 0 and ident != "top-nav-line":
                fill = (p.card if ident == "segmented-tabs" or i else selected)
                widgets.append(_plate(x,y,w,h,fill,p.edge if ident=="segmented-tabs" or i else fill,
                                      12 if ident=="top-nav-pill" else 4))
            if i == 0 and ident in ("side-nav","top-nav-line"):
                widgets.append(_line(x,y if vertical else y+h-3,3 if vertical else w,h if vertical else 3,p.clock))
            widgets.append(_widget("function_key",x,y,w,h,label=label,window_no=10+i,
                                   use_picture=False,use_vector=False, **_button_props(label, ink if not i else p.secondary)))
        yield _entry(ident,name,"导航",widgets,"切页","导航")
    widgets = []
    for i, label in enumerate(("准备","上料","加工","完成")):
        x = i*96
        color = p.clock if i < 2 else p.edge
        if i < 3:
            widgets.append(_line(x+50,18,68,2,p.clock if not i else p.divider))
        widgets += [_widget("ellipse",x+24,4,28,28,filled=True,fill_color=color,border_color=color),
                    _text(label,x+19,39,70,24,p.primary if i<2 else p.secondary)]
    yield _entry("step-bar","工艺步骤条","导航",widgets,"阶段","流程")


def _stepper(p, well, jog):
    address = "LW-930" if jog else "LW-931"
    widgets = [_plate(0,0,228,48,p.card,p.edge),_plate(53,4,122,40,well,p.edge),
               _number(56,6,116,36,address,p,digits=3,editable=not jog)]
    for i,(mode,label) in enumerate((("递减 (JOG-)","<" if jog else "-"),("递加 (JOG+)",">" if jog else "+"))):
        widgets.append(_widget("set_word",i*178+3,4,44,40,address=address,mode=mode,label=label,
                               use_vector=False,use_picture=False,value=1,
                               **({"max_value":999} if i else {"min_value":0}),
                               label_font="Arial",label_size=16,label_color=p.clock))
    return widgets


def _mode_group(p, radio):
    widgets = [_plate(0,0,160 if radio else 318,128 if radio else 52,p.header,p.edge)]
    for i,label in enumerate(("手动","自动","检修")):
        box = (6,4+40*i,148,40) if radio else (5+i*103,5,100,42)
        widgets.append(_plate(*box,p.card,p.edge))
        lamp, command = _mode_button(box, dict(label=label, value=i), p, "LW-935")
        if radio:
            for state in (0, 2):
                lamp["blob_properties"][f"label_state_{state}"] = f"○ {label}"
        widgets.extend((lamp, command))
    return widgets


def _buttons(p, theme, well):
    commands = []
    for i,(ident,name,label,preset,look) in enumerate((
            ("start","启动按钮","启动","green","machined"), ("stop","停止按钮","停止","red","machined"),
            ("reset","描边复位按钮","复位",None,"flat"), ("navigate","页面导航键","返回首页","blue","glass"),
            ("acknowledge","警告确认键","确认","amber","machined"),
            ("primary-btn","主操作键","执行",None,"flat"), ("secondary-btn","次操作键","取消",None,"flat"))):
        nav = ident == "navigate"
        color = ("#062033" if theme != "light_clean" else "#FFFFFF") if ident=="primary-btn" else (
            "#FFFFFF" if preset else p.primary if ident=="secondary-btn" else p.clock)
        button = _face("function_key" if nav else "bit_switch",ident,0,0,126,48,
                       None if nav else f"LB-{900+i}",label,**_button_props(label,color))
        if nav:
            button["blob_properties"]["window_no"] = 10
        if preset:
            button["skin_recipe"] = ("button",ident,preset,look if theme==DEFAULT_THEME else p.look)
        commands.append(button)
        yield _entry(ident,name,"导航" if nav else "按钮",[button],label)
    row = [dict(deepcopy(w), x=i*134) for i,w in enumerate(commands[:3])]
    row[1]["skin_recipe"] = ("art","stop-outline")
    row[1]["blob_properties"].update(label_color="#F87171",label_color_state_1="#F87171")
    yield _entry("operator-row","三键启停操作条","按钮",row,"运行","复位")
    for i,(ident,name) in enumerate((("pilot-btn-green","绿色带灯按钮"),("pilot-btn-red","红色带灯按钮"),
                                    ("estop-btn","急停按钮"))):
        yield _entry(ident,name,"按钮",[_face("bit_switch",ident,0,0,64,64,f"LB-{920+i}")],name)
    yield _entry("mode-switch-group","模式切换","按钮",_mode_group(p,False),"手动","自动","检修")
    yield _entry("jog-stepper","点动调节","按钮",_stepper(p,well,True),"点动")


def _inputs(p, well):
    yield _entry("numeric","数值输入框","输入",[_plate(0,0,246,52,well,p.edge),
                 _text("设定",12,13,54,26,p.secondary),_number(69,6,110,40,"LW-940",p,decimals=1,editable=True),
                 _text("kPa",190,14,48,24,p.secondary)],"数值","读数")
    yield _entry("number-stepper","数值调节器","输入",_stepper(p,well,False),"步进")
    field = dict(use_vector=False,draw_interior=True,draw_frame=True,interior_color=well,
                 frame_color=p.edge,font_color=p.primary,font_family="黑体")
    yield _entry("text-input","文本输入框","输入",[_widget("ascii",0,0,236,46,address="LW-950",
                 word_count=8,input_enabled=True,**field)],"字符")
    yield _entry("dropdown-select","下拉选择","输入",[_widget("option_list",0,0,236,46,address="LW-960",
                 mode="下拉式选单",options=["连续运行","单步运行","维护模式"],background_color=well,
                 selection_color=p.clock,**field)],"选项")
    yield _entry("slider-h","水平滑块","输入",[_widget("slider",0,0,181,40,address="LW-965",
                 fill_color=p.clock,track_color=p.edge,knob_color=p.primary,use_vector=False),
                 _number(190,0,70,40,"LW-965",p,digits=3)],"调节")
    yield _entry("toggle-switch","滑动开关","输入",[_face("bit_switch","toggle-switch",0,0,72,38,"LB-930",
                 mode="切换开关")],"开关")
    checks = []
    for i,label in enumerate(("声响提示","状态记录","故障联报")):
        checks += [_face("bit_switch","checkbox",0,i*40,40,38,f"LB-{932+i}",mode="切换开关"),
                   _text(label,48,i*40+6,114,26,p.primary)]
    yield _entry("checkbox-group","复选框组","输入",checks,"勾选")
    yield _entry("radio-group","单选模式组","输入",_mode_group(p,True),"互斥")


def _lamps():
    for i,(ident,name,tags) in enumerate((
            ("indicator","双态指示灯","运行 绿色"),("status","圆形状态灯","状态 绿色"),
            ("lamp-red","告警指示灯","告警 红色"),("lamp-amber","预警指示灯","预警 琥珀"),
            ("ring-lamp","光环指示灯","状态 环形"),("pill-status","运行状态牌","状态 胶囊"),
            ("pump","离心水泵","泵 管路"),("valve","电动阀门","阀门 管路"),("tank","储液罐","槽罐 液位"),
            ("fan","工业风机","通风 风机"),("motor","驱动电机","电机 驱动"))):
        if ident=="pill-status":
            lamp=_face("bit_lamp",ident,0,0,128,38,"LB-950","待机",**_button_props("运行","#8DA2B8"))
            lamp["blob_properties"].update(label_padding_left=22,label_color_state_1="#2BAF7F")
        else:
            lamp=_face("bit_lamp",ident,0,0,72,72,f"LB-{940+i}")
        yield _entry(ident,name,"指示灯",[lamp],*tags.split())


def _composites(p, well):
    for ident,label,unit,digits,decimals,address in (
            ("temperature","温度","℃",2,1,"LW-900"),("pressure","压力","MPa",1,2,"LW-901")):
        yield _entry(ident,f"KPI {label}卡片","组合控件",[_plate(0,0,216,106,p.card,p.edge,8),
                     _text(label,16,12,72,24,p.secondary),_number(16,43,110,45,address,p,digits=digits,
                     decimals=decimals,size=26),_text(unit,139,55,62,25,p.secondary,15)],"KPI",label,unit)
    def panel(w,h,title):
        return [_plate(0,0,w,h,p.card,p.edge,8),_plate(12,11,4,20,p.clock,p.clock,0),
                _text(title,24,8,w-40,28,p.primary,15),_line(12,42,w-24,1,p.divider)]
    yield _entry("white-card","区块分组卡片","组合控件",panel(240,132,"设备信息"),"底板","圆角")
    yield _entry("device-card","设备运行卡片","组合控件",panel(280,154,"循环水泵") + [
        _face("bit_lamp","pump",14,57,76,76,"LB-960"),_face("bit_lamp","indicator",231,6,31,31,"LB-960"),
        _text("流量",98,53,54,28,p.secondary),_number(154,48,102,37,"LW-970",p,decimals=1),
        _text("扬程",98,101,54,28,p.secondary),_number(154,96,102,37,"LW-971",p,decimals=1)],"水泵")
    yield _entry("switch-card","开关控制卡片","组合控件",panel(280,112,"自动联锁") + [
        _text("联锁使能",16,64,132,28,p.secondary),_face("bit_switch","toggle-switch",190,54,72,38,
        "LB-961",mode="切换开关")],"联锁")
    form = panel(300,206,"工艺参数")
    interlock = panel(240,178,"启动条件")
    for i,(label,unit) in enumerate((("温度","℃"),("压力","kPa"),("延时","s"))):
        y=49+51*i
        form += [_text(label,16,y+6,75,27,p.secondary),_plate(95,y,141,39,well,p.edge),
                 _number(99,y+1,132,37,f"LW-{980+i}",p,digits=3,decimals=1,editable=True),
                 _text(unit,245,y+7,48,27,p.secondary)]
        if i<2:
            form.append(_line(14,y+45,272,1,p.divider))
        interlock += [_face("bit_lamp","status",14,48+i*40,31,31,f"LB-{965+i}"),
                      _text(("防护门关闭","气源压力正常","润滑就绪")[i],56,52+i*40,172,26,p.primary)]
    yield _entry("param-form-card","参数表单卡片","组合控件",form,"设定")
    yield _entry("interlock-panel","启动条件卡片","组合控件",interlock,"联锁")
    yield _entry("alarm-banner","报警横幅","组合控件",[_plate(0,0,370,46,"#361F29","#79434E",4),
                 _plate(0,6,4,34,"#F87171","#F87171",0),_widget("alarm_display",14,4,346,38,
                 transparent=True,use_vector=False)],"告警")
    for kind,label,w,h,props in (
            ("bar_graph","进度棒图",196,32,dict(direction="往右移动",use_vector=False,foreground_color=p.clock,
                                           background_color=p.card,frame_color=p.edge)),
            ("meter","仪表",144,144,dict(use_picture=False,scale_color=p.primary,needle_color=p.clock,needle_frame_color=p.clock)),
            ("trend_display","趋势曲线",300,163,dict(show_grid=True,use_vector=False)),
            ("alarm_table","报警显示表",300,164,dict(transparent=True,use_vector=False)),
            ("table","数据表格",300,162,dict(border_color=p.edge,grid_color=p.divider)),
            ("flow_block","管道流动块",190,40,dict(foreground_color=p.clock,background_color=p.header))):
        controls = [_widget(kind,0,0,w,h,**props)]
        if kind in {"alarm_table","trend_display"}:
            controls.insert(0,_plate(0,0,w,h,p.card,p.edge))
        yield _entry(kind,label,"组合控件",controls,label)


@lru_cache(maxsize=len(THEMES))
def _preset_catalog(theme):
    p = get_theme(theme)
    well = "#0A121D" if theme==DEFAULT_THEME else p.header
    return [*_navigation(p,theme), *_buttons(p,theme,well), *_inputs(p,well), *_lamps(), *_composites(p,well)]


def _builtins(theme=DEFAULT_THEME):
    selected = {'header', 'side-nav', 'navigate', 'start', 'stop', 'reset',
                'mode-switch-group', 'operator-row', 'estop-btn', 'numeric',
                'number-stepper', 'text-input', 'dropdown-select', 'toggle-switch',
                'indicator', 'ring-lamp', 'pump', 'valve', 'tank', 'fan', 'motor',
                'temperature', 'pressure', 'white-card', 'param-form-card',
                'interlock-panel', 'bar_graph', 'meter', 'trend_display', 'alarm_table'}
    return deepcopy([item for item in _preset_catalog(theme) if item['id'] in selected])



def _paint_label(painter, rect, label, size, color, fonts):
    if not isinstance(QGuiApplication.instance(), QGuiApplication):
        return
    # QRawFont loads a specific font file for the calling thread. It avoids
    # resolving a QFont through the application-wide font database.
    if size not in fonts:
        folder = Path(os.environ.get("WINDIR") or os.environ.get("SystemRoot", "")) / "Fonts"
        for file in ("msyh.ttc", "segoeui.ttf", "simhei.ttf", "arial.ttf"):
            font = QRawFont(str(folder / file), float(size) * 96 / 72)
            if font.isValid():
                fonts[size] = font
                break
        else:
            fonts[size] = None
    font = fonts[size]
    if font is None:
        return
    lines = label.splitlines()
    height = font.ascent() + font.descent()
    baseline = rect.center().y() - height * len(lines) / 2 + font.ascent()
    painter.setPen(QColor(color))
    for line in lines:
        glyphs = font.glyphIndexesForString(line)
        if glyphs:
            positions, width = [], 0.0
            for advance in font.advancesForGlyphIndexes(glyphs):
                positions.append(QPointF(width, 0))
                width += advance.x()
            outline = QPainterPath()
            for glyph, position in zip(glyphs, positions):
                key = ('outline', size, glyph)
                if key not in fonts:
                    fonts[key] = font.pathForGlyph(glyph)
                transform = QTransform.fromTranslate(rect.center().x() - width / 2 + position.x(), baseline)
                outline.addPath(transform.map(fonts[key]))
            painter.fillPath(outline, QColor(color))
        baseline += height


class AssetLibrary:
    def __init__(self, inbox: Path | None = None, *, providers=None):
        self.inbox = (Path(inbox) if inbox is not None else asset_inbox()).resolve()
        self.root = self.inbox / "_library"
        self.builtin = BuiltinProvider(_builtins)
        self.local = LocalPackProvider(self.inbox)
        self.providers = tuple(providers) if providers is not None else (
            self.builtin, self.local,
        )
        self._recent_path = self.root / ".recent.json"
        self._indexed_pictures = {}

    def _relative(self, path):
        return path.relative_to(self.inbox).as_posix()

    def _check_path(self, path):
        if not path.resolve().is_relative_to(self.inbox):
            raise ValueError("素材路径必须位于素材目录内。")
        return path

    def _thumbnail(self, item, fonts, theme):
        name = item["id"] + "-stage7" + item.pop("_preview_suffix", "")
        if not isinstance(QGuiApplication.instance(), QGuiApplication):
            name += "-shapes"
        target = self._check_path(self.root / "_previews" / theme / f"{name}.png")
        if target.is_file():
            return self._relative(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        image = QImage(512, 288, QImage.Format.Format_ARGB32_Premultiplied)
        palette = THEMES[theme]
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.scale(2, 2)
        painter.setClipRect(QRectF(0, 0, 256, 144))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(palette.preview))
        painter.drawRoundedRect(QRectF(0, 0, 256, 144), 10, 10)
        focus_width = min(item['width'], 360)
        scale = min(236 / focus_width, 124 / item["height"], 2.2)
        painter.translate((256 - scale * focus_width) / 2, (144 - scale * item["height"]) / 2)
        painter.scale(scale, scale)
        for widget in item["widgets"]:
            self._paint_widget(painter, widget, fonts, palette)
        painter.end()
        if not image.save(str(target), "PNG"):
            raise RuntimeError("无法保存素材缩略图。")
        return self._relative(target)

    def _paint_widget(self, painter, widget, fonts, palette):
        kind = widget["type"]
        rect = QRectF(*(widget[k] for k in ("x", "y", "width", "height")))
        props = widget.get("blob_properties", {})
        if skins := widget.get("skins"):
            state = "on_png" if kind == "bit_lamp" or "pilot-btn" in skins["on_png"] or "toggle-switch" in skins["on_png"] or ("checkbox" in skins["on_png"] and rect.top() == 0) else "off_png"
            face = re.search(r'-art-(pump|valve|tank|fan|motor|indicator|ring-lamp|estop-btn|toggle-switch)-', skins[state])
            image = (render_face(face[1],widget['width']*3,widget['height']*3,state=='on_png',palette)
                     if face else QImage(str(self.inbox / skins[state])))
            painter.drawImage(rect, image)
        elif kind == "line":
            painter.fillRect(rect, QColor(props.get("line_color", "#73a6c6")))
        elif kind in {"rectangle", "ellipse"}:
            path = QPainterPath()
            radius = props.get("corner_radius", 0)
            if kind == "ellipse":
                path.addEllipse(rect)
            else:
                path.addRoundedRect(rect, radius, radius)
            painter.fillPath(path, QColor(props.get("fill_color", palette.card)))
            if border := props.get("border_color"):
                painter.strokePath(path, QPen(QColor(border), props.get("border_width", 1)))
        elif kind == "meter":
            center, radius = rect.center(), min(rect.width(), rect.height()) * .43
            painter.setBrush(QColor(palette.header))
            painter.setPen(QPen(QColor(palette.edge), 1))
            painter.drawEllipse(center, radius, radius)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            gauge = rect.adjusted(rect.width()*.12, rect.height()*.12, -rect.width()*.12, -rect.height()*.12)
            painter.setPen(QPen(QColor(palette.divider), 6))
            painter.drawArc(gauge, -40*16, 260*16)
            painter.setPen(QPen(QColor(props.get('needle_color', palette.clock)), 6))
            painter.drawArc(gauge, 55*16, 165*16)
            for tick in range(21):
                angle = math.radians(140 + tick*13)
                inner = radius*(.67 if tick%5==0 else .74)
                painter.setPen(QPen(QColor(palette.primary if tick%5==0 else palette.secondary), 1))
                painter.drawLine(center+QPointF(math.cos(angle)*inner,math.sin(angle)*inner),
                                 center+QPointF(math.cos(angle)*radius*.83,math.sin(angle)*radius*.83))
            painter.setPen(QPen(QColor(props.get('needle_color',palette.clock)), 2))
            painter.drawLine(center, center+QPointF(radius*.47,-radius*.5))
            painter.setBrush(QColor(palette.primary))
            painter.drawEllipse(center,3,3)
            _paint_label(painter,QRectF(rect.left(),rect.top()+rect.height()*.7,rect.width(),20),'62.4',12,palette.primary,fonts)
        elif kind == "bar_graph":
            painter.setPen(QPen(QColor(props.get("frame_color", palette.edge)), 1))
            painter.setBrush(QColor(props.get("background_color", palette.card)))
            painter.drawRoundedRect(rect, 4, 4)
            fill = rect.adjusted(2, 2, -2, -2)
            fill.setWidth(fill.width() * .64)
            painter.setBrush(QColor(props.get("foreground_color", palette.secondary)))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(fill, 3, 3)
            _paint_label(painter,rect,'64.2 %',12,palette.primary,fonts)
        elif kind == "slider":
            track = QRectF(rect.left(), rect.center().y() - 3, rect.width(), 6)
            painter.fillRect(track, QColor(props["track_color"]))
            track.setWidth(track.width() * .62)
            painter.fillRect(track, QColor(props["fill_color"]))
            painter.setBrush(QColor(props["knob_color"]))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QPointF(track.right(), track.center().y()), 8, 8)
        elif kind not in {"text", "date_time", "function_key", "set_word", "word_lamp", "alarm_display"}:
            if not props.get("transparent") and props.get("draw_interior") is not False:
                painter.fillRect(rect, QColor(props.get("interior_color", props.get("background_color", palette.card))))
            if props.get("draw_frame") and "frame_color" in props:
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(QColor(props["frame_color"]), 1))
                painter.drawRect(rect)
            if kind == "flow_block":
                painter.setPen(QPen(QColor(props["foreground_color"]), 3))
                for i in range(1, 6):
                    x = rect.left() + i * rect.width()/6
                    y = rect.center().y()
                    painter.drawPolyline([QPointF(x-5,y-6), QPointF(x+1,y), QPointF(x-5,y+6)])
            if kind in {"table", "alarm_table", "trend_display"}:
                painter.setPen(QPen(QColor(props.get("grid_color", palette.divider)), 1))
                for row in range(1, 4):
                    y = rect.top() + rect.height() * row / 4
                    painter.drawLine(int(rect.left() + 8), int(y), int(rect.right() - 8), int(y))
                if kind == "trend_display":
                    for col in range(1,6):
                        x=rect.left()+rect.width()*col/6
                        painter.drawLine(QPointF(x,rect.top()+8),QPointF(x,rect.bottom()-8))
                    curve = QPainterPath()
                    curve.moveTo(rect.left() + 8, rect.bottom() - rect.height() * .28)
                    for x, y in ((.22, .48), (.37, .37), (.52, .65), (.73, .51), (.95, .72)):
                        curve.lineTo(rect.left() + rect.width() * x, rect.bottom() - rect.height() * y)
                    painter.strokePath(curve, QPen(QColor(palette.clock), 3))
                    second = QPainterPath()
                    for i in range(31):
                        x=rect.left()+10+(rect.width()-20)*i/30
                        y=rect.center().y()+math.sin(i*.32)*rect.height()*.14
                        second.moveTo(x,y) if not i else second.lineTo(x,y)
                    painter.strokePath(second,QPen(QColor('#50BFA0'),2))
                    _paint_label(painter,QRectF(rect.left()+12,rect.top()+5,85,22),'实时趋势',12,palette.primary,fonts)
                else:
                    for column in range(1, 4):
                        x = rect.left() + rect.width() * column / 4
                        painter.drawLine(QPointF(x,rect.top()+4), QPointF(x,rect.bottom()-4))
                    for row, values in enumerate((('时间','级别','设备','状态'),('14:32','提示','供料泵','运行'),
                                                   ('14:28','确认','调节阀','就绪'),('14:20','记录','储液罐','正常'))):
                        for col,value in enumerate(values):
                            cell=QRectF(rect.left()+col*rect.width()/4,rect.top()+row*rect.height()/4,
                                        rect.width()/4,rect.height()/4)
                            if row==0:
                                painter.fillRect(cell,QColor(palette.header))
                            _paint_label(painter,cell,value,11,palette.primary if row==0 else palette.secondary,fonts)
        label = widget.get("label")
        label_color = props.get("font_color", props.get("color", props.get("label_color", palette.primary)))
        if kind == "word_lamp":
            active = int(props.get("value_offset") == -1)
            label = props.get(f"label_state_{active}")
            label_color = props.get(f"label_color_{active}", palette.primary)
        elif kind == "bit_lamp":
            label = props.get("label_state_1", label)
            label_color = props.get("label_color_state_1", label_color)
        elif kind == "ascii":
            label = "AX-204"
        elif kind == "option_list":
            label = props.get("options", [""])[0] + "   ﹀"
        elif kind == "alarm_display":
            label, label_color = "设备报警", "#F87171"
        if kind == "numeric":
            digits, decimals = props.get('integer_digits',4), props.get('decimal_places',0)
            label = ('2' if digits==1 else '62' if digits==2 else '128' if digits==3 else '1250')
            if decimals:
                label += '.' + ('4' if decimals==1 else '62' if decimals==2 else '625' if decimals==3 else '6250')
        if kind == "date_time":
            label = "12:30:00"
        if label and isinstance(QGuiApplication.instance(), QGuiApplication):
            _paint_label(painter, rect, label, props.get("font_size", props.get("label_size", 16)),
                         label_color, fonts)

    def _prepare(self, item, fonts, theme):
        if "preview_png" in item:
            return item
        folder = self._check_path(self.root / "_skins" / theme)
        for widget in item["widgets"]:
            recipe = widget.pop("skin_recipe", None)
            if not recipe:
                continue
            style, ident, *options = recipe
            name = f"v6-{style}-{ident}-{widget['width']}x{widget['height']}"
            paths = {key: folder / f"{name}_{suffix}.png" for key, suffix in
                     (("off_png", "off"), ("on_png", "on"))}
            for path in paths.values():
                self._check_path(path)
            if not all(p.is_file() for p in paths.values()):
                folder.mkdir(parents=True, exist_ok=True)
                if style == "button":
                    render_button_pair(widget["width"], widget["height"], color_preset=options[0],
                                       look=options[1], out_dir=folder, name=name, shade=THEMES[theme].button_shade)
                else:
                    for path, enabled in zip(paths.values(), (False, True)):
                        if not render_face(ident, widget["width"], widget["height"], enabled, THEMES[theme]).save(str(path)):
                            raise RuntimeError("无法保存设备图元。")
            widget["skins"] = {key: self._relative(path) for key, path in paths.items()}
        item["preview_png"] = self._thumbnail(item, fonts, theme)
        return item

    @staticmethod
    def _is_saved_widget(widget):
        return (isinstance(widget, dict) and widget.keys() <= set(PLACEMENT_FIELDS)
                and isinstance(widget.get("type"), str) and widget["type"] in BLOB_ENCODERS
                and widget["type"] != "picture" and isinstance(widget.get("blob_properties"), dict)
                and all(type(widget.get(k)) is int and 0 <= widget[k] <= 65535
                        for k in ("x", "y", "width", "height"))
                and widget["width"] > 0 and widget["height"] > 0)

    def _catalog(self, theme):
        items, packs = {}, {}
        for provider in self.providers:
            entries, manifests = provider.catalog(theme)
            for pack in manifests:
                packs.setdefault(pack.pack_id, pack.public())
            for item in entries:
                if item.get("category") in _LEGACY:
                    item = {**item, "category": _LEGACY[item["category"]]}
                if item.get("_saved"):
                    if item.get("clipboard_file"):
                        try:
                            if (item.get("category") not in CATEGORIES
                                    or not isinstance(item.get("widgets"), list)
                                    or not item.get("widgets") or not isinstance(item.get("name"), str)
                                    or any(type(item.get(k)) is not int or not 1 <= item[k] <= 65536 for k in ("width", "height"))):
                                continue
                            item["content_sha256"] = clipboard_digest(self.clipboard_formats(item))
                        except (ValueError, OSError, TypeError, KeyError):
                            continue
                        item.pop("_saved", None)
                        items.setdefault(item["id"], item)
                        continue
                    if item.get("picture_file"):
                        path = self._check_path(self.inbox / item["picture_file"])
                        if not path.is_file() or item.get("category") not in CATEGORIES:
                            continue
                        item.pop("_saved", None)
                        items.setdefault(item["id"], item)
                        continue
                    if (item.get("category") not in CATEGORIES or not isinstance(item.get("name"), str)
                            or not item["name"] or not isinstance(item.get("widgets"), list)
                            or not item["widgets"]
                            or not all(self._is_saved_widget(widget) for widget in item["widgets"])):
                        continue
                    item = {**_entry(item["id"], item["name"], item["category"],
                                     deepcopy(item["widgets"]), "自定义"), "pack_id": item["pack_id"],
                            "_preview_suffix": "-" + item["_saved"]}
                items.setdefault(item["id"], item)
        file_hashes = {item["preview_png"]: item["content_sha256"] for item in items.values()
                       if "preview_revision" in item}
        for item in items.values():
            if item.get("picture_file") in file_hashes:
                item["content_sha256"] = file_hashes[item["picture_file"]]
        managed_images = {item["picture_file"] for item in items.values() if item.get("picture_file")}
        items = {ident: item for ident, item in items.items()
                 if not ("preview_revision" in item and item.get("preview_png") in managed_images)}
        self._indexed_pictures = {ident: item for ident, item in items.items() if "preview_revision" in item}
        packs["recent"] = Pack("recent", "最近用过").public()
        return items, list(packs.values())

    def clipboard_formats(self, item):
        path = self._check_path(self.inbox / item["clipboard_file"])
        document = read_json(path)
        if (not isinstance(document, dict) or document.get("version") != 1
                or not isinstance(document.get("formats"), list) or not document["formats"]):
            raise ValueError("收藏数据不完整，请重新保存。")
        records = []
        for row in document["formats"]:
            data = base64.b64decode(row["data"], validate=True)
            if not row["name"] or hashlib.sha256(data).hexdigest() != row["sha256"]:
                raise ValueError("收藏数据校验失败，请重新保存。")
            records.append((row["name"], data))
        brand = item.get("clipboard_brand","weintek")
        if document.get("brand",brand) != brand:
            raise ValueError("收藏品牌信息不一致，请重新保存。")
        if brand != "weintek":
            raise ValueError("收藏的适用品牌无法识别。")
        if len({name for name, _ in records}) != len(records) or not any(n == "EBClipboardObject" for n, _ in records):
            raise ValueError("收藏控件数据无效。")
        return records

    def list(self, query="", category="", *, pack="", theme=DEFAULT_THEME):
        """Return the full matching list for desktop and existing Python callers."""
        return self.list_page(query, category, pack=pack, theme=theme, limit=None)["items"]

    def list_page(self, query="", category="", *, pack="", theme=DEFAULT_THEME, limit=50, offset=0):
        get_theme(theme)
        category = _LEGACY.get(category, category)
        if category not in ("", "全部", *CATEGORIES):
            raise ValueError("素材分类无效。")
        if (limit is not None and (type(limit) is not int or not 1 <= limit <= 500)
                or type(offset) is not int or offset < 0):
            raise ValueError("素材分页参数无效。")
        terms = query.casefold().split()
        with _CATALOG_LOCK:
            items, packs = self._catalog(theme)
            recents = self.recent_ids()
            if pack == "recent":
                entries = [items[ident] for ident in recents if ident in items]
            elif not pack or any(pack == manifest["pack_id"] for manifest in packs):
                entries = [item for item in items.values() if not pack or pack == item.get("pack_id")]
            else:
                raise ValueError("未找到指定素材包。")
            def matches_query(item):
                searchable = search_text(item)
                return all(term in searchable for term in terms)

            matches = [item for item in entries if (not category or category in ("全部", item["category"]))
                       and (not terms or matches_query(item))]
            fonts = {}
            page = matches[offset:None if limit is None else offset + limit]
            return {"total": len(matches), "items": [self._prepare(item, fonts, theme) for item in page],
                    "packs": packs, "themes": [{"id": key, "name": value.name} for key, value in THEMES.items()],
                    "recent_ids": recents}

    def get(self, item_id, *, theme=DEFAULT_THEME):
        get_theme(theme)
        if not isinstance(item_id, str) or not _ITEM_ID.fullmatch(item_id):
            raise ValueError("素材 ID 无效。")
        with _CATALOG_LOCK:
            if self.providers and self.providers[0] is self.builtin:
                entries = deepcopy(_preset_catalog(theme))
                if item := next((entry for entry in entries if entry["id"] == item_id), None):
                    return self._prepare(item, {}, theme)
            if item := self._indexed_pictures.get(item_id):
                path = self._check_path(self.inbox / item["preview_png"])
                try:
                    stat = path.stat()
                    if [stat.st_mtime_ns, stat.st_size] == item["preview_revision"]:
                        return deepcopy(item)
                except OSError:
                    pass
            items, _ = self._catalog(theme)
            if item := items.get(self._canonical_id(item_id)):
                return self._prepare(item, {}, theme)
        raise ValueError("未找到指定素材。")

    def save(self, widgets, name, category):
        with _CATALOG_LOCK:
            ident = "saved-" + uuid4().hex
            item = _entry(ident, name, category, widgets, "自定义")
            path = self._check_path(self.root / f"{ident}.json")
            write_json(path, item)
            return self._prepare(item, {}, DEFAULT_THEME)

    def import_local_folder(self, folder_path, pack_name=None):
        with _CATALOG_LOCK:
            return self.local.import_local_folder(folder_path, pack_name)

    def _managed_item(self, item_id):
        if not isinstance(item_id, str) or not re.fullmatch(r'(?:saved|clip)-[a-f0-9]{32}', item_id):
            raise ValueError('仅支持管理自己保存的素材。')
        path = self._check_path(self.root / f'{item_id}.json')
        item = read_json(path)
        if not isinstance(item, dict) or item.get('id') != item_id:
            raise ValueError('未找到可管理的自定义素材。')
        return path, item

    def rename_item(self, item_id, name):
        if (not isinstance(name, str) or not 1 <= len(name.strip()) <= 64
                or not name.isprintable() or any(c in '<>:"/\\|?*' for c in name)):
            raise ValueError('素材名称须为不含路径符号的 1–64 个可显示字符。')
        with _CATALOG_LOCK:
            path, item = self._managed_item(item_id)
            item['name'] = name.strip()
            write_json(path, item)
            self._indexed_pictures.clear()
        return item

    def move_item(self, item_id, category):
        if category not in CATEGORIES:
            raise ValueError('素材分类无效。')
        with _CATALOG_LOCK:
            path, item = self._managed_item(item_id)
            item['category'] = category
            write_json(path, item)
            self._indexed_pictures.clear()
        return item

    def delete_item(self, item_id):
        with _CATALOG_LOCK:
            manifest, item = self._managed_item(item_id)
            paths = {manifest}
            for field in ('clipboard_file', 'picture_file', 'preview_png'):
                if relative := item.get(field):
                    path = self._check_path(self.inbox / relative).resolve()
                    if path.is_relative_to(self.root.resolve()) and path.name.startswith(item_id):
                        paths.add(path)
            preview_root = self._check_path(self.root / '_previews')
            if preview_root.exists():
                for path in preview_root.rglob(item_id + '*.png'):
                    paths.add(self._check_path(path))
            for other_path, _ in self.local._files(self.root, ".json"):
                if other_path == manifest or not re.fullmatch(r"(saved|clip)-[a-f0-9]{32}", other_path.stem):
                    continue
                other = read_json(other_path)
                if not isinstance(other, dict):
                    continue
                references = [other.get(key) for key in ("picture_file", "clipboard_file", "preview_png")]
                for widget in other.get("widgets", []):
                    if isinstance(widget, dict) and isinstance(widget.get("skins"), dict):
                        references.extend(widget["skins"].values())
                for reference in references:
                    if isinstance(reference, str):
                        paths.discard((self.inbox / reference).resolve())
            # Validate every target before deleting any file; shared skins stay reusable.
            for path in paths:
                if path.is_symlink() or not path.resolve().is_relative_to(self.root.resolve()):
                    raise ValueError('素材路径必须位于素材目录内。')
            for path in sorted(paths, key=lambda p: p == manifest):
                path.unlink(missing_ok=True)
            recent = [ident for ident in self.recent_ids(100) if ident != item_id]
            write_json(self._check_path(self._recent_path), recent)
            self._indexed_pictures.clear()
        return {'ok': True, 'item_id': item_id}

    def _canonical_id(self, ident):
        if ident.startswith("png-"):
            return self.local.identity_records().get("aliases", {}).get(ident, ident)
        return ident

    def recent_ids(self, limit=8):
        if type(limit) is not int or limit < 0:
            raise ValueError("最近使用条数无效。")
        saved = read_json(self._check_path(self._recent_path))
        if not isinstance(saved, list):
            return []
        return list(dict.fromkeys(self._canonical_id(i) for i in saved
                                  if isinstance(i, str) and _ITEM_ID.fullmatch(i)))[:limit]

    def record_recent(self, item_id):
        if not isinstance(item_id, str) or not _ITEM_ID.fullmatch(item_id):
            raise ValueError("素材 ID 无效。")
        with _CATALOG_LOCK:
            item_id = self._canonical_id(item_id)
            recent = [ident for ident in self.recent_ids(100) if ident != item_id]
            write_json(self._check_path(self._recent_path), [item_id, *recent[:99]])


def save_canvas_as_template(executor, name, category="我的收藏"):
    if not isinstance(name, str) or not name.isprintable() or not 1 <= len(name.strip()) <= 64:
        raise ValueError("收藏名称须为 1–64 个可显示字符。")
    category = _LEGACY.get(category, category)
    if category not in CATEGORIES:
        raise ValueError("素材分类无效。")
    canvas = read_active_canvas(executor, include_archive_fields=True)
    widgets = []
    for observed in canvas["widgets"]:
        kind = observed.get("type")
        if (kind not in BLOB_ENCODERS or kind == "picture"
                or not all(type(observed.get(k)) is int for k in ("x", "y", "width", "height"))
                or min(observed["width"], observed["height"]) <= 0):
            continue
        item = {key: deepcopy(observed[key]) for key in PLACEMENT_FIELDS
                if key in observed and observed[key] is not None}
        item.setdefault("blob_properties", {})
        item["blob_properties"].pop("image_asset_id", None)
        if kind == "text":
            item["label"] = observed.get("label") or observed.get("description") or "文字"
        item.pop("description", None)
        widgets.append(item)
    if not widgets:
        raise ValueError("当前页没有可收藏的控件。")
    left, top = (min(widget[axis] for widget in widgets) for axis in ("x", "y"))
    for item in widgets:
        item["x"] -= left
        item["y"] -= top
    saved = AssetLibrary(executor.asset_inbox).save(widgets, name.strip(), category)
    skipped = len(canvas["widgets"]) - len(widgets)
    saved["warnings"] = ["已收藏可识别的类型和布局，未读出的控件属性使用模板默认值。"]
    if skipped:
        saved["warnings"].append(f"有 {skipped} 个控件缺少可复用的数据，已跳过。")
    return saved


def save_clipboard_to_library(executor, library, name: str, category: str = "我的收藏") -> dict:
    from .ebpro_executor import serialized
    return serialized(_save_clipboard)(executor, library, name, category)


def _save_clipboard(executor, library, name, category):
    from . import library_clipboard
    from .ebpro_canvas_reader import parse_clipboard_objects
    if not isinstance(name, str) or len(name) > 64 or (name and (
            not name.strip() or not name.isprintable() or any(c in '<>:"/\\|?*' for c in name))):
        raise ValueError("素材名称须为不含路径符号的 1–64 个可显示字符。")
    category = _LEGACY.get(category, category)
    if category not in CATEGORIES:
        raise ValueError("素材分类无效。")
    snapshot = library_clipboard.snapshot()
    with _CATALOG_LOCK:
        library.root.mkdir(parents=True, exist_ok=True)
        created, items = [], []
        try:
            if formats := snapshot.get("formats"):
                if sum(len(data) for _, data in formats) > 20 * 1024 * 1024:
                    raise ValueError("控件数据超过 20 MB，请分批收藏。")
                parsed = parse_clipboard_objects(next(data for fmt, data in formats if fmt == "EBClipboardObject"))
                rect = parsed["envelope"]
                bounds = dict(x=rect["left"], y=rect["top"], width=rect["right"]-rect["left"]+1,
                              height=rect["bottom"]-rect["top"]+1) if rect else None
                if not bounds or min(bounds["width"], bounds["height"]) <= 0:
                    raise ValueError("无法读取控件尺寸，请重新复制后再试。")
                widgets = []
                for raw in parsed["widgets"]:
                    if raw.get("type") in BLOB_ENCODERS and all(type(raw.get(k)) is int for k in ("x", "y", "width", "height")):
                        widget = {key: deepcopy(raw[key]) for key in PLACEMENT_FIELDS if raw.get(key) is not None}
                        widget["x"] -= bounds["x"]
                        widget["y"] -= bounds["y"]
                        widget.setdefault("blob_properties", {})
                        widgets.append(widget)
                suggestion = next((w["label"] for w in widgets if w.get("label")), None) or next(
                    (w["description"] for w in widgets if w.get("description")),
                    "复制的控件")
                ident = "clip-" + uuid4().hex
                clip = library._check_path(library.root / (ident + ".clip.json"))
                write_json(clip, dict(version=1, brand="weintek", formats=[dict(name=fmt, data=base64.b64encode(data).decode("ascii"),
                           sha256=hashlib.sha256(data).hexdigest()) for fmt, data in formats]))
                created.append(clip)
                item = dict(id=ident, name=name.strip() or suggestion[:64], category=category, tags=["收藏", "控件"],
                            width=bounds["width"], height=bounds["height"], widgets=widgets,
                            badge="原生收藏", clipboard_file=library._relative(clip), envelope=bounds,
                            object_count=parsed["count"])
                item["clipboard_brand"] = "weintek"
                item["content_sha256"] = clipboard_digest(formats)
                if not widgets:
                    item["widgets"] = [_plate(0, 0, item["width"], item["height"], "#131E2D", "#2A3B50")]
                from .canvas_drop import capture_clipboard_preview
                if (preview := capture_clipboard_preview(executor, bounds)) is not None:
                    path = library._check_path(library.root / '_previews' / 'captured' / (ident + '.png'))
                    path.parent.mkdir(parents=True, exist_ok=True)
                    created.append(path)
                    if preview.save(str(path), 'PNG'):
                        item['preview_png'] = library._relative(path)
                items.append(item)
            else:
                images = []
                if files := snapshot.get("files"):
                    for filename in files:
                        path = Path(filename)
                        if path.suffix.lower() not in {".png", ".bmp", ".jpg", ".jpeg", ".webp"} or not path.is_file():
                            raise ValueError("请仅复制本地 PNG、BMP、JPG 或 WebP 图片文件。")
                        images.append((library_clipboard.decode(path), path.stem))
                elif image := snapshot.get("image"):
                    images.append((image, "复制的图片"))
                if not images:
                    raise ValueError("剪贴板中没有可导入的组态控件或图片，请先复制后再试。")
                for index, (image, title) in enumerate(images, 1):
                    data = library_clipboard.png_bytes(image)
                    ident = "saved-" + uuid4().hex
                    png = library._check_path(library.root / (ident + ".png"))
                    created.append(png)
                    png.write_bytes(data)
                    relative = library._relative(png)
                    item = _entry(ident, (name.strip() or title) + (f" {index}" if len(images) > 1 else ""),
                                  category, [_widget("picture", 0, 0, image.width(), image.height())], "图片")
                    item["widgets"][0]["skins"] = dict(off_png=relative, on_png=relative)
                    item.update(picture_file=relative, preview_png=relative, content_sha256=pixel_digest(image))
                    items.append(item)
            for item in items:
                prepared = library._prepare(item, {}, DEFAULT_THEME)
                manifest = library._check_path(library.root / (item["id"] + ".json"))
                write_json(manifest, prepared)
                created.append(manifest)
            return {**items[0], "ok": True, "imported_count": len(items), "item_ids": [i["id"] for i in items]}
        except Exception:
            for path in reversed(created):
                path.unlink(missing_ok=True)
            raise
