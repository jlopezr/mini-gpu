/*
 * MiniCPU unity build of mini-shell: mini-lcc has no linker, so the TUI, the MMIO
 * console, the file listing and the application go in one translation unit. The
 * order of the TUI modules follows v.tui/tui_unity.c. The runtime that does the
 * file work (vfs, FatFs, the SD driver) goes in as separate files: see
 * Makefile.msvc.
 */
#define TUI_BACKEND_MMIO

#include "../v.tui/tui.c"
#include "../v.tui/tui_window.c"
#include "../v.tui/tui_button.c"
#include "../v.tui/tui_label.c"
#include "../v.tui/tui_panel.c"
#include "../v.tui/tui_edit.c"
#include "../v.tui/tui_listbox.c"
#include "../v.tui/tui_menu.c"
#include "../v.tui/tui_statusbar.c"
#include "../v.tui/tui_checkbox.c"
#include "../v.tui/tui_radiobutton.c"
#include "../v.tui/tui_combobox.c"
#include "../v.tui/tui_scrollbar.c"
#include "../v.tui/tui_textmodel.c"
#include "../v.tui/tui_editor.c"
#include "../v.tui/tui_canvas.c"
#include "../v.tui/console_mini.c"

#include "ms_fs_mini.c"
#include "ms_exc_mini.c"
#include "ms_exec_mini.c"
#include "ms_main.c"
