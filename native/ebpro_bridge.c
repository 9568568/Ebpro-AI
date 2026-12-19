/*
 * native/ebpro_bridge.c — 32-bit in-process native bridge v3 for EasyBuilder Pro V6.10.02.421s.
 *
 * Exposes a local named pipe (\\.\pipe\weintek_ebpro_bridge_v3_<pid>) running synchronous
 * UI-thread commands inside EasyBuilder Pro:
 *   cmd = 1  : PING (returns base VA + active window number)
 *   cmd = 2  : IMPORT_PAIR (insert two-state PNG pair into active CEBDoc picture library)
 *   cmd = 3  : SWITCH_WINDOW (natively open if closed, activate MDI window, verify active no)
 *   cmd = 4  : PASTE_BLOBS (optionally switch window, deserialize N EBClipboardObject blobs
 *              directly via CEBDoc::PasteFromMemory, refresh view & mark modified once)
 *   cmd = 5  : GET_WINDOWS (list existing window numbers + open/active flags from WindowMgr)
 *   cmd = 6  : READ_ACTIVE_CANVAS (serialize the active window's selectable objects)
 *   cmd = 11 : ENUM_CANVAS_OBJECTS (read the active window's objects and inclusive geometry)
 *   cmd = 7  : CLEAR_ACTIVE_CANVAS (delete the active window's selectable objects)
 *   cmd = 8  : CREATE_WINDOW
 *   cmd = 9  : GET_WINDOW_PROPS
 *   cmd = 10 : SET_WINDOW_PROPS
 *   cmd = 99 : UNLOAD (unsubclass main HWND cleanly and FreeLibraryAndExitThread)
 */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdint.h>
#include <limits.h>
#include <string.h>
#include <stdio.h>
#include <wchar.h>

/* Verified RVAs for EasyBuilder Pro V6.10.02.421s (ImageBase = 0x00400000) */
#define RVA_GET_MAIN_FRAME      0x001B1EA0u  /* 0x005B1EA0: CMainFrame* __cdecl () */
#define RVA_GET_ACTIVE_DOC_FAST 0x00875D80u  /* 0x00C75D80: CEBDoc* __cdecl () (nullable) */
#define RVA_GET_PIC_CONTAINER   0x00847DC0u  /* 0x00C47DC0: void* __thiscall (CEBDoc*, int type) */
#define RVA_MARK_MODIFIED       0x008805D0u  /* 0x00C805D0: void __thiscall (CEBDoc*, uint8_t flag) */
#define RVA_DOC_NOTIFY_WIN_MOD  0x00880610u  /* 0x00C80610: void __thiscall (CEBDoc*, int win_no) */
#define RVA_DOC_PASTE_MEM       0x00872AE0u  /* 0x00C72AE0: int  __thiscall (CEBDoc*, const void*, uint32_t) */

#define RVA_GET_WIN_MGR         0x015B8BD0u  /* 0x019B8BD0: void* __cdecl () */
#define RVA_WINMGR_GET_ACTIVE   0x015B9930u  /* 0x019B9930: int  __thiscall (void*) */
#define RVA_WINMGR_EXISTS       0x015B9A20u  /* 0x019B9A20: int  __thiscall (void*, int win_no) */
#define RVA_WINMGR_IS_OPEN      0x015B9A60u  /* 0x019B9A60: int  __thiscall (void*, int win_no) */
#define RVA_WINMGR_SELECTED     0x015C49E0u  /* Selected-object vector used at 0x00FDCCD7. */
#define RVA_FREE_VECTOR         0x00113360u  /* Matching vector deallocator at 0x00FDCD20. */
#define RVA_MAINFRAME_OPEN_WIN  0x00CBE8B0u  /* 0x010BE8B0: void __thiscall (CMainFrame*, int win_no) */
#define RVA_MAINFRAME_ACTIVATE  0x00CBE280u  /* 0x010BE280: void __thiscall (CMainFrame*, int win_no) */

#define RVA_GET_ACTIVE_VIEW     0x00BEEF40u  /* 0x00FEEF40: CEBView* __cdecl () */
#define RVA_VIEW_CLEAR_SEL      0x00BE0050u  /* 0x00FE0050: void __thiscall (CEBView*, int win_no) */
#define RVA_VIEW_UPDATE_EDIT    0x00BE00F0u  /* 0x00FE00F0: void __thiscall (CEBView*, int flag) */
#define RVA_VIEW_REDRAW         0x00BDCD90u  /* 0x00FDCD90: void __thiscall (CEBView*, int win_no, int a, int b) */
#define RVA_VIEW_DELETE_SEL     0x00BEF8A0u  /* WM_COMMAND 0x666F at 0x02778278. */
#define RVA_VIEW_SELECT_ALL     0x00BEFD30u  /* Ctrl+A (0x666C); jumps to 0x00FF6AF0. */
#define RVA_VIEW_SELECTION_RECT 0x00BDCC70u  /* Used for Copy at 0x00C239E3. */
#define RVA_DOC_SAVE_SELECTION  0x00879CB0u  /* Called before clipboard write at 0x00C23A02. */
#define RVA_FREE_SELECTION      0x01A2B1EAu  /* Matching deallocator called at 0x00C23A1D. */
#define VIEW_DOC_OFFSET         0x80u       /* Owner used by 0x00FE005A and 0x00FEF8E0. */
#define WINMGR_SLOTS_OFFSET     0xB0u
#define WINMGR_SLOTS_END_OFFSET 0xB4u
#define WIN_SLOT_STRIDE         0x40u       /* Slot bounds/index arithmetic at 0x019B9A20. */
#define WIN_SLOT_NAME_OFFSET    4u         /* CStringW assignment at 0x019BB15B. */

/* Window settings and the regular window creation path (0x00C19DA0/0x00CBE3E0). */
#define RVA_DOC_PANEL_WIDTH     0x0083CAB0u
#define RVA_DOC_PANEL_HEIGHT    0x0083CA80u
#define RVA_DOC_TITLE_STYLE     0x0084B380u
#define RVA_WIN_SET_NAME        0x015BB100u
#define RVA_WIN_SET_LAYER       0x015BB190u
#define RVA_WIN_SET_SIZE        0x015BB1C0u
#define RVA_WIN_SET_EXISTS      0x015B6B50u
#define RVA_WIN_SET_OPEN        0x015BA6F0u
#define RVA_WIN_FORMAT_TITLE    0x015C5760u
#define RVA_WIN_READ_POSITION   0x015CD5E0u
#define RVA_WIN_WRITE_POSITION  0x015D1080u
#define RVA_WIN_DEFAULT_NAME    0x00C19CC0u
#define RVA_WIN_ITER_BEGIN      0x015B9940u
#define RVA_WIN_ITER_NEXT       0x015B9970u
#define RVA_WIN_ITER_VALID      0x015DF8F0u
#define RVA_WIN_ITER_END        0x015DDBD0u
#define RVA_PART_GET_RECT       0x015CC290u  /* 0x019CC290 copies the uninflated rectangle at +0x60. */
#define RVA_UPDATE_DEPENDENTS   0x01637440u
#define RVA_NEW_WINDOW_PART     0x00C19EF0u
#define RVA_INSERT_WINDOW_PART  0x00C1B450u
#define RVA_DIRECTORY_UPDATE    0x01137840u
#define RVA_TAB_UPDATE          0x01139090u
#define RVA_CHILD_GET_VIEW      0x00AFC710u
#define RVA_SET_WINDOW_TEXT     0x01A2B12Au
#define RVA_REFRESH_VIEW        0x00BE0040u
#define RVA_STRING_FROM_WIDE    0x02265774u
#define RVA_STRING_WIDE         0x02265770u
#define RVA_STRING_DESTROY      0x02265754u
#define FRAME_DIRECTORY_OFFSET  0x413cu
#define FRAME_TAB_BAR_OFFSET    0x4140u
#define FRAME_CHILDREN_OFFSET   0x4f90u
#define TAB_WIDGET_OFFSET       0x3c8u
#define SLOT_LAYER_OFFSET       0x08u
#define SLOT_OBJECT_LIST_OFFSET 0x18u
#define SLOT_WIDTH_OFFSET       0x38u
#define SLOT_HEIGHT_OFFSET      0x3cu
#define PART_RECT_OFFSET        0x060u
#define PART_CUSTOM_BG_OFFSET   0x0a0u
#define PART_BORDER_COLOR_OFFSET 0x0a4u
#define PART_COLOR_OFFSET       0x0a8u
#define PART_FRAME_OFFSET       0x0b0u
#define PART_TYPE_OFFSET        0x190u
#define PART_FLAGS_OFFSET       0x292u
#define PART_ALTERNATE_WINDOW   0x294u
#define PART_ALTERNATE_X        0x298u
#define PART_ALTERNATE_Y        0x29cu

#define RVA_BASE_PICGROUP_CTOR  0x00E4FB20u  /* 0x0124FB20: void __thiscall (void*) */
#define RVA_GUIDOBJ_CTOR        0x00822840u  /* 0x00C22840: void __thiscall (void*) */
#define RVA_GUIDOBJ_DTOR        0x00823AC0u  /* 0x00C23AC0: void __thiscall (void*) */
#define RVA_BASE_PICGROUP_DTOR  0x00822E00u  /* 0x00C22E00: void __thiscall (void*) */
#define RVA_VT_PICGROUP_BMP     0x0230E778u  /* 0x0270E778 */
#define RVA_VT_PICGROUP_GUID    0x0230E790u  /* 0x0270E790 */
#define RVA_VT_GUIDOBJ_BASE     0x0230E770u  /* 0x0270E770 */
#define RVA_INSERT_GROUP        0x00E4C400u  /* 0x0124C400: int __thiscall (container*, int idx, group*) */
#define RVA_INSERT_PICTURE      0x00E50200u  /* 0x01250200: uint8_t __thiscall (group*, int idx, bmp*) */
#define RVA_BMP_CTOR            0x00AF20F0u  /* 0x00EF20F0: void __thiscall (bmp*) */
#define RVA_BMP_LOAD            0x00AF3430u  /* 0x00EF3430: void __thiscall (bmp*, const MsvcWString*) */
#define RVA_BMP_IS_VALID        0x00AF31C0u  /* 0x00EF31C0: uint8_t __thiscall (bmp*) */
#define RVA_BMP_DTOR            0x00822EE0u  /* 0x00C22EE0: void __thiscall (bmp*) */

#define WM_BRIDGE_EXEC (WM_APP + 0x575)
#define MAX_PAYLOAD_BYTES (32u * 1024u * 1024u)

#define CMD_PING          1u
#define CMD_IMPORT_PAIR   2u
#define CMD_SWITCH_WINDOW 3u
#define CMD_PASTE_BLOBS   4u
#define CMD_GET_WINDOWS   5u
#define CMD_READ_CANVAS   6u
#define CMD_CLEAR_CANVAS  7u
#define CMD_CREATE_WINDOW 8u
#define CMD_GET_WINDOW_PROPS 9u
#define CMD_SET_WINDOW_PROPS 10u
#define CMD_ENUM_CANVAS_OBJECTS 11u
#define CMD_ACTIVE_CAPS 12u
#define CMD_PASTE_ACTIVE 13u
#define CMD_READ_UNSELECTED 14u
#define CMD_WINDOW_UNDERLAYS 15u
#define ACTIVE_PROTOCOL 0x42150001u
#define CMD_UNLOAD        99u
#define STATUS_NOT_AVAILABLE 97u
#define STATUS_WINDOW_MISSING 40u
#define STATUS_WINDOW_EXISTS 41u
#define STATUS_INVALID_LAYER 42u
#define STATUS_INVALID_WINDOW_PROPS 43u
#define STATUS_WINDOW_VERIFY_FAILED 44u
#define STATUS_NO_WRITABLE_CANVAS 31u
#define STATUS_EDITOR_BLOCKED 45u
#define STATUS_EDITOR_EXCEPTION 96u
#define WRITE_SAFETY_REVISION 2u
#define EDITOR_IMAGE_BASE 0x00400000u
#define MAX_WINDOW_NAME_CHARS 256u
#define MAX_WINDOW_SLOTS 2048u
#define MAX_CANVAS_OBJECTS 65536u
#define PICTURE_VECTOR_BEGIN 0x4cu
#define PICTURE_VECTOR_END   0x50u
#define PICTURE_GROUP_STRIDE 8u
#define MAX_PICTURE_GROUPS   1000u

/* 32-bit MSVC std::wstring layout (24 bytes). Setting cap >= 8 forces reading ptr at offset 0. */
typedef struct {
    union {
        wchar_t* ptr;
        wchar_t  buf[8];
    } u;
    uint32_t size;
    uint32_t cap;
} MsvcWString;

typedef struct {
    uint32_t cmd;
    uint32_t arg0;          /* cmd=2: off_wchars; cmd=3: win_no; cmd=4: win_no (0xFFFFFFFF=current) */
    uint32_t arg1;          /* cmd=2: on_wchars;  cmd=4: blob_count */
    uint32_t payload_bytes; /* byte count following header */
} BridgeReqHeader;

typedef struct {
    uint32_t status;        /* 0 = ok, nonzero = error code */
    uint32_t val0;          /* cmd=1/3/5: active_win_no; cmd=4: pasted_count */
    uint32_t val1;          /* cmd=4: active_win_no; cmd=5: win_count */
    uint32_t extra_len;     /* trailing bytes written right after BridgeResp */
    uint8_t  group_id[16];
    uint8_t  frame0_id[16];
    uint8_t  frame1_id[16];
    char     message[128];
} BridgeResp;

typedef struct {
    uint32_t win_no;
    uint32_t flags;         /* bit 0 = is_open, bit 1 = is_active */
} WinEntry;

typedef struct {
    WinEntry entry;
    uint32_t name_chars;
    wchar_t name[MAX_WINDOW_NAME_CHARS];
} NamedWinEntry;

typedef struct {
    int32_t left, top, right, bottom;
} CanvasRect;

typedef struct {
    uint32_t type;
    CanvasRect rect;
} CanvasEntry;

#ifdef __cplusplus
#define _Static_assert static_assert
#endif
_Static_assert(sizeof(CanvasEntry) == 20u, "Unexpected canvas entry layout");

enum {
    PROP_NAME = 1u, PROP_WIDTH = 2u, PROP_HEIGHT = 4u, PROP_X = 8u,
    PROP_Y = 16u, PROP_COLOR = 32u, PROP_LAYERS = 64u, PROP_ALL = 127u,
    WINDOW_PROPS_VERSION = 1u, WINDOW_PROPS_NAME_UNITS = 128u,
};

typedef struct {
    uint32_t fields;
    int32_t width, height, start_x, start_y;
    uint32_t color;
    uint16_t layers[3], name_units;
    wchar_t name[WINDOW_PROPS_NAME_UNITS];
} WindowProps;

_Static_assert(sizeof(WindowProps) == 288u, "Unexpected window settings packet layout");

typedef struct {
    void** begin;
    void** end;
    void** capacity;
} ObjectVector;

typedef struct {
    uint32_t   cmd;
    uint32_t   arg0;
    uint32_t   arg1;
    uint8_t*   payload;
    uint32_t   payload_bytes;
    uint8_t*   extra_out;
    uint32_t   stage;
    BridgeResp resp;
} UiTask;

enum {
    STAGE_WINDOW_CHECK = 1u, STAGE_WINDOW_OPEN, STAGE_SELECTION_CLEAR,
    STAGE_CONTROL_WRITE, STAGE_EDIT_REFRESH, STAGE_CANVAS_REDRAW,
    STAGE_SELECTION_FINISH, STAGE_WINDOW_NOTIFY, STAGE_DOCUMENT_MARK,
};

typedef struct {
    uint32_t code;
    uint32_t stage;
    uint32_t address_rva;
} EditorFault;

typedef void*   (__cdecl    *fn_ptr0)(void);
typedef void*   (__thiscall *fn_get_pic_container)(void*, int);
typedef void    (__thiscall *fn_mark_modified)(void*, uint8_t);
typedef void    (__thiscall *fn_void0)(void*);
typedef void    (__thiscall *fn_void1)(void*, int);
typedef void    (__thiscall *fn_void3)(void*, int, int, int);
typedef int     (__thiscall *fn_int0)(void*);
typedef int     (__thiscall *fn_int1)(void*, int);
typedef int     (__thiscall *fn_paste_mem)(void*, const void*, uint32_t);
typedef int     (__thiscall *fn_insert_group)(void*, int, void*);
typedef uint8_t (__thiscall *fn_insert_picture)(void*, int, void*);
typedef void    (__thiscall *fn_bmp_load)(void*, const MsvcWString*);
typedef uint8_t (__thiscall *fn_bmp_is_valid)(void*);
typedef CanvasRect* (__thiscall *fn_selection_rect)(void*, CanvasRect*);
typedef ObjectVector* (__thiscall *fn_selected)(void*, ObjectVector*, int, int);
typedef void    (__thiscall *fn_save_selection)(void*, void**, uint64_t*, CanvasRect, int);
typedef void    (__cdecl *fn_free_selection)(void*);
typedef void    (__cdecl *fn_free_vector)(void*, size_t, size_t);
typedef void*   (__thiscall *fn_ptr_this)(void*);
typedef void    (__thiscall *fn_void2)(void*, int, int);
typedef void    (__thiscall *fn_set_window_name)(void*, int, void*);
typedef void    (__thiscall *fn_wide)(void*, const wchar_t*);
typedef uint16_t (__thiscall *fn_dimension)(void*);
typedef uint8_t (__thiscall *fn_flag)(void*);
typedef void    (__thiscall *fn_format_title)(void*, void*, int, int);
typedef const wchar_t* (__thiscall *fn_string_text)(void*);
typedef void    (__cdecl *fn_window_dependents)(int, void*);
typedef void*   (__cdecl *fn_default_name)(void**, int);
typedef void*   (__thiscall *fn_iter_begin)(void*, void*, int);
typedef void*   (__thiscall *fn_iter_next)(void*, int, void*);
typedef void    (__thiscall *fn_insert_part)(void*, void**);
typedef POINT*  (__thiscall *fn_read_position)(void*, POINT*, int, int);
typedef void    (__thiscall *fn_write_position)(void*, int, int, int, int, int, int);

static HMODULE       g_hmodule = NULL;
static uintptr_t     g_base = 0;
static HWND          g_main_hwnd = NULL;
static WNDPROC       g_orig_wndproc = NULL;
static volatile LONG g_running = 0;
static EditorFault   g_paste_fault = {0};

#ifdef __cplusplus
extern "C"
#endif
__declspec(dllexport) unsigned __cdecl MaiiWriteSafetyRevision(void) {
    return WRITE_SAFETY_REVISION;
}

static BOOL CALLBACK enum_main_win(HWND hwnd, LPARAM lparam) {
    DWORD pid = 0;
    GetWindowThreadProcessId(hwnd, &pid);
    if (pid != GetCurrentProcessId()) return TRUE;
    if (!IsWindowVisible(hwnd)) return TRUE;
    wchar_t title[256] = {0};
    GetWindowTextW(hwnd, title, 255);
    if (wcsstr(title, L"EasyBuilder Pro") != NULL) {
        *(HWND*)lparam = hwnd;
        return FALSE;
    }
    return TRUE;
}

static void init_msvc_wstring(MsvcWString* ws, wchar_t* text) {
    memset(ws, 0, sizeof(*ws));
    ws->u.ptr = text;
    ws->size = (uint32_t)wcslen(text);
    ws->cap = ws->size < 16 ? 16 : ws->size;
}

static BOOL readable_span(const void* data, size_t bytes) {
    MEMORY_BASIC_INFORMATION info;
    if (!data || !VirtualQuery(data, &info, sizeof(info)) || info.State != MEM_COMMIT ||
        (info.Protect & (PAGE_NOACCESS | PAGE_GUARD))) return FALSE;
    uintptr_t offset = (uintptr_t)data - (uintptr_t)info.BaseAddress;
    return offset < info.RegionSize && bytes <= info.RegionSize - offset;
}

static size_t manager_slot_count(const void* manager) {
    if (!readable_span(manager, WINMGR_SLOTS_END_OFFSET + sizeof(void*))) return 0;
    const uint8_t* base = (const uint8_t*)manager;
    uintptr_t begin = *(const uintptr_t*)(base + WINMGR_SLOTS_OFFSET);
    uintptr_t end = *(const uintptr_t*)(base + WINMGR_SLOTS_END_OFFSET);
    if (!begin || end < begin || (end - begin) % WIN_SLOT_STRIDE ||
        (end - begin) / WIN_SLOT_STRIDE > MAX_WINDOW_SLOTS ||
        !readable_span((const void*)begin, end - begin)) return 0;
    return (end - begin) / WIN_SLOT_STRIDE;
}

static void* open_window_child(const uint8_t* frame, void* manager, int number) {
    if (number < 3 || (size_t)number >= manager_slot_count(manager) ||
        !((fn_int1)(g_base + RVA_WINMGR_IS_OPEN))(manager, number) ||
        !readable_span(frame, FRAME_CHILDREN_OFFSET + sizeof(void*))) return NULL;
    /* The editor iterates this array with the document's slot count (0x010BE343). */
    void* const* children = *(void* const* const*)(frame + FRAME_CHILDREN_OFFSET);
    if (!readable_span(children, ((size_t)number + 1) * sizeof(void*))) return NULL;
    return readable_span(children[number], sizeof(void*)) ? children[number] : NULL;
}

static uint8_t* writable_view(void* doc, void* manager, int number) {
    if (!IsWindowEnabled(g_main_hwnd) || !doc || number < 3 ||
        (size_t)number >= manager_slot_count(manager) ||
        ((fn_int0)(g_base + RVA_WINMGR_GET_ACTIVE))(manager) != number ||
        !((fn_int1)(g_base + RVA_WINMGR_IS_OPEN))(manager, number)) return NULL;
    uint8_t* view = (uint8_t*)((fn_ptr0)(g_base + RVA_GET_ACTIVE_VIEW))();
    if (!readable_span(view, VIEW_DOC_OFFSET + sizeof(void*)) ||
        *(void**)(view + VIEW_DOC_OFFSET) != doc) return NULL;
    return view;
}

static void report_editor_fault(UiTask* task, const EditorFault* fault) {
    task->resp.status = STATUS_EDITOR_EXCEPTION;
    task->resp.extra_len = 0;
    memcpy(task->resp.group_id, fault, sizeof(*fault));
}

static int capture_editor_fault(UiTask* task, EXCEPTION_POINTERS* exception) {
    EditorFault fault = {exception->ExceptionRecord->ExceptionCode, task->stage, UINT32_MAX};
    uintptr_t address = (uintptr_t)exception->ExceptionRecord->ExceptionAddress;
    MEMORY_BASIC_INFORMATION region;
    if (address >= g_base && VirtualQuery((const void*)address, &region, sizeof(region)) &&
        (uintptr_t)region.AllocationBase == g_base) {
        fault.address_rva = (uint32_t)(address - g_base);
    }
    if ((task->cmd == CMD_PASTE_BLOBS || task->cmd == CMD_PASTE_ACTIVE)) g_paste_fault = fault;
    report_editor_fault(task, &fault);
    return EXCEPTION_EXECUTE_HANDLER;
}

static BOOL picture_group_vector(const uint8_t* container, uintptr_t* begin_out, size_t* count_out) {
    if (!readable_span(container, PICTURE_VECTOR_END + sizeof(void*))) return FALSE;
    /* InsertGroup takes the difference of these pointers in 8-byte units (0x0124C42D). */
    uintptr_t begin = *(const uintptr_t*)(container + PICTURE_VECTOR_BEGIN);
    uintptr_t end = *(const uintptr_t*)(container + PICTURE_VECTOR_END);
    if (end < begin || (end - begin) % PICTURE_GROUP_STRIDE) return FALSE;
    size_t count = (end - begin) / PICTURE_GROUP_STRIDE;
    if (count > MAX_PICTURE_GROUPS || (count && !readable_span((const void*)begin, end - begin))) return FALSE;
    *begin_out = begin;
    *count_out = count;
    return TRUE;
}

static int switch_window_internal(int target_win, int* out_active, char* msg, size_t msg_cap) {
    fn_ptr0  get_doc_fast   = (fn_ptr0)(g_base + RVA_GET_ACTIVE_DOC_FAST);
    fn_ptr0  get_main_frame = (fn_ptr0)(g_base + RVA_GET_MAIN_FRAME);
    fn_ptr0  get_win_mgr    = (fn_ptr0)(g_base + RVA_GET_WIN_MGR);
    fn_int1  win_exists     = (fn_int1)(g_base + RVA_WINMGR_EXISTS);
    fn_int1  win_is_open    = (fn_int1)(g_base + RVA_WINMGR_IS_OPEN);
    fn_int0  win_get_active = (fn_int0)(g_base + RVA_WINMGR_GET_ACTIVE);
    fn_void1 mf_open_win    = (fn_void1)(g_base + RVA_MAINFRAME_OPEN_WIN);
    fn_void1 mf_activate    = (fn_void1)(g_base + RVA_MAINFRAME_ACTIVATE);

    if (!IsWindowEnabled(g_main_hwnd)) return STATUS_EDITOR_BLOCKED;
    void* doc = get_doc_fast();
    if (!doc) {
        snprintf(msg, msg_cap, "no active CEBDoc");
        return 1;
    }
    void* mf = get_main_frame();
    if (!mf) {
        snprintf(msg, msg_cap, "no CMainFrame");
        return 10;
    }
    void* mgr = get_win_mgr();
    if (!mgr) {
        snprintf(msg, msg_cap, "no WindowMgr");
        return 11;
    }
    if (target_win < 3 || (size_t)target_win >= manager_slot_count(mgr) || !win_exists(mgr, target_win)) {
        snprintf(msg, msg_cap, "window %d does not exist", target_win);
        return 12;
    }
    if (!win_is_open(mgr, target_win)) {
        mf_open_win(mf, target_win);
    }
    if (!IsWindowEnabled(g_main_hwnd)) return STATUS_EDITOR_BLOCKED;
    if (!win_is_open(mgr, target_win)) return STATUS_NO_WRITABLE_CANVAS;
    if (!writable_view(doc, mgr, target_win)) {
        if (!open_window_child((const uint8_t*)mf, mgr, target_win)) return STATUS_NO_WRITABLE_CANVAS;
        mf_activate(mf, target_win);
    }
    int cur = win_get_active(mgr);
    if (out_active) *out_active = cur;
    if (cur != target_win) {
        snprintf(msg, msg_cap, "switch mismatch: target=%d active=%d", target_win, cur);
        return 13;
    }
    snprintf(msg, msg_cap, "switched to window %d", cur);
    return 0;
}

static void exec_import_pair(UiTask* task) {
    if (!IsWindowEnabled(g_main_hwnd)) {
        task->resp.status = STATUS_EDITOR_BLOCKED;
        return;
    }
    fn_ptr0              get_doc        = (fn_ptr0)(g_base + RVA_GET_ACTIVE_DOC_FAST);
    fn_get_pic_container get_container  = (fn_get_pic_container)(g_base + RVA_GET_PIC_CONTAINER);
    fn_mark_modified     mark_modified  = (fn_mark_modified)(g_base + RVA_MARK_MODIFIED);
    fn_void0             base_grp_ctor  = (fn_void0)(g_base + RVA_BASE_PICGROUP_CTOR);
    fn_void0             guid_ctor      = (fn_void0)(g_base + RVA_GUIDOBJ_CTOR);
    fn_void0             guid_dtor      = (fn_void0)(g_base + RVA_GUIDOBJ_DTOR);
    fn_void0             base_grp_dtor  = (fn_void0)(g_base + RVA_BASE_PICGROUP_DTOR);
    fn_insert_group      insert_group   = (fn_insert_group)(g_base + RVA_INSERT_GROUP);
    fn_insert_picture    insert_picture = (fn_insert_picture)(g_base + RVA_INSERT_PICTURE);
    fn_void0             bmp_ctor       = (fn_void0)(g_base + RVA_BMP_CTOR);
    fn_bmp_load          bmp_load       = (fn_bmp_load)(g_base + RVA_BMP_LOAD);
    fn_bmp_is_valid      bmp_is_valid   = (fn_bmp_is_valid)(g_base + RVA_BMP_IS_VALID);
    fn_void0             bmp_dtor       = (fn_void0)(g_base + RVA_BMP_DTOR);

    uint32_t off_len = task->arg0;
    uint32_t on_len  = task->arg1;
    if (off_len >= MAX_PATH * 2 || on_len >= MAX_PATH * 2 ||
        (off_len + on_len) * sizeof(wchar_t) != task->payload_bytes) {
        task->resp.status = 99;
        snprintf(task->resp.message, sizeof(task->resp.message), "invalid path payload");
        return;
    }

    wchar_t off_path[MAX_PATH * 2];
    wchar_t on_path[MAX_PATH * 2];
    memcpy(off_path, task->payload, off_len * sizeof(wchar_t));
    off_path[off_len] = 0;
    memcpy(on_path, task->payload + off_len * sizeof(wchar_t), on_len * sizeof(wchar_t));
    on_path[on_len] = 0;

    void* doc = get_doc();
    if (!doc) {
        task->resp.status = 1;
        snprintf(task->resp.message, sizeof(task->resp.message), "no active CEBDoc");
        return;
    }
    uint8_t* container = (uint8_t*)get_container(doc, 0);
    uintptr_t begin;
    size_t group_count;
    if (!picture_group_vector(container, &begin, &group_count) || group_count >= MAX_PICTURE_GROUPS) {
        task->resp.status = 2;
        snprintf(task->resp.message, sizeof(task->resp.message), "no project PicturesGroupContainer");
        return;
    }

    uint8_t bmp0[32], bmp1[32];
    memset(bmp0, 0, sizeof(bmp0));
    memset(bmp1, 0, sizeof(bmp1));
    bmp_ctor(bmp0);
    bmp_ctor(bmp1);

    MsvcWString ws_off, ws_on;
    init_msvc_wstring(&ws_off, off_path);
    init_msvc_wstring(&ws_on, on_path);

    bmp_load(bmp0, &ws_off);
    if (!bmp_is_valid(bmp0)) {
        DWORD attr = GetFileAttributesW(off_path);
        bmp_dtor(bmp1);
        bmp_dtor(bmp0);
        task->resp.status = 3;
        snprintf(task->resp.message, sizeof(task->resp.message), "off load fail attr=0x%lX", attr);
        return;
    }
    bmp_load(bmp1, &ws_on);
    if (!bmp_is_valid(bmp1)) {
        bmp_dtor(bmp1);
        bmp_dtor(bmp0);
        task->resp.status = 4;
        snprintf(task->resp.message, sizeof(task->resp.message), "failed to load on_png");
        return;
    }

    uint8_t* impl0 = *(uint8_t**)(bmp0 + 4);
    uint8_t* impl1 = *(uint8_t**)(bmp1 + 4);
    if (!readable_span(impl0, 20) || !readable_span(impl1, 20)) {
        bmp_dtor(bmp1);
        bmp_dtor(bmp0);
        task->resp.status = 5;
        snprintf(task->resp.message, sizeof(task->resp.message), "null BitmapPicture::IMPL");
        return;
    }
    memcpy(task->resp.frame0_id, impl0 + 4, 16);
    memcpy(task->resp.frame1_id, impl1 + 4, 16);

    uint8_t group[0x60];
    memset(group, 0, sizeof(group));
    base_grp_ctor(group);
    guid_ctor(group + 0x2C);
    *(uint32_t*)(group + 0x00) = (uint32_t)(g_base + RVA_VT_PICGROUP_BMP);
    *(uint32_t*)(group + 0x2C) = (uint32_t)(g_base + RVA_VT_PICGROUP_GUID);
    memcpy(task->resp.group_id, group + 0x30, 16);

    int idx = insert_group(container, -1, group);

    *(uint32_t*)(group + 0x2C) = (uint32_t)(g_base + RVA_VT_GUIDOBJ_BASE);
    guid_dtor(group + 0x2C);
    base_grp_dtor(group);

    if (idx < 0) {
        bmp_dtor(bmp1);
        bmp_dtor(bmp0);
        task->resp.status = 6;
        snprintf(task->resp.message, sizeof(task->resp.message), "InsertGroup failed");
        return;
    }

    void* live_group = NULL;
    if (picture_group_vector(container, &begin, &group_count) && (size_t)idx < group_count) {
        live_group = *(void**)(begin + (size_t)idx * PICTURE_GROUP_STRIDE);
    }
    if (!readable_span(live_group, 0x30u + 16u)) {
        bmp_dtor(bmp1);
        bmp_dtor(bmp0);
        task->resp.status = 7;
        snprintf(task->resp.message, sizeof(task->resp.message), "live_group null at idx=%d", idx);
        return;
    }
    memcpy(task->resp.group_id, (uint8_t*)live_group + 0x30, 16);

    uint8_t ok0 = insert_picture(live_group, -1, bmp0);
    uint8_t ok1 = insert_picture(live_group, -1, bmp1);
    bmp_dtor(bmp1);
    bmp_dtor(bmp0);

    if (!ok0 || !ok1) {
        task->resp.status = 8;
        snprintf(task->resp.message, sizeof(task->resp.message), "InsertPicture failed (%u,%u)", ok0, ok1);
        return;
    }

    mark_modified(doc, 0);
    task->resp.status = 0;
    task->resp.val0 = (uint32_t)idx;
    snprintf(task->resp.message, sizeof(task->resp.message), "ok idx=%d", idx);
}

static void exec_active_canvas(UiTask*, BOOL);
static BOOL selection_empty(void* mgr, int active);

/* A strict segment is pinned to an exact editor caption and a nonempty
   current-project archive (including its complete device table). Never
   synthesize evidence for an empty canvas, or consume an existing selection. */
static BOOL verify_active_segment(UiTask* task, void* mgr, int active, uint32_t* offset) {
    if (active < 10 || IsIconic(g_main_hwnd) || task->payload_bytes < 8 ||
        !task->arg1 || task->arg1 > 50 || !selection_empty(mgr, active)) return FALSE;
    uint32_t title_bytes, size;
    memcpy(&title_bytes, task->payload, 4);
    memcpy(&size, task->payload + 4, 4);
    wchar_t title[1024];
    if (!title_bytes || title_bytes >= sizeof(title) || title_bytes % 2 ||
        size < 96 || title_bytes + 8 > task->payload_bytes ||
        size > task->payload_bytes - title_bytes - 8 ||
        GetWindowTextLengthW(g_main_hwnd) * 2u != title_bytes ||
        GetWindowTextW(g_main_hwnd, title, 1024) * 2u != title_bytes ||
        memcmp(title, task->payload + 8, title_bytes)) return FALSE;
    const uint8_t* expected = task->payload + 8 + title_bytes;
    uint32_t cursor = 8 + title_bytes + size;
    *offset = cursor;
    for (uint32_t i = 0; i < task->arg1; ++i) {
        if (task->payload_bytes - cursor < 4) return FALSE;
        uint32_t length;
        memcpy(&length, task->payload + cursor, 4);
        cursor += 4;
        if (length < 96 || length > task->payload_bytes - cursor) return FALSE;
        cursor += length;
    }
    if (cursor != task->payload_bytes) return FALSE;
    UiTask probe = {0};
    probe.arg0 = task->arg0;
    exec_active_canvas(&probe, FALSE);
    BOOL match = !probe.resp.status && probe.extra_out && probe.resp.extra_len == size &&
        !memcmp(probe.extra_out, expected, 2) &&
        !memcmp(probe.extra_out + 6, expected + 6, size - 6);
    if (probe.extra_out) HeapFree(GetProcessHeap(), 0, probe.extra_out);
    return match && selection_empty(mgr, active);
}

static void exec_paste_blobs(UiTask* task) {
    fn_ptr0          get_doc_fast    = (fn_ptr0)(g_base + RVA_GET_ACTIVE_DOC_FAST);
    fn_ptr0          get_win_mgr     = (fn_ptr0)(g_base + RVA_GET_WIN_MGR);
    fn_int0          win_get_active  = (fn_int0)(g_base + RVA_WINMGR_GET_ACTIVE);
    fn_void1         view_clear_sel  = (fn_void1)(g_base + RVA_VIEW_CLEAR_SEL);
    fn_paste_mem     doc_paste_mem   = (fn_paste_mem)(g_base + RVA_DOC_PASTE_MEM);
    fn_void1         view_upd_edit   = (fn_void1)(g_base + RVA_VIEW_UPDATE_EDIT);
    fn_void3         view_redraw     = (fn_void3)(g_base + RVA_VIEW_REDRAW);
    fn_void1         doc_notify_mod  = (fn_void1)(g_base + RVA_DOC_NOTIFY_WIN_MOD);
    fn_mark_modified mark_modified  = (fn_mark_modified)(g_base + RVA_MARK_MODIFIED);

    task->resp.val1 = UINT32_MAX;
    task->stage = STAGE_WINDOW_CHECK;
    if (!IsWindowEnabled(g_main_hwnd)) {
        task->resp.status = STATUS_EDITOR_BLOCKED;
        return;
    }
    void* doc = get_doc_fast();
    void* mgr = doc ? get_win_mgr() : NULL;
    if (!doc || !manager_slot_count(mgr)) {
        task->resp.status = STATUS_NO_WRITABLE_CANVAS;
        return;
    }

    int active_win = win_get_active(mgr);
    int target = task->arg0 == UINT32_MAX ? active_win :
        (task->arg0 <= INT_MAX ? (int)task->arg0 : -1);
    if (target < 0 || (size_t)target >= manager_slot_count(mgr)) {
        task->resp.status = STATUS_NO_WRITABLE_CANVAS;
        return;
    }
    uint32_t offset = 0;
    if (task->cmd == CMD_PASTE_ACTIVE) {
        if (task->arg0 == UINT32_MAX || target != active_win || !writable_view(doc, mgr, target) ||
            !verify_active_segment(task, mgr, target, &offset)) {
            task->resp.status = 42;
            return;
        }
    } else if (!writable_view(doc, mgr, target)) {
        task->stage = STAGE_WINDOW_OPEN;
        int status = switch_window_internal(target, &active_win, task->resp.message, sizeof(task->resp.message));
        if (status) {
            task->resp.status = (uint32_t)status;
            task->resp.val1 = (uint32_t)active_win;
            return;
        }
    }
    task->resp.val1 = (uint32_t)active_win;
    task->stage = STAGE_WINDOW_CHECK;
    if (active_win != target || get_doc_fast() != doc || get_win_mgr() != mgr ||
        !writable_view(doc, mgr, active_win)) {
        task->resp.status = STATUS_NO_WRITABLE_CANVAS;
        return;
    }

    for (uint32_t i = 0; i < task->arg1; ++i) {
        if (task->payload_bytes - offset < sizeof(uint32_t)) {
            task->resp.status = 21;
            break;
        }
        uint32_t length;
        memcpy(&length, task->payload + offset, sizeof(length));
        offset += sizeof(length);
        if (length == 0 || length > task->payload_bytes - offset) {
            task->resp.status = 22;
            break;
        }
        task->stage = STAGE_WINDOW_CHECK;
        uint8_t* view = get_doc_fast() == doc && get_win_mgr() == mgr ? writable_view(doc, mgr, active_win) : NULL;
        if (!view) {
            task->resp.status = STATUS_NO_WRITABLE_CANVAS;
            break;
        }
        task->stage = STAGE_SELECTION_CLEAR;
        view_clear_sel(view, active_win);
        task->stage = STAGE_CONTROL_WRITE;
        /* x86 HeapAlloc guarantees only 8-byte alignment. Keep the base for
           HeapFree and leave at least 32 zero bytes after the private copy. */
        HANDLE heap = GetProcessHeap();
        void* allocation = HeapAlloc(heap, HEAP_ZERO_MEMORY, (SIZE_T)length + 15 + 32);
        if (!allocation) {
            task->resp.status = 23;
            break;
        }
        uint8_t* buffer = (uint8_t*)(((uintptr_t)allocation + 15) & ~(uintptr_t)15);
        int ok = 0;
        __try {
            __try {
                memcpy(buffer, task->payload + offset, length);
                ok = doc_paste_mem(doc, buffer, length);
            } __finally {
                HeapFree(heap, 0, allocation);
            }
        } __except (capture_editor_fault(task, GetExceptionInformation())) {
            return;
        }
        if (!ok) {
            task->resp.status = 20;
            break;
        }
        ++task->resp.val0;
        offset += length;
    }

    if (task->resp.val0) {
        task->stage = STAGE_WINDOW_CHECK;
        uint8_t* view = get_doc_fast() == doc && get_win_mgr() == mgr ? writable_view(doc, mgr, active_win) : NULL;
        if (!view) {
            if (!task->resp.status) task->resp.status = STATUS_NO_WRITABLE_CANVAS;
            return;
        }
        task->stage = STAGE_EDIT_REFRESH;
        view_upd_edit(view, 1);
        task->stage = STAGE_CANVAS_REDRAW;
        view_redraw(view, active_win, 1, 0);
        task->stage = STAGE_SELECTION_FINISH;
        view_clear_sel(view, active_win);
        task->stage = STAGE_WINDOW_NOTIFY;
        doc_notify_mod(doc, active_win);
        task->stage = STAGE_DOCUMENT_MARK;
        mark_modified(doc, 0);
    }
}


static void exec_get_windows(UiTask* task) {
    fn_ptr0 get_doc_fast   = (fn_ptr0)(g_base + RVA_GET_ACTIVE_DOC_FAST);
    fn_ptr0 get_win_mgr    = (fn_ptr0)(g_base + RVA_GET_WIN_MGR);
    fn_int0 win_get_active = (fn_int0)(g_base + RVA_WINMGR_GET_ACTIVE);
    fn_int1 win_exists     = (fn_int1)(g_base + RVA_WINMGR_EXISTS);
    fn_int1 win_is_open    = (fn_int1)(g_base + RVA_WINMGR_IS_OPEN);

    void* doc = get_doc_fast();
    if (!doc) {
        task->resp.status = 1;
        snprintf(task->resp.message, sizeof(task->resp.message), "no active CEBDoc");
        return;
    }
    void* mgr = get_win_mgr();
    if (!mgr) {
        task->resp.status = 11;
        snprintf(task->resp.message, sizeof(task->resp.message), "no WindowMgr");
        return;
    }
    int active = win_get_active(mgr);
    const uint8_t* vec_begin = *(const uint8_t**)((uint8_t*)mgr + WINMGR_SLOTS_OFFSET);
    const uint8_t* vec_end   = *(const uint8_t**)((uint8_t*)mgr + WINMGR_SLOTS_END_OFFSET);
    uint32_t total_slots = (vec_begin && vec_end >= vec_begin)
        ? (uint32_t)((vec_end - vec_begin) / WIN_SLOT_STRIDE) : 0;
    if (total_slots > MAX_WINDOW_SLOTS) total_slots = MAX_WINDOW_SLOTS;
    if (total_slots == 0) {
        task->resp.status = STATUS_NOT_AVAILABLE;
        return;
    }
    if (task->cmd == CMD_WINDOW_UNDERLAYS) {
        if (manager_slot_count(mgr) != total_slots) {
            task->resp.status = STATUS_NOT_AVAILABLE;
            return;
        }
        const size_t stride = 4 * sizeof(uint16_t);
        task->extra_out = (uint8_t*)HeapAlloc(GetProcessHeap(), 0, total_slots * stride);
        if (!task->extra_out) {
            task->resp.status = 30;
            return;
        }
        uint32_t count = 0;
        for (uint32_t w = 0; w < total_slots; ++w) {
            if (!win_exists(mgr, (int)w)) continue;
            uint16_t* row = (uint16_t*)(task->extra_out + count * stride);
            row[0] = (uint16_t)w;
            memcpy(row + 1, vec_begin + w * WIN_SLOT_STRIDE + SLOT_LAYER_OFFSET, 3 * sizeof(uint16_t));
            count++;
        }
        task->resp.val0 = (uint32_t)active;
        task->resp.val1 = count;
        task->resp.extra_len = count * stride;
        return;
    }
    BOOL include_names = task->arg0 != 0;
    uint32_t entry_size = include_names ? sizeof(NamedWinEntry) : sizeof(WinEntry);
    task->extra_out = (uint8_t*)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, total_slots * entry_size);
    if (!task->extra_out) {
        task->resp.status = 30;
        return;
    }
    uint32_t count = 0;
    for (uint32_t w = 0; w < total_slots; ++w) {
        if (!win_exists(mgr, (int)w)) continue;
        WinEntry* out = (WinEntry*)(task->extra_out + count * entry_size);
        out->win_no = w;
        if (win_is_open(mgr, (int)w)) out->flags |= 1u;
        if ((int)w == active) out->flags |= 2u;
        if (include_names) {
            const uint8_t* slot = vec_begin + w * WIN_SLOT_STRIDE;
            const wchar_t* name = *(const wchar_t**)(slot + WIN_SLOT_NAME_OFFSET);
            NamedWinEntry* named = (NamedWinEntry*)out;
            while (name && named->name_chars < MAX_WINDOW_NAME_CHARS && name[named->name_chars]) {
                named->name[named->name_chars] = name[named->name_chars];
                named->name_chars++;
            }
            if (named->name_chars == MAX_WINDOW_NAME_CHARS) {
                task->resp.status = STATUS_NOT_AVAILABLE;
                return;
            }
        }
        count++;
    }
    task->resp.status = 0;
    task->resp.val0 = (uint32_t)active;
    task->resp.val1 = count;
    task->resp.extra_len = count * entry_size;
    snprintf(task->resp.message, sizeof(task->resp.message), "active=%d count=%u", active, count);
}

static BOOL selection_empty(void* mgr, int active) {
    ObjectVector objects = {0};
    fn_selected selected = (fn_selected)(g_base + RVA_WINMGR_SELECTED);
    ObjectVector* result = selected(mgr, &objects, 1, active);
    if (result != &objects || objects.end < objects.begin || objects.capacity < objects.end ||
        (!objects.begin && objects.capacity)) return FALSE;
    BOOL empty = objects.begin == objects.end;
    if (objects.begin) {
        ((fn_free_vector)(g_base + RVA_FREE_VECTOR))(objects.begin,
            objects.capacity - objects.begin, sizeof(*objects.begin));
    }
    return empty;
}

static BOOL has_selected_objects(void* mgr, int active) {
    fn_selected selected = (fn_selected)(g_base + RVA_WINMGR_SELECTED);
    fn_free_vector free_vector = (fn_free_vector)(g_base + RVA_FREE_VECTOR);
    ObjectVector objects = {0};
    selected(mgr, &objects, 1, active);
    BOOL has_selected = objects.begin != objects.end;
    if (objects.begin) {
        free_vector(objects.begin, objects.capacity - objects.begin, sizeof(*objects.begin));
    }
    return has_selected;
}

static void exec_active_canvas(UiTask* task, BOOL clear) {
    fn_ptr0 get_doc = (fn_ptr0)(g_base + RVA_GET_ACTIVE_DOC_FAST);
    fn_ptr0 get_mgr = (fn_ptr0)(g_base + RVA_GET_WIN_MGR);
    fn_ptr0 get_view = (fn_ptr0)(g_base + RVA_GET_ACTIVE_VIEW);
    fn_int0 get_active = (fn_int0)(g_base + RVA_WINMGR_GET_ACTIVE);
    fn_int1 is_open = (fn_int1)(g_base + RVA_WINMGR_IS_OPEN);
    fn_void0 select_all = (fn_void0)(g_base + RVA_VIEW_SELECT_ALL);
    fn_void1 clear_selection = (fn_void1)(g_base + RVA_VIEW_CLEAR_SEL);
    fn_void3 redraw = (fn_void3)(g_base + RVA_VIEW_REDRAW);
    void* doc = get_doc();
    void* mgr = doc ? get_mgr() : NULL;
    uint8_t* view = mgr ? (uint8_t*)get_view() : NULL;
    int active = mgr ? get_active(mgr) : -1;
    if (active < 0 || (uint32_t)active != task->arg0 || !is_open(mgr, active)
            || !view || *(void**)(view + VIEW_DOC_OFFSET) != doc) {
        task->resp.status = 31;
        return;
    }
    task->resp.val0 = (uint32_t)active;
    clear_selection(view, active);
    select_all(view);
    if (!has_selected_objects(mgr, active)) {
        clear_selection(view, active);
        return;
    }
    if (clear) {
        fn_void0 delete_selection = (fn_void0)(g_base + RVA_VIEW_DELETE_SEL);
        fn_void1 update_edit = (fn_void1)(g_base + RVA_VIEW_UPDATE_EDIT);
        fn_void1 notify_modified = (fn_void1)(g_base + RVA_DOC_NOTIFY_WIN_MOD);
        fn_mark_modified mark_modified = (fn_mark_modified)(g_base + RVA_MARK_MODIFIED);
        delete_selection(view);
        select_all(view);
        if (has_selected_objects(mgr, active)) task->resp.status = 34;
        clear_selection(view, active);
        update_edit(view, 1);
        redraw(view, active, 1, 0);
        notify_modified(doc, active);
        mark_modified(doc, 1);
        return;
    }
    fn_save_selection save_selection = (fn_save_selection)(g_base + RVA_DOC_SAVE_SELECTION);
    fn_free_selection free_selection = (fn_free_selection)(g_base + RVA_FREE_SELECTION);
    fn_selection_rect selection_rect = (fn_selection_rect)(g_base + RVA_VIEW_SELECTION_RECT);
    CanvasRect envelope = {0};
    void* archive = NULL;
    uint64_t size = 0;
    selection_rect(view, &envelope);
    save_selection(doc, &archive, &size, envelope, 1);
    clear_selection(view, active);
    redraw(view, active, 1, 0);
    if (!archive || size == 0 || size > MAX_PAYLOAD_BYTES) {
        task->resp.status = 32;
    } else {
        task->extra_out = (uint8_t*)HeapAlloc(GetProcessHeap(), 0, (SIZE_T)size);
        if (task->extra_out) {
            memcpy(task->extra_out, archive, (SIZE_T)size);
            task->resp.extra_len = (uint32_t)size;
        } else {
            task->resp.status = 30;
        }
    }
    if (archive) free_selection(archive);
}

static uint8_t* window_slot(uint8_t* slots, int number) {
    return slots + (size_t)number * WIN_SLOT_STRIDE;
}

static void exec_enum_canvas(UiTask* task) {
    task->resp.status = STATUS_NOT_AVAILABLE;
    if (!IsWindowEnabled(g_main_hwnd) || task->payload_bytes) return;
    void* doc = ((fn_ptr0)(g_base + RVA_GET_ACTIVE_DOC_FAST))();
    void* manager = doc ? ((fn_ptr0)(g_base + RVA_GET_WIN_MGR))() : NULL;
    uint8_t* view = manager ? (uint8_t*)((fn_ptr0)(g_base + RVA_GET_ACTIVE_VIEW))() : NULL;
    int active = manager ? ((fn_int0)(g_base + RVA_WINMGR_GET_ACTIVE))(manager) : -1;
    if (!view || *(void**)(view + VIEW_DOC_OFFSET) != doc || active < 0 ||
        (uint32_t)active != task->arg0 ||
        !((fn_int1)(g_base + RVA_WINMGR_IS_OPEN))(manager, active)) {
        task->resp.status = 31;
        return;
    }

    HANDLE heap = GetProcessHeap();
    uint32_t iterator[4];
    size_t capacity = 128, count = 0, visited = 0;
    CanvasEntry* entries = (CanvasEntry*)HeapAlloc(heap, 0, capacity * sizeof(*entries));
    if (!entries) { task->resp.status = 30; return; }
    fn_flag valid = (fn_flag)(g_base + RVA_WIN_ITER_VALID);
    fn_iter_next next = (fn_iter_next)(g_base + RVA_WIN_ITER_NEXT);
    fn_selection_rect get_rect = (fn_selection_rect)(g_base + RVA_PART_GET_RECT);
    ((fn_iter_begin)(g_base + RVA_WIN_ITER_BEGIN))(manager, iterator, active);
    task->resp.status = 0;
    while (valid(iterator)) {
        uint8_t* part = (uint8_t*)next(manager, active, iterator);
        if (!part || ++visited > MAX_CANVAS_OBJECTS) { task->resp.status = 32; break; }
        uint32_t type = part[PART_TYPE_OFFSET];  /* Same getter used in the editor at 0x019CB310. */
        if (type == 0x2d) continue;
        if (count == capacity) {
            capacity *= 2;
            CanvasEntry* expanded = (CanvasEntry*)HeapReAlloc(heap, 0, entries, capacity * sizeof(*entries));
            if (!expanded) { task->resp.status = 30; break; }
            entries = expanded;
        }
        CanvasEntry* entry = &entries[count++];
        entry->type = type;
        get_rect(part, &entry->rect);
        /* Diagonal drawing endpoints may be stored in either order. */
        CanvasRect* rect = &entry->rect;
        if (rect->left > rect->right) {
            int32_t swap = rect->left; rect->left = rect->right; rect->right = swap;
        }
        if (rect->top > rect->bottom) {
            int32_t swap = rect->top; rect->top = rect->bottom; rect->bottom = swap;
        }
    }
    ((fn_void0)(g_base + RVA_WIN_ITER_END))(iterator);
    if (task->resp.status != 0 || !count) {
        HeapFree(heap, 0, entries);
    } else {
        task->extra_out = (uint8_t*)entries;
        task->resp.extra_len = (uint32_t)(count * sizeof(*entries));
    }
    task->resp.val0 = (uint32_t)active;
    task->resp.val1 = (uint32_t)count;
}

static uint8_t* window_settings_part(void* manager, int number, int* other_objects) {
    /* The window settings reader uses the same 16-byte iterator (0x015B8E40). */
    uint32_t iterator[4];
    uint8_t* settings = NULL;
    fn_flag valid = (fn_flag)(g_base + RVA_WIN_ITER_VALID);
    fn_iter_next next = (fn_iter_next)(g_base + RVA_WIN_ITER_NEXT);
    ((fn_iter_begin)(g_base + RVA_WIN_ITER_BEGIN))(manager, iterator, number);
    *other_objects = 0;
    int count = 0;
    while (valid(iterator) && count++ < 65536) {
        uint8_t* part = (uint8_t*)next(manager, number, iterator);
        if (!readable_span(part, PART_TYPE_OFFSET + 1u)) { settings = NULL; break; }
        if (part[PART_TYPE_OFFSET] == 0x2d) {
            if (settings) { settings = NULL; break; }
            settings = part;
        } else {
            ++*other_objects;
        }
    }
    BOOL complete = !valid(iterator);
    ((fn_void0)(g_base + RVA_WIN_ITER_END))(iterator);
    return complete ? settings : NULL;
}

static BOOL read_window_settings(const uint8_t* slot, uint8_t* part, WindowProps* result) {
    if (!readable_span(slot, WIN_SLOT_STRIDE) || !readable_span(part, PART_ALTERNATE_Y + sizeof(int32_t))) return FALSE;
    memset(result, 0, sizeof(*result));
    result->fields = PROP_ALL;
    result->width = *(const int32_t*)(slot + SLOT_WIDTH_OFFSET);
    result->height = *(const int32_t*)(slot + SLOT_HEIGHT_OFFSET);
    const CanvasRect* rect = (const CanvasRect*)(part + PART_RECT_OFFSET);
    if (result->width <= 0 || result->height <= 0 || rect->left || rect->top ||
        rect->right != result->width - 1 || rect->bottom != result->height - 1) return FALSE;
    POINT start;
    ((fn_read_position)(g_base + RVA_WIN_READ_POSITION))(part, &start, 0, 0);
    result->start_x = start.x;
    result->start_y = start.y;
    result->color = *(const uint32_t*)(part + PART_COLOR_OFFSET) & 0xffffffu;
    memcpy(result->layers, slot + SLOT_LAYER_OFFSET, sizeof(result->layers));
    const wchar_t* name = *(const wchar_t* const*)(slot + WIN_SLOT_NAME_OFFSET);
    if (!readable_span(name, sizeof(wchar_t))) return FALSE;
    size_t units = wcsnlen(name, WINDOW_PROPS_NAME_UNITS + 1);
    if (units > WINDOW_PROPS_NAME_UNITS) return FALSE;
    result->name_units = (uint16_t)units;
    memcpy(result->name, name, units * sizeof(*name));
    return TRUE;
}

static BOOL valid_window_settings(const WindowProps* props) {
    unsigned fields = props->fields;
    if (fields & ~PROP_ALL) return FALSE;
    if ((fields & PROP_WIDTH) && (props->width < 16 || props->width > 4096)) return FALSE;
    if ((fields & PROP_HEIGHT) && (props->height < 16 || props->height > 4096)) return FALSE;
    if ((fields & PROP_X) && (props->start_x < 0 || props->start_x > 4095)) return FALSE;
    if ((fields & PROP_Y) && (props->start_y < 0 || props->start_y > 4095)) return FALSE;
    if ((fields & PROP_COLOR) && props->color > 0xffffffu) return FALSE;
    if (fields & PROP_NAME) {
        if (!props->name_units || props->name_units > WINDOW_PROPS_NAME_UNITS ||
            wcsnlen(props->name, WINDOW_PROPS_NAME_UNITS) != props->name_units) return FALSE;
    }
    return TRUE;
}

/* Reject cycles before changing any fields. Reserved underlays use the editor's own rules. */
static uint32_t validate_window_layers(uint8_t* slots, size_t slot_count, void* manager,
                                       int number, const uint16_t layers[3]) {
    uint8_t visited[MAX_WINDOW_SLOTS] = {0};
    uint16_t pending[MAX_WINDOW_SLOTS];
    size_t count = 0;
    fn_int1 exists = (fn_int1)(g_base + RVA_WINMGR_EXISTS);
    for (size_t index = 0; index < 3; ++index) {
        uint16_t layer = layers[index];
        if (!layer) continue;
        if (layer < 10) return STATUS_NOT_AVAILABLE;
        if (layer == number || layer >= slot_count || layer > 1999 || visited[layer] ||
            !exists(manager, layer)) return STATUS_INVALID_LAYER;
        visited[layer] = 1;
        pending[count++] = layer;
    }
    while (count) {
        const uint16_t* parents = (const uint16_t*)(window_slot(slots, pending[--count]) + SLOT_LAYER_OFFSET);
        for (size_t i = 0; i < 3; ++i) {
            uint16_t parent = parents[i];
            if (!parent) continue;
            if (parent == number) return STATUS_INVALID_LAYER;
            if (parent >= slot_count || parent > 1999) return STATUS_NOT_AVAILABLE;
            if (!visited[parent]) {
                visited[parent] = 1;
                pending[count++] = parent;
            }
        }
    }
    return 0;
}

static void refresh_window_settings(void* doc, uint8_t* frame, void* manager, int number, BOOL renamed) {
    if (!IsWindowEnabled(g_main_hwnd) || !readable_span(frame, FRAME_TAB_BAR_OFFSET + sizeof(void*))) return;
    void* directory = *(void**)(frame + FRAME_DIRECTORY_OFFSET);
    uint8_t* tabs = *(uint8_t**)(frame + FRAME_TAB_BAR_OFFSET);
    BOOL open = ((fn_int1)(g_base + RVA_WINMGR_IS_OPEN))(manager, number) != 0;
    void* child = open ? open_window_child(frame, manager, number) : NULL;
    if (child) {
        void* view = ((fn_ptr_this)(g_base + RVA_CHILD_GET_VIEW))(child);
        if (!readable_span(view, VIEW_DOC_OFFSET + sizeof(void*)) ||
            *(void**)((uint8_t*)view + VIEW_DOC_OFFSET) != doc) view = NULL;
        if (renamed) {
            void* caption = NULL;
            int style = ((fn_flag)(g_base + RVA_DOC_TITLE_STYLE))(doc);
            ((fn_format_title)(g_base + RVA_WIN_FORMAT_TITLE))(manager, &caption, number, style);
            const wchar_t* title = (*(fn_string_text*)(g_base + RVA_STRING_WIDE))(&caption);
            if (title) {
                ((fn_wide)(g_base + RVA_SET_WINDOW_TEXT))(child, title);
                if (view) ((fn_wide)(g_base + RVA_SET_WINDOW_TEXT))(view, title);
            }
            (*(fn_void0*)(g_base + RVA_STRING_DESTROY))(&caption);
        }
        if (view) ((fn_void0)(g_base + RVA_REFRESH_VIEW))(view);
    }
    if (renamed && readable_span(directory, sizeof(void*)))
        ((fn_void2)(g_base + RVA_DIRECTORY_UPDATE))(directory, number, open ? 2 : 1);
    if (renamed && readable_span(tabs, TAB_WIDGET_OFFSET + sizeof(void*)))
        ((fn_void1)(g_base + RVA_TAB_UPDATE))(tabs + TAB_WIDGET_OFFSET, number);
}

static void exec_window_settings(UiTask* task) {
    task->resp.status = STATUS_NOT_AVAILABLE;
    if (task->arg1 != WINDOW_PROPS_VERSION || !IsWindowEnabled(g_main_hwnd)) return;
    const BOOL create = task->cmd == CMD_CREATE_WINDOW;
    const BOOL read_only = task->cmd == CMD_GET_WINDOW_PROPS;
    WindowProps requested = {0};
    if (task->payload_bytes != (read_only ? 0 : sizeof(requested))) {
        task->resp.status = STATUS_INVALID_WINDOW_PROPS;
        return;
    }
    if (!read_only) memcpy(&requested, task->payload, sizeof(requested));
    if (!valid_window_settings(&requested)) {
        task->resp.status = STATUS_INVALID_WINDOW_PROPS;
        return;
    }
    void* doc = ((fn_ptr0)(g_base + RVA_GET_ACTIVE_DOC_FAST))();
    if (!doc) return;
    void* manager = ((fn_ptr0)(g_base + RVA_GET_WIN_MGR))();
    uint8_t* frame = (uint8_t*)((fn_ptr0)(g_base + RVA_GET_MAIN_FRAME))();
    size_t slot_count = manager_slot_count(manager);
    if (!slot_count || !readable_span(frame, FRAME_TAB_BAR_OFFSET + sizeof(void*))) return;
    uint8_t* slots = *(uint8_t**)((uint8_t*)manager + WINMGR_SLOTS_OFFSET);
    int number = (int)task->arg0;
    if (number == -1 && !create) number = ((fn_int0)(g_base + RVA_WINMGR_GET_ACTIVE))(manager);
    if (number < 10 || number > 1999 || (size_t)number >= slot_count || slot_count > MAX_WINDOW_SLOTS) return;
    BOOL exists = ((fn_int1)(g_base + RVA_WINMGR_EXISTS))(manager, number) != 0;
    if (create == exists) {
        task->resp.status = create ? STATUS_WINDOW_EXISTS : STATUS_WINDOW_MISSING;
        return;
    }

    WindowProps before = {0};
    uint8_t* slot = window_slot(slots, number);
    int other_objects = 0;
    uint8_t* part = window_settings_part(manager, number, &other_objects);
    void* empty_list = NULL;
    if (create) {
        if (part || other_objects || *(uint32_t*)(slot + SLOT_OBJECT_LIST_OFFSET + 4) != 1) return;
        void** head = *(void***)(slot + SLOT_OBJECT_LIST_OFFSET);
        void** first = readable_span(head, sizeof(void*)) ? (void**)head[0] : NULL;
        uint8_t* wrapper = first != head && readable_span(first, 3 * sizeof(void*)) ? (uint8_t*)first[2] : NULL;
        if (!readable_span(wrapper, 0x38) || !*(void**)(wrapper + 0x30) || *(uint32_t*)(wrapper + 0x34)) return;
        empty_list = wrapper + 0x30;
    } else if (!part || !read_window_settings(slot, part, &before)) {
        return;
    }
    int panel_width = ((fn_dimension)(g_base + RVA_DOC_PANEL_WIDTH))(doc);
    int panel_height = ((fn_dimension)(g_base + RVA_DOC_PANEL_HEIGHT))(doc);
    unsigned fields = requested.fields;
    int width = fields & PROP_WIDTH ? requested.width : (create ? panel_width : before.width);
    int height = fields & PROP_HEIGHT ? requested.height : (create ? panel_height : before.height);
    int x = fields & PROP_X ? requested.start_x : before.start_x;
    int y = fields & PROP_Y ? requested.start_y : before.start_y;
    BOOL resize = create || width != before.width || height != before.height;
    if (!read_only && (create || resize || (fields & (PROP_X | PROP_Y)))) {
        /* Unusual panel geometries and editor-assisted object repositioning stay with the editor. */
        if (width > panel_width || height > panel_height || width < 16 || height < 16 ||
            x >= panel_width || y >= panel_height ||
            (resize && other_objects && (width < before.width || height < before.height))) return;
        if (!create && (*(uint16_t*)(part + PART_FLAGS_OFFSET) & ~4u)) return;
    }
    if (fields & PROP_LAYERS) {
        uint32_t status = validate_window_layers(slots, slot_count, manager, number, requested.layers);
        if (status) { task->resp.status = status; return; }
    }
    WindowProps* actual = (WindowProps*)HeapAlloc(GetProcessHeap(), 0, sizeof(*actual));
    if (!actual) { task->resp.status = 30; return; }
    task->extra_out = (uint8_t*)actual;
    if (read_only) {
        *actual = before;
    } else {
        if (create) {
            part = (uint8_t*)((fn_ptr0)(g_base + RVA_NEW_WINDOW_PART))();
            if (!part) { task->resp.status = 30; return; }
            /* Ordinary window defaults verified against the editor's own created page. */
            *(uint32_t*)(part + PART_BORDER_COLOR_OFFSET) = RGB(192, 192, 192);
            part[PART_CUSTOM_BG_OFFSET] = 0;
            part[PART_FRAME_OFFSET] = 0;
            *(uint16_t*)(part + PART_FLAGS_OFFSET) = 4;
            *(uint16_t*)(part + PART_ALTERNATE_WINDOW) = UINT16_MAX;
            *(uint32_t*)(part + PART_ALTERNATE_X) = UINT16_MAX;
            *(uint32_t*)(part + PART_ALTERNATE_Y) = UINT16_MAX;
        }
        BOOL renamed = (fields & PROP_NAME) && (requested.name_units != before.name_units ||
            wmemcmp(requested.name, before.name, requested.name_units) != 0);
        BOOL recolored = (fields & PROP_COLOR) &&
            (create || requested.color != before.color || !part[PART_CUSTOM_BG_OFFSET]);
        BOOL moved = x != before.start_x || y != before.start_y;
        BOOL relayered = (fields & PROP_LAYERS) && memcmp(requested.layers, before.layers, sizeof(before.layers));
        if (create || renamed) {
            void* name = NULL;
            if (fields & PROP_NAME) {
                wchar_t terminated[WINDOW_PROPS_NAME_UNITS + 1] = {0};
                wmemcpy(terminated, requested.name, requested.name_units);
                (*(fn_wide*)(g_base + RVA_STRING_FROM_WIDE))(&name, terminated);
            } else {
                ((fn_default_name)(g_base + RVA_WIN_DEFAULT_NAME))(&name, number);
            }
            /* The host consumes the by-value string argument. */
            ((fn_set_window_name)(g_base + RVA_WIN_SET_NAME))(manager, number, name);
        }
        if (resize) {
            ((fn_void3)(g_base + RVA_WIN_SET_SIZE))(manager, number, width, height);
            CanvasRect rect = {0, 0, width - 1, height - 1};
            memcpy(part + PART_RECT_OFFSET, &rect, sizeof(rect));
        }
        if (recolored) {
            *(uint32_t*)(part + PART_COLOR_OFFSET) = requested.color;
            part[PART_CUSTOM_BG_OFFSET] = 1;
        }
        if (moved) ((fn_write_position)(g_base + RVA_WIN_WRITE_POSITION))(part, x, y, 0, 0, 1, 0);
        if (relayered) {
            fn_void3 set_layer = (fn_void3)(g_base + RVA_WIN_SET_LAYER);
            for (int i = 0; i < 3; ++i) set_layer(manager, number, i, requested.layers[i]);
        }
        if (create) {
            ((fn_insert_part)(g_base + RVA_INSERT_WINDOW_PART))(empty_list, (void**)&part);
            ((fn_void2)(g_base + RVA_WIN_SET_EXISTS))(manager, number, 1);
            ((fn_void2)(g_base + RVA_WIN_SET_OPEN))(manager, number, 0);
            void* directory = *(void**)(frame + FRAME_DIRECTORY_OFFSET);
            if (directory) ((fn_void2)(g_base + RVA_DIRECTORY_UPDATE))(directory, number, 1);
            if (switch_window_internal(number, NULL, task->resp.message, sizeof(task->resp.message))) {
                task->resp.status = STATUS_WINDOW_VERIFY_FAILED;
                return;
            }
        }
        if (resize || renamed || recolored || moved || relayered) {
            if (resize) ((fn_window_dependents)(g_base + RVA_UPDATE_DEPENDENTS))(number, manager);
            /* Opening already creates and paints the view and refreshes the directory and tab. */
            if (!create) refresh_window_settings(doc, frame, manager, number, renamed);
            ((fn_void1)(g_base + RVA_DOC_NOTIFY_WIN_MOD))(doc, number);
            ((fn_mark_modified)(g_base + RVA_MARK_MODIFIED))(doc, 1);
        }
        if (!read_window_settings(slot, part, actual) || actual->width != width || actual->height != height ||
            actual->start_x != x || actual->start_y != y ||
            ((fields & PROP_NAME) && (actual->name_units != requested.name_units ||
                wmemcmp(actual->name, requested.name, requested.name_units) != 0)) ||
            (!create && !(fields & PROP_NAME) && (actual->name_units != before.name_units ||
                wmemcmp(actual->name, before.name, before.name_units) != 0)) ||
            ((fields & PROP_COLOR) && (actual->color != requested.color || !part[PART_CUSTOM_BG_OFFSET])) ||
            (!create && !(fields & PROP_COLOR) && actual->color != before.color) ||
            memcmp(actual->layers, (fields & PROP_LAYERS) ? requested.layers : before.layers, sizeof(actual->layers))) {
            task->resp.status = STATUS_WINDOW_VERIFY_FAILED;
            return;
        }
    }
    task->resp.status = 0;
    task->resp.val0 = (uint32_t)number;
    task->resp.extra_len = sizeof(*actual);
}

static void dispatch_task(UiTask* task) {
    if (task->cmd == CMD_PING) {
        fn_ptr0 get_doc_fast   = (fn_ptr0)(g_base + RVA_GET_ACTIVE_DOC_FAST);
        fn_ptr0 get_win_mgr    = (fn_ptr0)(g_base + RVA_GET_WIN_MGR);
        fn_int0 win_get_active = (fn_int0)(g_base + RVA_WINMGR_GET_ACTIVE);
        int active = -1;
        if (get_doc_fast()) {
            void* mgr = get_win_mgr();
            if (mgr) active = win_get_active(mgr);
        }
        task->resp.status = 0;
        task->resp.val0 = (uint32_t)active;
        task->resp.val1 = WRITE_SAFETY_REVISION;
        snprintf(task->resp.message, sizeof(task->resp.message), "pong v3 base=0x%08X active=%d", (unsigned)g_base, active);
        return;
    }
    if (task->cmd == CMD_ACTIVE_CAPS || task->cmd == CMD_READ_UNSELECTED) {
        void* doc = ((fn_ptr0)(g_base + RVA_GET_ACTIVE_DOC_FAST))();
        void* mgr = doc ? ((fn_ptr0)(g_base + RVA_GET_WIN_MGR))() : NULL;
        if (!mgr || IsIconic(g_main_hwnd) || task->arg0 < 10 || task->arg0 > 1999 ||
            !writable_view(doc, mgr, (int)task->arg0) || !selection_empty(mgr, (int)task->arg0)) {
            task->resp.status = 42;
            return;
        }
        task->resp.val0 = task->arg0;
        task->resp.val1 = ACTIVE_PROTOCOL;
        if (task->cmd == CMD_READ_UNSELECTED) exec_active_canvas(task, FALSE);
        return;
    }
    if (task->cmd == CMD_IMPORT_PAIR) {
        exec_import_pair(task);
        return;
    }
    if (task->cmd == CMD_SWITCH_WINDOW) {
        int active = -1;
        int rc = switch_window_internal((int)task->arg0, &active, task->resp.message, sizeof(task->resp.message));
        task->resp.status = (uint32_t)rc;
        task->resp.val0 = (uint32_t)active;
        return;
    }
    if ((task->cmd == CMD_PASTE_BLOBS || task->cmd == CMD_PASTE_ACTIVE)) {
        exec_paste_blobs(task);
        return;
    }
    if (task->cmd == CMD_GET_WINDOWS || task->cmd == CMD_WINDOW_UNDERLAYS) {
        exec_get_windows(task);
        return;
    }
    if (task->cmd == CMD_READ_CANVAS || task->cmd == CMD_CLEAR_CANVAS) {
        exec_active_canvas(task, task->cmd == CMD_CLEAR_CANVAS);
        return;
    }
    if (task->cmd == CMD_ENUM_CANVAS_OBJECTS) {
        exec_enum_canvas(task);
        return;
    }
    if (task->cmd == CMD_CREATE_WINDOW || task->cmd == CMD_GET_WINDOW_PROPS || task->cmd == CMD_SET_WINDOW_PROPS) {
        exec_window_settings(task);
        return;
    }
    if (task->cmd == CMD_UNLOAD) {
        if (g_main_hwnd && g_orig_wndproc) {
            SetWindowLongPtrW(g_main_hwnd, GWLP_WNDPROC, (LONG_PTR)g_orig_wndproc);
            g_orig_wndproc = NULL;
        }
        InterlockedExchange(&g_running, 0);
        task->resp.status = 0;
        snprintf(task->resp.message, sizeof(task->resp.message), "unloading v3");
        return;
    }
    task->resp.status = 98;
    snprintf(task->resp.message, sizeof(task->resp.message), "unknown cmd %u", task->cmd);
}

static void exec_task_on_ui_thread(UiTask* task) {
    memset(&task->resp, 0, sizeof(task->resp));
    if ((task->cmd == CMD_PASTE_BLOBS || task->cmd == CMD_PASTE_ACTIVE)) task->resp.val1 = UINT32_MAX;
    /* This build has no relocation table and uses absolute addresses internally. */
    if (g_base != EDITOR_IMAGE_BASE && task->cmd != CMD_UNLOAD) {
        task->resp.status = STATUS_NOT_AVAILABLE;
        return;
    }
    /* A failed write can be partially applied. Keep that route stopped until
       the editor restarts, without disabling inspection or independent commands. */
    if ((task->cmd == CMD_PASTE_BLOBS || task->cmd == CMD_PASTE_ACTIVE) && g_paste_fault.code) {
        report_editor_fault(task, &g_paste_fault);
        task->resp.group_id[12] = 1; /* Prior request; no current item attempted. */
        task->resp.val1 = UINT32_MAX;
        return;
    }
    __try {
        dispatch_task(task);
    } __except (capture_editor_fault(task, GetExceptionInformation())) {
    }
}

static LRESULT CALLBACK bridge_wndproc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
    if (msg == WM_BRIDGE_EXEC && lp != 0) {
        exec_task_on_ui_thread((UiTask*)lp);
        return 1;
    }
    return CallWindowProcW(g_orig_wndproc, hwnd, msg, wp, lp);
}

static BOOL read_exact(HANDLE h, void* buf, DWORD n) {
    uint8_t* p = (uint8_t*)buf;
    DWORD done = 0;
    while (done < n) {
        DWORD got = 0;
        if (!ReadFile(h, p + done, n - done, &got, NULL) || got == 0) return FALSE;
        done += got;
    }
    return TRUE;
}

static BOOL write_exact(HANDLE h, const void* buf, DWORD n) {
    const uint8_t* p = (const uint8_t*)buf;
    DWORD done = 0;
    while (done < n) {
        DWORD wrote = 0;
        if (!WriteFile(h, p + done, n - done, &wrote, NULL) || wrote == 0) return FALSE;
        done += wrote;
    }
    return TRUE;
}

static DWORD WINAPI pipe_server_thread(LPVOID param) {
    (void)param;
    g_base = (uintptr_t)GetModuleHandleW(NULL);

    for (int i = 0; i < 50 && !g_main_hwnd; ++i) {
        EnumWindows(enum_main_win, (LPARAM)&g_main_hwnd);
        if (!g_main_hwnd) Sleep(100);
    }
    if (!g_main_hwnd) return 1;

    g_orig_wndproc = (WNDPROC)SetWindowLongPtrW(g_main_hwnd, GWLP_WNDPROC, (LONG_PTR)bridge_wndproc);

    wchar_t pipe_name[128];
    swprintf(pipe_name, 128, L"\\\\.\\pipe\\weintek_ebpro_bridge_v3_%lu", GetCurrentProcessId());

    BOOL do_unload = FALSE;

    HANDLE hPipe = CreateNamedPipeW(
        pipe_name,
        PIPE_ACCESS_DUPLEX,
        PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT,
        4, 65536, 65536, 0, NULL
    );
    if (hPipe == INVALID_HANDLE_VALUE) {
        return 2;
    }

    while (g_running) {
        BOOL connected = ConnectNamedPipe(hPipe, NULL) ? TRUE : (GetLastError() == ERROR_PIPE_CONNECTED);
        if (connected) {
            BridgeReqHeader hdr;
            if (read_exact(hPipe, &hdr, sizeof(hdr))) {
                UiTask task;
                memset(&task, 0, sizeof(task));
                task.cmd = hdr.cmd;
                task.arg0 = hdr.arg0;
                task.arg1 = hdr.arg1;
                task.payload_bytes = hdr.payload_bytes;

                BOOL ok = TRUE;
                if (hdr.payload_bytes > 0) {
                    if (hdr.payload_bytes > MAX_PAYLOAD_BYTES) {
                        ok = FALSE;
                    } else {
                        task.payload = (uint8_t*)HeapAlloc(GetProcessHeap(), 0, hdr.payload_bytes);
                        if (!task.payload || !read_exact(hPipe, task.payload, hdr.payload_bytes)) {
                            ok = FALSE;
                        }
                    }
                }
                if (ok) {
                    if (SendMessageW(g_main_hwnd, WM_BRIDGE_EXEC, 0, (LPARAM)&task) != 1) {
                        task.resp.status = 33;
                    }
                    if (hdr.cmd == CMD_UNLOAD && task.resp.status == 0) {
                        do_unload = TRUE;
                    }
                } else {
                    task.resp.status = 99;
                    snprintf(task.resp.message, sizeof(task.resp.message), "invalid request payload (%u bytes)", hdr.payload_bytes);
                }
                if (task.payload) {
                    HeapFree(GetProcessHeap(), 0, task.payload);
                }
                write_exact(hPipe, &task.resp, sizeof(task.resp));
                if (task.resp.extra_len > 0 && task.extra_out) {
                    write_exact(hPipe, task.extra_out, task.resp.extra_len);
                }
                if (task.extra_out) HeapFree(GetProcessHeap(), 0, task.extra_out);
                FlushFileBuffers(hPipe);
            }
            DisconnectNamedPipe(hPipe);
        } else {
            Sleep(20);
        }
    }

    CloseHandle(hPipe);
    if (do_unload && g_hmodule) {
        Sleep(50);
        FreeLibraryAndExitThread(g_hmodule, 0);
    }
    return 0;
}

BOOL WINAPI DllMain(HINSTANCE hinst, DWORD reason, LPVOID reserved) {
    (void)reserved;
    if (reason == DLL_PROCESS_ATTACH) {
        g_hmodule = hinst;
        DisableThreadLibraryCalls(hinst);
        if (InterlockedCompareExchange(&g_running, 1, 0) == 0) {
            HANDLE h = CreateThread(NULL, 0, pipe_server_thread, NULL, 0, NULL);
            if (h) CloseHandle(h);
        }
    }
    return TRUE;
}
