"""Detect editable HMI element candidates in the splitter's canvas coordinates."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path, PureWindowsPath
import re
from threading import Lock

import cv2
import numpy as np
from PySide6.QtCore import QIODevice, QSaveFile
from PySide6.QtGui import QImage

from .image_splitter import _INBOX, _load_reference_canvas, _name, _reserved_name
from .hmi_roles import UNIT, mode_family, mode_label

MAX_ELEMENTS = 500
_OCR_LOCK = Lock()
_ocr = None
_NUMERIC = re.compile(r"[+\-−]?(?:\d[\d,.]*|\.\d+)\s*(?:[%％°]|[a-zA-Z°]{1,4})?")
_DATA_TEXT = re.compile(r"(?=.*\d)(?:\d{1,4}[./:-]\d[\d ./:-]*|[a-z][a-z0-9 ./_:-]+)", re.I)
_CLOCK = r"\d{1,2}[:：]\d{2}(?:[:：]\d{2})?"
_DATE_TIME = re.compile(fr"(?:\d{{4}}[-/.]\d{{1,2}}[-/.]\d{{1,2}}(?:[ T]*{_CLOCK})?|{_CLOCK})")
_ALARM = re.compile(r"报警|告警|故障|alarm", re.I)
_TABLE_TITLES = {
    "operation_log": re.compile(r"操作记录|操作日志|\boperations?\b", re.I),
    "recipe_view": re.compile(r"配方|\brecipes?\b", re.I),
    "alarm_table": re.compile(r"报警|告警|故障记录|alarm", re.I),
    "event_display": re.compile(r"事件|日志|\bevents?\b", re.I),
    "history_data_display": re.compile(r"历史|记录|报表|数据表|\bhistory\b", re.I),
}
_FLAT_TABLE_HEADER = re.compile(
    r"日期|时间|内容|消息|事件|报警|用户|操作|项目|编号|数值|名称|状态|结果|温度|压力|流量|"
    r"\b(?:date|time|message|description|event|alarm|user|action|value|status|name|result|id)\b",
    re.I,
)
_SELECT = re.compile(r"▼|▾|⌄|∨|﹀|下拉|请选择")
_EDIT = re.compile(r"设置|参数|设定|编辑|保存|恢复|configuration|settings|setpoint|save|restore", re.I)
_MONITOR = re.compile(r"监控|总览|实时|monitor|overview|realtime", re.I)
_STATUS = re.compile(r"^(?:已保存|未保存|校验通过|校验失败|在线|离线|运行中|就绪|online|offline|saved|ready|passed)$", re.I)
_COMMAND = re.compile(
    r"^(?:启动|停止|暂停|复位|急停|运行|确认|应用|保存(?:参数|设置)?|恢复默认|"
    r"start|stop|pause|resume|reset|emergency stop|apply|save|confirm)$", re.I
)


@dataclass(frozen=True)
class Box:
    x: int
    y: int
    width: int
    height: int
    shape: str = "rect"

    @property
    def area(self):
        return self.width * self.height

    @property
    def right(self):
        return self.x + self.width

    @property
    def bottom(self):
        return self.y + self.height

    def contains(self, inner):
        return (self.x <= inner.x and self.y <= inner.y
                and self.right >= inner.right and self.bottom >= inner.bottom)

    def iou(self, other):
        overlap = (max(0, min(self.right, other.right) - max(self.x, other.x))
                   * max(0, min(self.bottom, other.bottom) - max(self.y, other.y)))
        return overlap / (self.area + other.area - overlap)

    def fields(self):
        return dict(x=self.x, y=self.y, width=self.width, height=self.height)

    def crop(self, image):
        return image[self.y:self.bottom, self.x:self.right]


def _ocr_blocks(bgr):
    global _ocr
    # RapidOCR mutates inference configuration and is shared across requests.
    try:
        with _OCR_LOCK:
            if _ocr is None:
                from rapidocr_onnxruntime import RapidOCR

                _ocr = RapidOCR()
            rows, _ = _ocr(bgr)
    except Exception as exc:
        raise RuntimeError(f"参考图 OCR 执行失败：{exc}") from exc
    height, width = bgr.shape[:2]
    blocks = []
    for polygon, label, score in rows or ():
        left, top = np.floor(np.min(polygon, axis=0)).astype(int)
        right, bottom = np.ceil(np.max(polygon, axis=0)).astype(int) + 1
        x, y = max(0, int(left)), max(0, int(top))
        w, h = min(width, int(right)) - x, min(height, int(bottom)) - y
        if label.strip() and w > 0 and h > 0:
            blocks.append((Box(x, y, w, h), label.strip(), round(float(score), 4)))
    return sorted(blocks, key=lambda item: (item[0].y, item[0].x))


def _contour_boxes(mask, lab, text_boxes):
    contours, _ = cv2.findContours(mask, cv2.RETR_TREE, cv2.CHAIN_APPROX_SIMPLE)
    canvas_height, canvas_width = mask.shape
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if (w < 12 or h < 6 or w * h < 132
                or (w >= canvas_width - 4 and h >= canvas_height - 4)):
            continue
        area = cv2.contourArea(contour)
        fill = area / (w * h)
        perimeter = cv2.arcLength(contour, True)
        if perimeter <= 0:
            continue
        ratio = w / h
        circularity = 4 * np.pi * area / (perimeter * perimeter)
        crop_gray = cv2.convertScaleAbs(lab[y:y+h, x:x+w, 0], alpha=2.55)
        if 3 <= ratio and h <= 44 and _slider_profile(crop_gray):
            shape = "wide_bar"
        elif fill < .59:
            continue
        elif .80 <= ratio <= 1.25 and circularity >= .80 and fill < .86:
            shape = "circle"
        elif ratio >= 6 and w >= 80 and 6 <= h <= 24:
            shape = "wide_bar"
        elif ratio >= 1.35 and fill <= .91 and len(cv2.approxPolyDP(contour, .02 * perimeter, True)) > 4:
            shape = "pill"
        elif fill >= .76:
            shape = "rect"
        else:
            continue
        box = Box(x, y, w, h, shape)
        if any(text.contains(box) for text in text_boxes):
            continue
        if (any(box.contains(text) for text in text_boxes)
                or _slider_profile(crop_gray)
                or (shape == "circle" and _pie_profile(crop_gray))
                or (w >= 130 and h >= 75
                    and (_graph_type(crop_gray, ()) or _picture_profile(crop_gray)))
                or _plain_control(box, lab, fill)):
            yield box


def _plain_control(box, lab, fill):
    pixels = box.crop(lab)
    h, w = pixels.shape[:2]
    middle = pixels[h // 4:h - h // 4, w // 4:w - w // 4]
    mean, std = cv2.meanStdDev(middle)
    chroma = np.linalg.norm(mean[1:])
    if box.shape == "circle":
        return min(w, h) >= 10 and np.linalg.norm(std) <= 8 and (chroma >= 12 or mean[0, 0] < 47)
    if box.shape == "wide_bar":
        return chroma >= 40 and np.linalg.norm(std) <= 8
    return (w >= 36 and h >= 20 and fill >= .85 and np.linalg.norm(std) <= 7
            and (chroma >= 30 or (w >= 130 and h >= 36)))


def _visual_boxes(bgr, gray, lab, text_boxes):
    kernel = np.ones((3, 3), np.uint8)
    edges = cv2.Canny(gray, 28, 90)
    yield from _contour_boxes(cv2.morphologyEx(edges, cv2.MORPH_CLOSE, kernel), lab, text_boxes)
    if min(gray.shape) >= 3:
        adaptive = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                                         cv2.THRESH_BINARY_INV, 21, 5)
        yield from _contour_boxes(adaptive, lab, text_boxes)

    # Adjacent Lab colors reveal filled regions, including chromatic boundaries
    # with similar luminance and gradients with a contrasting outer edge.
    boundaries = np.zeros_like(gray)
    for axis in (0, 1):
        if gray.shape[axis] < 2:
            continue
        leading = (slice(None, -1), slice(None)) if axis == 0 else (slice(None), slice(None, -1))
        trailing = (slice(1, None), slice(None)) if axis == 0 else (slice(None), slice(1, None))
        contrast = np.linalg.norm(lab[leading] - lab[trailing], axis=2)
        boundaries[leading] |= (contrast >= 10).astype(np.uint8) * 255
    yield from _contour_boxes(cv2.morphologyEx(boundaries, cv2.MORPH_CLOSE, kernel), lab, text_boxes)
    hue, saturation, value = cv2.split(cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV))
    chromatic = (saturation >= 70) & (value >= 48)
    if chromatic.any():
        hue = hue.astype(np.int16)
        for center in range(0, 180, 30):
            # Overlapping hue bands keep gradients intact across band borders.
            mask = (chromatic & (abs((hue - center + 90) % 180 - 90) <= 24)).astype(np.uint8) * 255
            yield from _contour_boxes(cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel), lab, text_boxes)


def _ring(image, box, pad):
    height, width = image.shape[:2]
    x, y = max(0, box.x - pad), max(0, box.y - pad)
    right, bottom = min(width, box.right + pad), min(height, box.bottom + pad)
    return np.concatenate((image[y:box.y, x:right].reshape(-1, 3),
                           image[box.bottom:bottom, x:right].reshape(-1, 3),
                           image[box.y:box.bottom, x:box.x].reshape(-1, 3),
                           image[box.y:box.bottom, box.right:right].reshape(-1, 3)))


def _seed_button(lab, text):
    height, width = lab.shape[:2]
    x, y = max(0, text.x - 280), max(0, text.y - 90)
    local = lab[y:min(height, text.bottom + 90), x:min(width, text.right + 280)]
    core = Box(text.x - x, text.y - y, text.width, text.height)
    ring = _ring(local, core, 2)
    if not len(ring):
        return None
    color = np.median(ring, axis=0)
    dist = np.linalg.norm(local - color, axis=2)
    for threshold in (7, 10, 4):
        mask = (dist <= threshold).astype(np.uint8)
        _, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
        # Sample the connected component on all sides of the OCR box.
        edges = _ring(np.broadcast_to(labels[:, :, None], (*labels.shape, 3)), core, 2)[:, 0]
        edges = edges[edges != 0]
        if not len(edges):
            continue
        component = int(np.bincount(edges).argmax())
        left, top, w, h, _ = (int(value) for value in stats[component])
        if not (36 <= w <= 280 and 20 <= h <= 90):
            continue
        box = Box(x + left, y + top, w, h)
        if not box.contains(text) or box.area < text.area * 1.5:
            continue
        # Text and icons are holes inside the button, not deficits at its edge.
        region = (labels[top:top + h, left:left + w] == component).astype(np.uint8)
        contours, _ = cv2.findContours(region, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if max(map(cv2.contourArea, contours), default=0) / box.area < .78:
            continue
        outer = _ring(lab, box, 4)
        if len(outer) and np.median(np.linalg.norm(outer - color, axis=1)) >= 10:
            return box
    return None


def _progress_bars(lab):
    # Extend the saturated fill across a neutral track bounded by the same
    # upper and lower background, even when the track edge is faint.
    chroma = np.linalg.norm(lab[:, :, 1:], axis=2)
    mask = cv2.morphologyEx((chroma >= 25).astype(np.uint8), cv2.MORPH_CLOSE, np.ones((2, 5), np.uint8),
                            anchor=(2, 0))
    neutral = np.zeros_like(mask)
    if len(lab) > 16:
        middle, upper, lower = lab[8:-8], lab[:-16], lab[16:]
        neutral[8:-8] = ((np.linalg.norm(middle - upper, axis=2) >= 5)
                         & (np.linalg.norm(middle - lower, axis=2) >= 5)
                         & (np.linalg.norm(upper - lower, axis=2) <= 5))
    filled, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    two_tone, _ = cv2.findContours(neutral, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    candidates = [(contour, False) for contour in filled] + [(contour, True) for contour in two_tone]
    for contour, neutral_seed in candidates:
        x, y, w, h = cv2.boundingRect(contour)
        if w < 80 or not 4 <= h <= 24 or w / h < 6:
            continue
        cy = y + h // 2
        edge = max(8 if neutral_seed else 5, h // 2 + 3)
        if cy < edge or cy + edge >= lab.shape[0]:
            continue
        above, below = lab[cy - edge], lab[cy + edge]
        profile = ((np.linalg.norm(lab[cy] - above, axis=1) >= 4)
                   & (np.linalg.norm(lab[cy] - below, axis=1) >= 4)
                   & (np.linalg.norm(above - below, axis=1) < 12))
        center = x + w // 2
        if not profile[center]:
            continue
        left_gaps = np.flatnonzero(~profile[:center])
        right_gaps = np.flatnonzero(~profile[center:])
        left = int(left_gaps[-1] + 1) if len(left_gaps) else 0
        right = center + int(right_gaps[0]) if len(right_gaps) else lab.shape[1]
        if neutral_seed:
            part = (right - left) // 5
            if not part:
                continue
            start, end = lab[cy, left + part:left + 2 * part], lab[cy, right - 2 * part:right - part]
            start_color, end_color = start.mean(axis=0), end.mean(axis=0)
            if (max(np.linalg.norm(start_color[1:]), np.linalg.norm(end_color[1:])) > 22
                    or np.linalg.norm(start_color - end_color) < 9
                    or max(np.linalg.norm(start.std(axis=0)), np.linalg.norm(end.std(axis=0))) > 6):
                continue
        # Determine thickness from the center of the filled segment.
        band = lab[cy - edge:cy + edge + 1, x + w // 4:x + 3 * w // 4].mean(axis=1)
        contrast = np.maximum(np.linalg.norm(band - band[0], axis=1),
                              np.linalg.norm(band - band[-1], axis=1))
        rows = np.flatnonzero(contrast >= 8)
        if len(rows) and 6 <= (bar_height := int(rows[-1] - rows[0] + 1)) <= 24:
            if right - left >= max(80, 6 * bar_height):
                yield Box(left, cy - edge + int(rows[0]), right - left, bar_height, "wide_bar")


def _sort_key(box):
    return box.y, box.x, -box.area


def _separator_boxes(gray):
    for transposed, plane in ((False, gray), (True, gray.T)):
        if plane.shape[0] < 9:
            continue
        plane = plane.astype(np.int16)
        upper, center, lower = plane[:-8], plane[4:-4], plane[8:]
        strokes = ((abs(upper - lower) <= 8) & (abs(center - upper) >= 18)
                   & (abs(center - lower) >= 18))
        mask = cv2.morphologyEx(strokes.astype(np.uint8), cv2.MORPH_OPEN, np.ones((1, 25), np.uint8))
        _, _, stats, _ = cv2.connectedComponentsWithStats(mask)
        for x, y, w, h, area in stats[1:]:
            if not (1 <= h <= 6 and w >= 8 * h and area >= .8 * w * h):
                continue
            contrast = abs(center[y:y+h, x:x+w] - upper[y:y+h, x:x+w])
            if w < 100 and h <= 2 and np.median(contrast) < 58:
                continue
            x, y, w, h = map(int, (x, y + 4, w, h))
            yield Box(y, x, h, w) if transposed else Box(x, y, w, h)


def _traces_border(line, box):
    if line.width >= line.height:
        overlap = min(line.right, box.right) - max(line.x, box.x)
        near_edge = min(abs(line.y - box.y), abs(line.bottom - box.bottom)) <= 5
        return near_edge and overlap >= .85 * line.width
    overlap = min(line.bottom, box.bottom) - max(line.y, box.y)
    near_edge = min(abs(line.x - box.x), abs(line.right - box.right)) <= 5
    return near_edge and overlap >= .85 * line.height


def _unlabeled_picture_boxes(gray, visual, text_boxes):
    edges = cv2.Canny(gray, 30, 85)
    labelled_controls = [box for box in visual if 30 <= box.width <= 300 and 12 <= box.height <= 68
                         and any(box.contains(text) for text in text_boxes)]
    for box in (*text_boxes, *labelled_controls):
        pad = 4 if box in text_boxes else 2
        edges[max(0, box.y - pad):box.bottom + pad, max(0, box.x - pad):box.right + pad] = 0
    grouped = cv2.dilate(edges, np.ones((9, 15), np.uint8))
    _, labels, stats, _ = cv2.connectedComponentsWithStats(grouped)
    for index, (x, y, w, h, _) in enumerate(stats[1:], start=1):
        if w < 120 or h < 75 or w * h > .40 * gray.size:
            continue
        area = np.s_[y:y+h, x:x+w]
        ys, xs = np.nonzero(edges[area] & (labels[area] == index))
        if not len(xs):
            continue
        box = Box(int(x + xs.min()), int(y + ys.min()),
                  int(xs.max() - xs.min() + 1), int(ys.max() - ys.min() + 1))
        if any(box.iou(text) > 0 for text in text_boxes) or any(box.iou(other) >= .75 for other in visual):
            continue
        if not _graph_type(box.crop(gray), ()) and _picture_profile(box.crop(gray)):
            yield box


def _candidates(bgr, gray, blocks, limit):
    text_boxes = [item[0] for item in blocks]
    lab = cv2.cvtColor(cv2.medianBlur(bgr, 3).astype(np.float32) / 255, cv2.COLOR_BGR2LAB)
    seeds = {text: button for text, label, _ in blocks
             if len(label) <= 12 and text.width <= 160
             and not (_NUMERIC.fullmatch(label) or _DATA_TEXT.fullmatch(label) or _DATE_TIME.fullmatch(label))
             and (button := _seed_button(lab, text)) is not None}
    bars = list(_progress_bars(lab))
    # Compare nearby boxes in logarithmic area bins. An IoU of .80
    # cannot occur between regions with very different sizes.
    bins = {}
    visual = []
    candidates = sorted(_visual_boxes(bgr, gray, lab, text_boxes), key=lambda box: -box.area)
    for box in (*seeds.values(), *bars, *candidates):
        scale = box.area.bit_length()
        if any(box.iou(other) >= .80 for group in range(scale - 1, scale + 2)
               for other in bins.get(group, ())):
            continue
        if (box.shape == "wide_bar" and any(bar.width > box.width + 4 and abs(bar.y - box.y) <= 3
                                            and abs(bar.bottom - box.bottom) <= 3
                                            and bar.x <= box.x + 2 and bar.right >= box.right - 2
                                            for bar in bars)
                or any(button != box and button.contains(box)
                       and (box.contains(text) or not any(box.contains(t) for t in text_boxes))
                       for text, button in seeds.items())):
            continue
        if box.shape == "circle" and any(
                outer.shape == "circle" and outer.contains(box)
                and abs(outer.x + outer.right - box.x - box.right) <= 4
                and abs(outer.y + outer.bottom - box.y - box.bottom) <= 4 for outer in visual):
            continue
        bins.setdefault(scale, []).append(box)
        visual.append(box)

    illustrations = list(_unlabeled_picture_boxes(gray, visual, text_boxes))
    visual.extend(illustrations)
    compound = illustrations + [box for box in visual if _graph_type(box.crop(gray), ())
                or (box.shape == "wide_bar" and _slider_profile(box.crop(gray)))]
    for line in _separator_boxes(gray):
        if any(box.contains(line) for box in compound):
            continue
        if any(text.iou(line) >= .1 for text in text_boxes):
            continue
        if any(box.iou(line) >= .65 or _traces_border(line, box) for box in visual):
            continue
        visual.append(line)

    tables = _flat_tables(gray, blocks, visual)
    visual.extend(box for box in tables if box not in visual)
    height, width = gray.shape
    fallback = []
    owners = set()
    for text_box in text_boxes:
        matches = [box for box in visual if box.contains(text_box)]
        if text_box in seeds and matches:
            owner = min(matches, key=lambda box: abs(box.area - seeds[text_box].area))
            if owner.iou(seeds[text_box]) >= .80:
                owners.add(owner)
                continue
        if matches:
            owner = min(matches, key=lambda box: box.area)
            # A large enclosing panel is not a dedicated control for a label.
            if owner.area <= 2.8 * text_box.area:
                owners.add(owner)
                continue
        x, y = max(0, text_box.x - 4), max(0, text_box.y - 4)
        fallback.append(Box(x, y, min(width, text_box.right + 4) - x,
                            min(height, text_box.bottom + 4) - y))
    count = len(visual) + len(fallback)
    if count > limit:
        # Preserve OCR-backed controls and their encompassing panels, then
        # spend remaining slots on unlabelled visual candidates.
        priority = owners | set(fallback)
        panels = {outer for outer in visual if sum(outer != box and outer.contains(box)
                                                   for box in priority) >= 2}
        visual = sorted(visual + fallback, key=lambda box: (
            0 if box in tables else 1 if box in priority else 2 if box in panels or box.shape == "circle" else 3,
            *_sort_key(box)))[:limit]
    else:
        visual.extend(fallback)
    return sorted(visual, key=_sort_key), set(fallback), count, tables


def _graph_type(gray, texts):
    height, width = gray.shape
    if width < 130 or height < 75:
        return None
    # Exclude the card's own border when looking for a grid or trend traces.
    edges = cv2.Canny(gray[4:-4, 4:-4], 24, 75)
    rows = cv2.morphologyEx(edges, cv2.MORPH_OPEN, np.ones((1, max(18, width // 4)), np.uint8))
    bands = (rows != 0).sum(axis=1) > width * .45
    row_ids = np.flatnonzero(bands)
    line_count = sum(i == 0 or y - row_ids[i - 1] > 3 for i, y in enumerate(row_ids))
    if line_count < 3:
        return None
    vertical = cv2.morphologyEx(edges, cv2.MORPH_OPEN, np.ones((max(22, height // 3), 1), np.uint8))
    columns = (vertical != 0).sum(axis=0) >= height * .38
    col_ids = np.flatnonzero(columns)
    column_count = sum(i == 0 or x - col_ids[i - 1] > 4 for i, x in enumerate(col_ids))
    segments = cv2.HoughLinesP(edges, 1, np.pi / 180, 24,
                               minLineLength=max(26, width // 10), maxLineGap=5)
    if segments is not None and any(abs(x1 - x0) >= max(24, width // 9)
                                    and abs(y1 - y0) >= max(12, height // 12)
                                    for x0, y0, x1, y1 in segments.reshape(-1, 4)):
        return "trend_display"
    return "alarm_table" if len(texts) >= 4 and column_count >= 2 else None


def _has_chevron(gray):
    height, width = gray.shape
    if not 20 <= height <= 65 or width < max(75, height * 2):
        return False
    marker = gray[height // 5:height - height // 5, width - min(36, width // 4):width - 5]
    ink = (np.abs(marker.astype(np.int16) - np.median(marker)) >= 30).astype(np.uint8)
    for contour in cv2.findContours(ink, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
        x, y, w, h = cv2.boundingRect(contour)
        if not (5 <= w <= 19 and 3 <= h <= 11 and 1.25 <= w / h <= 4):
            continue
        ys, xs = np.nonzero(ink[y:y + h, x:x + w])
        left, middle, right = ys[xs < w / 3], ys[(xs >= w / 3) & (xs < 2 * w / 3)], ys[xs >= 2 * w / 3]
        if left.size and middle.size and right.size and np.median(middle) >= max(
                np.median(left), np.median(right)) + .9:
            return True
    return False


def _slider_profile(gray):
    h, w = gray.shape
    if not 12 <= h <= 44 or w < max(65, 3 * h):
        return False
    background = np.median(gray[[0, -1], :])
    counts = (abs(gray.astype(np.int16) - background) >= 20).sum(axis=0)
    tall = np.flatnonzero(counts >= .65 * h)
    return bool(len(tall) and .45 * h <= len(tall) <= 1.4 * h
                and tall[-1] - tall[0] + 1 <= len(tall) + 2
                and np.count_nonzero((counts > 0) & (counts <= .45 * h)) >= .55 * (w - len(tall)))


def _pie_profile(gray):
    h, w = gray.shape
    if min(h, w) < 44:
        return False
    y, x = np.ogrid[:h, :w]
    radius = np.hypot((x - (w - 1) / 2) / (w / 2), (y - (h - 1) / 2) / (h / 2))
    center, ring, corners = (gray[radius < .30], gray[(radius >= .55) & (radius <= .85)], gray[radius >= 1.10])
    base = np.median(corners)
    ring_contrast = np.count_nonzero(abs(ring.astype(np.int16) - base) >= 18) / len(ring)
    return ring_contrast >= .65 and (abs(np.median(center) - base) <= 12 or ring.std() >= 22)


def _picture_profile(gray):
    h, w = gray.shape
    if min(w, h) < 75 or w < 120 or gray.std() < 22:
        return False
    edges = cv2.Canny(gray[3:-3, 3:-3], 28, 80)
    return np.count_nonzero(edges) >= .045 * edges.size


def _suggest_type(box, gray, labels, is_container, from_text, *, multicolumn=False, title=""):
    label = " ".join(labels)
    card = box.width >= 130 and box.height >= 75
    patch = box.crop(gray)
    kind = _graph_type(patch, labels)
    if kind == "trend_display" and re.search(
        r"(?<![A-Z0-9])X\s*[-–—/]?\s*Y(?![A-Z0-9])|压力\s*[-–—/]?\s*位移|曲线\s*散点", title, re.I
    ):
        return "xy_plot"
    if card and not from_text and multicolumn and kind != "trend_display":
        if table_type := _titled_table_type(title):
            return table_type
    if kind:
        return kind
    if _DATE_TIME.fullmatch(label) and (from_text or (box.width <= 350 and box.height <= 60)):
        return "date_time"
    if len(labels) == 1 and (_SELECT.search(label) or not from_text and _has_chevron(patch)):
        return "option_list"
    if (not labels and min(box.width, box.height) <= 6
            and max(box.width, box.height) >= 8 * min(box.width, box.height)):
        return "line"
    if len(labels) == 1 and box.width <= 280 and box.height <= 90 and re.search(
            r"启动|停止|复位|start|stop|reset", label, re.I):
        return "bit_switch"
    if len(labels) == 1 and box.width >= 160 and box.width >= 4 * box.height and _ALARM.search(label):
        return "alarm_display"
    if not labels and box.shape == "wide_bar" and _slider_profile(box.crop(gray)):
        return "slider"
    if not labels and box.shape == "rect" and _picture_profile(box.crop(gray)):
        return "picture"
    if is_container:
        return "rectangle"
    if not from_text and box.width >= 350 and 30 <= box.height <= box.width / 5 and box.crop(gray).std() < 20:
        return "rectangle"
    if box.shape == "circle":
        if _pie_profile(box.crop(gray)):
            return "pie_chart"
        if box.width <= 20:
            return "ellipse"
        return "meter" if box.width >= 68 else "bit_lamp"
    if _NUMERIC.fullmatch(label):
        return "numeric"
    if _DATA_TEXT.fullmatch(label):
        return "ascii"
    if not labels and box.shape == "wide_bar":
        return "bar_graph"
    if re.search(r"首页|返回|上一页|下一页|Home|Back|关闭", label, re.I):
        return "function_key"
    if re.search(r"启动|停止|复位|start|stop|reset", label, re.I):
        return "bit_switch"
    if from_text:
        return "text"
    if box.shape == "pill":
        return "bit_lamp"
    if label and re.fullmatch(r"[a-zA-Z0-9_./-]{3,}", label):
        return "ascii"
    if box.shape == "rect" and card and not label:
        return "rectangle"
    return "function_key" if label else "bit_switch"


def _same_row(first, second):
    return abs(first.y + first.height / 2 - second.y - second.height / 2) <= .55 * min(first.height, second.height)


def _titled_table_type(title):
    return next((kind for kind, pattern in _TABLE_TITLES.items() if pattern.search(title)), None)


def _flat_tables(gray, blocks, visual):
    rows = []
    for box, text, _ in blocks:
        # OCR blocks are ordered by top edge. Compare rows whose vertical
        # ranges can still intersect this block.
        row = None
        for candidate in reversed(rows):
            anchor = candidate[0][0]
            if anchor.bottom < box.y:
                break
            if _same_row(anchor, box):
                row = candidate
                break
        if row is None:
            rows.append([(box, text)])
        else:
            row.append((box, text))
    rows = [sorted(row, key=lambda item: item[0].x) for row in rows]
    tables = {}
    height, width = gray.shape
    for i, row in enumerate(rows):
        for title_box, title in row:
            kind = _titled_table_type(title)
            if not kind or kind == "recipe_view" or len(title) > 28:
                continue
            strips = [box for box in visual if box.contains(title_box)
                      and box.height <= max(42, 3 * title_box.height)
                      and box.width >= 3 * box.height]
            strip = max(strips, key=lambda box: box.width, default=None)
            left = strip.x if strip else title_box.x - 2 * title_box.height
            right = strip.right if strip else width
            following = ([item for item in line if left <= item[0].x < right] for line in rows[i + 1:])
            following = (line for line in following if line)
            headers = next(following, ())
            if len(headers) < 3 or sum(bool(_FLAT_TABLE_HEADER.search(text)) for _, text in headers) < 2:
                continue
            header_y = headers[0][0].y
            if header_y - title_box.bottom > max(24, title_box.height * 2):
                continue
            cells = [box for box, _ in headers]
            previous_y = header_y
            tolerance = max(10, min(22, title_box.height))
            row_count = 0
            for data in following:
                matches = [min((box for box, _ in data if abs(box.x - col.x) <= tolerance),
                               key=lambda box: abs(box.x - col.x), default=None) for col, _ in headers]
                aligned = set(matches) - {None}
                if len(aligned) < 3:
                    break
                y = min(box.y for box in aligned)
                if y - previous_y > max(30, 3 * title_box.height):
                    break
                previous_y = y
                row_count += 1
                cells.extend(aligned)
            if row_count < 2:
                continue
            cells.append(title_box)
            if strip is not None:
                cells.append(strip)
            x0 = max(0, min(box.x for box in cells) - 3)
            y0 = max(0, min(box.y for box in cells) - 3)
            x1 = min(width, max(box.right for box in cells) + 3)
            y1 = min(height, max(box.bottom for box in cells) + 3)
            region = Box(x0, y0, x1 - x0, y1 - y0)
            region = min((box for box in visual if all(box.contains(cell) for cell in cells)
                          and box.area <= 1.35 * region.area),
                         key=lambda box: box.area, default=region)
            tables[region] = (kind, title_box)
    return tables


def _title_and_table(box, blocks):
    if not blocks:
        return "", False
    title = min(blocks, key=lambda item: (item[0].y // 6, item[0].x))
    row = [item for item in blocks if _same_row(title[0], item[0])]
    left, name = min(row, key=lambda item: item[0].x)
    main_title = name if left.y - box.y <= min(42, box.height * .25) and left.x <= box.x + box.width * .42 else ""
    rows = []
    for region, label in blocks:
        if any(region == item[0] for item in row):
            continue
        target = next((line for line in rows if _same_row(line[0], region)), None)
        if target is None:
            rows.append([region])
        else:
            target.append(region)
    # Three aligned cells in at least two rows distinguish a table from a
    # two-column label/value form. Repeated rows also reject legend text.
    columns = [sorted(line, key=lambda cell: cell.x) for line in rows if len(line) >= 3]
    grid = any(sum(abs(a.x - b.x) <= 18 for a, b in zip(first, second)) >= 3
               for i, first in enumerate(columns) for second in columns[i + 1:])
    return main_title, grid


def _describe(boxes, fallback, blocks, bgr, gray, tables=None):
    tables = tables or {}
    height, width = gray.shape
    page_frames = {box for box in boxes if box.area > .6 * width * height
                   or (box.width > .85 * width and box.height > .85 * height)}
    children = [[] for _ in boxes]
    parents = []
    for index, box in enumerate(boxes):
        parent = min((i for i, outer in enumerate(boxes) if outer.area > box.area and outer.contains(box)),
                     key=lambda i: boxes[i].area, default=None)
        parents.append(parent)
        if parent is not None:
            children[parent].append(index)

    ids = [f"B{i:02d}" for i in range(1, len(boxes) + 1)]
    text_blocks = [dict(text=label, score=score, **box.fields()) for box, label, score in blocks]
    detected_types = {}
    attached = [[text for (region, _, _), text in zip(blocks, text_blocks) if box.contains(region)]
                for box in boxes]
    for index in sorted(range(len(boxes)), key=lambda i: boxes[i].area):
        box = boxes[index]
        if box in page_frames:
            detected_types[index] = "rectangle"
            continue
        if box in tables:
            detected_types[index] = tables[box][0]
            continue
        title, table = _title_and_table(box, [(Box(t["x"], t["y"], t["width"], t["height"]),
                                               t["text"]) for t in attached[index]])
        contains_graph = any(detected_types[child] in {"trend_display", "alarm_table", "history_data_display",
                                                       "event_display", "recipe_view", "operation_log", "xy_plot"}
                             for child in children[index])
        detected_types[index] = ("rectangle" if contains_graph else
                                 _suggest_type(box, gray, [text["text"] for text in attached[index]],
                                               len(children[index]) >= 2, box in fallback,
                                               multicolumn=table, title=title))
        if detected_types[index] == "alarm_display" and any(
                outer.contains(box) and box.contains(title_box) for outer, (_, title_box) in tables.items()):
            detected_types[index] = "text"
    elements = []
    for index, box in enumerate(boxes):
        texts = attached[index]
        labels = [text["text"] for text in texts]
        blue, green, red, _ = cv2.mean(box.crop(bgr))
        is_container = box in page_frames or len(children[index]) >= 2
        elements.append(dict(id=ids[index], **box.fields(), shape=box.shape,
                             parent_id=ids[parents[index]] if parents[index] is not None else None,
                             child_ids=[ids[i] for i in children[index]], is_container=is_container,
                             texts=texts, combined_text=" ".join(labels),
                             avg_color=f"#{round(red):02X}{round(green):02X}{round(blue):02X}",
                             aspect_ratio=round(box.width / box.height, 3),
                             suggested_type=detected_types[index]))
    _describe_roles(elements, boxes, parents, fallback, blocks, gray.shape)
    return elements, text_blocks


def _describe_roles(elements, boxes, parents, fallback, blocks, shape):
    roles = {
        "option_list": ("dropdown_select", "单行选择框具有下拉标记"),
        "bit_switch": ("command_button", "候选区域具有按钮形状"),
        "bit_lamp": ("status_indicator", "候选区域具有状态提示外观"),
        "line": ("divider_line", "细长分隔线"),
        "picture": ("icon", "无匹配文字的独立图形"),
        "trend_display": ("trend_chart", "绘图区有水平参考线和长斜向轨迹"),
        "xy_plot": ("trend_chart", "绘图区有轨迹及 XY 标题"),
    }
    tables = {"alarm_table", "recipe_view", "operation_log", "event_display", "history_data_display"}
    viewport_height, viewport_width = shape
    modes = {}
    for i, (element, box) in enumerate(zip(elements, boxes)):
        kind, label = element["suggested_type"], element["combined_text"]
        parent_ids = []
        parent = parents[i]
        while parent is not None:
            parent_ids.append(parent)
            parent = parents[parent]
        contexts = [elements[p]["combined_text"] for p in parent_ids
                    if boxes[p].area < viewport_height * viewport_width * .8]
        role, reason = roles.get(kind, ("text" if label else "decoration", "独立文字或装饰"))
        if kind in tables:
            role, reason = "data_table", "检测到表格布局"
        elif kind == "rectangle" and element["is_container"]:
            role, reason = "card_container", "区域包含多个独立元素"
        elif kind == "date_time":
            if box.y <= viewport_height * .13:
                role, reason = "live_clock", "顶栏出现连续日期或时间"
        elif kind == "numeric":
            aligned = [(region, text) for region, text, _ in blocks if _same_row(box, region)]
            has_label = any(region.right <= box.x + 2 and box.x - region.right <= 125
                            and not UNIT.fullmatch(text) and not _NUMERIC.fullmatch(text)
                            for region, text in aligned)
            has_unit = any(box.x < region.x < box.right + 60 and UNIT.fullmatch(text) and text != label
                           for region, text in aligned)
            editable = next((bool(_EDIT.search(context)) for context in contexts
                             if _EDIT.search(context) or _MONITOR.search(context)), None)
            if (editable is not False and has_label
                    and (editable is True or box not in fallback and has_unit)):
                role, reason = "param_input", "数值与标签同行，且具有编辑上下文或输入框和单位"
            else:
                role, reason = "readonly_metric", "显示数值，编辑用途尚无足够证据"
        elif _STATUS.fullmatch(label):
            role, reason = "status_indicator", "文字表示当前状态"
        elif label and kind == "function_key":
            role, reason = "command_button", "可操作区域，需核实动作"
        elif kind == "ellipse" and not label:
            role, reason = "icon", "独立圆形标记"
        if label and len(label) <= 24 and kind in {"function_key", "text", "bit_switch"}:
            if (family := mode_family(label)) is not None and box not in fallback:
                modes.setdefault(family, []).append(i)
            red, green, blue = bytes.fromhex(element["avg_color"][1:])
            colored_button = box not in fallback and max(red, green, blue) - min(red, green, blue) >= 55
            action = _COMMAND.fullmatch(label.strip()) is not None
            bottom_bar = box.y > .78 * viewport_height
            caption_only = box in fallback and any(
                elements[p]["suggested_type"] in {"function_key", "bit_switch"} and
                elements[p]["combined_text"].strip() == label.strip() for p in parent_ids)
            if box.x < .18 * viewport_width and box.width <= .17 * viewport_width:
                if re.search(r"首页|主页|设置|监控|记录|管理|统计|home|settings|monitor|history", label, re.I):
                    role, reason = "page_nav", "靠近侧栏的导航标签"
            elif not (bottom_bar or colored_button or action) and any(
                    boxes[p].width >= viewport_width * .37 and box.height < boxes[p].height <= 75
                    and len(elements[p]["texts"]) >= 3 for p in parent_ids[:3]):
                role, reason = "tab_switch", "同一窄横栏内的并列标签"
            if action and not caption_only and role not in {"page_nav", "tab_switch"} and (
                    bottom_bar or box not in fallback):
                role, reason = "command_button", "独立操作按钮的文字表示执行命令"
                element["suggested_type"] = "bit_switch"
            if role in {"page_nav", "tab_switch"}:
                element["suggested_type"] = "function_key"
        if (not label and box.shape == "circle" and 15 <= box.width <= 60
                and any(re.search(r"时序|步骤|流程|sequence|step", text, re.I) for text in contexts)
                and sum(other != box and other.shape == "circle" and _same_row(box, other)
                        and abs(other.x - box.x) <= 550 for other in boxes) >= 2):
            role, reason = "step_node", "流程区中与多个步骤节点同行"
        element.update(semantic_role=role, role_reason=reason)
    for family, indices in modes.items():
        for i in indices:
            group = [j for j in indices if _same_row(boxes[i], boxes[j])
                     and abs(boxes[i].x - boxes[j].x) <= 420]
            if len({mode_label(elements[j]["combined_text"]) for j in group}) >= 2:
                elements[i].update(semantic_role="mode_switch", role_reason="同行按钮表示同一个模式的互斥状态",
                                   semantic_group=f"mode-{family}-{min(group)}")


def _preview_path(root, source_image, output_name):
    if output_name is None:
        stem = PureWindowsPath(source_image).stem
        output_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", stem).strip(".-")
        if output_name != stem or len(output_name) > 64 or _reserved_name(output_name):
            suffix = sha256(stem.encode("utf-8")).hexdigest()[:8]
            output_name = f"{output_name[:55] or 'reference'}_{suffix}"
    _name(output_name, "output_name")
    directory = root / "_detected"
    path = directory / f"{output_name}_annotated.png"
    if directory.is_symlink() or directory.resolve() != directory or path.is_symlink() or path.resolve() != path:
        raise ValueError("标注预览路径必须留在素材目录内。")
    directory.mkdir(exist_ok=True)
    return path


def _save_preview(bgr, boxes, elements, text_blocks, path):
    height, width = bgr.shape[:2]
    for box, item in zip(boxes, elements):
        if item["is_container"]:
            color = (170, 170, 170)
            for x in range(box.x, box.right, 9):
                for y in (box.y, box.bottom - 1):
                    cv2.line(bgr, (x, y), (min(x + 5, box.right - 1), y), color, 1)
            for y in range(box.y, box.bottom, 9):
                for x in (box.x, box.right - 1):
                    cv2.line(bgr, (x, y), (x, min(y + 5, box.bottom - 1)), color, 1)
        else:
            cv2.rectangle(bgr, (box.x, box.y), (box.right - 1, box.bottom - 1), (235, 95, 0), 2)
    occupied = np.zeros((height, width), dtype=bool)
    lettering = np.zeros_like(occupied)
    for text, _, _ in text_blocks:
        text.crop(lettering)[:] = True
    for box, item in sorted(zip(boxes, elements), key=lambda pair: pair[1]["is_container"]):
        label = item["id"]
        size, _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, .37, 1)
        label_width, label_height = size[0] + 4, 13
        x = min(box.x, max(0, width - label_width))
        y = min(box.y, max(0, height - label_height))
        upper = max(0, box.y - label_height)
        right = min(x + label_width, max(0, width - label_width))
        positions = [(x, upper), (right, upper), (x, y),
                     (max(0, x - label_width), y),
                     (x, min(box.bottom, max(0, height - label_height)))]
        placements = [Box(px, py, label_width, label_height) for px, py in positions]
        badge = min(placements, key=lambda rect: (
            3 * np.count_nonzero(rect.crop(occupied)) + np.count_nonzero(rect.crop(lettering))))
        badge.crop(occupied)[:] = True
        color = (93, 93, 93) if item["is_container"] else (155, 44, 0)
        if badge.x != x or badge.y not in (y, upper):
            cv2.line(bgr, (x, y), (badge.x + label_width // 2, badge.y + label_height // 2), color, 1)
        region = badge.crop(bgr)
        tint = np.full_like(region, color)
        cv2.addWeighted(tint, .76, region, .24, 0, dst=region)
        cv2.putText(bgr, label, (badge.x + 2, badge.y + 9), cv2.FONT_HERSHEY_SIMPLEX, .37, (255, 255, 255),
                    1, cv2.LINE_AA)
    image = QImage(bgr.data, width, height, bgr.strides[0], QImage.Format.Format_BGR888)
    output = QSaveFile(str(path))
    if not output.open(QIODevice.OpenModeFlag.WriteOnly) or not image.save(output, "PNG") or not output.commit():
        raise OSError(f"无法保存标注预览：{path.name}。")


def detect_reference_elements(
    source_image: str, *, canvas_width: int = 1024, canvas_height: int = 600,
    fit_mode: str = "contain", output_name: str | None = None, max_elements: int = 120,
    asset_inbox: Path | None = None,
) -> dict:
    """Return OCR and visual candidates on the rendered target canvas."""
    if type(max_elements) is not int or not 1 <= max_elements <= MAX_ELEMENTS:
        raise ValueError(f"max_elements 必须是 1–{MAX_ELEMENTS} 的整数。")
    if output_name is not None:
        _name(output_name, "output_name")
    if isinstance(source_image, str) and PureWindowsPath(source_image).anchor:
        raise ValueError("source_image 必须是素材目录内的相对路径。")
    root = (_INBOX if asset_inbox is None else asset_inbox).resolve()
    canvas, transform = _load_reference_canvas(root, source_image, canvas_width, canvas_height, fit_mode)
    path = _preview_path(root, source_image, output_name)
    rgba = np.frombuffer(canvas.constBits(), dtype=np.uint8).reshape(canvas_height, canvas_width, 4)
    bgr = cv2.cvtColor(rgba, cv2.COLOR_RGBA2BGR)
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    blocks = _ocr_blocks(bgr)
    boxes, fallback, candidates, tables = _candidates(bgr, gray, blocks, max_elements)
    elements, text_blocks = _describe(boxes, fallback, blocks, bgr, gray, tables)
    _save_preview(bgr, boxes, elements, blocks, path)
    warnings = ([f"候选框共 {candidates} 个，已保留 {len(boxes)} 个。可提高 max_elements 查看其余候选。"]
                if candidates > max_elements else [])
    return dict(source_image=source_image, canvas_width=canvas_width, canvas_height=canvas_height,
                fit_mode=fit_mode, transform=transform, annotated_preview=path.relative_to(root).as_posix(),
                annotated_preview_abs=str(path), element_count=len(elements), text_count=len(text_blocks),
                elements=elements, text_blocks=text_blocks, warnings=warnings)
