"""Visit every property tab and export visible input values without editing them."""
from __future__ import annotations

from collections import Counter
import json
import sys
import time

if __package__:
    from .clipboard_sniffer import TEMPLATE_DIR, find_ebpro
    from .template_schema import write_json_atomic
else:
    from clipboard_sniffer import TEMPLATE_DIR, find_ebpro
    from template_schema import write_json_atomic


def read_value(control, kind):
    errors = []
    if kind == "CheckBoxControl":
        try:
            state = control.GetTogglePattern().ToggleState
            return {0: False, 1: True, 2: "Indeterminate"}.get(state, state), "TogglePattern", errors
        except Exception as exc:
            errors.append(str(exc))
    elif kind == "RadioButtonControl":
        try:
            return bool(control.GetSelectionItemPattern().IsSelected), "SelectionItemPattern", errors
        except Exception as exc:
            errors.append(str(exc))
    else:
        try:
            getter = getattr(control, "GetValuePattern", None)
            pattern = getter() if getter else None
            if pattern is not None:
                return str(pattern.Value), "ValuePattern", errors
        except Exception as exc:
            errors.append(str(exc))
        if kind == "ComboBoxControl":
            try:
                selected = control.GetSelectionPattern().GetSelection()
                names = [item.Name for item in selected]
                if names:
                    return names[0] if len(names) == 1 else names, "SelectionPattern", errors
            except Exception as exc:
                errors.append(str(exc))
    try:
        pattern = control.GetLegacyIAccessiblePattern()
        if pattern is not None:
            return str(pattern.Value), "LegacyIAccessiblePattern", errors
    except Exception as exc:
        errors.append(str(exc))
    return None, "unavailable", errors or ["控件未提供可读取的当前值模式。"]


def select_tab(dialog, name, occurrence):
    tab = dialog.TabItemControl(Name=name, foundIndex=occurrence)
    if not tab.Exists(0.3):
        raise RuntimeError(f"选项卡已消失：{name!r}，第 {occurrence} 个同名项。")
    # MFC property sheets may update UIA selection without receiving the tab
    # notification that swaps the actual page. Click first to trigger it.
    dialog.SetActive()
    tab.Click()
    time.sleep(0.15)


def scan_dialog(auto, dialog):
    tabs, original, counts = [], None, Counter()
    for item, depth in auto.WalkControl(dialog, includeTop=False):
        if item.ControlType != auto.ControlType.TabItemControl:
            continue
        name = item.Name or ""
        counts[name] += 1
        descriptor = {"TabName": name, "AutomationId": item.AutomationId,
                      "Occurrence": counts[name], "Depth": depth}
        tabs.append(descriptor)
        try:
            if item.GetSelectionItemPattern().IsSelected:
                original = descriptor
        except Exception:
            pass
    if not tabs:
        raise RuntimeError("属性窗口内没有找到 TabItemControl。")
    kinds = {getattr(auto.ControlType, name): name for name in (
        "EditControl", "ComboBoxControl", "CheckBoxControl", "RadioButtonControl")}
    report = {"version": 1, "DialogName": dialog.Name, "tabs": [], "controls": [], "errors": []}
    try:
        for index, descriptor in enumerate(tabs, 1):
            tab_report = {**descriptor, "ControlCount": 0, "errors": []}
            report["tabs"].append(tab_report)
            print(f"\n=== 选项卡 {index}/{len(tabs)}：{descriptor['TabName']} ===", flush=True)
            try:
                select_tab(dialog, descriptor["TabName"], descriptor["Occurrence"])
                for control, depth in auto.WalkControl(dialog, includeTop=False):
                    try:
                        kind = kinds.get(control.ControlType)
                        if kind is None or control.IsOffscreen:
                            continue
                        value, source, errors = read_value(control, kind)
                        record = {"TabName": descriptor["TabName"], "TabIndex": index,
                                  "ControlType": kind, "Name": control.Name,
                                  "AutomationId": control.AutomationId, "Value": value,
                                  "ValueSource": source}
                        if errors:
                            record["ValueReadNotes"] = errors
                        report["controls"].append(record)
                        tab_report["ControlCount"] += 1
                        print(json.dumps(record, ensure_ascii=False), flush=True)
                    except Exception as exc:
                        tab_report["errors"].append(f"读取控件失败：{exc}")
            except Exception as exc:
                tab_report["errors"].append(str(exc))
            for error in tab_report["errors"]:
                print(f"扫描提示：{error}", file=sys.stderr)
    finally:
        if original is not None:
            try:
                select_tab(dialog, original["TabName"], original["Occurrence"])
            except Exception as exc:
                report["errors"].append(f"无法恢复原选项卡：{exc}")
    report["complete"] = not report["errors"] and all(not tab["errors"] for tab in report["tabs"])
    return report


def main():
    print("请先打开 EasyBuilder Pro 控件属性弹窗。扫描只切换选项卡并读取值，不点击确定或修改输入值。", flush=True)
    try:
        import uiautomation as auto

        with auto.UIAutomationInitializerInThread():
            main_win = find_ebpro(auto)
            dialog = main_win.WindowControl(searchDepth=1, SubName="属性")
            if not dialog.Exists(2):
                raise RuntimeError("主窗口下未找到属性对话框，请先手动打开控件属性。")
            dialog.SetActive()
            report = scan_dialog(auto, dialog)
            report["MainWindowName"] = main_win.Name
        path = TEMPLATE_DIR / "dialog_schema_dump.json"
        write_json_atomic(path, report)
        print(f"\n已保存：{path}；共 {len(report['tabs'])} 个选项卡、{len(report['controls'])} 条属性。", flush=True)
        print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
        return 0 if report["complete"] else 2
    except KeyboardInterrupt:
        print("\n扫描已取消。", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"扫描失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
