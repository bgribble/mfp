#! /usr/bin/env python
"""
text_element.py
A text element (comment) in a patch
"""

from abc import ABCMeta, abstractmethod
from contextlib import nullcontext

from flopsy import mutates, saga

from mfp import log
from mfp.gui_main import MFPGUI

from .backend_interfaces import BackendInterface
from .base_element import BaseElement
from .colordb import ColorDB
from .modes.clickable import AltClickableControlMode
from .modes.label_edit import LabelEditMode
from .param_info import ParamInfo
from .text_widget import TextWidget


class TextElementImpl(BackendInterface, metaclass=ABCMeta):
    @abstractmethod
    def redraw(self):
        pass


class TextElement(BaseElement):
    display_type = "text"
    proc_type = "text"
    help_patch = "text.help.mfp"

    ELBOW_ROOM = 5

    extra_params = {
        "clickchange": ParamInfo(label="Click to change", param_type=bool, show=True, sync=ParamInfo.SYNC_PARAMS),
        "max_width": ParamInfo(label="Max width", param_type=float, show=True, sync=ParamInfo.SYNC_PARAMS),
        "value": ParamInfo(label="Text value", param_type=str, show=False, sync=ParamInfo.SYNC_CUSTOM),
        "default": ParamInfo(label="Default value", param_type=str, show=False, sync=ParamInfo.SYNC_PARAMS),
        "save_in_preset": ParamInfo(label="Save in preset", param_type=bool, show=True, sync=ParamInfo.SYNC_PARAMS),
    }

    store_attrs = {**BaseElement.store_attrs, **extra_params}
    store_type = "TextElement"

    style_defaults = {"border": False, "draw-ports": "selected"}

    def __init__(self, window, x, y, **kwargs):
        super().__init__(window, x, y, **kwargs)
        self.value = ""
        self.clickchange = False
        self.default = ""
        self.max_width = 600
        self.save_in_preset = False
        self.dnd_drop_port = 1
        self.param_list.extend([*self.extra_params])

        # these can't be initialized until there's a backend
        type(self).style_defaults.update(
            {
                "text-cursor-color": ColorDB().find("default-text-cursor-color"),
                "fill-color": ColorDB().find("transparent"),
                "fill-color:selected": ColorDB().find("transparent"),
            }
        )
        self._all_styles = self.combine_styles()

        self.label = TextWidget.build(self)
        self.label.set_color(self.get_color("text-element-text-color"))
        self.label.set_font_name(self.get_fontspec())
        self.label.set_position(3, 3)

        self.label_changed_cb = self.label.signal_listen("text-changed", self.text_changed_cb)

    @classmethod
    def get_backend(cls, backend_name):
        return TextElementImpl.get_backend(backend_name)

    @saga("value")
    async def post_value_change(self, action, state_diff, previous):
        if action.payload.get("sync") is False:
            yield None
            return
        if action.type_name != self.RESTORE_STATE and action.payload.get("undoable") is False:
            yield None
            return
        self.set_text()
        if action.type_name == self.RESTORE_STATE:
            yield self.action(
                self.SET_WIDTH, value=self.max_width, undoable=False, sync=False
            )
        if self.obj_id is not None and self.mfp_sync_allowed():
            await MFPGUI().mfp.send(self.obj_id, 0, self.value)
            self.request_sync()

    @saga("style")
    async def update_all_styles(self, action, state_diff, previous):
        self._all_styles = self.combine_styles()
        self.label.set_color(self.get_color("text-element-text-color"))
        yield None

    async def update(self):
        pass

    async def label_edit_start(self):
        return self.value

    async def label_edit_finish(self, widget, new_text, aborted=False):
        if self.obj_id is None:
            await self.create(self.proc_type, None)
        if self.obj_id is None:
            log.warning("TextElement: could not create obj")
        elif new_text != self.value and not aborted:
            history = self.undo_history
            atom = history.atom("Edit text") if history else nullcontext()
            async with atom:
                await self.dispatch_setter(self.VALUE, new_text)
                if widget:
                    # just setting text, don't be aggressive about shrinking
                    await self.set_size(1.5 * widget.width, 1.5 * widget.height)
                self.set_text()
                self.request_sync()
        await self.update()

    async def end_edit(self):
        await BaseElement.end_edit(self)
        self.set_text()

    async def text_changed_cb(self, *args):
        await self.update()

    async def clicked(self):
        def newtext(txt):
            self.value = txt or ""
            self.set_text()

        if self.selected and self.clickchange:
            await self.app_window.cmd_get_input("New text:", newtext, self.value)
        return True

    def set_text(self):
        if len(self.value) > 0:
            self.label.set_markup(self.value)
        else:
            self.value = self.default
            self.label.set_markup(self.value)

    def unclicked(self):
        return True

    def select(self, *args):
        BaseElement.select(self)
        self.label.set_color(self.get_color("text-element-text-color"))
        self.redraw()
        self.draw_ports()

    def unselect(self, *args):
        BaseElement.unselect(self)
        self.label.set_color(self.get_color("text-element-text-color"))
        self.redraw()
        self.hide_ports()

    async def make_edit_mode(self):
        return LabelEditMode(
            self.app_window, self, self.label, multiline=True, markup=True, initial=self.value
        )

    def make_control_mode(self):
        return AltClickableControlMode(self.app_window, self, "Change text")

    @mutates("clickchange", "max_width", "value", "default", "save_in_preset", undoable=False)
    async def configure(self, params):
        self.save_in_preset = params.get("save_in_preset", self.save_in_preset)
        if params.get("value") is not None:
            new_text = params.get("value")
            if new_text != self.value:
                self.value = new_text
                self.set_text()

        if params.get("clickchange") is not None:
            self.clickchange = params["clickchange"]

        if params.get("default") is not None:
            self.default = params["default"]

        if params.get("max_width") is not None:
            self.max_width = params["max_width"]

        await super().configure(params)

        if "style" in params:
            newstyle = params["style"]
            if "font-face" in newstyle or "font-size" in newstyle:
                self.label.set_font_name(self.get_fontspec())

        await self.update()
