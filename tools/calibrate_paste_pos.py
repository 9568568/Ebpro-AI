"""Paste one bit_switch and record the user-pointed button center after 3s."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import time

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.clipboard_sniffer import TEMPLATE_DIR, find_ebpro, load_template_payloads, write_clipboard_payloads


PASTE_ANCHOR_PATH = TEMPLATE_DIR / "paste_anchor.json"


def main() -> int:
    try:
        import uiautomation as auto
        import win32api

        payloads = load_template_payloads("bit_switch")
        with auto.UIAutomationInitializerInThread():
            main_win = find_ebpro(auto)
            existing = main_win.WindowControl(
                searchDepth=2,
                Compare=lambda control, depth: not control.IsOffscreen
                and control.GetWindowPattern() is not None
                and control.GetWindowPattern().IsModal,
            )
            if existing.Exists(maxSearchSeconds=0.1, searchIntervalSeconds=0.05):
                raise RuntimeError("请先关闭 EasyBuilder Pro 的弹窗，再选择目标编辑页面。")
            main_win.SetActive()
            main_win.SetFocus()
            mdi = main_win.WindowControl(searchDepth=2, SubName="WINDOW_")
            if not mdi.Exists(2):
                raise RuntimeError("未找到 WINDOW_ MDI 编辑窗口。")
            rect = mdi.BoundingRectangle
            if rect.right - rect.left <= 64 or rect.bottom - rect.top <= 64:
                raise RuntimeError("编辑窗口尺寸过小，请展开画布。")
            cx = int((rect.left + rect.right) / 2)
            canvas_top = rect.top + min(64, max(32, (rect.bottom - rect.top) // 10))
            cy = int((canvas_top + rect.bottom) / 2)
            write_clipboard_payloads(payloads)
            auto.Click(cx, cy)
            main_win.SendKeys("{Ctrl}v", waitTime=0.25)
            print("请将鼠标移动到刚刚粘贴出来的按钮正中心，3 秒后自动记录其屏幕坐标", flush=True)
            for seconds in (3, 2, 1):
                print(f"{seconds}...", flush=True)
                time.sleep(1)
            target_x, target_y = win32api.GetCursorPos()

        anchor = {"target_x": target_x, "target_y": target_y}
        PASTE_ANCHOR_PATH.parent.mkdir(parents=True, exist_ok=True)
        PASTE_ANCHOR_PATH.write_text(json.dumps(anchor, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"已记录屏幕坐标：({target_x}, {target_y})", flush=True)
        print(f"已保存：{PASTE_ANCHOR_PATH}", flush=True)
        print("保持窗口位置、显示缩放和画布视图一致；发生变化后请重新校准。", flush=True)
    except KeyboardInterrupt:
        print("\n校准已取消，未保存新坐标。", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"校准失败：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
