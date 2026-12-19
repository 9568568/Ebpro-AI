# Maii Studio for EasyBuilder Pro

[中文](README.md) · [Release notes](CHANGELOG.md) · [Test results in Chinese](NIGHT_ACCEPTANCE.md)

Maii Studio is a Windows sidebar and local automation service for Weintek EasyBuilder Pro. The desktop app, REST API and MCP tools share one executor. Use them to lay out native controls, import PLC tags, inspect a page, and configure labels, sampling and alarms.

## Try v1.2.0-rc.4

1. Install EasyBuilder Pro separately on Windows 10 or 11. The tested editor is **V6.10.02.421s, Chinese UI**. Open a copy of a project and select the target page.
2. Place `Maii-Studio-v1.2.0-rc.4-win64.zip` and its `SHA256SUMS.txt` in the same folder. Compare the hash from the command below with the checksum file. Published builds are available on [GitHub Releases](https://github.com/Maii-kai/ebpro-ai-studio/releases).
3. Extract the entire archive into a new folder. Run `01-启动MaiiAI.cmd`. Keep any previous workspace and update your MCP client to use the new location.

```powershell
Get-FileHash .\Maii-Studio-v1.2.0-rc.4-win64.zip -Algorithm SHA256
```

### Before writing

Run `get_ebpro_environment` with the project open. If `environment_error` reports `missing_win32timezone`, check for an older service and restart from a fresh extraction of rc.3. The sidebar shows the editor version and fast-path status. Hover for details.

Check `editor_version`, `editor_build_verified` and `native_bridge_available`. The fields `fast_path_available` and `fast_path_reason` describe prerequisites. Each control still needs a compatible driver and style. For Xinje MTX XD/XL, address changes can verify the exact device in system settings if the canvas lacks driver information. Confirm dimensions with `get_window_properties` and resolve conflicting addresses before binding.

**Simulation previews save the project.** If saving is prohibited, use `validate_hmi_layout` or `read_active_canvas` and avoid both `save_project` and `capture_simulation_preview`.

## External PLC pages

Import a tag table from the asset library, then open **PLC** to preview new external pages or inspect an existing page. The default `external_pages_only` mode blocks unresolved devices and navigation gaps. Select `local_demo` explicitly for simulation. Existing Siemens rebind controls remain available.

The 106 Chinese 421s profiles require an exact driver signature, a verified first item on the current page and ASCII aliases. The default 144×39 numeric controls cover signed 16-bit, REAL and DINT formats with zero decimals and fixed input limits of 0–9999. Word-based 32-bit values occupy two consecutive registers.

| Driver | Numeric areas | Bit controls |
| --- | --- | --- |
| S7 absolute | Even MW and DBW offsets in DB1, DB2, DB10 and DB100 | I/Q/M and DBnBit lamps, momentary and toggle M switches |
| H3U, FX3U, DVP, XC | D | Octal X/Y and decimal M lamps, both M switch actions |
| QJ71E71 | D | Hexadecimal X/Y and decimal M lamps, both M switch actions |
| H5U Ethernet | UW | UB lamps and both switch actions. M/D remain preview-only |
| XINJE MTX XD/XL Series | D and HD | X/Y, M and HM lamps. Both switch actions on Y, M and HM |
| Standard one-based MODBUS TCP | 4x, including REAL and DINT | 0x lamps and switches including toggle |

For explicit `s7` imports with REAL or DINT formats, MW and DBW inputs use the MD and DBDn double-word selectors at the same byte offset. The tested offsets and input restrictions are listed in the [driver matrix](PLC_DRIVERS.md).

The MTX driver uses signature `500200`, distinct from XC `420000`. The editor preserved X10000 as `X-10000` through save, reopen and offline compilation. The tested octal ranges are 0–377 and 10000–10377. These are software limits for the tested profiles. PLC hardware and live communication were outside the test.

For MTX XD/XL imports, specify `driver="xd"` and the exact project device name. Check `warnings` and `unresolved_external_count`, then pass the returned `table_id` as `tag_table`. The generated `*-weintek.csv` contains local demo mappings only. When the project tree has missing entries, use `archive_hint` for comparison and verify individual properties with the one-based `canvas_index`.

GX Works2 two-column FX comment files support tab separation, double quotes, an optional title and UTF-8, UTF-8 BOM or GB18030 encoding. Imports default to read-only and list skipped program pointers. Use `gx_overrides` keyed by device address for explicit types and permissions. See the [synthetic example](tests/fixtures/gxworks2_comments.csv).

The external page builder passed save, reopen and offline compilation on isolated S7 blank and occupied projects. A third occupied copy passed with two BOOL lamps each for TwinCAT, CODESYS V3 and Omron NJ/NX. Preimport matching symbol catalogs. Unresolved navigation, including unrecognized default keyboard objects, blocks page allocation.

The background experiment needs a verified first item on the active page. Multi-page generation can still require foreground interaction. See the [driver matrix and restrictions](PLC_DRIVERS.md) in Chinese.

### S7 styles and page recovery in the development build

Eight existing S7 profiles include nine verified styles. Query `external_styles` with `get_ebpro_environment(types=["numeric","bit_switch"])`. With an imported S7 table, `auto_style=true` fills missing style fields for an unambiguous match in size, type, access, range and action. Each group requires a live first-item check on the current page.

On an open, empty page, send the layout once to `validate_hmi_layout` with `tag_table`, `window_no`, a fresh `checkpoint_id` and `prepare=true`. Check `ok`, the estimated fast rate and the time range if available. When `checkpoint.next_action` is `generate`, call `generate_hmi_layout(layout_id=…, background=true)`. Poll `validate_hmi_layout(check="task", task_id=…)` for confirmed counts and the estimated time remaining. After reconnecting, use the layout ID in place of the task ID. To stop at the next safe checkpoint, call `generate_hmi_layout(stop_task_id=…)` and poll until the task ends. After a stop or failure, use `validate_hmi_layout` with that ID and `check="progress"`. Add `resume=true` to generation only when instructed to resume. Use `check="audit"` to review each page and its `audit.quality` findings. Pass the resulting `audit_ids` with `check="coverage"` to check coverage of a shared external PLC table. Keep the full request and original checkpoint ID for use after a restart or cache expiry. Checkpoints require native canvas access and zero offsets. Pictures, label tags and safety conditions are excluded. **A checkpoint does not save the project.**

Use `check="audit"` to verify the page against the request. Inspect `audit.issues` and `audit.unchecked`. The 421s MCP client test covered 346 controls on four pages. Of 84 PLC controls, 71 used fast placement and 13 required first-item dialogs. Reopening confirmed 64 distinct points and 16 navigation targets. Offline compilation reported zero errors and zero warnings. A mixed page can still return `verified_objects=false`. A successful audit grants no editing privileges. Use the actual `readback` fields to check individual address changes.

## Style existing text, shapes and controls in the development build

Locate objects by type and position. Take all `object_ref` values from the same `read_active_canvas` result. Include only the fields you want to change.

| Object | Example `changes` |
|---|---|
| Static `text` | `{"properties":{"文字/批注":{"color":"#165A82","font":"Arial","font_size":18,"alignment":"left","italic":false,"underline":true}}}` |
| `rectangle` | `{"properties":{"形状":{"border_color":"#165A82","fill_color":"#EDF3F7"}}}` |
| `line` | `{"properties":{"形状":{"line_color":"#165A82"}}}` |
| Plain captions on a `bit_switch` or `bit_lamp` | `{"properties":{"Style":{"label_color":"#165A82","label_font":"微软雅黑","label_size":16,"label_color_state_1":"#08734C","label_font_state_1":"微软雅黑","label_size_state_1":18}}}` |
| Lamp - Standard library image on a `bit_lamp` | `{"properties":{"Style":{"picture_color":"#8094A5","picture_color_state_1":"#16B77D"}}}` |
| Display or input `numeric` | `{"properties":{"Style":{"font_family":"Arial","font_size":18,"font_color":"#165A82"}}}` |

Only use `fill_color` on a rectangle with fill already enabled. For static text, `alignment` sets multiline alignment. The nested fields `Label.Color` and `标签.颜色` also set static text color. These static text fields exclude control captions, window backgrounds and text library entries.

On 421s, both single and batch edits to existing bit switches, bit lamps and numeric controls use `changes.properties.Style` or its alias `changes.properties.外观`. Local controls and recognized register and symbolic PLC bindings share the same property dialog checks. The canvas reader supplies `style_guard_sha256` only when it can verify the original style and read back the address after editing. Skip objects that lack this field. Plan style changes separately from address changes, caption rewrites and other property tabs.

- For bit controls, unsuffixed fields affect state 0. The suffix `_state_1` selects state 1. Captions must be enabled and the chosen state's plain text must be readable. The standard lamp image can be recolored with captions disabled. Only picture colors accept `"default"` to restore the library color of that state.
- Numeric controls support the font family, integer size and text color. Background and frame colors are read-only here. Check the device, address, bit control mode, numeric access and data format after editing. Stop and inspect any mismatch.

- For one object, use `plan_hmi_change(action="update_object", object_ref=ref, changes=changes)`. Review the plan before calling `apply_hmi_change`.
- For 1–100 distinct objects on the active page, call `plan_batch_update(items=[{"object_ref":ref,"changes":changes}])`. Review `before` and `after` for each object. Call `apply_batch_update(plan_id=…, confirm=true)` with an optional `limit` to work in chunks.
- After a timeout or interruption, call `get_batch_update_status(plan_id=…)`. Avoid resubmitting a running batch. Check the project, canvas, open dialogs and confirmed count. Use the original `plan_id` and `confirm=true` with `resume=true` to continue or `restore=true` to revert verified edits. Pass both flags to continue a partial restore. Using `cancel=true` alone cancels the remaining work and preserves completed edits.

Batch static text changes require a verified, disabled annotation-only flag. Read the canvas again and check spacing around resized text. Checkpoints are encrypted for the current Windows user. Creating a plan clears records left unchanged for over 30 days. Save the project separately. After reopening, verify the original file and explicitly select its editor instance. The canvas alone cannot distinguish identical copies with the same name.

## Run from source

Use Python 3.10 or newer. The optional x86 editor components require Visual Studio C++ Build Tools and a Windows SDK. Run `.\native\build_ebpro_x86.ps1` after installing the Python dependencies if you need these components. Without them the app uses the clipboard and property dialogs.

```powershell
git clone https://github.com/Maii-kai/ebpro-ai-studio.git
cd ebpro-ai-studio
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

The local service listens on loopback. REST, SSE at `http://127.0.0.1:18888/mcp/`, and SSE message requests require `X-API-Key`. The default key file in source mode is `.local/api_key.txt`. Keep it private. For MCP stdio, run `.\.venv\Scripts\python.exe mcp_cli.py --stdio-bridge` from the repository root.

## First write and upgrade notes

- Inspect `get_ebpro_environment`. With multiple editors open, select the instance using `select_ebpro_instance` per MCP session. REST clients may pass `X-Maii-Editor-Hwnd` per request or use the session target from `POST /api/editor/select`.
- Use `validate_hmi_layout`, then `generate_hmi_layout` with the active `window_no`, then `read_active_canvas`. Clipboard contents may change. On failure, inspect the page before retrying. Already pasted controls remain.
- Clearing a page or replacing existing pages in a four-page tag project requires a preview. Review the project and page numbers with the operator. After approval, repeat the same request with `confirm=true` and its single-use `confirmation_id` within ten minutes. A changed page requires a fresh preview.
- On an initially empty page, eligible runs of 2 or more controls can be grouped in batches of up to 40. Check `local_selection_count` and `local_selection_batches` for confirmed results. See the [control matrix](README.md#在线写入核验) for supported properties. External PLC bindings and label tags still require first-item calibration.

## Siemens S7-1200/1500 absolute addressing

This workflow has been available since v1.2.0-rc.2. The v1.2.0-rc.1 portable package predates it. In the Chinese 421s editor, open a project copy with the absolute-address device already configured and select the target page. In Maii, choose **素材库 → + → 西门子变量关联**, import the tag table, and preview the active page. You can look up existing bindings and compare old and new tables before selecting changes.

For MCP or CLI, run `preview_s7_bindings`, then `plan_s7_rebind` for eligible rows. Supply either full `object_ref` values or one page `snapshot` with 1-based `canvas_index` values. Review the plan before calling `apply_hmi_change` with `confirm=true`. Each edit uses the real property dialog and a full-page readback. A failure stops the batch and leaves prior edits in place. Maii does not save or roll back the project automatically.

| Verified control | Supported targets and limits |
| --- | --- |
| Bit lamp | I, Q, M, DBnBit |
| Set ON or momentary bit switch | Local HMI LB to M, or M to M, Q or DBnBit on the same device |
| Read-only numeric | Signed 16-bit on IW, MW, QW or DBn. Unsigned 16-bit on MW. Float 32-bit only from MD to MD |
| Input-enabled numeric | Signed 16-bit on MW or DBn, four integer digits, no decimals, fixed limits 0–9999 |

Numeric controls require even byte offsets and a description. Except for floats, they can start from Local HMI LW. Existing external numeric bindings must stay on the same device, in the same area and DB block. Switches and writable numeric controls require explicit `RW` access. See the [verified styles and directions](SIEMENS_BINDINGS.md#5-在独立测试副本上核对换绑计划) for all restrictions. Interlocks, separate write addresses and S7CommPlus symbol rebinding remain blocked. Verification covered editor copies and offline compilation. Field PLC communication was not tested.

## Measured performance

Generation times in milliseconds on 421s with local test points. The tests used in-process REST and MCP calls, excluding network and preflight time. Each cell is one run except the two-lamp median of three. Field PLC communication was not tested.

| Workload | Before API fix | Same project copy after fix | Second copy |
| --- | ---: | ---: | ---: |
| REST, 80 mixed controls | 2930 | 782 | 740 |
| MCP, 80 local lamps | 2955 | 538 | 542 |
| REST, two local lamps | 143 | 184 | 162 |

Run `.\.venv\Scripts\python.exe -m unittest discover -s tests` for the automated suite. This community project is independent of Weintek. See the [MIT license](LICENSE) and [third-party notices](THIRD_PARTY_NOTICES.md).
