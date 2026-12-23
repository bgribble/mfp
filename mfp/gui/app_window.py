#! /usr/bin/env python
"""
app_window.py
The main MFP window and associated code
"""

import asyncio
from abc import ABC, abstractmethod

from mfp import log
from mfp.gui.collision import collision_check
from mfp.utils import SignalMixin

from ..gui_main import MFPGUI
from .backend_interfaces import BackendInterface
from .base_element import BaseElement
from .colordb import ColorDB, RGBAColor
from .console_manager import ConsoleManager
from .event import PatchSelectEvent
from .input_manager import InputManager
from .input_mode import InputMode
from .layer import Layer
from .modes.global_mode import GlobalMode
from .modes.patch_control import PatchControlMode
from .modes.patch_edit import PatchEditMode
from .prompter import Prompter
from .text_widget import TextWidget
from .undo_history import UndoableStore, UndoManager

UNDO_ACTION_LABEL_OVERRIDES = {
    "SET_CLICKCHANGE": "Set Click-to-change",
    "SET_ZEROPOINT": "Set Zero Point",
    "SET_OBJ_NAME": "Set Object Name",
}


class AppWindowImpl(BackendInterface, ABC):
    #####################
    # backend control

    @abstractmethod
    def initialize(self):
        pass

    @abstractmethod
    def shutdown(self):
        pass

    @abstractmethod
    def render(self):
        pass

    @abstractmethod
    def grab_focus(self):
        pass

    @abstractmethod
    def ready(self):
        pass

    #####################
    # coordinate transforms and zoom

    @abstractmethod
    def screen_to_canvas(self, x, y):
        pass

    @abstractmethod
    def canvas_to_screen(self, x, y):
        pass

    @abstractmethod
    def rezoom(self):
        pass

    @abstractmethod
    def get_size(self):
        pass

    #####################
    # element operations

    @abstractmethod
    def register(self, element):
        pass

    @abstractmethod
    def unregister(self, element):
        pass

    @abstractmethod
    def refresh(self, element):
        pass

    @abstractmethod
    async def select(self, element):
        pass

    @abstractmethod
    async def unselect(self, element):
        pass

    #####################
    # autoplace

    @abstractmethod
    def show_autoplace_marker(self, x, y):
        pass

    @abstractmethod
    def hide_autoplace_marker(self):
        pass

    #####################
    # HUD/cmd prompt/console

    @abstractmethod
    def hud_banner(self, message, display_time=3.0):
        pass

    @abstractmethod
    def hud_write(self, message, display_time=3.0):
        pass

    @abstractmethod
    def cmd_set_prompt(self, prompt, default="", space=True, filename=False):
        pass

    @abstractmethod
    def console_activate(self):
        pass

    #####################
    # clipboard

    @abstractmethod
    def clipboard_get(self):
        pass

    @abstractmethod
    def clipboard_set(self, cliptext):
        pass

    #####################
    # selection box

    @abstractmethod
    def show_selection_box(self, x0, y0, x1, y1):
        pass

    @abstractmethod
    def hide_selection_box(self):
        pass

    #####################
    # layers
    def layer_create(self, layer, patch):
        pass

    def layer_update(self, layer, patch):
        pass

    #####################
    # patches / MDI
    def add_patch(self, patch, **kwargs):
        pass

    #####################
    # log output

    @abstractmethod
    def log_write(self, message, level):
        pass

    #####################
    # key bindings display

    @abstractmethod
    def display_bindings(self):
        pass


def element_store_factory(element_type):
    def _inner(**kwargs):
        o = element_type.build(
            MFPGUI().appwin,
            kwargs.get("position_x", 0),
            kwargs.get("position_y", 0),
            id=kwargs.get("id", None),
            undoable=False,
        )
        log.debug(f"[factory] {o} {element_type}")

        MFPGUI().remember(o)
        MFPGUI().appwin.refresh(o)

        return o

    return _inner


class AppWindow(SignalMixin):
    def __init__(self, **kwargs):
        super().__init__()

        # self.objects is BaseElement instances representing the
        # currently-displayed patch(es)
        self.patches = []
        self.objects = []
        self.object_counts_by_type = {}

        self.selected_patch = None
        self.selected_layer = None
        self.zone_selected = "canvas"

        self.selected = []

        self.load_in_progress = 0
        self.quit_in_progress = False
        self.close_in_progress = False
        self.freewheel_in_progress = False
        self.last_activity_time = None
        self.dsp_info = {}
        self.dsp_load = 0.0

        self.undo_manager = UndoManager(
            hud_callback=lambda msg: self.hud_write(msg),
            active_scope_provider=lambda: self.selected_patch,
            action_labels=UNDO_ACTION_LABEL_OVERRIDES,
        )
        for undoable_type in UndoableStore.undoable_store_types:
            if undoable_type.store_type in ("BaseElement", "UndoHistory"):
                continue
            self.undo_manager.monitor(
                undoable_type, factory=element_store_factory(undoable_type)
            )

        # dumb colors
        self.color_unselected = self.get_color("stroke-color")
        self.color_transparent = ColorDB().find("transparent")
        self.color_selected = self.get_color("stroke-color:selected")
        self.color_bg = self.get_color("canvas-color")

        # viewport info has been modified by code (not a backend lib)
        self.viewport_zoom_set = False
        self.viewport_pos_set = False
        self.viewport_selection_set = False
        self.viewport_drag_active = False

        # impl-specific mapping of widgets to MFP display elements
        self.event_sources = {}

        # command line entry / prompted response
        self.cmd_prompt = None
        self.cmd_input = None
        self.cmd_input_filename = False

        for k, v in kwargs.items():
            if hasattr(self, k):
                setattr(self, k, v)

        # set up key and mouse handling
        self.input_mgr = InputManager(self)
        self.init_input()

        self.initialize()

        self.cmd_input = TextWidget.build(self)
        self.cmd_input.set_color(self.get_color("text-element-text-color"))

        self.cmd_manager = Prompter(
            self, self.cmd_input, completions=InputMode._bindings_by_label.keys()
        )

        # buffer editor
        self.buffer_editor = None

        # Python REPL
        self.console_manager = ConsoleManager.build("MFP interactive console", self)
        self.console_manager.start()

        self.init_loadmeter()

    @classmethod
    def get_backend(cls, backend_name):
        return AppWindowImpl.get_backend(backend_name)

    @classmethod
    def build(cls, *args, **kwargs):
        return cls.get_backend(MFPGUI().backend_name)(*args, **kwargs)

    def input_handler(self, target, signal, event, *rest):
        from mfp.gui.event import EnterEvent

        try:
            rv = self.input_mgr.handle_event(target, event)
            self.grab_focus()
            return rv
        except Exception as e:
            log.error("Error handling UI event", event)
            log.debug(e)
            log.debug_traceback(e)
            return False

    def init_loadmeter(self):
        async def loadmeter():
            while not self.quit_in_progress:
                if self.selected_patch:
                    await MFPGUI().mfp.dsp_load(self.selected_patch.obj_id)
                await asyncio.sleep(0.5)

        MFPGUI().async_task(loadmeter())

    def init_input(self):
        # set initial major mode
        self.input_mgr.global_mode = GlobalMode(self)
        self.input_mgr.major_mode = PatchEditMode(self)
        self.input_mgr.major_mode.enable()

        # hook up input signals
        self.signal_listen("button-press-event", self.input_handler)
        self.signal_listen("patch-select", self.input_handler)
        self.signal_listen("button-release-event", self.input_handler)
        self.signal_listen("key-press-event", self.input_handler)
        self.signal_listen("key-release-event", self.input_handler)
        self.signal_listen("motion-event", self.input_handler)
        self.signal_listen("scroll-event", self.input_handler)
        self.signal_listen("enter-event", self.input_handler)
        self.signal_listen("leave-event", self.input_handler)
        self.signal_listen("quit", self.quit)
        self.signal_listen("freewheel", self.freewheel_handler)
        self.signal_listen("dsp_load", self.dsp_load_handler)

        self.signal_listen("add", self.new_element_handler)

    def new_element_handler(self, target, signal, element):
        log.debug(f"new_element: {target} {signal} {element}")

    def freewheel_handler(self, target, signal, status):
        self.freewheel_in_progress = status

    def dsp_load_handler(self, target, signal, value):
        self.dsp_load = value

    def get_color(self, colorspec):
        from mfp.gui_main import MFPGUI

        rgba = MFPGUI().style_defaults.get(colorspec)
        if not rgba:
            return None
        elif isinstance(rgba, str):
            return ColorDB().find(rgba)
        elif isinstance(rgba, (list, tuple)):
            return ColorDB().find(rgba[0], rgba[1], rgba[2], rgba[3])
        else:
            return rgba

    def load_start(self):
        self.load_in_progress += 1
        if getattr(self, "undo_manager", None):
            self.undo_manager.suppress_begin()

    def load_complete(self):
        if getattr(self, "undo_manager", None):
            self.undo_manager.suppress_end()
        self.load_in_progress -= 1
        if self.load_in_progress <= 0:
            if self.selected_layer is None and self.selected_patch is not None:
                self.layer_select(self.selected_patch.layers[0])
            if self.selected_patch is None and len(self.patches):
                self.layer_select(self.patches[0].layers[0])

    def add_patch(self, patch_display, **kwargs):
        self.patches.append(patch_display)
        if len(patch_display.layers):
            self.layer_select(patch_display.layers[0])
        else:
            self.selected_patch = patch_display
            MFPGUI().async_task(
                self.signal_emit("patch-select", PatchSelectEvent(target=patch_display))
            )

    def object_visible(self, obj):
        patch = None

        if obj == self.console_manager:
            return True
        if obj == self.buffer_editor:
            return True
        if self.selected_layer:
            patch = self.selected_layer.patch
        if patch and patch.panel_mode:
            return obj.panel_enable
        if obj and hasattr(obj, "layer"):
            return obj.layer == self.selected_layer
        return True

    def active_layer(self):
        if self.selected_layer is None:
            if self.selected_patch is not None:
                self.layer_select(self.selected_patch.layers[0])

        return self.selected_layer

    @property
    def active_undo_history(self):
        manager = getattr(self, "undo_manager", None)
        if manager is None or self.selected_patch is None:
            return None
        return manager.history_for(self.selected_patch)

    def edit_major_mode(self):
        for o in self.selected:
            o.end_control()

        if isinstance(self.input_mgr.major_mode, PatchControlMode):
            self.input_mgr.set_major_mode(PatchEditMode(self))
        return True

    async def control_major_mode(self):
        for o in self.selected:
            await o.end_edit()

        if isinstance(self.input_mgr.major_mode, PatchEditMode):
            self.input_mgr.set_major_mode(PatchControlMode(self))

        for o in self.selected:
            o.begin_control()
        return True

    def register(self, element):
        self.objects.append(element)

        oldcount = self.object_counts_by_type.get(element.display_type, 0)
        self.object_counts_by_type[element.display_type] = oldcount + 1
        MFPGUI().async_task(self.signal_emit("add", element))

        if element.obj_id is not None:
            element.send_params()

    def unregister(self, element):
        if element in self.selected:
            MFPGUI().async_task(self.unselect(element))
        if element.layer:
            element.layer.remove(element)
        if element in self.objects:
            self.objects.remove(element)

        MFPGUI().async_task(self.signal_emit("remove", element))

    async def add_element(self, factory, x=None, y=None, on_created=None):
        if x is None:
            x = self.input_mgr.pointer_x
        if y is None:
            y = self.input_mgr.pointer_y

        async with self.undo_manager.atom("Create element", scope=self.selected_patch):
            try:
                b = factory(self, x, y)
            except Exception as e:
                log.debug(f"Error in factory: {e}")
                return True

            layer = self.active_layer()
            if layer is not None and hasattr(b, "_undo_scope"):
                b._undo_scope = layer.patch
            layer.add(b)
            self.register(b)
            self.refresh(b)
            await self.select(b)
            await b.begin_edit()
            if on_created is not None:
                await on_created(b)

            if not b.obj_ready:
                await b.obj_ready_event.wait()

        return b

    async def quit(self, *rest):
        from .patch_display import PatchDisplay

        if self.quit_in_progress:
            return

        log.debug("quit: received command from GUI or WM")
        self.quit_in_progress = True
        self.close_in_progress = True
        try:
            to_delete = [p for p in self.patches if p.deletable]
            for p in to_delete:
                await self.patch_close(p, allow_quit=False)
            allpatches = await MFPGUI().mfp.open_patches()
            guipatches = [p.obj_id for p in self.objects if isinstance(p, PatchDisplay)]
        except Exception as e:
            log.debug(f"Error while quitting: {e}")
            raise

        for a in allpatches:
            if a not in guipatches:
                log.debug("Some patches cannot be deleted, not quitting")
                log.debug(f"{allpatches} {guipatches}")
                self.close_in_progress = False
                return False

        if hasattr(self, "console_manager") and self.console_manager:
            self.console_manager.finish()

        await MFPGUI().mfp.quit()
        self.close_in_progress = False
        self.quit_in_progress = False
        log.debug("quit: shutdown complete")
        return True

    def console_write(self, msg, bring_to_front=False):
        self.console_manager.append(msg)
        if bring_to_front:
            self.console_manager.bring_to_front = True

    def console_show_prompt(self, msg):
        self.console_manager.show_prompt(msg)
        self.console_activate()

    async def cmd_get_input(
        self, prompt, callback, default="", filename=False, incremental=False, space=True
    ):
        await self.cmd_manager.get_input(prompt, callback, default, filename, incremental, space)

    async def clipboard_cut(self, pointer_pos):
        if self.selected:
            await self.clipboard_copy(pointer_pos)
            await self.delete_selected()
            return True
        return False

    async def clipboard_copy(self, pointer_pos):
        if self.selected:
            cliptxt = await MFPGUI().mfp.clipboard_copy(
                pointer_pos, [o.obj_id for o in self.selected if o.obj_id is not None]
            )
            self.clipboard_set(cliptxt)
            return True
        return False

    async def clipboard_paste(self, pointer_pos=None, action_label="Paste"):
        from .patch_display import PatchDisplay

        cliptxt = self.clipboard_get()
        if not cliptxt:
            return False

        patch = self.selected_patch
        layer = self.selected_layer
        if patch is None or layer is None:
            return False

        before_ids = set(MFPGUI().objects)
        async with self.undo_manager.atom(action_label, scope=patch):
            newobj = await MFPGUI().mfp.clipboard_paste(
                cliptxt, patch.obj_id, layer.scope, None, layer.name
            )
            if not newobj:
                return False

            await self.unselect_all()
            new_elements = [
                obj
                for obj_id, obj in MFPGUI().objects.items()
                if obj_id not in before_ids
            ]

            with self.undo_manager.suppress():
                for obj in new_elements:
                    if isinstance(obj, PatchDisplay):
                        continue
                    if obj.layer != layer:
                        await obj.dispatch_setter("layer", layer)
                    if obj not in self.selected:
                        await self.select(obj)

            recorded = []
            for obj in new_elements:
                if isinstance(obj, PatchDisplay):
                    continue
                if not getattr(obj, "store_undoable", True):
                    continue
                if await self.undo_manager.record_new_store(obj, scope=patch):
                    recorded.append(obj)

            recorded_set = set(recorded)
            connections = []
            seen_connections = set()
            for obj in recorded:
                for conn in list(getattr(obj, "connections_out", [])) + list(
                    getattr(obj, "connections_in", [])
                ):
                    if conn in seen_connections:
                        continue
                    if not getattr(conn, "store_undoable", True):
                        continue
                    if (
                        getattr(conn, "obj_1", None) in recorded_set
                        and getattr(conn, "obj_2", None) in recorded_set
                    ):
                        seen_connections.add(conn)
                        connections.append(conn)
            for conn in connections:
                await self.undo_manager.record_new_store(conn, scope=patch)

        return bool(new_elements)

    def find_contained(self, x0, y0, x1, y1):
        if x0 > x1:
            x0, x1 = x1, x0
        if y0 > y1:
            y0, y1 = y1, y0

        enclosed = []
        selection_corners = [(x0, y0), (x1, y0), (x0, y1), (x1, y1)]
        for obj in self.selected_layer.objects:
            if obj.parent_id and MFPGUI().recall(obj.parent_id).parent_id:
                continue
            corners = obj.corners()

            if corners and collision_check(selection_corners, corners):
                enclosed.append(obj)

        return enclosed


# additional methods in @extends wrappers
from . import app_window_layer  # noqa
from . import app_window_views  # noqa
from . import app_window_select  # noqa
