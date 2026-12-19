"""Inspect tabs and visible edits/buttons in an EasyBuilder Pro dialog."""

from __future__ import annotations

from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.clipboard_sniffer import find_ebpro


RUN_STEPS = (
    "运行步骤：先在 EasyBuilder Pro 中选中一个按钮并按 Enter 打开属性弹窗，"
    "切换到包含 X/Y/宽/高 的选项卡，再运行 python tools/inspect_dialog.py。"
)


def find_dialog(main_window):
    """Use the owner's last active popup even when the terminal has focus."""
    import ctypes
    from ctypes import wintypes

    get_last_active_popup = ctypes.WinDLL("user32", use_last_error=True).GetLastActivePopup
    get_last_active_popup.argtypes = [wintypes.HWND]
    get_last_active_popup.restype = wintypes.HWND
    main_handle = main_window.NativeWindowHandle
    popup_handle = get_last_active_popup(main_handle) if main_handle else 0

    def is_active_dialog(control, depth):
        if control.IsOffscreen or not control.IsEnabled:
            return False
        if popup_handle and popup_handle != main_handle:
            return control.NativeWindowHandle == popup_handle
        # Some UIA providers expose a modal window without a native HWND.
        pattern = control.GetWindowPattern()
        return pattern is not None and pattern.IsModal

    dialog = main_window.WindowControl(searchDepth=2, Compare=is_active_dialog)
    if not dialog.Exists(maxSearchSeconds=2, searchIntervalSeconds=0.2):
        raise RuntimeError("未在主窗口下两层内找到当前激活且可见的属性对话框。" + RUN_STEPS)
    return dialog


def current_value(control) -> str:
    try:
        pattern = control.GetValuePattern()
        if pattern is None:
            return "<不支持 ValuePattern>"
        return str(pattern.Value)
    except Exception as exc:
        # Buttons commonly do not expose ValuePattern; still print their data.
        return f"<无法读取 ValuePattern：{exc}>"


def inspect_dialog(auto, dialog) -> None:
    print(f"属性对话框：{dialog.Name!r}, AutomationId={dialog.AutomationId!r}")
    print("\n选项卡（TabItemControl）：")
    tab_count = 0
    visible_count = 0
    # Collect controls once so output is grouped without changing the active tab.
    fields = []
    for control, depth in auto.WalkControl(dialog, includeTop=False):
        try:
            kind = control.ControlType
            if kind == auto.ControlType.TabItemControl:
                tab_count += 1
                print(f"  [{tab_count}] Name={control.Name!r}, AutomationId={control.AutomationId!r}")
            elif kind in (auto.ControlType.EditControl, auto.ControlType.ButtonControl):
                if not control.IsOffscreen:
                    fields.append((control, depth, kind))
        except Exception as exc:
            print(f"读取控件失败（界面可能已变化）：{exc}", file=sys.stderr)

    print("\n当前可见的输入框和按钮：")
    for index, (control, depth, kind) in enumerate(fields, start=1):
        try:
            rect = control.BoundingRectangle
            kind_name = "EditControl" if kind == auto.ControlType.EditControl else "ButtonControl"
            print(
                f"[{index}] {kind_name}, depth={depth}\n"
                f"  Name: {control.Name!r}\n"
                f"  AutomationId: {control.AutomationId!r}\n"
                f"  ClassName: {control.ClassName!r}\n"
                f"  Value: {current_value(control)!r}\n"
                f"  BoundingRectangle: left={rect.left}, top={rect.top}, "
                f"right={rect.right}, bottom={rect.bottom}, "
                f"width={rect.right - rect.left}, height={rect.bottom - rect.top}"
            )
            visible_count += 1
        except Exception as exc:
            print(f"读取控件 [{index}] 失败（界面可能已变化）：{exc}", file=sys.stderr)
    print(f"\n共找到 {tab_count} 个选项卡，成功读取 {visible_count} 个可见输入框/按钮。")


def main() -> int:
    print(RUN_STEPS)
    if sys.platform != "win32":
        print("此工具仅支持 Windows 10/11。", file=sys.stderr)
        return 1
    try:
        import uiautomation as auto

        with auto.UIAutomationInitializerInThread():
            main_window = find_ebpro(auto)
            print(f"主窗口：{main_window.Name!r}")
            inspect_dialog(auto, find_dialog(main_window))
    except Exception as exc:
        print(f"探测失败：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
