"""
buffer_editor/buffer_ops.py -- manipulate the shared mem buffers

Copyright (c) Bill Gribble <grib@billgribble.com>
"""

import asyncio
import os
from datetime import datetime

import numpy as np
from imgui_bundle import implot
from posix_ipc import SharedMemory

from mfp import log
from mfp.buffer_info import BufferInfo
from mfp.gui_main import MFPGUI
from mfp.utils import extends

from .buffer_editor import BufferEditor


########################################
# buffer operations
@extends(BufferEditor)
async def buffer_grab(self, shm_obj=None, buffer_info=None, channels=None):
    if buffer_info is None:
        buffer_info = self.buffer_info

    def offset(channel):
        return channel * buffer_info.size * self.FLOAT_SIZE

    if buffer_info is None:
        return None

    if shm_obj is None:
        if self.shm_obj is None:
            self.shm_obj = SharedMemory(buffer_info.buf_id)
        shm_obj = self.shm_obj

    if channels is None:
        channels = buffer_info.channels

    self.buffer_data = []
    self.spectral_data_cache = {}

    self.channel_selections = [None] * channels
    self.channel_selections_active = [False] * channels
    if len(self.channel_options) < channels:
        new_options = (
            self.channel_options
            + [dict(fx=True) for _ in range(channels - len(self.channel_options))]
        )
        action = self.action(
            self.SET_CHANNEL_OPTIONS,
            value=new_options,
            undoable=False,
            sync=False,
        )
        await self.dispatch(action)
    self.implot_limits = None
    self.implot_limits_need_set = [None] * channels

    try:
        for c in range(channels):
            os.lseek(shm_obj.fd, offset(c), os.SEEK_SET)
            slc = os.read(shm_obj.fd, int(buffer_info.size * self.FLOAT_SIZE))
            self.buffer_data.append(np.fromstring(slc, dtype=np.float32))
    except Exception as e:
        log.debug("[grab]: error grabbing data", e)
        import traceback
        traceback.print_exc()
        return None
    self.buffer_data_last_update = datetime.now()
    self.buffer_compute_peaks()


@extends(BufferEditor)
def buffer_sync(self, from_obj, from_info, to_obj, to_info, data=None):
    sync_channels = to_info.channels
    if from_info:
        sync_channels = min(from_info.channels, to_info.channels)
    for c in range(sync_channels):
        self.buffer_sync_channel(c, from_obj, from_info, to_obj, to_info, data[c] if data else None)


@extends(BufferEditor)
def buffer_sync_channel(self, channel, from_obj, from_info, to_obj, to_info, data=None):
    def offset(buf_info, channel):
        return channel * buf_info.size * self.FLOAT_SIZE

    if from_obj:
        os.lseek(from_obj.fd, offset(from_info, channel), os.SEEK_SET)
        slc = os.read(from_obj.fd, int(from_info.size * self.FLOAT_SIZE))
    elif data is not None:
        slc = data.tobytes()
    elif len(self.buffer_data) > channel:
        slc = self.buffer_data[channel].tobytes()
    else:
        slc = np.zeros(len(self.buffer_data[0]), dtype=np.float32)

    os.lseek(to_obj.fd, offset(to_info, channel), os.SEEK_SET)
    os.write(to_obj.fd, slc)


@extends(BufferEditor)
def buffer_compute_peaks(self):
    self.buffer_peaks = {}
    self.spectral_data_cache = {}

    padding = 10 - len(self.buffer_data[0]) % 10
    padded = [
        np.pad(chan, (0, padding), mode='constant')
        for chan in self.buffer_data
    ]
    total_time = self.sample_to_position(len(padded[0]), origin=0)
    sample_time = 1/self.buffer_info.rate
    self.implot_total_time = total_time
    self.implot_limits = implot.Rect(
        x_min=0, x_max=total_time, y_min=-1, y_max=1
    )
    self.implot_limits_need_set = [True] * self.buffer_info.channels
    self.implot_limits_counter = 5
    self.buffer_peaks["1"] = (
        padded,
        np.arange(0, total_time, sample_time, dtype=np.float32)
    )
    last_peaks = padded

    for peak_factor in (10, 100, 1000, 10000):
        if peak_factor == 10:
            shape = 10
        else:
            shape = 20
        next_peaks = []
        for channel in last_peaks:
            maxima = channel.reshape(-1, shape).max(axis=1)
            minima = channel.reshape(-1, shape).min(axis=1)
            combined = np.ravel(np.column_stack((maxima, minima)))
            padding = 20 - len(combined) % 20
            padded = np.pad(combined, (0, padding), mode='constant')
            next_peaks.append(padded)

        x_values = np.arange(
            0, sample_time * peak_factor * len(padded) / 2,
            peak_factor * sample_time / 2, dtype=np.float32
        )
        self.buffer_peaks[str(peak_factor)] = (
            next_peaks, x_values
        )
        last_peaks = next_peaks


@extends(BufferEditor)
async def buffer_trim_to_selection(self):
    if not self.buffer_data or not self.implot_selection:
        return

    sel_start = int(self.position_to_sample(self.implot_selection.x.min))
    sel_size = int(self.position_to_sample(self.implot_selection.x.max)) - sel_start

    self.buffer_data = [
        np.delete(
            np.delete(chan, np.s_[:sel_start]),
            np.s_[sel_size:]
        ).copy()
        for chan in self.buffer_data
    ]

    bufsize = len(self.buffer_data[0]) / (self.buffer_info.rate / 1000.0)

    # source buffer "owns" the reshape
    working_buf = await self.buffer_reshape(
        self.working_source_id,
        size=bufsize,
        channels=len(self.buffer_data) + 3
    )
    self.working_buf_id = working_buf.buf_id
    self.working_buf_obj = SharedMemory(self.working_buf_id)
    self.working_buf_info = working_buf

    # sink buffer just needs to point to the new segment and
    # adjust internal buffers
    if working_buf:
        await self.buffer_reshape(
            self.working_sink_id,
            buf_id=working_buf.buf_id,
            size=bufsize,
            channels=len(self.buffer_data) + 3
        )

    self.buffer_sync(None, None, self.working_buf_obj, self.working_buf_info)
    self.buffer_compute_peaks()

    await self._dispatch_state({"buffer_origin": 0}, undoable=False)
    await self.playhead_move(0, undoable=False)
    await self.playhead_set_selection(
        self.sample_to_position(0),
        self.sample_to_position(len(self.buffer_data[0])),
        undoable=False,
    )


@extends(BufferEditor)
async def buffer_change_tempo(self, ratio, method):
    import paulstretch
    import samplerate as rateconv

    if not self.buffer_data:
        return

    if self.implot_selection is None:
        sel_start = 0
        sel_size = len(self.buffer_data[0])
    else:
        sel_start = int(self.position_to_sample(self.implot_selection.x.min))
        sel_size = int(self.position_to_sample(self.implot_selection.x.max)) - sel_start

    orig_data = [
        chan[sel_start:sel_start+sel_size].copy()
        for chan in self.buffer_data
    ]

    if method == "resample":
        new_data = [
            rateconv.resample(chan, ratio)
            for chan in orig_data
        ]

    elif method == "stretch":
        new_data = [
            paulstretch.stretch(chan, stretch_factor=ratio).squeeze()
            for chan in orig_data
        ]

    self.buffer_data = [
        np.insert(np.delete(orig, np.s_[sel_start:sel_start+sel_size]), sel_start, new)
        for orig, new in zip(self.buffer_data, new_data)
    ]

    bufsize = len(self.buffer_data[0]) / (self.buffer_info.rate / 1000.0)

    # source buffer "owns" the reshape
    working_buf = await self.buffer_reshape(
        self.working_source_id,
        size=bufsize,
        channels=len(self.buffer_data) + 3
    )
    self.working_buf_id = working_buf.buf_id
    self.working_buf_obj = SharedMemory(self.working_buf_id)
    self.working_buf_info = working_buf

    # sink buffer just needs to point to the new segment and
    # adjust internal buffers
    if working_buf:
        await self.buffer_reshape(
            self.working_sink_id,
            buf_id=working_buf.buf_id,
            size=bufsize,
            channels=len(self.buffer_data) + 3
        )

    await self.playhead_set_selection(
        self.sample_to_position(sel_start),
        self.sample_to_position(sel_start + len(new_data[0])),
        undoable=False,
    )

    self.buffer_sync(None, None, self.working_buf_obj, self.working_buf_info)
    self.buffer_compute_peaks()


@extends(BufferEditor)
def get_peak_scale(self, plot_limits):
    """
    called within a begin_plot()
    """
    compress = self.buffer_info.rate * (
        (max(plot_limits.x.max, 1.0) - plot_limits.x.min)
        / self.app_window.canvas_panel_width
    )

    if compress < 10:
        peak_scale = "1"
    elif compress < 100:
        peak_scale = "10"
    elif compress < 1000:
        peak_scale = "100"
    elif compress < 10000:
        peak_scale = "1000"
    else:
        peak_scale = "10000"
    return peak_scale


@extends(BufferEditor)
def buffer_set_selection(self):
    if not self.implot_selection or self.working_buf_obj is None:
        return
    preroll = 0
    xfade = 0

    if "preroll_enum" in self.fx_patch_elements:
        preroll = self.fx_patch_elements.get('preroll_enum').value
        xfade = self.fx_patch_elements.get('xfade_enum').value

    working_buf_info = BufferInfo(
        buf_id=self.working_buf_id,
        size=self.buffer_info.size,
        channels=self.buffer_info.channels + 3,
        rate=self.buffer_info.rate,
        offset=self.buffer_info.offset
    )
    # input level signal
    startpos = int(
        self.position_to_sample(self.implot_selection.x.min - (preroll / 1000.0))
    )
    endpos = int(
        self.position_to_sample(self.implot_selection.x.max + (preroll / 1000.0))
    )

    startpos = max(0, startpos)
    endpos = min(self.buffer_info.size, endpos)

    input_arr = np.zeros(self.buffer_info.size, dtype=np.float32)
    input_arr[startpos:endpos] = 1
    self.buffer_sync_channel(
        self.buffer_info.channels + 1, None, None, self.working_buf_obj, working_buf_info,
        data=input_arr
    )

    # crossfade signal
    inramp_start = int(self.position_to_sample(self.implot_selection.x.min))
    outramp_end = int(self.position_to_sample(self.implot_selection.x.max))

    ramp_len = max(
        0,
        min(
            int(self.position_to_sample(xfade / 1000)),
            int((outramp_end - inramp_start) / 2)
        )
    )

    inramp_end = inramp_start + ramp_len
    outramp_start = outramp_end - ramp_len

    xfade_arr = np.zeros(self.buffer_info.size, dtype=np.float32)
    xfade_arr[inramp_start:outramp_end] = 1
    xfade_arr[inramp_start:inramp_end] = np.linspace(0, 1, ramp_len, dtype=np.float32)
    xfade_arr[outramp_start:outramp_end] = np.linspace(1, 0, ramp_len, dtype=np.float32)

    self.buffer_sync_channel(
        self.buffer_info.channels + 2, None, None, self.working_buf_obj, working_buf_info,
        data=xfade_arr
    )


@extends(BufferEditor)
async def buffer_reshape(self, buffer_proc_id, **params):
    # to prevent synchronization errors, we let the buffer resize itself.
    # send it a message, then wait for a signal in response that the buffer
    # has been reshaped.

    event = asyncio.Event()
    new_buf = []

    async def buf_ready(target, signal, bufdata):
        new_buf.append(BufferInfo(**bufdata))
        event.set()
        return False

    handler_id = self.app_window.signal_listen("buffer_ready", buf_ready)

    params["gui_notify"] = True
    await MFPGUI().mfp.send(
        buffer_proc_id, 0, params
    )
    if len(new_buf) == 0:
        await asyncio.wait_for(event.wait(), 1)

    self.app_window.signal_unlisten(handler_id)

    if len(new_buf) > 0:
        return new_buf[0]
    return None


@extends(BufferEditor)
async def buffer_apply(self):
    # transfer working buffer to origin buffer
    bufsize = len(self.buffer_data[0]) / (self.buffer_info.rate / 1000.0)

    if len(self.buffer_data[0]) != self.buffer_info.size:
        buf_info = await self.buffer_reshape(
            self.buffer_source_info.get('proc_id'),
            channels=self.buffer_info.channels,
            size=bufsize,
        )
        buf_id = buf_info.buf_id
        buf_obj = SharedMemory(buf_id)
        self.buffer_sync(None, None, buf_obj, buf_info)

    await MFPGUI().mfp.send(
        self.buffer_source_info.get('proc_id'),
        0,
        dict(
            region_start=0,
            region_end=len(self.buffer_data[0]),
            file_name=self.working_buf_info.file_name
        )
    )

    return True


@extends(BufferEditor)
async def buffer_import(self, filename):
    event = asyncio.Event()
    handler_id = []

    async def buf_ready(target, signal, bufdata):
        self.buffer_data = None
        self.buffer_selected = BufferInfo(**bufdata)
        self.working_buf_id = bufdata.get("buf_id")
        self.working_buf_obj = SharedMemory(self.working_buf_id)
        await self.buffer_grab(self.working_buf_obj, self.buffer_selected)

        # buffer_data only should include the audio data
        self.buffer_data = self.buffer_data[:-3]
        self.implot_limits_need_set = [True] * len(self.buffer_data)

        self.app_window.signal_unlisten(handler_id[0])

        new_chan = self.buffer_selected.channels
        new_size = self.buffer_selected.size / (self.buffer_info.rate / 1000.0)
        working_buf = await self.buffer_reshape(
            self.working_source_id,
            channels=new_chan,
            size=new_size,
            file_name=filename,
        )
        self.working_buf_id = working_buf.buf_id
        self.working_buf_obj = SharedMemory(self.working_buf_id)
        self.working_buf_info = working_buf

        await self.buffer_reshape(
            self.working_sink_id,
            buf_id=self.working_buf_id,
            channels=new_chan,
            size=new_size,
            file_name=filename,
        )
        self.buffer_sync(None, None, self.working_buf_obj, working_buf)
        await self.reset_undo_history()
        event.set()
        return False

    handler_id.append(self.app_window.signal_listen("buffer_ready", buf_ready))

    # working buffer has 3 extra channels plus the audio data
    await MFPGUI().mfp.eval_and_send(
        self.working_source_id, 0,
        f"MethodCall('import_file', {filename!r}, 3)"
    )
    await asyncio.wait_for(event.wait(), 5)


@extends(BufferEditor)
async def buffer_export(self, filename):
    await MFPGUI().mfp.eval_and_send(
        self.working_sink_id, 0,
        f"MethodCall('export_file', {filename!r}, {self.buffer_info.channels})"
    )
