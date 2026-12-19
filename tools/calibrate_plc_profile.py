"""421s bench runner. Use only disposable DemoA/DemoB copies.

Import run_pair from a bench session in the repository root. The fixture is deliberately separate
from the product service. Captures are never blindly registered as profiles.
"""
import json
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from core import ebpro_native_bridge as bridge
from core.ebpro_executor import editor_instances, serialized
from core.plc_active_batch import page_records
from core.plc_calibration import Sample, candidate, certify
from core.plc_driver_registry import rule_for
from core.plc_panels import inspect_panel
from core.plc_profile import digest, frame, single
from core.plc_reconcile import geometry


def _close_owned(process):
    """Only the original Popen handle can be terminated, never a PID lookup."""
    import win32gui
    import win32process
    if process.poll() is not None:
        return
    try:
        for row in editor_instances():
            hwnd = row["hwnd"]
            if (row["pid"] == process.pid and process.poll() is None
                    and win32process.GetWindowThreadProcessId(hwnd)[1] == process.pid):
                win32gui.PostMessage(hwnd, 16, 0, 0)
                break
        process.wait(timeout=6)
    except (OSError, RuntimeError, subprocess.TimeoutExpired, win32gui.error):
        pass
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)


def _resume_owned(proc):
    """Resume the only thread after job assignment, closing the child launch race."""
    import ctypes
    from ctypes import wintypes as wt
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateToolhelp32Snapshot.restype = kernel.OpenThread.restype = wt.HANDLE
    snap = kernel.CreateToolhelp32Snapshot(4, 0)  # TH32CS_SNAPTHREAD
    if snap == wt.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        entry = (wt.DWORD * 7)()
        entry[0] = ctypes.sizeof(entry)
        ok = kernel.Thread32First(wt.HANDLE(snap), ctypes.byref(entry))
        while ok:
            if entry[3] == proc.pid and proc.poll() is None:
                thread = kernel.OpenThread(0x0002, False, entry[2])
                if not thread:
                    raise ctypes.WinError(ctypes.get_last_error())
                try:
                    if proc.poll() is None and kernel.ResumeThread(wt.HANDLE(thread)) == 1:
                        return
                finally:
                    kernel.CloseHandle(wt.HANDLE(thread))
                break
            ok = kernel.Thread32Next(wt.HANDLE(snap), ctypes.byref(entry))
        raise RuntimeError("测试进程启动失败")
    finally:
        kernel.CloseHandle(wt.HANDLE(snap))


@contextmanager
def bench_editor(executable, project, *, timeout=240):
    """One disposable editor per session. Keep the handle until cleanup is confirmed."""
    import win32gui
    import win32job
    from core.ebpro_executor import EBProExecutor
    project = Path(project).resolve(strict=True)
    executable = Path(executable).resolve(strict=True)
    local = Path(__file__).resolve().parents[1] / ".local"
    root = project.parent
    if root not in (local / "baton3", local / "baton4"):
        raise ValueError("仅限标定目录")
    if (not project.is_relative_to(root) or not project.name.startswith("Demo")
            or project.suffix != ".emtp" or executable.name.casefold() != "easybuilder pro.exe"
            or any(r["project"] == project.name for r in editor_instances())):
        raise ValueError("仅允许未打开的自建 Demo 副本")
    journal = root / "sessions.jsonl"
    from uuid import uuid4
    job = win32job.CreateJobObject(None, 'Demo-' + uuid4().hex)
    info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
    # Descendants inherit this private job, including helpers started during shutdown.
    info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, info)
    timer = proc = None
    expired = threading.Event()

    def log(event):
        with journal.open("a", encoding="utf8") as stream:
            print(json.dumps(dict(pid=proc.pid, project=project.name, event=event, time=time.time())), file=stream)

    def deadline():
        expired.set()
        _close_owned(proc)

    try:
        # The PySide regression runner is headless. The real 421s process needs a desktop.
        import os
        env = os.environ.copy()
        env.pop("QT_QPA_PLATFORM", None)
        proc = subprocess.Popen([str(executable), str(project)], stdin=subprocess.DEVNULL, env=env,
                                creationflags=0x00000004)  # CREATE_SUSPENDED
        log("started")
        win32job.AssignProcessToJobObject(job, proc._handle)
        _resume_owned(proc)
        timer = threading.Timer(timeout, deadline)
        timer.daemon = True
        timer.start()
        until = time.monotonic() + min(45, timeout)
        while time.monotonic() < until and proc.poll() is None:
            rows = [r for r in editor_instances() if r["pid"] == proc.pid and r["project"] == project.name
                    and win32gui.IsWindowEnabled(r["hwnd"])]
            if len(rows) == 1:
                ex = EBProExecutor(timeout=12)
                ex.select_instance(hwnd=rows[0]["hwnd"])
                yield ex
                if expired.is_set():
                    raise TimeoutError("测试实例已超时关闭")
                return
            time.sleep(.15)
        raise RuntimeError("未找到本次拉起的测试副本")
    finally:
        try:
            if timer is not None:
                timer.cancel()
                if timer.is_alive():
                    timer.join()
            if proc is not None:
                _close_owned(proc)
        finally:
            job.Close()
            if proc is not None:
                proc.wait(timeout=10)
                log("timeout" if expired.is_set() else "exited")


def control(device, area, offset, *, target=False, kind="numeric", writable=False,
            data_format="16-bit Signed", action="复归型", block=1):
    if kind == "numeric":
        if data_format not in {"16-bit Signed", "32-bit Signed", "32-bit Float"}:
            raise ValueError("未标定的数值格式")
        fmt = {"1952": data_format}
        if writable:
            fmt.update({"1200": "0", "1203": "9999"})
        props = {"格式": fmt, "一般属性": {"1206": writable}}
    elif kind == "bit_switch" and action in ("复归型", "切换开关"):
        props = {"一般属性": {"1151": action}}
    elif kind == "bit_lamp" and not writable:
        props = {}
    else:
        raise ValueError("控件类型或写入权限不符")
    number = str(offset)
    if area in {"DBn", "DBDn", "DBnBit"}:
        scale = 100000 if area == "DBnBit" else 10000
        if type(block) is not int or not 1 <= block <= 65535 or not 0 <= int(offset) < scale:
            raise ValueError("DB 块或偏移无法编码")
        number = block * scale + int(offset)
    return dict(type=kind, device=device, address=f"{area}-{number}", x=320 if target else 100,
                y=120, width=144, height=39, properties=props)


def expected_fields(widget):
    area, offset = widget["address"].split("-")
    truth = dict(description="", device=widget["device"], area=area, offset=offset,
                 safety="absent", restriction="无")
    if widget["type"] == "bit_switch":
        return dict(truth, primary_write="confirmed", primary_write_address=widget["address"],
                    action=widget["properties"]["一般属性"]["1151"])
    truth.update(primary_read="confirmed", primary_read_address=widget["address"], primary_write="absent")
    if widget["type"] == "numeric":
        enabled = widget["properties"]["一般属性"]["1206"]
        truth.update(input_enabled=enabled, notification="absent", data_format=widget["properties"]["格式"]["1952"],
                     integer_digits="4", decimals="0", password=False, constant=True, dynamic=False,
                     conversion="无", alarm=False, lower="0", upper="9999",
                     dynamic_lower="absent", dynamic_upper="absent")
        if enabled:
            truth.update(primary_write="confirmed", primary_write_address=widget["address"], separate_write=False)
    return truth


def panel(ex, project, widget, index):
    fields = inspect_panel(ex, geometry(ex, (project, 10)), index)
    if fields != expected_fields(widget):
        raise RuntimeError("属性、权限、动作或安全状态不符")
    return fields


def inspect_copy(ex, project):
    hwnd, pid = ex.requested_instance
    ex._verify_editor_target(hwnd, pid)
    if not any(e["hwnd"] == hwnd and e["pid"] == pid and e["project"] == project for e in editor_instances()):
        raise RuntimeError("测试副本身份变化")
    args = pid, ex.ebpro_executable
    if bridge.ping_native(*args)["active_window"] != 10:
        raise RuntimeError("请先打开测试副本第 10 页")
    return bridge.read_canvas_native(*args, 10)


@serialized
def capture(ex, project, widget):
    if inspect_copy(ex, project) or geometry(ex, (project, 10))["widgets"]:
        raise ValueError("仅在已核实的空白测试页采首件")
    result = ex.place_widgets([widget], window_no=10)
    if result.get("external_dialog_count") != 1 or result.get("count") != 1:
        raise RuntimeError("未核实首件属性窗")
    fields = panel(ex, project, widget, 1)
    raw = inspect_copy(ex, project)
    return Sample(project, fields["offset"], raw, frame(ex, widget)), fields


@serialized
def blind(ex, sample, predicted, widget, source_fields):
    import win32gui
    from core.plc_baseline import stable
    hwnd, pid = ex.requested_instance
    actual = inspect_copy(ex, sample.copy_id)
    if stable(actual) != stable(sample.raw):
        raise ValueError("首件现场变化")
    result = bridge.paste_blobs_native(pid, ex.ebpro_executable, [ex._stamp_unique_clipboard_id(predicted)],
                                       window_no=10, active_guard=(win32gui.GetWindowText(hwnd), actual))
    if result["pasted"] != 1 or result["active_window"] != 10:
        raise RuntimeError("盲测回执不匹配")
    records = page_records(inspect_copy(ex, sample.copy_id), 10)[2]
    if records != [single(raw, widget["type"], widget["device"])[1] for raw in (sample.raw, predicted)]:
        raise RuntimeError("盲测对象正文不一致")
    fields = panel(ex, sample.copy_id, widget, 2)
    expected = dict(source_fields, offset=widget["address"].split("-")[1])
    for key in ("primary_read_address", "primary_write_address"):
        if key in expected:
            expected[key] = widget["address"]
    if fields != expected:
        raise RuntimeError("第三地址属性不符")
    return records, fields


def run_pair(copies, driver, device, area, accept_copy, *, kind="numeric", writable=False):
    """accept_copy is a separate bench save/reopen/compile operation, never a product fallback."""
    if len(copies) != 2 or set(copies) != {"DemoA.emtp","DemoB.emtp"}:
        raise ValueError("需要两份独立 Demo 副本")
    rule = rule_for(driver)
    bits = 16 if kind == "numeric" else 1
    if (not rule or rule["areas"].get(area) != bits or not device.startswith("Bench")
            or (writable or kind == "bit_switch") and area in rule["read_only"]):
        raise ValueError("测试设备、权限或区不符")
    from core.plc_devices import _SIGNATURES
    if len({ex.requested_instance for ex in copies.values()}) != 2:
        raise ValueError("需要两份已分别选定的测试副本")
    samples, fields = [], []
    for (project, ex), offset in zip(copies.items(), ("20", "84"), strict=True):
        sample, observed = capture(ex, project, control(device, area, offset, kind=kind, writable=writable))
        signature, _, _ = single(sample.raw, kind, device)
        if _SIGNATURES.get(bytes.fromhex(signature)) != driver:
            raise ValueError("当前副本驱动不符合计划")
        samples.append(sample)
        fields.append(observed)
    target = control(device, area, "124", target=True, kind=kind, writable=writable)
    profile, predicted = candidate(samples, driver=driver, area=area, kind=kind, device=device, bits=bits,
                                   alignment=bits, blind=target["address"].split("-")[1], target_frame=frame(ex, target))
    receipts = []
    for s, blob, source in zip(samples, predicted, fields, strict=True):
        after, observed = blind(copies[s.copy_id], s, blob, target, source)
        receipts.append(dict(copy_id=s.copy_id, after=after, panel=observed))
    for row in receipts:
        reopened, truth, errors, size = accept_copy(row["copy_id"], target)
        row.update(reopened=reopened, reopened_panel=truth, errors=errors, compiled_bytes=size)
    result = certify(samples, profile, predicted, device, receipts[0]["panel"], receipts)
    result.update(properties=target["properties"], sizes=[[144,39]], offset_digits=[5] if area == "DBn" else [2,3])
    data = (json.dumps(result, ensure_ascii=False, indent=2)+"\n").encode()
    return data, digest(data)
