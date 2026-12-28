#! /usr/bin/env python
"""
base_element.py
A patch element is the parent of all GUI entities backed by MFP objects

Copyright (c) 2011 Bill Gribble <grib@billgribble.com>
"""

import asyncio
from abc import ABCMeta, abstractmethod
from contextlib import nullcontext

from flopsy import Action, Store, mutates, reducer, saga

from mfp import log
from mfp.gui_main import MFPGUI

from .colordb import ColorDB
from .layer import Layer
from .param_info import CodeBlock, DictOfProperty, ListOfInt, ParamInfo
from .undo_history import UndoableStore


class BaseElementImpl(metaclass=ABCMeta):
    @abstractmethod
    async def delete(self, **kwargs):
        await super().delete(**kwargs)

    @abstractmethod
    def update_badge(self):
        pass

    @abstractmethod
    def draw_ports(self):
        pass

    @abstractmethod
    def hide_ports(self):
        pass

    @abstractmethod
    async def set_size(self, width, height, **kwargs):
        await super().set_size(width, height, **kwargs)

    @abstractmethod
    async def move(self, x, y, **kwargs):
        await super().move(x, y, **kwargs)

    @abstractmethod
    def move_z(self, z):
        pass

    @abstractmethod
    def move_to_top(self):
        pass


BASE_STORE_ATTRS = {
    "obj_id": ParamInfo(label="Object ID", param_type=int, editable=False, sync=ParamInfo.SYNC_LOCAL),
    "obj_type": ParamInfo(label="Type", param_type=str, sync=ParamInfo.SYNC_CUSTOM),
    "obj_args": ParamInfo(label="Creation args", param_type=str, sync=ParamInfo.SYNC_CUSTOM),
    "display_type": ParamInfo(label="Display type", param_type=str, editable=False, sync=ParamInfo.SYNC_LOCAL),
    "obj_name": ParamInfo(label="Name", param_type=str, sync=ParamInfo.SYNC_CUSTOM),
    "obj_state": ParamInfo(label="State", param_type=int, editable=False, sync=ParamInfo.SYNC_LOCAL),
    "scope": ParamInfo(label="Lexical scope", param_type=str, sync=ParamInfo.SYNC_CUSTOM),
    "layer": ParamInfo(
        label="Layer",
        choices=lambda obj: (
            [(layer.name, layer) for layer in obj.layer.patch.layers] if obj and obj.layer else []
        ),
        param_type=Layer,
        sync=ParamInfo.SYNC_CUSTOM,
    ),
    "position_x": ParamInfo(label="X position", param_type=float, sync=ParamInfo.SYNC_CUSTOM),
    "position_y": ParamInfo(label="Y position", param_type=float, sync=ParamInfo.SYNC_CUSTOM),
    "position_z": ParamInfo(label="Z position", param_type=float, sync=ParamInfo.SYNC_CUSTOM),
    "patch_x": ParamInfo(label="X position (patch mode)", param_type=float, sync=ParamInfo.SYNC_LOCAL),
    "patch_y": ParamInfo(label="Y position (patch mode)", param_type=float, sync=ParamInfo.SYNC_LOCAL),
    "patch_z": ParamInfo(label="Z position (patch mode)", param_type=float, sync=ParamInfo.SYNC_LOCAL),
    "panel_x": ParamInfo(label="X position (panel mode)", param_type=float, sync=ParamInfo.SYNC_LOCAL),
    "panel_y": ParamInfo(label="Y position (panel mode)", param_type=float, sync=ParamInfo.SYNC_LOCAL),
    "panel_z": ParamInfo(label="Z position (panel mode)", param_type=float, sync=ParamInfo.SYNC_LOCAL),
    "panel_enable": ParamInfo(label="Enable panel display", param_type=bool, show=True, sync=ParamInfo.SYNC_PARAMS),
    "width": ParamInfo(label="Width", param_type=float, editable=False, show=True, sync=ParamInfo.SYNC_DEFERRED),
    "height": ParamInfo(label="Height", param_type=float, editable=False, show=True, sync=ParamInfo.SYNC_DEFERRED),
    "min_width": ParamInfo(label="Min width", param_type=float, sync=ParamInfo.SYNC_DEFERRED),
    "min_height": ParamInfo(label="Min height", param_type=float, sync=ParamInfo.SYNC_DEFERRED),
    "update_required": ParamInfo(label="Update required", param_type=bool, sync=ParamInfo.SYNC_LOCAL),
    "no_export": ParamInfo(label="No export", param_type=bool, sync=ParamInfo.SYNC_PARAMS),
    "is_export": ParamInfo(label="Is export", param_type=bool, sync=ParamInfo.SYNC_PARAMS),
    "num_inlets": ParamInfo(label="# inlets", param_type=int, editable=False, sync=ParamInfo.SYNC_LOCAL),
    "num_outlets": ParamInfo(label="# outlets", param_type=int, editable=False, sync=ParamInfo.SYNC_LOCAL),
    "dsp_inlets": ParamInfo(label="DSP inlets", param_type=ListOfInt, editable=False, sync=ParamInfo.SYNC_LOCAL),
    "dsp_outlets": ParamInfo(label="DSP outlets", param_type=ListOfInt, editable=False, sync=ParamInfo.SYNC_LOCAL),
    "style": ParamInfo(label="Style variables", param_type=dict, sync=ParamInfo.SYNC_CUSTOM),
    "export_offset_x": ParamInfo(label="Export offset X", param_type=float, sync=ParamInfo.SYNC_PARAMS),
    "export_offset_y": ParamInfo(label="Export offset Y", param_type=float, sync=ParamInfo.SYNC_PARAMS),
    "debug": ParamInfo(label="Enable debugging", param_type=bool, sync=ParamInfo.SYNC_LOCAL),
    "properties": ParamInfo(label="Properties", param_type=DictOfProperty, show=True, sync=ParamInfo.SYNC_PARAMS),
    "code": ParamInfo(label="Custom code", param_type=CodeBlock, show=True, sync=ParamInfo.SYNC_PARAMS),
}


class BaseElement(UndoableStore):
    """
    Parent class of elements represented in the patch window
    """

    store_attrs = BASE_STORE_ATTRS
    store_undoable = True

    style_defaults = {
        "porthole-width": 8,
        "porthole-height": 4,
        "porthole-border": 1,
        "porthole-minspace": 14,
        "padding": dict(left=4, top=2, right=4, bottom=2),
        "badge-size": 15,
    }

    PORT_IN = 0
    PORT_OUT = 1

    OBJ_NONE = 0
    OBJ_HALFCREATED = 1
    OBJ_ERROR = 2
    OBJ_COMPLETE = 3
    OBJ_DELETED = 4
    TINY_DELTA = 0.0001

    last_id = 0

    def __init__(self, window, x, y, **kwargs):
        if "id" not in kwargs or kwargs["id"] is None:
            self.id = BaseElement.last_id + 1
            BaseElement.last_id = self.id
        else:
            self.id = kwargs["id"]

        # MFP object and UI descriptors
        self.obj_id = None
        self.parent_id = None
        self.obj_name = None
        self.obj_type = None
        self.obj_args = None
        self.obj_state = self.OBJ_COMPLETE
        self.obj_ready = False
        self.obj_ready_event = asyncio.Event()
        self.scope = None
        self.num_inlets = 1
        self.num_outlets = 0
        self.dsp_inlets = []
        self.dsp_outlets = []
        self.dsp_context = ""
        self.connections_out = []
        self.connections_in = []
        self.is_export = False
        self.param_list = [a for a in self.store_attrs]
        self.code = None
        self.dnd_drop_port = 0
        self.app_window = window

        # Collect main-process sync policy from ParamInfo metadata across MRO
        self._mfp_sync_modes = {}
        for cls in type(self).__mro__:
            attrs = cls.__dict__.get("store_attrs")
            if isinstance(attrs, dict):
                for name, info in attrs.items():
                    if isinstance(info, ParamInfo):
                        mode = getattr(info, "sync", ParamInfo.SYNC_PARAMS)
                        if mode not in (None, ParamInfo.SYNC_LOCAL):
                            self._mfp_sync_modes[name] = mode
        self._sync_pending = False
        self._sync_task_pending = False

        # undo scope is the document/editor that owns this element's history
        self._undo_scope = None

        # container is either a layer or another BaseElement (graph-on-parent)
        self.container = None
        self.children = set()

        # could be the same as self.container but is definitely a layer
        self.layer = None

        self.tags = {}

        # these can't be initialized until there's a backend
        BaseElement.style_defaults.update(
            {
                "badge-edit-color": ColorDB().find("default-edit-badge-color"),
                "badge-learn-color": ColorDB().find("default-learn-badge-color"),
                "badge-error-color": ColorDB().find("default-error-badge-color"),
                "badge-play-color": ColorDB().find("default-play-badge-color"),
                "badge-record-color": ColorDB().find("default-record-badge-color"),
                "cursor-color": ColorDB().find("default-cursor-color"),
                "text-cursor-color": ColorDB().find("default-cursor-color"),
            }
        )

        # UI state
        self.position_x = x
        self.position_y = y
        self.position_z = 0
        self.export_offset_x = 0
        self.export_offset_y = 0
        self.min_width = 0
        self.min_height = 0
        self.width = None
        self.height = None
        self.drag_start_x = None
        self.drag_start_y = None
        self.selected = False
        self.editable = True
        self.debug = False
        self.update_required = False
        self.no_export = False
        self.edit_mode = None
        self.control_mode = None
        self.properties = {}
        self._property_defs = None
        self.style = {}
        self._all_styles = self.combine_styles()

        self.patch_x = x
        self.patch_y = y
        self.patch_z = 0
        self.panel_x = x
        self.panel_y = y
        self.panel_z = 0
        self.panel_enable = False

        # for interactive search
        self.highlight_text = None

        parent_kwargs = {"id": self.id}
        if "undoable" in kwargs:
            parent_kwargs["undoable"] = kwargs["undoable"] and self.store_undoable
        if not self.store_undoable:
            parent_kwargs["undoable"] = False

        super().__init__(window, x, y, **parent_kwargs)

    def __repr__(self):
        return f"<{type(self).__name__} {id(self)}>"

    @property
    def undo_scope(self):
        if self._undo_scope is not None:
            return self._undo_scope
        layer = getattr(self, "layer", None)
        if layer is not None and getattr(layer, "patch", None) is not None:
            return layer.patch
        container = getattr(self, "container", None)
        if container is not None:
            if getattr(container, "patch", None) is not None:
                return container.patch
            scope = getattr(container, "undo_scope", None)
            if scope is not None:
                return scope
        return None

    @property
    def undo_history(self):
        manager = getattr(self.app_window, "undo_manager", None)
        if manager is None:
            return None
        return manager.history_for(self)

    @classmethod
    def build(cls, *args, **kwargs):
        backend = cls.get_backend(MFPGUI().backend_name)
        if not backend:
            log.error(f"[build] No '{MFPGUI().backend_name}' backend found for {cls}")
            raise ValueError
        return backend(*args, **kwargs)

    def corners(self):
        return [
            (self.position_x, self.position_y),
            (self.position_x + self.width, self.position_y),
            (self.position_x + self.width, self.position_y + self.height),
            (self.position_x, self.position_y + self.height),
        ]

    @property
    def name(self):
        return self.obj_name

    @property
    def property_defs(self):
        async def assign_defs():
            self._property_defs = await MFPGUI().mfp.get_property_defs(self.obj_id)

        if self._property_defs is None:
            self._property_defs = {}
            MFPGUI().async_task(assign_defs())

        return self._property_defs

    @reducer
    def restore_state(self, action, state, previous):
        new_state = super().restore_state(self, action, state, previous)
        if state in ("position_x", "position_y", "position_z") and new_state is None:
            new_state = previous if previous is not None else 0.0

        trigger = action.payload.get("trigger")
        trigger_action = action.payload.get("action")

        if state == "display_type" and (
            (
                trigger.type_name == "REDO"
                and trigger_action.type_name == Store.STORE_INIT
            )
            or (
                trigger.type_name == "UNDO"
                and trigger_action.type_name == Store.STORE_DELETE
            )
        ):
            MFPGUI().appwin.register(self)

        if state in ("position_x", "position_y", "position_z"):
            self.position_set = True
        elif state == "layer":
            self.move_to_layer(new_state)

        return new_state

    def get_size(self):
        return (self.width, self.height)

    async def set_size(self, width, height, **kwargs):
        update_state = kwargs.get("update_state", True)
        prev_width = kwargs.get("previous_width", self.width)
        prev_height = kwargs.get("previous_height", self.height)
        changed_w = not self.width or abs(width - self.width) > BaseElement.TINY_DELTA
        changed_h = not self.height or abs(height - self.height) > BaseElement.TINY_DELTA

        undoable = kwargs.get("undoable", True) and self.store_undoable

        if self.width and self.height and not changed_w and not changed_h:
            return

        width = max(width, self.min_width)
        height = max(height, self.min_height)

        if update_state:
            undo_history = self.undo_history
            wrap_atom = (
                undoable
                and (changed_w or changed_h)
                and undo_history is not None
                and getattr(undo_history, "atoms_open", 0) <= 0
            )
            atom = undo_history.atom("Resize element") if wrap_atom else nullcontext()
            async with atom:
                if changed_w:
                    await self.dispatch(
                        self.action(self.SET_WIDTH, value=width, undoable=undoable),
                        previous=dict(width=prev_width),
                    )
                if changed_h:
                    await self.dispatch(
                        self.action(self.SET_HEIGHT, value=height, undoable=undoable),
                        previous=dict(height=prev_height),
                    )
        else:
            self.width = width
            self.height = height

        self.draw_ports()
        if not update_state:
            self.request_sync(deferred=True)

    def description(self):
        return self.obj_name

    def get_style(self, propname, default=None):
        return self._all_styles.get(propname, default)

    def get_position(self):
        return (self.position_x, self.position_y)

    def get_fontspec(self):
        return "{} {}px".format(self.get_style("font-face"), self.get_style("font-size"))

    def get_color(self, colorspec):
        rgba = None
        if self.debug:
            rgba = self.get_style(colorspec + ":debug")
        elif self.selected:
            rgba = self.get_style(colorspec + ":selected")
        if not rgba:
            rgba = self.get_style(colorspec)
        if not rgba:
            rgba = self.get_style(colorspec.split(":")[0])

        if not rgba:
            log.error(f"Could not find color {colorspec} in {self._all_styles}")
            return ColorDB().find(64, 64, 64, 255)
        if isinstance(rgba, str):
            return ColorDB().find(rgba)
        if isinstance(rgba, (list, tuple)):
            return ColorDB().find(rgba[0], rgba[1], rgba[2], rgba[3])
        if isinstance(rgba, int):
            return ColorDB().find(
                (rgba & 0xFF000000) >> 24,
                (rgba & 0xFF0000) >> 16,
                (rgba & 0xFF00) >> 8,
                rgba & 0xFF,
            )
        return rgba

    def combine_styles(self):
        styles = {}
        styles.update(MFPGUI().style_defaults)
        for base_type in reversed(type(self).mro()):
            if hasattr(base_type, "style_defaults"):
                styles.update(base_type.style_defaults)
        styles.update(self.style)
        return styles

    async def update(self):
        pass

    def event_source(self):
        return self

    def select(self):
        self.selected = True
        self.move_to_top()
        self.draw_ports()

    def unselect(self):
        self.selected = False
        self.draw_ports()

    def drag_start(self):
        self.drag_start_x = self.position_x
        self.drag_start_y = self.position_y

    async def drag_end(self):
        await self.move(
            self.position_x,
            self.position_y,
            update_state=True,
            previous_x=self.drag_start_x,
            previous_y=self.drag_start_y,
        )

    async def drag(self, dx, dy):
        if "drag" not in self.app_window.motion_overrides:
            await self.move(self.position_x + dx, self.position_y + dy, update_state=False)

    async def move(self, x, y, **kwargs):
        update_state = kwargs.get("update_state", True)
        previous_x = kwargs.get("previous_x", self.position_x)
        previous_y = kwargs.get("previous_y", self.position_y)
        undoable = kwargs.get("undoable", True) and self.store_undoable

        if update_state:
            dispatch_x = previous_x is None or abs(x - previous_x) > self.TINY_DELTA
            dispatch_y = previous_y is None or abs(y - previous_y) > self.TINY_DELTA
            undo_history = self.undo_history
            wrap_atom = (
                undoable
                and (dispatch_x or dispatch_y)
                and undo_history is not None
                and getattr(undo_history, "atoms_open", 0) <= 0
            )

            atom = undo_history.atom("Move element") if wrap_atom else nullcontext()
            async with atom:
                if dispatch_x:
                    await self.dispatch(
                        self.action(self.SET_POSITION_X, value=x, undoable=undoable),
                        previous=dict(position_x=previous_x),
                    )

                if dispatch_y:
                    await self.dispatch(
                        self.action(self.SET_POSITION_Y, value=y, undoable=undoable),
                        previous=dict(position_y=previous_y),
                    )
        else:
            self.position_x = x
            self.position_y = y

    def _is_restore_creation(self, action):
        if action.type_name != self.RESTORE_STATE:
            return False
        trigger = action.payload.get("trigger")
        trigger_action = action.payload.get("action")
        return (
            trigger is not None
            and trigger.type_name in ("UNDO", "REDO")
            and trigger_action is not None
            and trigger_action.type_name in (Store.STORE_INIT, Store.STORE_DELETE)
        )

    @saga("obj_name")
    async def name_changed(self, action, state_diff, previous):
        if self.obj_id and self.obj_name and not self._is_restore_creation(action):
            await MFPGUI().mfp.rename_obj(self.obj_id, self.obj_name)

    @saga("position_x", "position_y", "position_z")
    async def position_changed(self, action, state_diff, previous):
        if not (self.layer and self.layer.patch) or self.is_export:
            return

        if self.layer.patch.panel_mode or not self.panel_enable:
            if "position_x" in state_diff:
                yield self.action(self.SET_PANEL_X, value=self.position_x, undoable=False)
            if "position_y" in state_diff:
                yield self.action(self.SET_PANEL_Y, value=self.position_y, undoable=False)
            if "position_z" in state_diff:
                yield self.action(self.SET_PANEL_Z, value=self.position_z, undoable=False)

        if not self.layer.patch.panel_mode:
            if "position_x" in state_diff:
                yield self.action(self.SET_PATCH_X, value=self.position_x, undoable=False)
            if "position_y" in state_diff:
                yield self.action(self.SET_PATCH_Y, value=self.position_y, undoable=False)
            if "position_z" in state_diff:
                yield self.action(self.SET_PATCH_Z, value=self.position_z, undoable=False)
        if (
            action.payload.get("sync") is not False
            and (
                action.type_name == self.RESTORE_STATE
                or action.payload.get("undoable") is not False
                or action.payload.get("sync") is True
            )
        ):
            self.request_sync()

    async def delete(self, delete_obj=True, **kwargs):
        if self.obj_state == self.OBJ_DELETED:
            return
        undoable = kwargs.get("undoable", True) and self.store_undoable
        deleted_layer = self.layer
        MFPGUI().appwin.unregister(self)
        if isinstance(self.container, BaseElement) and self in self.container.children:
            self.container.children.remove(self)

        for conn in [c for c in self.connections_out]:
            await conn.delete(delete_obj=delete_obj, undoable=undoable)
        for conn in [c for c in self.connections_in]:
            await conn.delete(delete_obj=delete_obj, undoable=undoable)

        if delete_obj and self.obj_id is not None and not self.is_export:
            await MFPGUI().mfp.delete(self.obj_id)

        parent_kwargs = kwargs.copy()
        if not self.store_undoable:
            parent_kwargs["undoable"] = False
        # unregister() detaches from the layer; keep the layer in the
        # deletion snapshot so undo can restore/recreate the element.
        if deleted_layer is not None and self.layer is None:
            self.layer = deleted_layer
        try:
            await super().delete(**parent_kwargs)
        finally:
            self.layer = None
        self.obj_id = None
        self.obj_state = self.OBJ_DELETED

    @reducer("layer")
    def SET_LAYER(self, action, state, previous):
        new_layer = action.payload["value"]
        self.move_to_layer(new_layer)
        return new_layer

    @saga("style")
    async def update_all_styles(self, action, state_diff, previous):
        self._all_styles = self.combine_styles()
        self.request_sync()

    async def create(self, obj_type, init_args, undoable=True):
        undo_history = self.undo_history
        wrap_atom = (
            undoable
            and self.store_undoable
            and undo_history is not None
            and getattr(undo_history, "atoms_open", 0) <= 0
        )
        if not wrap_atom:
            return await self._create(obj_type, init_args, undoable=undoable)

        label = "Change element" if self.obj_id is not None else "Create element"
        async with undo_history.atom(label):
            return await self._create(obj_type, init_args, undoable=undoable)

    async def _create(self, obj_type, init_args, undoable=True):
        scopename = self.layer.scope
        patchname = self.layer.patch.obj_name
        connections_out = self.connections_out
        connections_in = self.connections_in
        self.connections_out = []
        self.connections_in = []

        undoable = undoable and self.store_undoable

        # FIXME: optional name-root argument?  Need to pass the number at all,
        # with the scope handling it?
        if self.obj_name is not None:
            name = self.obj_name
        else:
            name_index = self.app_window.object_counts_by_type.get(self.display_type, 0)
            name = f"{self.display_type}_{name_index:03d}"

        if self.obj_id is not None:
            await MFPGUI().mfp.set_gui_created(self.obj_id, False)
            await MFPGUI().mfp.delete(self.obj_id)
            self.obj_id = None

        # need to emit this signal before creating so that if
        # create() makes sub-objects with visible elements they
        # get put in the correct place in the object tree
        await MFPGUI().appwin.signal_emit("created", self)

        self.tags = {}
        self.update_badge()
        params = self.synced_params()
        objinfo = await MFPGUI().mfp.create(obj_type, init_args, patchname, scopename, name, params)

        if not objinfo or "obj_id" not in objinfo:
            self.app_window.hud_write("ERROR: Could not create, see log for details")

            if objinfo and "code" in objinfo:
                self.code = objinfo["code"]

            self.connections_out = connections_out
            self.connections_in = connections_in
            self.tags["errorcount"] = 1
            self.update_badge()
            return None

        if self.layer is not None and objinfo and isinstance(objinfo, dict):
            objinfo["layername"] = self.layer.name

        objinfo["obj_type"] = obj_type
        objinfo["undoable"] = undoable
        new_obj_id = objinfo.get("obj_id")
        del objinfo["obj_id"]

        # init state from objinfo
        await self.dispatch(
            self.action(self.CREATE_OBJECT, **objinfo), previous=dict(obj_state=None, obj_id=None)
        )

        await self.dispatch(self.action(self.SET_OBJ_ID, value=new_obj_id, undoable=undoable))

        MFPGUI().remember(self)
        await self.configure(objinfo)

        # rebuild connections if necessary
        for c in connections_in:
            if c.obj_2 is self and c.port_2 >= self.num_inlets:
                c.obj_2 = None
                await c.delete()
            elif c.obj_1 is None or c.obj_2 is None:
                await c.delete()
            else:
                self.connections_in.append(c)
                if not c.dashed:
                    await MFPGUI().mfp.connect(
                        c.obj_1.obj_id,
                        c.port_1,
                        c.obj_2.obj_id,
                        c.port_2,
                        show_gui=False,
                    )

        for c in connections_out:
            if c.obj_1 is self and c.port_1 >= self.num_outlets:
                c.obj_1 = None
                await c.delete()
            elif c.obj_1 is None or c.obj_2 is None:
                await c.delete()
            else:
                self.connections_out.append(c)
                if not c.dashed:
                    await MFPGUI().mfp.connect(
                        c.obj_1.obj_id,
                        c.port_1,
                        c.obj_2.obj_id,
                        c.port_2,
                        show_gui=False,
                    )
        self.draw_ports()
        self.send_params()

        await MFPGUI().mfp.set_gui_created(self.obj_id, True)

        self.app_window.refresh(self)

        self.obj_ready = True
        self.obj_ready_event.set()

        return self.obj_id

    @reducer(
        "scope",
        "num_inlets",
        "num_outlets",
        "dsp_inlets",
        "dsp_outlets",
        "obj_type",
        "obj_name",
        "obj_args",
        "obj_state",
        "properties",
    )
    def CREATE_OBJECT(self, action, state, previous_value):
        """
        Initialize store from creation payload
        """
        objinfo = action.payload
        if state in (
            "obj_type",
            "obj_state",
            "scope",
            "num_inlets",
            "num_outlets",
            "dsp_inlets",
            "dsp_outlets",
            "properties",
        ):
            return objinfo.get(state, previous_value)

        if state == "obj_name":
            return objinfo.get("name", previous_value)
        if state == "obj_args":
            return objinfo.get("initargs", previous_value)

        return previous_value

    @saga("scope")
    async def update_scope(self, action, state_diff, previous):
        if self.obj_id and not self._is_restore_creation(action):
            await MFPGUI().mfp.set_scope(self.obj_id, self.scope)

    def synced_params(self):
        prms = {}
        for k in self.param_list:
            val = getattr(self, k)
            if k == "layer" and val:
                prms["layername"] = val.name
                continue
            if isinstance(val, BaseElement):
                val = val.obj_id
            prms[k] = val

        outbound = []
        for c in self.connections_out:
            outbound.append(c.synced_params())
        prms["connection_info"] = outbound

        return prms

    SYNC_DELAY = 0.02

    @saga
    async def sync_mfp_params(self, action, state_diff, previous):
        if action.payload.get("sync") is False:
            yield None
            return
        if (
            action.type_name != self.RESTORE_STATE
            and action.payload.get("undoable") is False
            and action.payload.get("sync") is not True
        ):
            yield None
            return

        modes = {self._mfp_sync_modes.get(attr) for attr in state_diff}
        if ParamInfo.SYNC_PARAMS in modes or ParamInfo.SYNC_DEFERRED in modes:
            self.request_sync(deferred=(ParamInfo.SYNC_PARAMS not in modes))
        yield None

    def mfp_sync_allowed(self):
        manager = getattr(self.app_window, "undo_manager", None)
        return manager is None or not manager.suppressed

    def request_sync(self, deferred=False):
        if self.obj_id is None or not self.mfp_sync_allowed():
            return
        self._sync_pending = True
        if self._sync_task_pending:
            return
        self._sync_task_pending = True
        delay = self.SYNC_DELAY if deferred else 0
        MFPGUI().async_task(self._flush_sync(delay))

    async def _flush_sync(self, delay=0.0):
        if delay:
            await asyncio.sleep(delay)
        else:
            await asyncio.sleep(0)
        self._sync_task_pending = False
        if not self._sync_pending or self.obj_id is None:
            return
        if not self.mfp_sync_allowed():
            self._sync_pending = False
            return
        self._sync_pending = False
        self.send_params()

    def send_params(self, **extras):
        if self.obj_id is None:
            return
        self._sync_pending = False

        prms = self.synced_params()
        for k, v in extras.items():
            prms[k] = v

        MFPGUI().async_task(MFPGUI().mfp.set_params(self.obj_id, prms))

    def get_stage_position(self):
        if not self.container or not self.layer or self.container == self.layer:
            return (self.position_x, self.position_y)

        pos_x = self.position_x
        pos_y = self.position_y

        c = self.container
        while isinstance(c, BaseElement):
            pos_x += c.position_x
            pos_y += c.position_y
            c = c.container

        return (pos_x, pos_y)

    def port_center(self, port_dir, port_num):
        ppos = self.port_position(port_dir, port_num)
        pos_x, pos_y = self.get_stage_position()

        return (pos_x + ppos[0], pos_y + ppos[1])

    def port_size(self):
        return (self.get_style("porthole-width"), self.get_style("porthole-height"))

    def port_position(self, port_dir, port_num):
        """
        port_position returns the (x,y) position of the center of the
        porthole, on the object bounding box. If the rendered box is
        offset from that position, that can be handled in the renderer.
        """
        w = self.width
        h = self.height
        port_width = self.get_style("porthole-width")
        # inlet
        if port_dir == BaseElement.PORT_IN:
            if self.num_inlets < 2:
                spc = 0
            else:
                spc = max(
                    self.get_style("porthole-minspace"),
                    (
                        (w - port_width - 2.0 * self.get_style("porthole-border"))
                        / (self.num_inlets - 1.0)
                    ),
                )
            return (self.get_style("porthole-border") + spc * port_num + port_width / 2.0, 0)

        # outlet
        if self.num_outlets < 2:
            spc = 0
        else:
            spc = max(
                self.get_style("porthole-minspace"),
                (
                    (w - port_width - 2.0 * self.get_style("porthole-border"))
                    / (self.num_outlets - 1.0)
                ),
            )
        return (self.get_style("porthole-border") + spc * port_num + port_width / 2.0, h)

    def port_alloc(self):
        space = self.get_style("porthole-minspace")
        border = self.get_style("porthole-border")
        return (max(self.num_inlets, self.num_outlets) - 1) * space + 2 * border

    @mutates(
        "num_inlets",
        "num_outlets",
        "dsp_inlets",
        "dsp_outlets",
        "obj_name",
        "no_export",
        "is_export",
        "export_offset_x",
        "export_offset_y",
        "debug",
        "layer",
        "code",
        "properties",
        "style",
        "panel_x",
        "panel_y",
        "panel_z",
        "panel_enable",
        "patch_x",
        "patch_y",
        "patch_z",
        undoable=False,
    )
    async def configure(self, params):
        self.num_inlets = params.get("num_inlets", 0)
        self.num_outlets = params.get("num_outlets", 0)
        self.dsp_inlets = params.get("dsp_inlets", [])
        self.dsp_outlets = params.get("dsp_outlets", [])
        self.obj_name = params.get("name") or params.get("obj_name")
        self.no_export = params.get("no_export", False)
        self.is_export = params.get("is_export", False)
        self.export_offset_x = params.get("export_offset_x", 0)
        self.export_offset_y = params.get("export_offset_y", 0)
        self.patch_x = params.get("patch_x", self.patch_x)
        self.patch_y = params.get("patch_y", self.patch_y)
        self.patch_z = params.get("patch_z", self.patch_z)
        self.panel_x = params.get("panel_x", self.panel_x)
        self.panel_y = params.get("panel_y", self.panel_y)
        self.panel_z = params.get("panel_z", self.panel_z)
        self.panel_enable = params.get("panel_enable", self.panel_enable)
        self.debug = params.get("debug", False)
        self.code = params.get("code", None)
        self.properties = params.get("properties", {})

        newscope = params.get("scope", "__patch__")
        if (not self.scope) or newscope != self.scope:
            self.scope = newscope

        if params.get("tags") is not None and self.tags != params.get("tags"):
            self.tags = params.get("tags")
            self.update_badge()

        layer_name = params.get("layername") or params.get("layer")

        mypatch = (self.layer and self.layer.patch) or (
            self.app_window and self.app_window.selected_patch
        )
        layer = None
        if mypatch:
            layer = mypatch.find_layer(layer_name)

        if layer and self.layer != layer:
            self.move_to_layer(layer)

        if "style" in params:
            self.style.update(params.get("style"))

        self._all_styles = self.combine_styles()

        self.min_width = params.get("min_width", self.min_width)
        self.min_height = params.get("min_height", self.min_height)

        w_orig, h_orig = self.get_size()

        w = params.get("width") or w_orig
        h = params.get("height") or h_orig

        if "position_x" in params and "position_y" in params:
            xpos = params["position_x"]
            ypos = params["position_y"]

            await self.move(xpos, ypos)

        if "z_index" in params:
            self.move_z(params.get("z_index"))

        if (w != w_orig) or (h != h_orig):
            await self.set_size(w, h)

        self.draw_ports()
        self.app_window.refresh(self)

    def move_to_layer(self, layer):
        layer_child = False
        if layer is not None and getattr(layer, "patch", None) is not None:
            self._undo_scope = layer.patch
        if layer and layer == self.layer:
            return

        if self.layer:
            if self.container == self.layer:
                self.container = None
                layer_child = True
            # elif self.get_parent() is None:
            #    layer_child = True
            self.layer.remove(self)
        else:
            layer_child = True

        if layer:
            layer.add(self)
            if getattr(layer, "patch", None) is not None:
                self._undo_scope = layer.patch
            if layer_child:
                self.container = self.layer

        self.request_sync()

        for c in self.children:
            c.move_to_layer(layer)

        for c in self.connections_out + self.connections_in:
            c.move_to_layer(layer)

    async def make_edit_mode(self):
        return None

    def make_control_mode(self):
        # should be overridden
        return None

    async def begin_edit(self):
        if not self.editable:
            return False

        if not self.edit_mode:
            self.edit_mode = await self.make_edit_mode()
            if self.edit_mode:
                await self.edit_mode.setup()

        if self.edit_mode:
            self.app_window.input_mgr.enable_minor_mode(self.edit_mode)
        self.update_badge()

    async def end_edit(self):
        if self.edit_mode:
            self.app_window.input_mgr.disable_minor_mode(self.edit_mode)
            self.edit_mode = None
            self.app_window.refresh(self)
        self.update_badge()

    def begin_control(self):
        if not self.control_mode:
            self.control_mode = self.make_control_mode()

        if self.control_mode:
            self.app_window.input_mgr.enable_minor_mode(self.control_mode)

    def end_control(self):
        if self.control_mode:
            self.app_window.input_mgr.disable_minor_mode(self.control_mode)
            self.control_mode = None

    async def get_help_patch(self):
        info = await MFPGUI().mfp.get_tooltip_info(self.obj_id)
        return info.get("help_patch", self.help_patch)

    async def show_tip(self, xpos, ypos, details):
        tiptxt = None
        orig_x, orig_y = self.get_stage_position()

        if self.obj_id is None:
            return False

        for direction, num_ports in [
            (self.PORT_IN, self.num_inlets),
            (self.PORT_OUT, self.num_outlets),
        ]:
            for port_num in range(num_ports):
                x, y = self.port_position(direction, port_num)
                x += orig_x - 1
                y += orig_y - 1
                w, h = self.port_size()
                w += 2
                h += 4
                if direction == self.PORT_IN:
                    y -= h - 2
                if (xpos >= x - 1) and (xpos <= x + w) and (ypos >= y) and (ypos <= y + h):
                    tiptxt = await MFPGUI().mfp.get_tooltip(
                        self.obj_id, direction, port_num, details
                    )

        if tiptxt is None:
            tiptxt = await MFPGUI().mfp.get_tooltip(self.obj_id, None, None, details)
        self.app_window.hud_banner(tiptxt)
        return True

    def command(self, action, args):
        pass
