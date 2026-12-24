#! /usr/bin/env python
"""
enum_element.py
A patch element corresponding to a number box or enum selector

Copyright (c) 2010 Bill Gribble <grib@billgribble.com>
"""

from abc import ABCMeta, abstractmethod
from contextlib import nullcontext

from flopsy import Store, mutates, saga

from mfp.gui_main import MFPGUI

from .backend_interfaces import BackendInterface
from .base_element import BaseElement
from .modes.enum_control import EnumControlMode, EnumEditMode
from .param_info import ParamInfo
from .text_widget import TextWidget


class EnumElementImpl(BackendInterface, metaclass=ABCMeta):
    @abstractmethod
    def redraw(self):
        pass


class EnumElement(BaseElement):
    display_type = "enum"
    proc_type = "enum"
    help_patch = "number.help.mfp"

    store_type = "EnumElement"
    store_attrs = {
        **BaseElement.store_attrs,
        **{
            "digits": ParamInfo(label="Digits", param_type=int, show=True, sync=ParamInfo.SYNC_PARAMS),
            "value": ParamInfo(
                label="Current value", param_type=float, show=True, null=False, default=0,
                sync=ParamInfo.SYNC_CUSTOM,
            ),
            "min_value": ParamInfo(label="Min value", param_type=float, show=True, null=True, sync=ParamInfo.SYNC_PARAMS),
            "max_value": ParamInfo(label="Max value", param_type=float, show=True, null=True, sync=ParamInfo.SYNC_PARAMS),
            "scientific": ParamInfo(label="Use scientific notation", param_type=bool, show=True, sync=ParamInfo.SYNC_PARAMS),
        },
    }
    PORT_TWEAK = 7

    def __init__(self, window, x, y, **kwargs):
        super().__init__(window, x, y, **kwargs)

        self.value = 0
        self.digits = 1
        self.min_value = None
        self.max_value = None
        self.scientific = False

        self.connections_out = []
        self.connections_in = []
        self.update_required = True

        self.obj_state = self.OBJ_HALFCREATED

        # configure label
        self.label = TextWidget.build(self)
        self.label.set_position(4, 1)
        self.label.set_font_name(self.get_fontspec())
        self.label.set_color(self.get_color("text-color"))
        self.label.signal_listen("text-changed", self.text_changed_cb)
        self.label.set_text(self.format_value(self.value))

    @classmethod
    def get_backend(cls, backend_name):
        return EnumElementImpl.get_backend(backend_name)

    @saga("obj_type", "obj_args")
    async def recreate_element(self, action, state_diff, previous):
        if "obj_state" in state_diff and state_diff["obj_state"][0] is None:
            return

        if self.obj_type:
            args = f" {self.obj_args}" if self.obj_args is not None else ""
            yield await self.label_edit_finish(
                None,
                f"{self.obj_type}{args}",
                undoable=(action.type_name != self.RESTORE_STATE),
            )

    @saga("min_value", "max_value", "digits", "scientific")
    async def reformat_label(self, action, state_diff, previous):
        self.format_update()
        if action.type_name == self.RESTORE_STATE:
            self.label.set_text(self.format_value(self.value))
            self.redraw()
        else:
            await self.update_value(self.value)
        yield None

    @saga("style")
    async def update_all_styles(self, action, state_diff, previous):
        self._all_styles = self.combine_styles()
        self.label.set_color(self.get_color("text-color"))
        yield None

    def format_update(self):
        pass

    def format_value(self, value):
        if self.min_value is not None and value < self.min_value:
            value = self.min_value
        if self.max_value is not None and value > self.max_value:
            value = self.max_value
        oper = "e" if self.scientific else "f"
        return f"{value:.{self.digits}{oper}}"

    async def text_changed_cb(self, *args):
        lwidth = self.label.get_property("width")
        bwidth = self.width

        new_w = None
        if lwidth > (bwidth - 20):
            new_w = lwidth + 20
        elif (bwidth > 35) and (lwidth < (bwidth - 20)):
            new_w = max(35, lwidth + 20)

        if new_w is not None and new_w != self.width:
            await self.set_size(new_w, self.height, undoable=False)

    async def create_obj(self, undoable=True):
        if self.obj_id is None:
            await self.create(self.proc_type, str(self.value), undoable=undoable)
        if self.obj_id is None:
            print("EnumElement: could not create var obj")
        else:
            await MFPGUI().mfp.set_do_onload(self.obj_id, True)
            await self.dispatch_setter(self.OBJ_STATE, self.OBJ_COMPLETE)

        self.draw_ports()
        self.redraw()

    async def set_bounds(self, lower, upper):
        manager = getattr(self.app_window, "undo_manager", None)
        atom = manager.atom("Set bounds", scope=self) if manager else nullcontext()
        async with atom:
            if lower != self.min_value:
                await self.dispatch(
                    self.action(self.SET_MIN_VALUE, value=lower),
                    previous=dict(min_value=self.min_value),
                )
            if upper != self.max_value:
                await self.dispatch(
                    self.action(self.SET_MAX_VALUE, value=upper),
                    previous=dict(max_value=self.max_value),
                )

            if (self.min_value is not None and self.value < self.min_value) or (
                self.max_value is not None and self.value > self.max_value
            ):
                await self.update_value(self.value)
            self.request_sync()
            if manager is not None:
                await Store.drain_tasks()

    async def update_value(self, value, undoable=True, previous=None):
        if self.min_value is not None and value < self.min_value:
            value = self.min_value

        if self.max_value is not None and value > self.max_value:
            value = self.max_value

        # called by enumcontrolmode
        str_rep = self.format_value(value)
        new_value = float(str_rep)

        if previous is not None or new_value != self.value:
            await self.dispatch(
                self.action(self.SET_VALUE, value=new_value, undoable=undoable),
                previous=dict(value=previous if previous is not None else self.value),
            )
        else:
            await self.update()

        if self.obj_id is None:
            await self.create_obj()
        if self.obj_id is not None and not undoable and self.mfp_sync_allowed():
            await MFPGUI().mfp.send(self.obj_id, 0, self.value)

    @saga("value")
    async def post_value_update(self, action, state_diff, previous):
        if action.payload.get("sync") is False:
            yield None
            return
        if action.type_name != self.RESTORE_STATE and action.payload.get("undoable") is False:
            yield None
            return
        self.label.set_text(self.format_value(self.value))
        if self.obj_id is not None and self.mfp_sync_allowed():
            await MFPGUI().mfp.send(self.obj_id, 0, self.value)
            self.request_sync()
        yield None

    async def update(self):
        self.label.set_text(self.format_value(self.value))
        self.redraw()

    async def label_edit_start(self):
        pass

    async def label_edit_finish(self, widget=None, text=None, aborted=False, undoable=True):
        # called by labeleditmode
        t = self.label.get_text()
        if t and not aborted:
            await self.update_value(float(t), undoable=undoable)
            if self.obj_id is None:
                await self.create_obj(undoable=undoable)
        self.redraw()

    @mutates(
        "value", "min_value", "max_value", "scientific", "digits", "width", "height",
        undoable=False
    )
    async def configure(self, params):
        fmt_changed = False
        val_changed = False

        v = params.get("value", float(self.obj_args or 0.0))
        if v != self.value:
            self.value = v
            val_changed = True

        self.min_value = params.get("min_value", self.min_value)
        self.max_value = params.get("max_value", self.max_value)

        v = params.get("scientific")
        if v:
            if not self.scientific:
                fmt_changed = True
            self.scientific = True
        else:
            if self.scientific:
                fmt_changed = True
            self.scientific = False

        v = params.get("digits")
        if v is not None and v != self.digits:
            self.digits = v
            fmt_changed = True

        if fmt_changed:
            self.format_update()
        if fmt_changed or val_changed:
            self.label.set_text(self.format_value(self.value))

        if "width" in params:
            del params["width"]
        if "height" in params:
            del params["height"]

        await super().configure(params)
        self.redraw()

    def select(self):
        BaseElement.select(self)
        self.label.set_color(self.get_color("text-color"))
        self.redraw()

    def unselect(self):
        BaseElement.unselect(self)
        self.label.set_color(self.get_color("text-color"))
        self.redraw()

    async def make_edit_mode(self):
        return EnumEditMode(self.app_window, self, self.label)

    def make_control_mode(self):
        return EnumControlMode(self.app_window, self)
