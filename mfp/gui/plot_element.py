#! /usr/bin/env python
'''
plot_element.py
A patch element corresponding to an XY scatter or line plot
'''


from abc import ABCMeta

from flopsy import mutates, saga

from mfp import log
from mfp.gui_main import MFPGUI

from .backend_interfaces import BackendInterface
from .base_element import BaseElement
from .colordb import ColorDB
from .modes.label_edit import LabelEditMode
from .param_info import DictOfRGBAColor, ParamInfo
from .text_widget import TextWidget


class PlotElementImpl(BackendInterface, metaclass=ABCMeta):
    pass


def _normalize_curve_map(value):
    if not isinstance(value, dict):
        return {}
    out = {}
    for key, val in value.items():
        try:
            key = int(key)
        except (TypeError, ValueError):
            pass
        out[key] = val
    return out


class PlotElement (BaseElement):
    display_type = "plot"
    proc_type = "plot"
    store_type = "PlotElement"

    extra_params = {
        'x_min': ParamInfo(label="X axis min value", param_type=float, null=True, show=True, sync=ParamInfo.SYNC_PARAMS),
        'y_min': ParamInfo(label="Y axis min value", param_type=float, null=True, show=True, sync=ParamInfo.SYNC_PARAMS),
        'x_max': ParamInfo(label="X axis max value", param_type=float, null=True, show=True, sync=ParamInfo.SYNC_PARAMS),
        'y_max': ParamInfo(label="Y axis max value", param_type=float, null=True, show=True, sync=ParamInfo.SYNC_PARAMS),
        'x_label': ParamInfo(label="X axis label", param_type=str, show=True, sync=ParamInfo.SYNC_PARAMS),
        'y_label': ParamInfo(label="Y axis label", param_type=str, show=True, sync=ParamInfo.SYNC_PARAMS),
        'plot_editable': ParamInfo(label="Is plot editable", param_type=bool, null=True, sync=ParamInfo.SYNC_PARAMS),
        'plot_edit_draw': ParamInfo(
            label="Draw-style editing (table only)", param_type=bool, null=True, show=True, sync=ParamInfo.SYNC_PARAMS
        ),
        'plot_type': ParamInfo(
            label="Plot type",
            param_type=str,
            choices=lambda _: [("Scatter", "scatter"), ("Bars", "bars"), ("Histogram", "histo"), ("Scope", "scope")],
            null=True, show=True, sync=ParamInfo.SYNC_PARAMS),
        'plot_style': ParamInfo(label="Plot style", param_type=dict, show=False, sync=ParamInfo.SYNC_PARAMS),
        'curve_label': ParamInfo(label="Curve labels", param_type=dict, show=True, sync=ParamInfo.SYNC_PARAMS),
        'curve_color': ParamInfo(label="Curve colors", param_type=DictOfRGBAColor, show=True, sync=ParamInfo.SYNC_PARAMS),
        'mark_type': ParamInfo(label="Mark types", param_type=dict, show=True, sync=ParamInfo.SYNC_PARAMS),
        'stroke_type': ParamInfo(label="Stroke types", param_type=dict, show=True, sync=ParamInfo.SYNC_PARAMS),
        'channels': ParamInfo(label="Channels", param_type=int, editable=False, show=False, sync=ParamInfo.SYNC_PARAMS),
    }

    store_attrs = {
        **BaseElement.store_attrs, **extra_params
    }

    # constants
    INIT_WIDTH = 320
    INIT_HEIGHT = 240
    LABEL_SPACE = 25
    WIDTH_PAD = 6
    HEIGHT_PAD = 4
    label_off_x = 6
    label_off_y = 0

    style_defaults = {
        'axis-color': 'default-alt-fill-color'
    }

    def __init__(self, window, x, y, params=None, **kwargs):
        if params is None:
            params = {}

        super().__init__(window, x, y, **kwargs)

        self.param_list.extend([*PlotElement.extra_params])

        # display bounds
        self.x_min = None
        self.x_max = None
        self.x_label = None

        self.y_min = None
        self.y_max = None
        self.y_label = None

        self.plot_type = "none"
        self.plot_editable = False
        self.plot_edit_draw = False
        self.channels = 1
        self.plot_style = {}
        self.mark_type = {}
        self.stroke_type = {}
        self.curve_label = {}
        self.curve_color = {}

        self.min_interval = 75
        self.last_draw = None

        # label
        self.label_text = None
        self.label = TextWidget.build(self)
        self.label.set_position(self.label_off_x, self.label_off_y)
        self.label.set_color(self.get_color('text-color'))
        self.label.set_font_name(self.get_fontspec())
        self.label.signal_listen('text-changed', self.label_changed_cb)
        self.label.set_reactive(False)

        self.obj_state = self.OBJ_HALFCREATED

    @classmethod
    def get_backend(cls, backend_name):
        return PlotElementImpl.get_backend(backend_name)

    async def update(self):
        self.draw_ports()

    def get_label(self):
        return self.label

    def set_label_text(self):
        if self.obj_args is None:
            text = f"{self.obj_type}"
        else:
            text = f"{self.obj_type} {self.obj_args}"
        self.label_text = text
        self.label.set_text(text)

    async def label_edit_start(self):
        self.obj_state = self.OBJ_HALFCREATED
        if self.obj_type:
            self.set_label_text()
        await self.update()
        return self.label.get_text()

    async def label_edit_finish(self, widget=None, text=None, aborted=False, undoable=True):
        if text is None and widget is not None:
            text = widget.get_text()

        if text is not None and not aborted:
            parts = text.split(' ', 1)
            obj_type = parts[0]
            obj_args = parts[1] if len(parts) > 1 else None

            await self.create(obj_type, obj_args, undoable=undoable)

            if self.obj_id is None:
                log.debug("PlotElement: could not create", obj_type, obj_args)
            else:
                self.request_sync()
                self.draw_ports()

            # FIXME set label to non-editing style

        if self.obj_id is not None and self.obj_state != self.OBJ_COMPLETE:
            await self.dispatch_setter(self.OBJ_STATE, self.OBJ_COMPLETE)

        await self.update()

    @saga("obj_type", "obj_args", "code")
    async def recreate_element(self, action, state_diff, previous):
        # don't recreate if this is the initial creation
        if action.type_name != "RESTORE_STATE" and "code" not in state_diff:
            if "obj_state" in state_diff and state_diff["obj_state"][0] is None:
                return
            if "obj_id" in state_diff and state_diff["obj_id"][0] is None:
                return

        if self.obj_type:
            args = f" {self.obj_args}" if self.obj_args is not None else ""
            yield await self.label_edit_finish(
                None, f"{self.obj_type}{args}", undoable=(action.type_name != self.RESTORE_STATE)
            )

    def label_changed_cb(self, *args):
        pass

    @saga('style')
    async def update_all_styles(self, action, state_diff, previous):
        self._all_styles = self.combine_styles()
        self.label.set_color(self.get_color('text-color'))
        yield None

    async def make_edit_mode(self):
        return LabelEditMode(self.app_window, self, self.label)

    @mutates(
        'x_min', 'x_max', 'y_min', 'y_max',
        'x_label', 'y_label',
        'plot_editable', 'plot_edit_draw', 'plot_type', 'plot_style',
        'curve_label', 'curve_color', 'mark_type', 'stroke_type',
        'channels', 'obj_state',
        undoable=False
    )
    async def configure(self, params):
        self.set_label_text()

        x_min = params.get('x_min', self.x_min)
        x_max = params.get('x_max', self.x_max)
        y_min = params.get('y_min', self.y_min)
        y_max = params.get('y_max', self.y_max)

        self.x_label = params.get('x_label', self.x_label)
        self.y_label = params.get('y_label', self.y_label)
        self.plot_type = params.get('plot_type', self.plot_type)
        self.plot_editable = params.get('plot_editable', self.plot_editable)
        self.plot_edit_draw = params.get('plot_edit_draw', self.plot_edit_draw)
        self.plot_style = params.get('plot_style', self.plot_style) or {}
        self.curve_label = _normalize_curve_map(params.get('curve_label', self.curve_label))
        self.curve_color = _normalize_curve_map(params.get('curve_color', self.curve_color))
        self.mark_type = _normalize_curve_map(params.get('mark_type', self.mark_type))
        self.stroke_type = _normalize_curve_map(params.get('stroke_type', self.stroke_type))
        self.channels = params.get('channels', self.channels) or 1

        self.set_bounds(x_min, y_min, x_max, y_max)

        for c in range(self.channels):
            if c not in self.curve_label:
                self.curve_label[c] = f"Curve {c}"
            if c not in self.mark_type:
                self.mark_type[c] = "default"
            if c not in self.stroke_type:
                self.stroke_type[c] = "default"
            if c not in self.curve_color:
                self.curve_color[c] = ColorDB().find(f'default-data-color-{c}')

        await super().configure(params)

        if self.obj_id is not None and self.obj_state != self.OBJ_COMPLETE:
            self.obj_state = self.OBJ_COMPLETE
