"""
buffer_editor.py -- BufferEditor() class definition
"""
import asyncio
import math
import os
from datetime import datetime

import numpy as np
from flopsy import Store, reducer, saga
from imgui_bundle import imgui, implot
from posix_ipc import SharedMemory

from mfp import log
from mfp.gui import image_utils
from mfp.gui.colordb import ColorDB
from mfp.gui.undo_history import UndoableStore, UndoScope


class BufferEditor(UndoScope, UndoableStore):
    """
    Visual editor for buffer~ contents as audio waveforms
    """
    store_type = "BufferEditor"
    store_attrs = [
        "selection_start",
        "selection_end",
        "playhead",
        "buffer_bpm",
        "buffer_units",
        "buffer_origin",
        "channel_options",
    ]

    SECONDS = "seconds"
    BEATS = "beats"
    SELECTION_COMMIT_DELAY = 0.2

    FLOAT_SIZE = 4
    SIZE_IN_LINES = {
        'small': 4,
        'normal': 6,
        'large': 10,
        'x-large': 16,
    }

    @classmethod
    def build(cls, app_window, *args, **kwargs):
        return cls(app_window, id=kwargs.get("id"))

    def __init__(self, app_window, id=None):
        self.app_window = app_window
        self.needs_focus = False

        self.implot_context = implot.create_context()
        self.implot_limits = None            # global plot limits
        self.implot_limits_need_set = [None]
        self.implot_limits_counter = 0
        self.implot_playhead_needs_set = False
        self.implot_playhead_start_time = None
        self.implot_playhead_start_pos = None
        self.implot_playhead_looping = False
        self.implot_total_time = 0
        self.implot_plot_hovered = False

        self.all_buffers = []

        self.shm_obj = None                  # primary (original) buffer
        self.buffer_source_info = None
        self.buffer_info = None
        self.buffer_data = None
        self.buffer_data_last_update = None
        self.buffer_peaks = {}

        # store-backed editor state
        self.selection_start = None
        self.selection_end = None
        self.playhead = 0
        self.buffer_units = self.SECONDS
        self.buffer_bpm = 60
        self.buffer_origin = 0
        self.channel_options = []             # switch settings for channels

        self.working_patch_id = None
        self.working_patch_info = None
        self.working_buf_id = None
        self.working_buf_obj = None          # working buffer, shared btw source/sink
        self.working_buf_info = None
        self.working_source_id = None
        self.working_source_info = None
        self.working_sink_id = None
        self.working_sink_info = None
        self.working_trigger_id = None
        self.working_ampl_buf_id = None
        self.working_ampl_buf_obj = None
        self.working_ampl_buf_info = None
        self.working_mon_gain = {}

        self.fx_patch_id = None
        self.fx_patch_elements = {}
        self.fx_patch_channel_enable = []

        self.channel_selections = [None]          # per-channel select box state (transient)
        self.channel_selections_active = [False]  # per-channel select box activity
        self.rec_enabled = 0
        self.rec_recording = False
        self.rec_recording_updated = None

        self.spectral_data_cache = {}

        self.clipboard_data = None
        self.clipboard_size = None
        self.clipboard_pos = None

        self._pending_selection = None
        self._selection_dispatch_pending = False
        self._selection_edit_base = None
        self._selection_commit_generation = 0
        self._selection_commit_running = False
        self._selection_commit_task = None
        self._cancel_implot_selection = False
        self._pending_playhead = None
        self._playhead_dispatch_pending = False

        if id is not None:
            super().__init__(id=id, undoable=False)
        else:
            super().__init__(undoable=False)

    @property
    def implot_selection(self):
        if self.selection_start is None or self.selection_end is None:
            return None
        return implot.Rect(
            x_min=self.selection_start,
            x_max=self.selection_end,
            y_min=-1,
            y_max=1,
        )

    @property
    def undo_manager(self):
        return getattr(self.app_window, "undo_manager", None)

    @property
    def undo_history(self):
        manager = self.undo_manager
        if manager is None:
            return None
        return manager.history_for(self)

    async def reset_undo_history(self):
        self.cancel_pending_selection_commit()
        manager = self.undo_manager
        if manager is not None:
            manager.drop_scope(self)

    def focus(self):
        self.needs_focus = True

    async def close(self):
        await self.close_working_patch()
        await self.reset_undo_history()

    def set_playhead_at_pointer(self):
        self.implot_playhead_needs_set = True

    @reducer("selection_start", "selection_end")
    def SET_SELECTION(self, action, state, previous):
        if state in action.payload:
            return action.payload[state]
        return previous

    async def _dispatch_selection(
        self, start, end, undoable=True, previous=None, preview=False, from_drag=False
    ):
        payload = {"selection_start": start, "selection_end": end}
        if not undoable:
            payload["undoable"] = False
        if preview:
            payload["preview"] = True
        if from_drag:
            payload["from_drag"] = True
        action = self.action(self.SET_SELECTION, **payload)
        if previous is not None:
            await self.dispatch(action, previous=previous)
        else:
            await self.dispatch(action)

    def queue_selection_preview(self, start, end):
        if self._selection_edit_base is None:
            self._selection_edit_base = (
                self.selection_start,
                self.selection_end,
            )
        self._selection_commit_generation += 1
        self._pending_selection = (start, end)
        if not self._selection_dispatch_pending:
            from mfp.gui_main import MFPGUI

            self._selection_dispatch_pending = True
            MFPGUI().async_task(self._flush_selection_preview())
        if not self._selection_commit_running:
            from mfp.gui_main import MFPGUI

            self._selection_commit_running = True
            self._selection_commit_task = MFPGUI().async_task(
                self._selection_commit_loop()
            )

    async def _selection_commit_loop(self):
        current_task = asyncio.current_task()
        try:
            while self._selection_edit_base is not None:
                generation = self._selection_commit_generation
                await asyncio.sleep(self.SELECTION_COMMIT_DELAY)
                if generation != self._selection_commit_generation:
                    continue
                await self.flush_selection_preview()
                if generation != self._selection_commit_generation:
                    continue
                await self._commit_selection_base()
        finally:
            if self._selection_commit_task is current_task:
                self._selection_commit_running = False
                self._selection_commit_task = None

    def cancel_pending_selection_commit(self):
        self._pending_selection = None
        self._selection_edit_base = None
        self._selection_commit_generation += 1
        task = self._selection_commit_task
        self._selection_commit_task = None
        self._selection_commit_running = False
        if task is not None:
            task.cancel()

    async def _commit_selection_base(self):
        base = self._selection_edit_base
        if base is None:
            return
        self._selection_edit_base = None
        current_start = self.selection_start
        current_end = self.selection_end
        if (current_start, current_end) == base:
            return
        await self._dispatch_selection(
            current_start,
            current_end,
            undoable=True,
            previous={
                "selection_start": base[0],
                "selection_end": base[1],
            },
            from_drag=True,
        )

    async def commit_pending_selection(self):
        await self.flush_selection_preview()
        if self._selection_edit_base is not None:
            await self._commit_selection_base()
            self._selection_commit_generation += 1

    async def _flush_selection_preview(self):
        try:
            while self._pending_selection is not None:
                start, end = self._pending_selection
                self._pending_selection = None
                await self._dispatch_selection(
                    start, end, undoable=False, preview=True
                )
        finally:
            self._selection_dispatch_pending = False

    async def flush_selection_preview(self):
        if self._pending_selection is not None:
            start, end = self._pending_selection
            self._pending_selection = None
            await self._dispatch_selection(
                start, end, undoable=False, preview=True
            )

    def queue_playhead_display(self, position):
        self._pending_playhead = position
        if self._playhead_dispatch_pending:
            return
        from mfp.gui_main import MFPGUI

        self._playhead_dispatch_pending = True
        MFPGUI().async_task(self._flush_playhead_display())

    async def _flush_playhead_display(self):
        try:
            while self._pending_playhead is not None:
                position = self._pending_playhead
                self._pending_playhead = None
                action = self.action(
                    self.SET_PLAYHEAD,
                    value=position,
                    undoable=False,
                    sync=False,
                )
                await self.dispatch(action)
        finally:
            self._playhead_dispatch_pending = False

    async def _dispatch_param_action(self, name, value, undoable=True, previous=None):
        payload = {"value": value}
        if not undoable:
            payload["undoable"] = False
        action = self.action(f"SET_{name.upper()}", **payload)
        if previous is not None:
            await self.dispatch(action, previous={name: previous})
        else:
            await self.dispatch(action)

    async def _dispatch_state(self, changes, label=None, undoable=True, previous=None):
        if self._selection_edit_base is not None:
            await self.commit_pending_selection()
        filtered = {}
        prev_for = {}
        for name, value in changes.items():
            old_value = (
                previous.get(name, getattr(self, name))
                if previous is not None
                else getattr(self, name)
            )
            if old_value == value:
                continue
            filtered[name] = value
            prev_for[name] = old_value

        if not filtered:
            return

        manager = self.undo_manager
        if undoable and label and manager is not None:
            async with manager.atom(label, scope=self):
                for name, value in filtered.items():
                    await self._dispatch_param_action(
                        name, value, undoable, prev_for.get(name)
                    )
        else:
            for name, value in filtered.items():
                await self._dispatch_param_action(
                    name, value, undoable, prev_for.get(name)
                )

    async def set_selection_bounds(
        self, start, end, undoable=True, label="Set Selection", previous=None
    ):
        if previous is None and self._selection_edit_base is not None:
            await self.commit_pending_selection()
        if start is None and end is None:
            new_start = None
            new_end = None
        else:
            new_start = start if start is not None else self.selection_start
            new_end = end if end is not None else self.selection_end
        if previous is None and (
            new_start == self.selection_start and new_end == self.selection_end
        ):
            return
        await self._dispatch_selection(
            new_start, new_end, undoable=undoable, previous=previous
        )

    async def commit_selection_change(self, prev_start=None, prev_end=None, undoable=True):
        await self.commit_pending_selection()

    async def set_channel_option(self, channel, key, value, undoable=True):
        if channel < 0 or channel >= len(self.channel_options):
            return

        new_options = []
        changed = False
        for idx, opt in enumerate(self.channel_options):
            if idx != channel:
                new_options.append(opt)
                continue
            new_opt = dict(opt)
            if value is None:
                if key in new_opt:
                    del new_opt[key]
                    changed = True
            elif key not in new_opt or new_opt.get(key) != value:
                new_opt[key] = value
                changed = True
            new_options.append(new_opt)

        if not changed:
            return

        option_labels = {
            "mute": "Mute",
            "solo": "Solo",
            "rec": "Rec",
            "fx": "FX",
            "spectrogram": "Spectrogram",
            "size": "Channel Size",
        }
        label = f"Set Channel {option_labels.get(key, key.capitalize())}"
        await self._dispatch_state(
            {"channel_options": new_options}, label=label, undoable=undoable
        )

    async def set_buffer_bpm(self, bpm, undoable=True):
        if not bpm or bpm == self.buffer_bpm:
            return

        changes = {"buffer_bpm": bpm}
        if self.buffer_units == self.BEATS:
            ratio = bpm / self.buffer_bpm
            if self.selection_start is not None:
                changes["selection_start"] = self.selection_start * ratio
            if self.selection_end is not None:
                changes["selection_end"] = self.selection_end * ratio
            if self.playhead:
                changes["playhead"] = self.playhead * ratio

        await self._dispatch_state(changes, label="Set BPM", undoable=undoable)

    async def set_buffer_origin(self, origin, undoable=True):
        new_origin = origin + self.buffer_origin
        delta = new_origin - self.buffer_origin
        changes = {"buffer_origin": new_origin}
        if self.selection_start is not None:
            changes["selection_start"] = self.selection_start - delta
        if self.selection_end is not None:
            changes["selection_end"] = self.selection_end - delta
        if self.playhead:
            changes["playhead"] = 0

        await self._dispatch_state(
            changes, label="Set Time Origin", undoable=undoable
        )

    async def set_buffer_units(self, units, undoable=True):
        if units == self.buffer_units:
            return

        changes = {"buffer_units": units}
        if self.buffer_data and self.buffer_info:
            old_units = self.buffer_units
            old_bpm = self.buffer_bpm
            old_origin = self.buffer_origin
            sample_zero = self._position_to_sample_with(
                0, old_units, old_bpm, old_origin
            )
            new_origin = self._sample_to_position_with(
                sample_zero, units, old_bpm, 0
            )
            changes["buffer_origin"] = new_origin
            if self.selection_start is not None:
                changes["selection_start"] = self._convert_position(
                    self.selection_start,
                    old_units, old_bpm, old_origin,
                    units, old_bpm, new_origin,
                )
            if self.selection_end is not None:
                changes["selection_end"] = self._convert_position(
                    self.selection_end,
                    old_units, old_bpm, old_origin,
                    units, old_bpm, new_origin,
                )
            if self.playhead:
                changes["playhead"] = self._convert_position(
                    self.playhead,
                    old_units, old_bpm, old_origin,
                    units, old_bpm, new_origin,
                )

        await self._dispatch_state(
            changes, label="Set Time Units", undoable=undoable
        )

    def _position_to_sample_with(self, position, units, bpm, origin, clip=True):
        position = position + origin
        max_position = len(self.buffer_data[0]) if self.buffer_data else 0
        if units == self.BEATS:
            sample_pos = (60 * position / bpm) * self.buffer_info.rate
        else:
            sample_pos = position * self.buffer_info.rate
        if clip:
            return max(0, min(max_position, sample_pos))
        return sample_pos

    def _sample_to_position_with(self, sample, units, bpm, origin):
        if units == self.BEATS:
            return (sample / self.buffer_info.rate) * (bpm / 60) - origin
        return sample / self.buffer_info.rate - origin

    def _convert_position(
        self,
        position,
        old_units, old_bpm, old_origin,
        new_units, new_bpm, new_origin,
    ):
        sample_pos = self._position_to_sample_with(
            position, old_units, old_bpm, old_origin
        )
        return self._sample_to_position_with(
            sample_pos, new_units, new_bpm, new_origin
        )

    def position_to_sample(self, position, units=None, origin=None, clip=True):
        if units is None:
            units = self.buffer_units
        if origin is None:
            origin = self.buffer_origin
        return self._position_to_sample_with(
            position, units, self.buffer_bpm, origin, clip=clip
        )

    def sample_to_position(self, sample, units=None, origin=None):
        if units is None:
            units = self.buffer_units
        if origin is None:
            origin = self.buffer_origin
        return self._sample_to_position_with(
            sample, units, self.buffer_bpm, origin
        )

    @saga("playhead")
    async def playhead_changed(self, action, state_diff, previous):
        if action.type_name in (Store.STORE_INIT, Store.STORE_DELETE):
            return
        if action.payload.get("sync") is False:
            return
        if (
            not self.buffer_data
            or self.working_source_id is None
            or self.working_sink_id is None
        ):
            return
        from mfp.gui_main import MFPGUI

        pos_samples = self.position_to_sample(self.playhead)
        buffer_params = dict(buf_pos=pos_samples)
        await MFPGUI().mfp.send(self.working_sink_id, 0, buffer_params)
        await MFPGUI().mfp.send(self.working_source_id, 0, buffer_params)
        if self.implot_playhead_start_time:
            self.implot_playhead_start_time = datetime.now()
            self.implot_playhead_start_pos = self.playhead

    @saga("selection_start", "selection_end")
    async def selection_changed(self, action, state_diff, previous):
        if action.type_name in (Store.STORE_INIT, Store.STORE_DELETE):
            return
        from_drag = (
            action.payload.get("preview") is True
            or action.payload.get("from_drag") is True
        )
        if not from_drag:
            self._cancel_implot_selection = True
            if self.channel_selections:
                self.channel_selections = [None] * len(self.channel_selections)
                self.channel_selections_active = [
                    False
                ] * len(self.channel_selections_active)
        if self.selection_start is None or self.selection_end is None:
            return
        if not self.buffer_data or not self.buffer_info:
            return
        await self.playhead_update_selection()

    @saga("buffer_bpm", "buffer_units", "buffer_origin")
    async def view_scale_changed(self, action, state_diff, previous):
        if action.type_name in (Store.STORE_INIT, Store.STORE_DELETE):
            return
        if not self.buffer_data or not self.buffer_info:
            return

        old_bpm = state_diff.get("buffer_bpm", (self.buffer_bpm, self.buffer_bpm))[0]
        old_units = state_diff.get("buffer_units", (self.buffer_units, self.buffer_units))[0]
        old_origin = state_diff.get("buffer_origin", (self.buffer_origin, self.buffer_origin))[0]
        new_bpm = self.buffer_bpm
        new_units = self.buffer_units
        new_origin = self.buffer_origin
        if old_bpm == new_bpm and old_units == new_units and old_origin == new_origin:
            return

        if self.implot_limits:
            limits = self.implot_limits
            sample_min = self._position_to_sample_with(
                limits.x.min, old_units, old_bpm, old_origin, clip=False
            )
            sample_max = self._position_to_sample_with(
                limits.x.max, old_units, old_bpm, old_origin, clip=False
            )
            new_min = self._sample_to_position_with(
                sample_min, new_units, new_bpm, new_origin
            )
            new_max = self._sample_to_position_with(
                sample_max, new_units, new_bpm, new_origin
            )
            self.implot_limits = implot.Rect(
                x_min=new_min,
                x_max=new_max,
                y_min=limits.y.min,
                y_max=limits.y.max,
            )
            self.implot_limits_need_set = [True] * len(self.buffer_data)

        self.implot_total_time = self._sample_to_position_with(
            len(self.buffer_data[0]), new_units, new_bpm, 0
        )

    @saga("channel_options")
    async def channel_options_changed(self, action, state_diff, previous):
        if action.type_name in (Store.STORE_INIT, Store.STORE_DELETE):
            return
        if action.payload.get("sync") is False:
            return
        if self.working_source_id is None or self.working_sink_id is None:
            return
        await self.channel_options_update()

    ########################################
    # plots
    def render_channels(self, toolbar_height):
        from mfp.gui_main import MFPGUI

        from . import menu_button
        implot.set_current_context(self.implot_context)
        plot_hovered = False

        plot_width = None
        plot_height = None
        num_channels = len(self.buffer_data or [])
        peak_scale = None
        peaks = None
        cancel_selection = self._cancel_implot_selection
        self._cancel_implot_selection = False

        line_height = imgui.get_text_line_height()
        imgui.set_next_window_size([
            self.app_window.window_width,
            self.app_window.console_panel_height - self.app_window.menu_height - toolbar_height
        ])
        xpos, ypos = imgui.get_window_pos()
        imgui.set_next_window_pos((xpos, ypos + toolbar_height))

        source_info = self.working_source_info or self.buffer_source_info
        binfo = self.working_buf_info or self.buffer_info

        if not binfo:
            return

        fname = binfo.file_name or 'No file'
        dots = image_utils.load_texture_from_file("icons/hicolor/36x36/dots-horiz.png")

        channel_ampls = [0] * (4 * self.buffer_info.channels)
        if self.working_ampl_buf_obj:
            os.lseek(self.working_ampl_buf_obj.fd, 0, os.SEEK_SET)
            slc = os.read(
                self.working_ampl_buf_obj.fd,
                int(self.working_ampl_buf_info.channels * self.FLOAT_SIZE)
            )
            for ind, ampl in enumerate(np.fromstring(slc, dtype=np.float32)):
                if ind >= len(channel_ampls):
                    continue
                channel_ampls[ind] = float(ampl)

        frames = binfo.size
        ttime = frames / self.buffer_info.rate
        display_name = f"{source_info.get('name')} ({fname}) channels={self.buffer_info.channels}"
        imgui.begin(
            f"{display_name} time={ttime:.1f}s frames={frames}##channelsview",
            flags=(
                imgui.WindowFlags_.no_collapse
                | imgui.WindowFlags_.no_resize
                | imgui.WindowFlags_.no_saved_settings
                | imgui.WindowFlags_.no_move
            )
        )
        if imgui.is_window_hovered(imgui.FocusedFlags_.child_windows):
            self.app_window.zone_hovered("bufedit")

        if implot.begin_aligned_plots("##aligned_plot_group"):
            implot.push_style_var(implot.StyleVar_.plot_padding, (2, 0))

            if self.implot_playhead_start_time and not self.implot_playhead_needs_set:
                playhead_offset_samples = (
                    datetime.now() - self.implot_playhead_start_time
                ).total_seconds() * self.buffer_info.rate
                playhead_offset = self.sample_to_position(playhead_offset_samples, origin=0)

                if self.implot_playhead_looping and self.implot_selection:
                    raw_offset = self.implot_playhead_start_pos + playhead_offset
                    if raw_offset < self.selection_start:
                        new_playhead = self.selection_start
                    elif raw_offset <= self.selection_end:
                        new_playhead = raw_offset
                    else:
                        window_size = self.selection_end - self.selection_start
                        window_offset = raw_offset - self.selection_start
                        new_playhead = (
                            self.selection_start
                            + (window_offset % window_size)
                        )
                else:
                    new_playhead = (
                        self.implot_playhead_start_pos + playhead_offset
                    )
                self.queue_playhead_display(new_playhead)

                if new_playhead + self.buffer_origin > self.implot_total_time:
                    self.implot_playhead_start_time = None
                    self.implot_playhead_looping = False
                    MFPGUI().async_task(self.playhead_pause())

            limits_changed = False
            limit_delay_frames = 2

            for channel in range(num_channels):
                channel_tool_width = 50 + 40 * self.app_window.imgui_global_scale

                imgui.push_id(str(channel))
                chan_size = self.channel_options[channel].get("size", "normal")
                chan_size_lines = self.SIZE_IN_LINES.get(chan_size, 6)
                plot_flags = implot.Flags_.crosshairs | implot.Flags_.no_legend

                if channel == 0:
                    x_axis_flags = implot.AxisFlags_.no_label | implot.AxisFlags_.opposite
                    y_axis_flags = implot.AxisFlags_.no_tick_labels | implot.AxisFlags_.no_label
                    chan_size_lines += 1
                else:
                    x_axis_flags = implot.AxisFlags_.no_tick_labels | implot.AxisFlags_.no_label
                    y_axis_flags = implot.AxisFlags_.no_tick_labels | implot.AxisFlags_.no_label

                height = line_height * chan_size_lines

                imgui.push_font(imgui.get_font(), 14)
                imgui.begin_group()
                imgui.dummy([1, height-1])
                imgui.same_line()

                # config buttons
                imgui.begin_group()

                # spacer in channel controls to allow for timeline
                if channel == 0:
                    imgui.dummy([1, line_height])

                imgui.push_style_color(
                    imgui.Col_.frame_bg, ColorDB().find("default-canvas-color").to_rgbaf()
                )
                imgui.push_style_var(imgui.StyleVar_.item_spacing, [0, 2])
                for option in ("mute", "solo", "rec", "fx"):
                    changed, checked = imgui.checkbox(
                        option.upper(),
                        self.channel_options[channel].get(option, False)
                    )
                    if changed:
                        MFPGUI().async_task(
                            self.set_channel_option(channel, option, checked)
                        )

                imgui.pop_style_var()
                imgui.pop_style_color()
                imgui.end_group()
                imgui.same_line()

                # channel menu and meters
                in_rms = in_peak = out_rms = out_peak = 0
                achan = 4*channel

                if len(channel_ampls) > achan + 3:
                    in_rms = channel_ampls[achan]
                    in_peak = channel_ampls[achan+1]
                    out_rms = channel_ampls[achan+2]
                    out_peak = channel_ampls[achan+3]

                imgui.dummy([10, 1])
                imgui.same_line()

                imgui.begin_group()

                # spacer in channel controls to allow for timeline
                if channel == 0:
                    imgui.dummy([1, line_height])

                # channel menu
                imgui.dummy([1, 3])
                imgui.push_style_var(imgui.StyleVar_.frame_padding, [4, 6])
                imgui.push_style_var(imgui.StyleVar_.frame_rounding, 4)
                if imgui.image_button(
                    "##channel_menubutton", imgui.ImTextureRef(dots[0]),
                    [15, 3]
                ):
                    imgui.open_popup("##bufedit_channel_popup")

                menu_button.render_channel_menu(self.app_window, channel)
                th = imgui.get_item_rect_size()[1]
                imgui.pop_style_var(2)
                imgui.dummy([1, 3])

                # meters
                imgui.begin_group()
                self.render_meter_bar(
                    min(height, 6 * line_height) - th - 10, in_rms, in_peak,
                )
                imgui.end_group()
                imgui.same_line()
                imgui.dummy([3, 1])
                imgui.same_line()

                imgui.begin_group()
                self.render_meter_bar(
                    min(height, 6 * line_height) - th - 10, out_rms, out_peak
                )
                imgui.end_group()
                imgui.end_group()
                imgui.end_group()
                spacer = channel_tool_width - imgui.get_item_rect_size()[0]
                imgui.same_line()
                imgui.dummy([spacer, 1])
                imgui.same_line()
                imgui.pop_font()

                # the plot itself
                imgui.begin_group()

                if implot.begin_plot("##buf_edit_plot", [-1, height], flags=plot_flags):
                    implot.setup_axes(
                        '', '',
                        x_flags=x_axis_flags, y_flags=y_axis_flags
                    )
                    implot.setup_axis_limits(
                        implot.ImAxis_.y1.value, -1, 1, implot.Cond_.always.value
                    )
                    if self.buffer_units == self.BEATS:
                        x_scale = self.buffer_bpm / 60
                    else:
                        x_scale = 1
                    x_offset = self.buffer_origin

                    # set up plot limits if not already set
                    if channel == 0:
                        if not self.implot_limits:
                            self.implot_limits = implot.Rect(
                                x_min=0, x_max=1, y_min=-1, y_max=1
                            )
                            self.implot_limits_need_set = [True] * num_channels
                        elif self.implot_limits_counter > 0:
                            self.implot_limits_counter -= 1

                    if channel >= len(self.implot_limits_need_set):
                        self.implot_limits_need_set.append(False)

                    # this is to reset limits after new file or change in view
                    if self.implot_limits_need_set[channel] or self.implot_limits_counter > 0:
                        implot.setup_axis_limits(
                            implot.ImAxis_.x1.value,
                            self.implot_limits.x.min,
                            self.implot_limits.x.max,
                            implot.Cond_.always.value
                        )
                        self.implot_limits_need_set[channel] = False

                    # catch changes done by implot when scroll-zooming
                    if cancel_selection:
                        implot.cancel_plot_selection()
                    chan_sel = implot.get_plot_selection()
                    chan_limits = implot.get_plot_limits()

                    if chan_sel.x.min not in (0, chan_sel.x.max):
                        self.queue_selection_preview(chan_sel.x.min, chan_sel.x.max)
                        self.channel_selections[channel] = chan_sel
                        self.channel_selections_active[channel] = True

                    if (
                        not self.implot_limits_need_set[channel]
                        and (
                            chan_limits.x.min != self.implot_limits.x.min
                            or chan_limits.x.max != self.implot_limits.x.max
                        )
                    ):
                        if (
                            self.implot_limits_counter <= 0
                            and not limits_changed
                        ):
                            limits_changed = chan_limits

                    if self.implot_playhead_needs_set:
                        pointer = implot.get_plot_mouse_pos()
                        if -1 <= pointer[1] <= 1:
                            MFPGUI().async_task(self.playhead_move(pointer[0]))

                    if chan_sel.x.min == 0 and chan_sel.x.max == 0:
                        if self.channel_selections_active[channel]:
                            self.implot_limits_need_set[channel] = True
                            limits_changed = self.implot_limits
                            limit_delay_frames = 1
                            self.channel_selections_active[channel] = False

                    # use the right subsampled data
                    if peak_scale is None:
                        peak_scale = self.get_peak_scale(self.implot_limits)
                        peaks = self.buffer_peaks[peak_scale]

                    y_values = peaks[0][channel]
                    x_values = peaks[1] * x_scale - x_offset

                    # the actual line!
                    implot.plot_line("Buffer edit", x_values, y_values)

                    # if we have a selection, show it as a drag rect
                    drag_color = [*self.app_window.get_color("selbox-fill-color").to_rgbaf()]
                    drag_color[3] = 1

                    if not self.channel_selections_active[channel] and self.implot_selection:
                        ss = self.implot_selection
                        rect = implot.drag_rect(0, ss.x.min, 1, ss.x.max, -1, drag_color)

                        if rect[1] != ss.x.min or rect[3] != ss.x.max:
                            self.queue_selection_preview(rect[1], rect[3])
                            self.channel_selections[channel] = implot.Rect(
                                x_min=rect[1], x_max=rect[3], y_min=-1, y_max=1
                            )

                    # playhead
                    implot.drag_line_x(0, self.playhead, drag_color)

                    implot.end_plot()
                    plot_width, plot_height = imgui.get_item_rect_size()

                    if imgui.is_item_hovered():
                        plot_hovered = True

                show_spectrogram = self.channel_options[channel].get("spectrogram")
                if show_spectrogram and implot.begin_plot(
                    "##buf_edit_spectrogram",
                    [-1, height],
                    flags=implot.Flags_.no_legend | implot.Flags_.no_mouse_text
                ):
                    x_axis_flags = (
                        implot.AxisFlags_.no_tick_labels | implot.AxisFlags_.no_label
                        | implot.AxisFlags_.lock | implot.AxisFlags_.no_grid_lines
                        | implot.AxisFlags_.no_tick_marks
                    )
                    y_axis_flags = (
                        implot.AxisFlags_.no_tick_labels | implot.AxisFlags_.no_label
                        | implot.AxisFlags_.lock | implot.AxisFlags_.no_grid_lines
                    )

                    implot.setup_axes(
                        '', '',
                        x_flags=x_axis_flags, y_flags=y_axis_flags
                    )
                    implot.setup_axes_limits(0, 1, 0, 1)

                    if plot_height:
                        spectrogram_data = self.get_spectrogram_data(
                            channel,
                            self.implot_limits.x.min, self.implot_limits.x.max,
                            plot_width, plot_height,
                        )
                        if spectrogram_data is None:
                            spectrogram_data = np.full((1, 1), 0)

                        implot.push_colormap(implot.Colormap_.viridis)
                        implot.plot_heatmap(
                            "##chan_spectrogram",
                            spectrogram_data,
                            label_fmt='',
                            scale_min=-60, scale_max=12,
                            bounds_min=implot.Point(0, 0),
                            bounds_max=implot.Point(1, 1),
                            spec=implot.Spec(flags=0)
                        )
                        implot.pop_colormap()
                    implot.end_plot()
                    if imgui.is_item_hovered():
                        plot_hovered = True
                imgui.end_group()
                imgui.pop_id()

            if self.implot_playhead_needs_set:
                self.implot_playhead_needs_set = False

            if limits_changed:
                self.implot_limits_need_set = [True] * num_channels
                self.implot_limits = limits_changed
                self.implot_limits_counter = limit_delay_frames

            implot.pop_style_var()
            implot.end_aligned_plots()

        self.implot_plot_hovered = plot_hovered
        imgui.end()

    def render_meter_bar(self, height, rms_value, peak_value):
        imgui.begin_group()
        imgui.dummy([10, 1])
        imgui.dummy([1, height-1])
        imgui.end_group()
        top_left = imgui.get_item_rect_min()
        bottom_right = imgui.get_item_rect_max()
        draw_list = imgui.get_window_draw_list()

        meter_max = 0
        meter_min = -40

        rms_db = min(meter_max, max(meter_min, 20*math.log10(max(0.000001, rms_value))))
        peak_db = min(meter_max, max(meter_min, 20*math.log10(max(0.000001, peak_value))))

        rms_fraction = (rms_db - meter_min) / (meter_max - meter_min)
        peak_fraction = (peak_db - meter_min) / (meter_max - meter_min)

        draw_list.add_rect_filled(
            top_left, bottom_right,
            ColorDB().backend.im_col32(ColorDB().find('default-fill-color-selected')),
            rounding=2,
        )
        draw_list.add_rect(
            top_left, bottom_right,
            ColorDB().backend.im_col32(ColorDB().find('default-stroke-color')),
            rounding=2,
            thickness=2,
        )
        draw_list.add_rect_filled(
            [top_left[0], bottom_right[1] - height * rms_fraction],
            bottom_right,
            ColorDB().backend.im_col32(ColorDB().find('meter-color-rms')),
            rounding=2,
        )

        draw_list.add_rect_filled(
            [top_left[0], bottom_right[1] - height * peak_fraction - 2],
            [bottom_right[0], bottom_right[1] - height*peak_fraction + 2],
            ColorDB().backend.im_col32(ColorDB().find('meter-color-peak')),
            rounding=2,
        )

    ########################################
    # render wrapper
    def render(self):
        keep_going = True

        imgui.set_next_window_size([
            self.app_window.window_width,
            self.app_window.console_panel_height - self.app_window.menu_height
        ])
        imgui.set_next_window_pos((
            0,
            self.app_window.window_height - self.app_window.console_panel_height
        ))

        imgui.push_style_var(imgui.StyleVar_.window_border_size, 1)
        imgui.push_style_var(imgui.StyleVar_.window_padding, (2, 2))
        imgui.push_style_var(imgui.StyleVar_.frame_padding, (2, 2))

        imgui.begin(
            "Buffer editor",
            flags=(
                imgui.WindowFlags_.no_collapse
                | imgui.WindowFlags_.no_title_bar
                | imgui.WindowFlags_.no_resize
                | imgui.WindowFlags_.no_saved_settings
                | imgui.WindowFlags_.no_move
                | imgui.WindowFlags_.no_bring_to_front_on_focus
            )
        )

        if imgui.is_window_hovered(imgui.FocusedFlags_.child_windows):
            self.app_window.zone_hovered("bufedit")

        if self.needs_focus:
            imgui.set_window_focus()
            imgui.set_window_collapsed(False)
            self.needs_focus = False

        toolbar_height = self.render_toolbar()
        self.render_channels(toolbar_height)

        if self.implot_playhead_start_time:
            self.app_window.imgui_prevent_idle = 1

        imgui.end()

        # grab new data once per second
        if self.rec_recording:
            from mfp.gui_main import MFPGUI

            now = datetime.now()
            if (now - self.buffer_data_last_update).total_seconds() > 1:
                MFPGUI().async_task(
                    self.buffer_grab(
                        self.working_buf_obj,
                        self.working_buf_info,
                        self.working_buf_info.channels - 3,
                    )
                )

        imgui.pop_style_var(3)

        return keep_going

    ########################################
    # view control
    async def zoom_change(self, delta):
        orig_range = self.implot_limits.x.max - self.implot_limits.x.min
        delta_range = -0.5 * orig_range * delta
        self.implot_limits.x.max += delta_range
        self.implot_limits.x.min -= delta_range
        self.implot_limits_need_set = [True] * self.buffer_info.channels

    async def zoom_to_selection(self):
        self.implot_limits.x.max = self.implot_selection.x.max
        self.implot_limits.x.min = self.implot_selection.x.min
        self.implot_limits_need_set = [True] * self.buffer_info.channels

    async def playhead_center_view(self):
        vmin = self.implot_limits.x.min
        vmax = self.implot_limits.x.max
        cur_center = (vmax - vmin)*0.5 + vmin
        delta_center = self.playhead - cur_center
        self.implot_limits.x.max = vmax + delta_center
        self.implot_limits.x.min = vmin + delta_center
        self.implot_limits_need_set = [True] * self.buffer_info.channels

    def channel_options_rec_mask(self):
        mask = 0
        for channel, copt in enumerate(self.channel_options):
            mask = mask + (copt.get("rec", 0) << channel)
        return mask

    async def channel_options_update(self):
        """
        Update the working patch to reflect current selected options
        """
        if self.working_source_id is None or self.working_sink_id is None:
            return
        from mfp.gui_main import MFPGUI
        rec_channels = self.channel_options_rec_mask()
        await MFPGUI().mfp.send(self.working_source_id, 0, dict(
            monitor_channels=rec_channels
        ))
        await MFPGUI().mfp.send(self.working_sink_id, 0, dict(
            monitor_channels=0xff,
            rec_channels=rec_channels
        ))

        self.rec_recording = self.rec_enabled and bool(rec_channels)

        solo_channels = False
        for channel, copt in enumerate(self.channel_options):
            solo = copt.get("solo")
            if solo:
                solo_channels = True

        for channel, copt in enumerate(self.channel_options):
            mute = copt.get("mute", False)
            solo = copt.get("solo", False)
            fx = copt.get("fx", True)

            gain_id = self.working_mon_gain[channel]

            if (
                (not solo_channels and not mute)
                or (solo and not mute)
            ):
                await MFPGUI().mfp.send(gain_id, 1, 1)
            else:
                await MFPGUI().mfp.send(gain_id, 1, 0)

            # crossfader to bypass wet FX chain for this channel
            if len(self.fx_patch_channel_enable) > channel:
                fx_id = self.fx_patch_channel_enable[channel]
                if fx and fx_id:
                    await MFPGUI().mfp.send(fx_id, 0, 1)
                else:
                    await MFPGUI().mfp.send(fx_id, 0, 0)


from . import (
    analyze,
    buffer_ops,
    clipboard_ops,
    fx_patch,
    playhead,
    spectrogram,
    toolbar,
    working_patch,
)
