/*
 * native/ebpro_attach.c — Tiny 32-bit helper to load ebpro_bridge.dll into
 * a running 32-bit EasyBuilder Pro.exe process by PID.
 *
 * Usage: ebpro_attach.exe <pid> <full_path_to_ebpro_bridge.dll>
 */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdio.h>
#include <stdlib.h>

int wmain(int argc, wchar_t** argv) {
    if (argc < 3) {
        fwprintf(stderr, L"Usage: ebpro_attach.exe <pid> <dll_path>\n");
        return 2;
    }
    DWORD pid = (DWORD)_wtol(argv[1]);
    const wchar_t* dll_path = argv[2];
    size_t bytes = (wcslen(dll_path) + 1) * sizeof(wchar_t);

    HANDLE hProc = OpenProcess(
        PROCESS_CREATE_THREAD | PROCESS_QUERY_INFORMATION |
        PROCESS_VM_OPERATION | PROCESS_VM_WRITE | PROCESS_VM_READ,
        FALSE, pid
    );
    if (!hProc) {
        fwprintf(stderr, L"OpenProcess(%lu) failed: %lu\n", pid, GetLastError());
        return 3;
    }
    LPVOID remote = VirtualAllocEx(hProc, NULL, bytes, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
    if (!remote) {
        fwprintf(stderr, L"VirtualAllocEx failed: %lu\n", GetLastError());
        CloseHandle(hProc);
        return 4;
    }
    if (!WriteProcessMemory(hProc, remote, dll_path, bytes, NULL)) {
        fwprintf(stderr, L"WriteProcessMemory failed: %lu\n", GetLastError());
        VirtualFreeEx(hProc, remote, 0, MEM_RELEASE);
        CloseHandle(hProc);
        return 5;
    }
    FARPROC load_lib = GetProcAddress(GetModuleHandleW(L"kernel32.dll"), "LoadLibraryW");
    HANDLE hThread = CreateRemoteThread(hProc, NULL, 0, (LPTHREAD_START_ROUTINE)load_lib, remote, 0, NULL);
    if (!hThread) {
        fwprintf(stderr, L"CreateRemoteThread failed: %lu\n", GetLastError());
        VirtualFreeEx(hProc, remote, 0, MEM_RELEASE);
        CloseHandle(hProc);
        return 6;
    }
    WaitForSingleObject(hThread, 5000);
    DWORD exit_code = 0;
    GetExitCodeThread(hThread, &exit_code);
    CloseHandle(hThread);
    VirtualFreeEx(hProc, remote, 0, MEM_RELEASE);
    CloseHandle(hProc);
    if (exit_code == 0) {
        fwprintf(stderr, L"LoadLibraryW returned NULL in target process.\n");
        return 7;
    }
    wprintf(L"OK hmod=0x%08lX\n", exit_code);
    return 0;
}
