"""Print all EditControl descendants of the EasyBuilder Pro main window."""

from __future__ import annotations

from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.clipboard_sniffer import find_ebpro


def current_text(control) -> str:
    """ValuePattern is authoritative for edit controls, including empty text."""
    errors = []
    for getter in (control.GetValuePattern, control.GetLegacyIAccessiblePattern):
        try:
            pattern = getter()
            if pattern is not None:
                return str(pattern.Value)
        except Exception as exc:
            errors.append(str(exc))
    return "<无法读取文本值" + (": " + "; ".join(errors) if errors else "") + ">"


def main() -> int:
    if sys.platform != "win32":
        print("此工具仅支持 Windows 10/11。", file=sys.stderr)
        return 1
    try:
        import uiautomation as auto

        with auto.UIAutomationInitializerInThread():
            window = find_ebpro(auto)
            print(f"主窗口：{window.Name!r}")
            count = 0
            for control, depth in auto.WalkControl(window, includeTop=False):
                try:
                    if control.ControlType != auto.ControlType.EditControl:
                        continue
                    count += 1
                    rect = control.BoundingRectangle
                    print(
                        f"[{count}] depth={depth}\n"
                        f"  Name: {control.Name!r}\n"
                        f"  AutomationId: {control.AutomationId!r}\n"
                        f"  ClassName: {control.ClassName!r}\n"
                        f"  Value: {current_text(control)!r}\n"
                        f"  BoundingRectangle: left={rect.left}, top={rect.top}, "
                        f"right={rect.right}, bottom={rect.bottom}, "
                        f"width={rect.right - rect.left}, height={rect.bottom - rect.top}"
                    )
                except Exception as exc:
                    print(f"读取控件失败（界面可能已变化）：{exc}", file=sys.stderr)
            print(f"共找到 {count} 个 EditControl。请打开含 X、Y、宽、高输入框的属性窗口后再次运行。")
    except Exception as exc:
        print(f"探测失败：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
