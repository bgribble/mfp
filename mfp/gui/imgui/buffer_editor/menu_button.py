"""
buffer_editor/menu_button.py -- hamburger menu in buffer editor

Copyright (c) Bill Gribble <grib@billgribble.com>
"""

import re

from imgui_bundle import imgui

from mfp import log

from ..app_window.menu_bar import add_menu_items, load_menupaths


def render_channel_menu(app_window, channel):
    imgui.push_style_var(imgui.StyleVar_.window_padding, (8, 8))
    imgui.push_style_var(imgui.StyleVar_.item_spacing, (0, 3))
    if imgui.begin_popup("##bufedit_channel_popup"):
        selected, val = imgui.menu_item(
            "Show spectrogram",
            '',
            "spectrogram" in app_window.buffer_editor.channel_options[channel],
            True
        )
        if selected:
            from mfp.gui_main import MFPGUI

            if val:
                MFPGUI().async_task(
                    app_window.buffer_editor.set_channel_option(
                        channel, "spectrogram", True
                    )
                )
            else:
                MFPGUI().async_task(
                    app_window.buffer_editor.set_channel_option(
                        channel, "spectrogram", None
                    )
                )

        imgui.separator()

        for size in ("small", "normal", "large", "x-large"):
            selected, _ = imgui.menu_item(
                size.capitalize(),
                '',
                app_window.buffer_editor.channel_options[channel].get("size", "normal") == size,
                True
            )
            if selected:
                from mfp.gui_main import MFPGUI

                MFPGUI().async_task(
                    app_window.buffer_editor.set_channel_option(
                        channel, "size", size
                    )
                )

        imgui.end_popup()
    imgui.pop_style_var(2)

def render_bufedit_menu(app_window):
    from mfp.gui_main import MFPGUI
    quit_selected = False

    by_menu = load_menupaths(app_window)

    imgui.push_style_var(imgui.StyleVar_.window_padding, (8, 8))
    imgui.push_style_var(imgui.StyleVar_.item_spacing, (0, 3))
    cur_x, cur_y = imgui.get_cursor_pos()
    width_remain = app_window.window_width - cur_x
    height_remain = app_window.window_width - cur_y

    imgui.set_next_window_size_constraints(
        (0,0),
        (width_remain, height_remain)
    )
    if imgui.begin_popup("##bufedit_popup"):
        app_window.bufedit_menu_open = True
        imgui.begin_group()

        add_menu_items(app_window, by_menu.get("BufEdit", {}))

        MFPGUI().async_task(app_window.update_buffer_info())
        if app_window.buffer_info is None:
            app_window.buffer_info = []

        if app_window.buffer_selected is None and len(app_window.buffer_info):
            app_window.buffer_selected = app_window.buffer_info[0]

        imgui.dummy(app_window.scaled(1, 2))
        imgui.separator()
        imgui.dummy(app_window.scaled(1, 2))

        for ind, buffer_info in enumerate(app_window.buffer_info):
            if buffer_info.get('proc_name') in ("source_buffer", "sink_buffer", "ampl_buffer"):
                continue

            imgui.push_id(f"{buffer_info.get('proc_name')}:{buffer_info.get('proc_id')}")
            imgui.dummy(app_window.scaled(1, 1))
            imgui.same_line()
            display_name = f"{buffer_info.get('proc_name')} ({buffer_info.get('buf_info').file_name or 'No file'})"
            buffer_selected, _ = imgui.menu_item(
                display_name,
                '',
                app_window.buffer_selected.get("proc_name") == buffer_info.get("proc_name"),
                True
            )
            if buffer_selected:
                from mfp.gui_main import MFPGUI

                async def switch_buffer(editor, info):
                    await editor.playhead_clear_selection(undoable=False)
                    editor.buffer_source_info = info
                    editor.buffer_info = info.get('buf_info')
                    editor.shm_obj = None
                    await editor.buffer_grab()
                    await editor.init_working_patch()

                app_window.buffer_selected = buffer_info
                MFPGUI().async_task(
                    switch_buffer(app_window.buffer_editor, buffer_info)
                )
            imgui.pop_id()

        imgui.end_group()
        content_size = imgui.get_item_rect_size()
        menu_y_off = 0
        if content_size[1] + 32 > app_window.console_panel_height:
            menu_y_off = content_size[1] + 32 - app_window.console_panel_height

        imgui.set_window_pos((
           app_window.window_width - content_size[0] - 32,
           app_window.window_height - app_window.console_panel_height - menu_y_off
        ))

        imgui.end_popup()
        imgui.pop_style_var(2)
    else:
        app_window.bufedit_menu_open = False
        imgui.pop_style_var(2)
    return quit_selected


